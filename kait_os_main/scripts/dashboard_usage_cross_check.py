from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from kait_os_main.core.common.request_analytics import (
    classify_request_analytics_client,
    is_conversation_turn_metadata,
)
from kait_os_main.core.common.message_analytics_projection import (
    ANALYTICS_PROJECTION_RULES_VERSION,
)
from kait_os_main.db_models.database import DATABASE_URL
from kait_os_main.services.system.dashboard_metrics_service import (
    LEDGER_RECONCILIATION_GRACE_DAYS,
    _build_client_bucket_case_sql,
    USAGE_WINDOW_DAYS,
    _bind_cutoff,
    _day_window_start,
)
from kait_os_main.services.system.dashboard_usage_sql import (
    build_bounded_cached_tokens_sql,
    build_conversation_turn_condition_sql,
    build_ledger_reconciliation_sql,
)


def _resolve_database_url(explicit_url: str | None) -> str:
    candidate = (explicit_url or os.getenv("DATABASE_URL") or DATABASE_URL or "").strip()
    if not candidate:
        raise RuntimeError("DATABASE_URL is required for dashboard usage cross-check")
    return candidate


def _build_queries(*, dialect: str) -> tuple[dict[str, str], str]:
    bounded_cached_tokens_sql = build_bounded_cached_tokens_sql(dialect=dialect, alias="tl")
    ledger_reconciliation_sql = build_ledger_reconciliation_sql(
        dialect=dialect, column="cm.message_metadata"
    )
    turn_condition_sql = build_conversation_turn_condition_sql(
        dialect=dialect, column="cm.message_metadata"
    )
    if dialect == "sqlite":
        ledger_turn_key_sql = (
            "CAST(tl.session_id AS TEXT) || ':' || COALESCE("
            "CAST(tl.turn_index AS TEXT), CAST(tl.message_id AS TEXT), CAST(tl.ledger_id AS TEXT))"
        )
    else:
        ledger_turn_key_sql = (
            "concat(tl.session_id::text, ':', COALESCE("
            "tl.turn_index::text, tl.message_id::text, tl.ledger_id::text))"
        )

    queries = {
        "threads_total": "SELECT COUNT(*) FROM chat_sessions WHERE user_id = :user_id",
        # The Usage tab leads with threads_30d and the token totals. Without a query for
        # each, neither headline number could be falsified by this tool or any test.
        "threads_30d": """
            SELECT COUNT(*)
            FROM chat_sessions cs
            WHERE cs.user_id = :user_id
              AND cs.created_at >= :cutoff
        """,
        "output_tokens_30d": """
            SELECT COALESCE(SUM(tl.output_tokens), 0)
            FROM token_ledger tl
            WHERE tl.user_id = :user_id
              AND tl.created_at >= :cutoff
        """,
        "reasoning_tokens_30d": """
            SELECT COALESCE(SUM(tl.reasoning_tokens), 0)
            FROM token_ledger tl
            WHERE tl.user_id = :user_id
              AND tl.created_at >= :cutoff
        """,
        "turns_total": f"""
            SELECT COUNT(*)
            FROM chat_messages cm
            WHERE cm.user_id = :user_id
              AND cm.sender_type = 'user'
              AND {turn_condition_sql}
        """,
        "assistant_rows_30d": """
            SELECT COUNT(*)
            FROM chat_messages
            WHERE user_id = :user_id
              AND sender_type IN ('assistant', 'ai')
              AND timestamp >= :cutoff
        """,
        "ledger_rows_30d": """
            SELECT COUNT(*)
            FROM token_ledger tl
            WHERE tl.user_id = :user_id
              AND tl.created_at >= :cutoff
        """,
        "input_tokens_30d": """
            SELECT COALESCE(SUM(tl.input_tokens), 0)
            FROM token_ledger tl
            WHERE tl.user_id = :user_id
              AND tl.created_at >= :cutoff
        """,
        "raw_cached_tokens_30d": """
            SELECT COALESCE(SUM(tl.cached_tokens), 0)
            FROM token_ledger tl
            WHERE tl.user_id = :user_id
              AND tl.created_at >= :cutoff
        """,
        "bounded_cached_tokens_30d": f"""
            SELECT COALESCE(SUM({bounded_cached_tokens_sql}), 0)
            FROM token_ledger tl
            WHERE tl.user_id = :user_id
              AND tl.created_at >= :cutoff
        """,
        "cached_turns_30d": f"""
            SELECT COUNT(DISTINCT CASE
                WHEN {bounded_cached_tokens_sql} > 0 THEN {ledger_turn_key_sql}
            END)
            FROM token_ledger tl
            WHERE tl.user_id = :user_id
              AND tl.created_at >= :cutoff
        """,
        "turn_metadata_30d": """
            SELECT message_metadata
            FROM chat_messages
            WHERE user_id = :user_id
              AND sender_type = 'user'
              AND timestamp >= :cutoff
        """,
    }
    return queries, ledger_reconciliation_sql


async def _run(args: argparse.Namespace) -> int:
    database_url = _resolve_database_url(args.database_url)
    engine = create_async_engine(database_url, echo=False)
    now_utc = datetime.now(UTC)

    async with engine.connect() as conn:
        dialect = "sqlite" if conn.engine.dialect.name == "sqlite" else "postgresql"
        queries, ledger_reconciliation_sql = _build_queries(dialect=dialect)
        turn_condition_sql = build_conversation_turn_condition_sql(
            dialect=dialect, column="cm.message_metadata"
        )
        client_condition_sql = _build_client_bucket_case_sql(
            dialect=dialect, column="cm.message_metadata"
        )
        # Window boundaries come from the service helpers, not a local re-derivation:
        # a cross-check that computes its own cutoff can agree with a broken service
        # (or disagree with a correct one) purely because the two windows differ.
        cutoff = _bind_cutoff(_day_window_start(now_utc, days=USAGE_WINDOW_DAYS), dialect=dialect)
        params = {"user_id": args.user_id, "cutoff": cutoff}
        payload: dict[str, object] = {}
        for key, sql in queries.items():
            result = await conn.execute(text(sql), params)
            if key == "turn_metadata_30d":
                # Deliberately unfiltered in SQL: turn selection is re-derived here in
                # Python so a drift between the predicate and its SQL mirror surfaces
                # as a mismatch against the service's SQL-side aggregate.
                # Pass the raw column through: SQLite hands back a JSON string and
                # both helpers coerce it, so pre-narrowing to dict drops the payload.
                rows = result.fetchall()
                turn_rows = [metadata for (metadata,) in rows if is_conversation_turn_metadata(metadata)]
                total_turns = len(turn_rows)
                payload["turns_30d"] = total_turns
                payload["runtime_authored_rows_30d"] = len(rows) - total_turns
                unknown_turns = sum(
                    1 for metadata in turn_rows if classify_request_analytics_client(metadata) == "unknown"
                )
                payload["unknown_client_ratio_30d"] = round((unknown_turns / total_turns), 4) if total_turns > 0 else 0.0
                continue
            payload[key] = int(result.scalar() or 0)

        reconciliation_params = {
            **params,
            "ledger_cutoff": _bind_cutoff(
                _day_window_start(
                    now_utc, days=USAGE_WINDOW_DAYS + LEDGER_RECONCILIATION_GRACE_DAYS
                ),
                dialect=dialect,
            ),
        }
        reconciliation_row = (
            await conn.execute(text(ledger_reconciliation_sql), reconciliation_params)
        ).mappings().one()
        witnessed_input_tokens_30d = int(reconciliation_row.get("witnessed_input_tokens") or 0)
        unreconciled_input_tokens_30d = int(reconciliation_row.get("unreconciled_input_tokens") or 0)
        payload["witnessed_usage_rows_30d"] = int(reconciliation_row.get("witnessed_usage_rows") or 0)
        payload["witnessed_input_tokens_30d"] = witnessed_input_tokens_30d
        payload["witnessed_output_tokens_30d"] = int(reconciliation_row.get("witnessed_output_tokens") or 0)
        payload["unreconciled_input_tokens_30d"] = unreconciled_input_tokens_30d
        payload["unreconciled_output_tokens_30d"] = int(reconciliation_row.get("unreconciled_output_tokens") or 0)
        payload["unreconciled_sessions_30d"] = int(reconciliation_row.get("unreconciled_sessions") or 0)
        # Projection audit: coverage plus a direct derived-vs-projected comparison, so an
        # operator can falsify the materialized classification rather than trust it.
        projection_row = (
            await conn.execute(
                text(
                    f"""
                    SELECT COUNT(*) AS user_rows,
                           COALESCE(SUM(CASE WHEN cm.analytics_rules_version = :rules_version
                                             THEN 1 ELSE 0 END), 0) AS projected_rows,
                           COALESCE(SUM(CASE WHEN cm.analytics_rules_version = :rules_version
                                              AND cm.is_conversation_turn THEN 1 ELSE 0 END), 0) AS projected_turns,
                           COALESCE(SUM(CASE WHEN cm.analytics_rules_version = :rules_version
                                              AND ({turn_condition_sql}) THEN 1 ELSE 0 END), 0) AS derived_turns,
                           COALESCE(SUM(CASE WHEN cm.analytics_rules_version = :rules_version
                                              AND (cm.is_conversation_turn IS DISTINCT FROM ({turn_condition_sql}))
                                             THEN 1 ELSE 0 END), 0) AS turn_disagreements,
                           COALESCE(SUM(CASE WHEN cm.analytics_rules_version = :rules_version
                                              AND (COALESCE(cm.analytics_client, '') <> ({client_condition_sql}))
                                             THEN 1 ELSE 0 END), 0) AS client_disagreements
                    FROM chat_messages cm
                    WHERE cm.user_id = :user_id
                      AND cm.sender_type = 'user'
                    """
                ),
                {**params, "rules_version": ANALYTICS_PROJECTION_RULES_VERSION},
            )
        ).mappings().one()
        payload["analytics_projection"] = {
            "rules_version": ANALYTICS_PROJECTION_RULES_VERSION,
            **{key: int(value or 0) for key, value in projection_row.items()},
        }

        payload["ledger_reconciliation_ratio_30d"] = (
            round(1.0 - (unreconciled_input_tokens_30d / witnessed_input_tokens_30d), 4)
            if witnessed_input_tokens_30d > 0
            else None
        )

    await engine.dispose()
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Cross-check dashboard usage aggregates with raw SQL")
    parser.add_argument("--database-url", dest="database_url", default=None)
    parser.add_argument("--user-id", dest="user_id", required=True)
    args = parser.parse_args()
    UUID(args.user_id)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
