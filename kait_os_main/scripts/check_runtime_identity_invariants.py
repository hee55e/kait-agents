from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from kait_os_main.db_models.database import AsyncSessionLocal, engine

CHAT_MESSAGE_METADATA_COLUMNS = ("message_metadata", "metadata")
JOURNAL_IDENTITY_PAYLOAD_PATHS = (
    ("payload_user_id", "payload->>'user_id'"),
    ("payload_data_user_id", "payload#>>'{data,user_id}'"),
    ("payload_metadata_user_id", "payload#>>'{metadata,user_id}'"),
    ("payload_actor_account_id", "payload#>>'{actor,account_id}'"),
    ("payload_data_actor_account_id", "payload#>>'{data,actor,account_id}'"),
    ("payload_metadata_actor_account_id", "payload#>>'{metadata,actor,account_id}'"),
)
IDENTITY_SURFACE_FINDING_KEYS = {
    "execution_states_null_user_id",
    "chat_messages_null_user_id",
    "execution_input_identity_projection_missing_or_wrong",
    "execution_input_identity_projection_mismatch",
    "chat_message_metadata_actor_account_conflict",
    "execution_journal_orphan_execution_id",
    "execution_journal_runtime_orphan_execution_id",
    "execution_journal_payload_identity_mismatch",
}
JOURNAL_ORPHAN_AUDIT_ALLOWLIST = {
    "sentinel_zero_uuid_test_execution",
    "parent_entity_deleted",
    "historical_state_pruned_or_missing",
}


def _row_dict(row: Any) -> dict[str, Any]:
    data = dict(row)
    for key, value in list(data.items()):
        if hasattr(value, "isoformat"):
            data[key] = value.isoformat()
        elif value is not None:
            data[key] = str(value) if key.endswith("_id") or key in {"execution_id", "session_id", "message_id"} else value
    return data


def _quote_identifier(value: str) -> str:
    if not value.replace("_", "").isalnum():
        raise ValueError(f"unsafe SQL identifier: {value!r}")
    return '"' + value.replace('"', '""') + '"'


async def _table_columns(db: Any, table_name: str) -> set[str]:
    rows = (
        await db.execute(
            text(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = :table_name
                """
            ),
            {"table_name": table_name},
        )
    ).mappings().all()
    return {str(row["column_name"]) for row in rows}


async def _chat_message_actor_identity_issues(
    db: Any,
    *,
    lookback_hours: int,
    limit: int,
) -> list[dict[str, Any]]:
    columns = await _table_columns(db, "chat_messages")
    metadata_column = next((candidate for candidate in CHAT_MESSAGE_METADATA_COLUMNS if candidate in columns), None)
    if metadata_column is None or "user_id" not in columns:
        return []
    id_column = next((candidate for candidate in ("message_id", "id", "chat_message_id") if candidate in columns), None)
    id_expr = f"{_quote_identifier(id_column)}::text" if id_column else "NULL::text"
    created_column = "created_at" if "created_at" in columns else "timestamp" if "timestamp" in columns else None
    created_filter = f"AND {_quote_identifier(created_column)} > now() - make_interval(hours => :hours)" if created_column else ""
    order_expr = f"{_quote_identifier(created_column)} DESC" if created_column else f"{id_expr} DESC NULLS LAST"
    metadata_expr = _quote_identifier(metadata_column)

    actor_conflict_rows = (
        await db.execute(
            text(
                f"""
                SELECT {id_expr} AS message_id,
                       user_id::text AS user_id,
                       sender_type,
                       {metadata_expr}->>'user_id' AS metadata_user_id,
                       {metadata_expr}->'actor'->>'kind' AS actor_kind,
                       {metadata_expr}->'actor'->>'account_id' AS actor_account_id
                FROM chat_messages
                WHERE user_id IS NOT NULL
                  {created_filter}
                  AND {metadata_expr}->'actor'->>'kind' IN ('owner_user', 'resident_ai')
                  AND coalesce({metadata_expr}->'actor'->>'account_id','') <> user_id::text
                ORDER BY {order_expr}
                LIMIT :limit
                """
            ),
            {"hours": int(lookback_hours), "limit": int(limit)},
        )
    ).mappings().all()
    return [_row_dict(row) for row in actor_conflict_rows]


async def _execution_journal_orphan_summary(db: Any) -> dict[str, Any]:
    journal_columns = await _table_columns(db, "execution_event_journal")
    if "execution_id" not in journal_columns:
        return {
            "total": 0,
            "allowed_total": 0,
            "runtime_total": 0,
            "allowed_by_reason": [],
            "runtime_samples": [],
        }

    summary = (
        await db.execute(
            text(
                """
                WITH orphan AS (
                    SELECT journal.*,
                           CASE
                             WHEN journal.execution_id::text LIKE '00000000-0000-0000-0000-%'
                               THEN 'sentinel_zero_uuid_test_execution'
                             WHEN journal.ai_instance_id IS NOT NULL AND ai.ai_instance_id IS NULL
                               THEN 'parent_entity_deleted'
                             WHEN journal.created_at < now() - interval '7 days'
                               THEN 'historical_state_pruned_or_missing'
                             ELSE 'runtime_orphan'
                           END AS orphan_reason
                    FROM execution_event_journal journal
                    LEFT JOIN execution_states state ON state.execution_id = journal.execution_id
                    LEFT JOIN ai_instances ai ON ai.ai_instance_id = journal.ai_instance_id
                    WHERE journal.execution_id IS NOT NULL
                      AND state.execution_id IS NULL
                )
                SELECT count(*) AS total,
                       count(*) FILTER (WHERE orphan_reason <> 'runtime_orphan') AS allowed_total,
                       count(*) FILTER (WHERE orphan_reason = 'runtime_orphan') AS runtime_total
                FROM orphan
                """
            )
        )
    ).mappings().first()
    allowed_rows = (
        await db.execute(
            text(
                """
                WITH orphan AS (
                    SELECT journal.*,
                           CASE
                             WHEN journal.execution_id::text LIKE '00000000-0000-0000-0000-%'
                               THEN 'sentinel_zero_uuid_test_execution'
                             WHEN journal.ai_instance_id IS NOT NULL AND ai.ai_instance_id IS NULL
                               THEN 'parent_entity_deleted'
                             WHEN journal.created_at < now() - interval '7 days'
                               THEN 'historical_state_pruned_or_missing'
                             ELSE 'runtime_orphan'
                           END AS orphan_reason
                    FROM execution_event_journal journal
                    LEFT JOIN execution_states state ON state.execution_id = journal.execution_id
                    LEFT JOIN ai_instances ai ON ai.ai_instance_id = journal.ai_instance_id
                    WHERE journal.execution_id IS NOT NULL
                      AND state.execution_id IS NULL
                )
                SELECT orphan_reason, count(*) AS total,
                       min(created_at) AS first_created_at,
                       max(created_at) AS last_created_at
                FROM orphan
                WHERE orphan_reason <> 'runtime_orphan'
                GROUP BY orphan_reason
                ORDER BY total DESC
                """
            )
        )
    ).mappings().all()
    runtime_rows = (
        await db.execute(
            text(
                """
                WITH orphan AS (
                    SELECT journal.*,
                           CASE
                             WHEN journal.execution_id::text LIKE '00000000-0000-0000-0000-%'
                               THEN 'sentinel_zero_uuid_test_execution'
                             WHEN journal.ai_instance_id IS NOT NULL AND ai.ai_instance_id IS NULL
                               THEN 'parent_entity_deleted'
                             WHEN journal.created_at < now() - interval '7 days'
                               THEN 'historical_state_pruned_or_missing'
                             ELSE 'runtime_orphan'
                           END AS orphan_reason
                    FROM execution_event_journal journal
                    LEFT JOIN execution_states state ON state.execution_id = journal.execution_id
                    LEFT JOIN ai_instances ai ON ai.ai_instance_id = journal.ai_instance_id
                    WHERE journal.execution_id IS NOT NULL
                      AND state.execution_id IS NULL
                )
                SELECT execution_id::text, event_type, user_id::text, session_id::text, created_at
                FROM orphan
                WHERE orphan_reason = 'runtime_orphan'
                ORDER BY created_at DESC
                LIMIT 20
                """
            )
        )
    ).mappings().all()
    return {
        "total": int((summary or {}).get("total") or 0),
        "allowed_total": int((summary or {}).get("allowed_total") or 0),
        "runtime_total": int((summary or {}).get("runtime_total") or 0),
        "allowed_by_reason": [_row_dict(row) for row in allowed_rows],
        "runtime_samples": [_row_dict(row) for row in runtime_rows],
    }


async def _execution_journal_payload_identity_mismatches(
    db: Any,
    *,
    lookback_hours: int,
    limit: int,
) -> list[dict[str, Any]]:
    journal_columns = await _table_columns(db, "execution_event_journal")
    required = {"execution_id", "payload"}
    if not required.issubset(journal_columns):
        return []
    explicit_identity_expr = "COALESCE(" + ", ".join(
        f"NULLIF({expr}, '')" for _name, expr in JOURNAL_IDENTITY_PAYLOAD_PATHS
    ) + ")"
    seq_expr = "journal.seq" if "seq" in journal_columns else "NULL::integer"
    event_type_expr = "journal.event_type" if "event_type" in journal_columns else "NULL::text"
    created_filter = ""
    order_expr = "journal.execution_id::text"
    if "created_at" in journal_columns:
        created_filter = "AND journal.created_at > now() - make_interval(hours => :hours)"
        order_expr = "journal.created_at DESC"
    rows = (
        await db.execute(
            text(
                f"""
                SELECT journal.execution_id::text AS execution_id,
                       state.user_id::text AS user_id,
                       {seq_expr} AS seq,
                       {event_type_expr} AS event_type,
                       {explicit_identity_expr} AS explicit_payload_user_id
                FROM execution_event_journal journal
                JOIN execution_states state ON state.execution_id = journal.execution_id
                WHERE state.user_id IS NOT NULL
                  {created_filter}
                  AND {explicit_identity_expr} IS NOT NULL
                  AND {explicit_identity_expr} <> state.user_id::text
                ORDER BY {order_expr}
                LIMIT :limit
                """
            ),
            {"hours": int(lookback_hours), "limit": int(limit)},
        )
    ).mappings().all()
    return [_row_dict(row) for row in rows]


async def run_audit(args: argparse.Namespace) -> dict[str, Any]:
    async with AsyncSessionLocal() as db:
        execution_null_user = (
            await db.execute(text("SELECT count(*) FROM execution_states WHERE user_id IS NULL"))
        ).scalar_one()
        chat_null_user = (await db.execute(text("SELECT count(*) FROM chat_messages WHERE user_id IS NULL"))).scalar_one()
        missing_projection_rows = (
            await db.execute(
                text(
                    """
                    SELECT execution_id::text, status, user_id::text, session_id::text,
                           coalesce(input_data->>'source','<none>') AS source,
                           input_data->'metadata'->>'user_id' AS metadata_user_id,
                           input_data->'metadata'->'actor'->>'account_id' AS actor_account_id,
                           created_at, updated_at
                    FROM execution_states
                    WHERE created_at > now() - make_interval(hours => :hours)
                      AND (
                        input_data IS NULL
                        OR NOT (input_data ? 'metadata')
                        OR coalesce(input_data->>'source','') = ''
                        OR coalesce(input_data->'metadata'->>'user_id','') <> user_id::text
                        OR (
                          input_data->'metadata'->'actor'->>'kind' IN (
                            'owner_user', 'user', 'human', 'account_owner', 'self_user',
                            'resident_ai', 'ai', 'assistant', 'agent', 'persistent_ai'
                          )
                          AND coalesce(input_data->'metadata'->'actor'->>'account_id','') <> user_id::text
                        )
                      )
                    ORDER BY created_at DESC
                    LIMIT :limit
                    """
                ),
                {"hours": int(args.lookback_hours), "limit": int(args.limit)},
            )
        ).mappings().all()
        mismatch_rows = (
            await db.execute(
                text(
                    """
                    SELECT execution_id::text, status, user_id::text,
                           input_data->'metadata'->>'user_id' AS metadata_user_id,
                           input_data->'metadata'->'actor'->>'account_id' AS actor_account_id,
                           coalesce(input_data->>'source','<none>') AS source, created_at
                    FROM execution_states
                    WHERE created_at > now() - make_interval(hours => :hours)
                      AND (
                        (input_data->'metadata'->>'user_id' IS NOT NULL AND input_data->'metadata'->>'user_id' <> user_id::text)
                        OR (input_data->'metadata'->'actor'->>'account_id' IS NOT NULL AND input_data->'metadata'->'actor'->>'account_id' <> user_id::text)
                      )
                    ORDER BY created_at DESC
                    LIMIT :limit
                    """
                ),
                {"hours": int(args.lookback_hours), "limit": int(args.limit)},
            )
        ).mappings().all()
        source_summary = (
            await db.execute(
                text(
                    """
                    SELECT coalesce(input_data->>'source','<none>') AS source,
                           count(*) AS total,
                           count(*) FILTER (WHERE NOT (input_data ? 'metadata')) AS missing_metadata,
                           count(*) FILTER (WHERE coalesce(input_data->>'source','') = '') AS missing_source,
                           count(*) FILTER (WHERE coalesce(input_data->'metadata'->>'user_id','') <> user_id::text) AS missing_or_wrong_metadata_user_id,
                           count(*) FILTER (WHERE coalesce(input_data->'metadata'->'actor'->>'account_id','') <> user_id::text) AS missing_or_wrong_actor_account_id
                    FROM execution_states
                    WHERE created_at > now() - make_interval(hours => :hours)
                    GROUP BY source
                    ORDER BY missing_or_wrong_actor_account_id DESC, total DESC
                    LIMIT :limit
                    """
                ),
                {"hours": int(args.lookback_hours), "limit": int(args.limit)},
            )
        ).mappings().all()
        chat_metadata_actor_conflicts = await _chat_message_actor_identity_issues(
            db,
            lookback_hours=int(args.lookback_hours),
            limit=int(args.limit),
        )
        journal_orphan_summary = await _execution_journal_orphan_summary(db)
        journal_orphan_count = int(journal_orphan_summary.get("total") or 0)
        journal_runtime_orphan_count = int(journal_orphan_summary.get("runtime_total") or 0)
        journal_payload_mismatches = await _execution_journal_payload_identity_mismatches(
            db,
            lookback_hours=int(args.lookback_hours),
            limit=int(args.limit),
        )

    findings = []
    if execution_null_user:
        findings.append("execution_states_null_user_id")
    if chat_null_user:
        findings.append("chat_messages_null_user_id")
    if missing_projection_rows:
        findings.append("execution_input_identity_projection_missing_or_wrong")
    if mismatch_rows:
        findings.append("execution_input_identity_projection_mismatch")
    if chat_metadata_actor_conflicts:
        findings.append("chat_message_metadata_actor_account_conflict")
    if journal_runtime_orphan_count:
        findings.append("execution_journal_orphan_execution_id")
        findings.append("execution_journal_runtime_orphan_execution_id")
    if journal_payload_mismatches:
        findings.append("execution_journal_payload_identity_mismatch")

    return {
        "ok": not findings,
        "timestamp": datetime.now(UTC).isoformat(),
        "lookback_hours": int(args.lookback_hours),
        "findings": findings,
        "execution_states_null_user_id_count": int(execution_null_user or 0),
        "chat_messages_null_user_id_count": int(chat_null_user or 0),
        "missing_projection_count_sampled": len(missing_projection_rows),
        "mismatch_count_sampled": len(mismatch_rows),
        "chat_metadata_actor_conflict_count_sampled": len(chat_metadata_actor_conflicts),
        "journal_orphan_execution_id_count": journal_orphan_count,
        "journal_runtime_orphan_execution_id_count": journal_runtime_orphan_count,
        "journal_orphan_allowlist": sorted(JOURNAL_ORPHAN_AUDIT_ALLOWLIST),
        "journal_orphan_allowed_by_reason": journal_orphan_summary.get("allowed_by_reason", []),
        "journal_runtime_orphan_samples": journal_orphan_summary.get("runtime_samples", []),
        "journal_payload_mismatch_count_sampled": len(journal_payload_mismatches),
        "missing_projection_samples": [_row_dict(row) for row in missing_projection_rows],
        "mismatch_samples": [_row_dict(row) for row in mismatch_rows],
        "chat_metadata_actor_conflict_samples": chat_metadata_actor_conflicts,
        "journal_payload_mismatch_samples": journal_payload_mismatches,
        "source_summary": [_row_dict(row) for row in source_summary],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Audit KAIT execution/session user identity invariants.")
    parser.add_argument("--lookback-hours", type=int, default=24)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--json", action="store_true")
    return parser


def main() -> None:
    args = build_parser().parse_args()

    async def _main_async() -> dict[str, Any]:
        try:
            return await run_audit(args)
        finally:
            await engine.dispose()

    result = asyncio.run(_main_async())
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
