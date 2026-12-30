from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text

from kait_os_main.db_models.database import AsyncSessionLocal, engine
from kait_os_main.services.execution.identity_invariants import ensure_execution_identity_metadata


EXECUTION_BACKFILL_WHERE_SQL = """
    user_id IS NOT NULL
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
"""


def _quote_identifier(value: str) -> str:
    if not value.replace("_", "").isalnum():
        raise ValueError(f"unsafe SQL identifier: {value!r}")
    return '"' + value.replace('"', '""') + '"'


def _normalize_lookback_hours(value: Any) -> int | None:
    if value in (None, "", 0):
        return None
    hours = int(value)
    return hours if hours > 0 else None


def _normalize_uuid(value: Any) -> UUID | str:
    try:
        return UUID(str(value))
    except Exception:
        return str(value)


def build_backfilled_input_data(row: dict[str, Any]) -> dict[str, Any]:
    input_data = row.get("input_data") if isinstance(row.get("input_data"), dict) else {}
    source = str(input_data.get("source") or row.get("source") or "human_input")
    return ensure_execution_identity_metadata(
        input_data,
        user_id=_normalize_uuid(row.get("user_id")),
        ai_instance_id=_normalize_uuid(row.get("ai_instance_id")) if row.get("ai_instance_id") else None,
        origin=source,
    )


def summarize_change(before: dict[str, Any] | None, after: dict[str, Any]) -> dict[str, Any]:
    before = before if isinstance(before, dict) else {}
    before_metadata = before.get("metadata") if isinstance(before.get("metadata"), dict) else {}
    before_actor = before_metadata.get("actor") if isinstance(before_metadata.get("actor"), dict) else {}
    after_metadata = after.get("metadata") if isinstance(after.get("metadata"), dict) else {}
    after_actor = after_metadata.get("actor") if isinstance(after_metadata.get("actor"), dict) else {}
    return {
        "source_before": before.get("source"),
        "source_after": after.get("source"),
        "metadata_user_id_before": before_metadata.get("user_id"),
        "metadata_user_id_after": after_metadata.get("user_id"),
        "metadata_user_id_changed": before_metadata.get("user_id") != after_metadata.get("user_id"),
        "actor_kind_before": before_actor.get("kind"),
        "actor_kind_after": after_actor.get("kind"),
        "actor_account_id_before": before_actor.get("account_id"),
        "actor_account_id_after": after_actor.get("account_id"),
        "actor_account_id_changed": before_actor.get("account_id") != after_actor.get("account_id"),
    }


async def _fetch_execution_candidates(
    db: Any,
    *,
    limit: int,
    source: str | None,
    lookback_hours: int | None = None,
) -> list[dict[str, Any]]:
    source_filter = ""
    lookback_filter = ""
    params: dict[str, Any] = {"limit": int(limit)}
    if source:
        source_filter = "AND coalesce(input_data->>'source','<none>') = :source"
        params["source"] = source
    if lookback_hours:
        lookback_filter = "AND created_at > now() - make_interval(hours => :lookback_hours)"
        params["lookback_hours"] = int(lookback_hours)
    rows = (
        await db.execute(
            text(
                f"""
                SELECT execution_id::text, user_id::text, ai_instance_id::text, session_id::text,
                       status, input_data, coalesce(input_data->>'source','') AS source, created_at, updated_at
                FROM execution_states
                WHERE {EXECUTION_BACKFILL_WHERE_SQL}
                  {source_filter}
                  {lookback_filter}
                ORDER BY created_at ASC
                LIMIT :limit
                """
            ),
            params,
        )
    ).mappings().all()
    return [dict(row) for row in rows]


async def _count_execution_candidates(
    db: Any,
    *,
    source: str | None,
    lookback_hours: int | None = None,
) -> int:
    source_filter = ""
    lookback_filter = ""
    params: dict[str, Any] = {}
    if source:
        source_filter = "AND coalesce(input_data->>'source','<none>') = :source"
        params["source"] = source
    if lookback_hours:
        lookback_filter = "AND created_at > now() - make_interval(hours => :lookback_hours)"
        params["lookback_hours"] = int(lookback_hours)
    return int(
        (
            await db.execute(
                text(
                    f"""
                    SELECT count(*)
                    FROM execution_states
                    WHERE {EXECUTION_BACKFILL_WHERE_SQL}
                      {source_filter}
                      {lookback_filter}
                    """
                ),
                params,
            )
        ).scalar_one()
        or 0
    )


async def run_backfill(args: argparse.Namespace) -> dict[str, Any]:
    lookback_hours = _normalize_lookback_hours(getattr(args, "lookback_hours", None))
    async with AsyncSessionLocal() as db:
        total_execution_candidates = await _count_execution_candidates(
            db,
            source=args.source,
            lookback_hours=lookback_hours,
        )
        execution_rows = await _fetch_execution_candidates(
            db,
            limit=args.limit,
            source=args.source,
            lookback_hours=lookback_hours,
        )
        execution_changes = []
        updated_executions = 0
        for row in execution_rows:
            before = row.get("input_data") if isinstance(row.get("input_data"), dict) else {}
            after = build_backfilled_input_data(row)
            change = {
                "kind": "execution_state",
                "execution_id": row.get("execution_id"),
                "status": row.get("status"),
                "summary": summarize_change(before, after),
            }
            execution_changes.append(change)
            if args.write:
                await db.execute(
                    text(
                        """
                        UPDATE execution_states
                        SET input_data = CAST(:input_data AS jsonb), updated_at = now()
                        WHERE execution_id = CAST(:execution_id AS uuid)
                        """
                    ),
                    {"execution_id": row["execution_id"], "input_data": json.dumps(after, ensure_ascii=False)},
                )
                updated_executions += 1

        if args.write:
            await db.commit()
        else:
            await db.rollback()

    return {
        "ok": True,
        "timestamp": datetime.now(UTC).isoformat(),
        "dry_run": not bool(args.write),
        "write": bool(args.write),
        "limit": int(args.limit),
        "source": args.source,
        "lookback_hours": lookback_hours,
        "total_candidates": total_execution_candidates,
        "total_execution_candidates": total_execution_candidates,
        "sampled_count": len(execution_rows),
        "sampled_execution_count": len(execution_rows),
        "updated_count": updated_executions,
        "updated_execution_count": updated_executions,
        "changes": execution_changes[: int(args.sample_output_limit)],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Backfill execution_states.input_data identity projection from DB user_id authority.")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--sample-output-limit", type=int, default=20)
    parser.add_argument("--source", default=None)
    parser.add_argument("--lookback-hours", type=int, default=None, help="Optionally bound repair to rows newer than this many hours.")
    parser.add_argument("--write", action="store_true", help="Mutate execution_states.input_data. Default is dry-run.")
    parser.add_argument("--json", action="store_true")
    return parser


def main() -> None:
    args = build_parser().parse_args()

    async def _main_async() -> dict[str, Any]:
        try:
            return await run_backfill(args)
        finally:
            await engine.dispose()

    result = asyncio.run(_main_async())
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
