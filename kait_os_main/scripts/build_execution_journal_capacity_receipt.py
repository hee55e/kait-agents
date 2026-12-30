"""Build a bounded read-only execution-journal payload capacity receipt.

The receipt measures one exact journal row or a bounded session/event cohort. It
never copies the source payload into the receipt and exposes no destructive mode.

Examples:
    python -m kait_os_main.scripts.build_execution_journal_capacity_receipt \
        --execution-id 11111111-1111-1111-1111-111111111111 --seq 7

    python -m kait_os_main.scripts.build_execution_journal_capacity_receipt \
        --session-id 22222222-2222-2222-2222-222222222222 \
        --event-type terminal_projection_committed --limit 20
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import UUID

from sqlalchemy import text


_RECEIPT_SCHEMA = "kait.execution_journal.payload_capacity_receipt.v1"
_QUERY_REVISION = "execution_journal_payload_capacity_v1"
_DEFAULT_EVENT_TYPE = "terminal_projection_committed"
_DEFAULT_LIMIT = 20
_MAX_LIMIT = 100


def measure_payload(
    payload: Any,
    *,
    postgres_payload_datum_bytes: int,
    postgres_json_text_utf8_bytes: int,
) -> dict[str, int]:
    """Return three explicitly non-interchangeable byte metrics."""

    canonical_bytes = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return {
        "postgres_payload_datum_bytes_pg_column_size": int(postgres_payload_datum_bytes),
        "postgres_payload_text_utf8_bytes_octet_length": int(postgres_json_text_utf8_bytes),
        "python_canonical_json_utf8_bytes_sort_keys_compact": len(canonical_bytes),
    }


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def build_capacity_receipt(
    *,
    database_fingerprint: Mapping[str, Any],
    selection: Mapping[str, Any],
    query_revision: str,
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Build a payload-free derived receipt from bounded query rows."""

    samples: list[dict[str, Any]] = []
    for row in rows:
        metrics = measure_payload(
            row.get("payload"),
            postgres_payload_datum_bytes=int(row["postgres_payload_datum_bytes"]),
            postgres_json_text_utf8_bytes=int(row["postgres_json_text_utf8_bytes"]),
        )
        samples.append(
            {
                "journal_id": str(row["journal_id"]),
                "execution_id": str(row["execution_id"]),
                "seq": int(row["seq"]),
                "event_type": str(row["event_type"]),
                "source": str(row["source"]),
                "created_at": _iso(row.get("created_at")),
                **metrics,
            }
        )

    return {
        "schema": _RECEIPT_SCHEMA,
        "status": "PASS",
        "transaction": "READ ONLY",
        "database_fingerprint": dict(database_fingerprint),
        "query_revision": str(query_revision),
        "selection": dict(selection),
        "serialization_contract": {
            "postgres_storage_metric": "pg_column_size(payload)",
            "postgres_text_metric": "octet_length(payload::text)",
            "python_canonical_metric": (
                "len(json.dumps(value, ensure_ascii=False, sort_keys=True, "
                "separators=(',', ':'), allow_nan=False).encode('utf-8'))"
            ),
            "compression_interpretation": (
                "PostgreSQL datum bytes may differ from logical JSON text/canonical bytes; "
                "none of the three metrics may be relabeled as generic MB."
            ),
        },
        "sample_row_count": len(samples),
        "samples": samples,
        "mutation_count": 0,
        "retirement_disposition": "HOLD",
        "retirement_gate": {
            "historical_row_rewrite": "FORBIDDEN",
            "arbitrary_row_slice": "FORBIDDEN",
            "required_before_destructive_phase": [
                "whole-execution archive manifest",
                "checksum and object-count verification",
                "isolated restore",
                "replay/projection equivalence",
                "retention and legal-hold clearance",
                "explicit Owner approval",
                "bounded cancellation and rollback reference",
            ],
        },
    }


async def load_capacity_rows(
    db: Any,
    *,
    execution_id: UUID | None,
    seq: int | None,
    session_id: UUID | None,
    event_type: str,
    limit: int,
) -> tuple[dict[str, Any], dict[str, Any], list[Mapping[str, Any]]]:
    """Read exactly one row or a bounded cohort in a read-only transaction."""

    await db.execute(text("SET TRANSACTION READ ONLY"))
    database_fingerprint = dict(
        (
            await db.execute(
                text(
                    "SELECT current_database() AS database_name, "
                    "current_setting('server_version') AS server_version, "
                    "inet_server_addr()::text AS server_addr, "
                    "inet_server_port() AS server_port"
                )
            )
        ).mappings().one()
    )

    common_projection = """
        SELECT
            journal_id::text AS journal_id,
            execution_id::text AS execution_id,
            seq,
            event_type,
            source,
            created_at,
            pg_column_size(payload) AS postgres_payload_datum_bytes,
            octet_length(payload::text) AS postgres_json_text_utf8_bytes,
            payload
        FROM execution_event_journal
    """

    if execution_id is not None:
        result = await db.execute(
            text(
                common_projection
                + """
                WHERE execution_id = CAST(:execution_id AS uuid)
                  AND seq = :seq
                LIMIT 1
                """
            ),
            {"execution_id": str(execution_id), "seq": int(seq)},
        )
        rows = list(result.mappings().all())
        selection = {
            "mode": "exact_row",
            "table": "execution_event_journal",
            "column": "payload",
            "predicate": "execution_id = exact UUID AND seq = exact integer",
            "execution_id": str(execution_id),
            "seq": int(seq),
            "cohort_row_count": len(rows),
            "sample_limit": 1,
        }
        return database_fingerprint, selection, rows

    count = int(
        (
            await db.execute(
                text(
                    """
                    SELECT count(*)::int
                    FROM execution_event_journal
                    WHERE session_id = CAST(:session_id AS uuid)
                      AND event_type = :event_type
                    """
                ),
                {"session_id": str(session_id), "event_type": event_type},
            )
        ).scalar_one()
    )
    result = await db.execute(
        text(
            common_projection
            + """
            WHERE session_id = CAST(:session_id AS uuid)
              AND event_type = :event_type
            ORDER BY octet_length(payload::text) DESC, created_at DESC, seq DESC
            LIMIT :limit
            """
        ),
        {
            "session_id": str(session_id),
            "event_type": event_type,
            "limit": int(limit),
        },
    )
    rows = list(result.mappings().all())
    selection = {
        "mode": "bounded_session_event_cohort",
        "table": "execution_event_journal",
        "column": "payload",
        "predicate": "session_id = exact UUID AND event_type = exact string",
        "session_id": str(session_id),
        "event_type": event_type,
        "cohort_row_count": count,
        "sample_order": "octet_length(payload::text) DESC, created_at DESC, seq DESC",
        "sample_limit": int(limit),
    }
    return database_fingerprint, selection, rows


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("--execution-id", type=UUID, help="Exact execution UUID.")
    selector.add_argument("--session-id", type=UUID, help="Exact session UUID for a bounded cohort.")
    parser.add_argument("--seq", type=int, help="Exact journal sequence; required with --execution-id.")
    parser.add_argument(
        "--event-type",
        default=_DEFAULT_EVENT_TYPE,
        help=f"Exact event type for --session-id. Defaults to {_DEFAULT_EVENT_TYPE}.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=_DEFAULT_LIMIT,
        help=f"Bounded cohort sample size, 1..{_MAX_LIMIT}. Defaults to {_DEFAULT_LIMIT}.",
    )
    parser.add_argument("--output", help="Optional JSON receipt path. Stdout always receives the receipt.")
    return parser


def _validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.execution_id is not None and args.seq is None:
        parser.error("--seq is required with --execution-id")
    if args.session_id is not None and args.seq is not None:
        parser.error("--seq is only valid with --execution-id")
    if args.seq is not None and args.seq < 0:
        parser.error("--seq must be non-negative")
    if not 1 <= int(args.limit) <= _MAX_LIMIT:
        parser.error(f"--limit must be between 1 and {_MAX_LIMIT}")
    if not str(args.event_type or "").strip():
        parser.error("--event-type must not be blank")


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    from kait_os_main.db_models.database import AsyncSessionLocal, dispose_database_engine

    try:
        async with AsyncSessionLocal(purpose="maintenance") as db:
            database_fingerprint, selection, rows = await load_capacity_rows(
                db,
                execution_id=args.execution_id,
                seq=args.seq,
                session_id=args.session_id,
                event_type=str(args.event_type),
                limit=int(args.limit),
            )
            return build_capacity_receipt(
                database_fingerprint=database_fingerprint,
                selection=selection,
                query_revision=_QUERY_REVISION,
                rows=rows,
            )
    finally:
        await dispose_database_engine()


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    _validate_args(parser, args)
    receipt = asyncio.run(_run(args))
    serialized = json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        destination = Path(args.output)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(serialized, encoding="utf-8")
    print(serialized, end="")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
