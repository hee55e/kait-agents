"""Self-healing for the dashboard's two materialized projections.

WHY THIS EXISTS
---------------
``chat_messages`` analytics columns and ``token_ledger`` pricing columns are
write-time caches of jsonb derivations (owners:
``core/common/message_analytics_projection.py`` and
``core/common/token_ledger_pricing_projection.py``). Readers detect rows written
under other rules via the ``*_rules_version`` fingerprint and fall back to
deriving from metadata — correct, but up to 20x slower (analytics) or priced at
the base rate with a disclosed count (pricing). Until now the only repair was a
human running ``scripts/backfill_*_projection.py``; a deploy that shipped a
process without the write-path hooks (it happened on 2026-07-30 and again on
2026-08-01) or a vocabulary change left the degradation in place until someone
noticed a log line.

This module turns that repair into a scheduled behavior with two entry points:

* ``startup/lifecycle.py`` runs one pass as DEFERRED startup work on the API
  server (after first-ready, per the runtime surface startup pruning contract),
  which heals the common case — a deploy that changed the vocabulary — minutes
  after the new code boots.
* ``workers/graph_worker.py`` runs an hourly arq cron pass, which bounds how
  long staleness produced DURING runtime (a still-running hookless process) can
  accumulate.

WHAT A PASS DOES
----------------
1. Census: count stale rows grouped by the version they carry, with the newest
   row timestamp per version. For ``chat_messages`` this is an index-only scan
   of the analytics covering index; for ``token_ledger`` it is a heap scan of a
   modest table that never touches TOAST.
2. Writer-signal evaluation (the census is also the detector):
   * a stale version group whose newest row is RECENT and NON-NULL means some
     live process is stamping under different rules — a split-version
     deployment. Backfilling would start a rewrite fight between the two
     processes, so the pass HOLDS and reports ``writer_version_conflict``.
   * a NULL/unstamped group whose newest row is recent means a live writer has
     no projection hook at all (the 2026-07-30/08-01 incident class). Healing
     those rows is one-directional and safe, so the pass proceeds and reports
     ``active_stale_writer`` so the root cause is visible even while the
     symptom keeps being repaired.
3. Backfill: the SAME batched, keyset/PK-cursor statements the manual scripts
   use (they import them from here), committed per batch.
4. ``VACUUM (ANALYZE)`` on PostgreSQL when enough rows were rewritten: a large
   UPDATE breaks the visibility map and with it the index-only scans the
   projections exist to serve.

Cross-process exclusion uses a PostgreSQL advisory lock; on SQLite (single
local deployment, instant backfills, serialized writers) passes are idempotent
and simply proceed. A pass NEVER raises: every failure is captured in the
returned report, logged, and visible via the startup results in ``/health``.

KNOWN LIMIT
-----------
The fingerprint can only witness which RULES stamped a row, not whether the
stamped values still describe the row's current metadata. A hookless process
that UPDATES an already-stamped row leaves a current-version stamp over
superseded metadata; no version predicate can see that. The write-path
``before_update`` hook is the only guard for it.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import blake2b
from time import perf_counter
from typing import Any, Awaitable, Callable, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kait_os_main.core.common.message_analytics_projection import (
    ANALYTICS_PROJECTION_RULES_VERSION,
)
from kait_os_main.core.common.token_ledger_pricing_projection import (
    TOKEN_LEDGER_PRICING_RULES_VERSION,
    build_token_ledger_pricing_projection,
)
from kait_os_main.utils.datetime_utils import get_utc_now

logger = logging.getLogger(__name__)

# Session-scoped PostgreSQL advisory lock key for the whole heal pass. Derived
# from a name rather than hardcoded so the value is reproducible from source.
PROJECTION_SELF_HEAL_ADVISORY_LOCK_KEY: Final[int] = int.from_bytes(
    blake2b(b"kait:projection_self_heal", digest_size=8).digest(), "big", signed=True
)

# Newest-row cutoff for "a live writer is producing this version RIGHT NOW".
# Floored at module load time: rows older than this process's code cannot have
# been written by a process newer than it, so blaming them would hold the
# post-deploy startup heal for the entire window.
_HEALER_LOADED_AT_UTC: Final[datetime] = get_utc_now()


def _coerce_row_datetime(value: Any) -> datetime | None:
    """Normalize a raw-SQL timestamp (PG datetime / SQLite text) to aware UTC."""

    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    return None


# ---------------------------------------------------------------------------
# chat_messages analytics projection — shared statements
# ---------------------------------------------------------------------------

def build_message_projection_stale_where_sql(*, alias: str = "cm") -> str:
    """Rows needing (re)projection: never stamped, or stamped under other rules.

    Same predicate as ``build_analytics_projection_stale_sql`` (reader side),
    kept as a WHERE fragment for counting and candidate selection.
    """

    return (
        f"({alias}.analytics_rules_version IS NULL "
        f"OR {alias}.analytics_rules_version <> :rules_version)"
    )


def build_message_projection_update_sql(*, dialect: str, scoped_to_user: bool) -> str:
    """One PK-batched UPDATE computing the projection with the reader's own SQL.

    Moved verbatim from ``scripts/backfill_message_analytics_projection.py`` so
    the manual script and the self-heal job can never drift apart. The
    projection is computed with the SAME SQL the reader would otherwise use, so
    the stored value is by construction the value the derivation produces.
    """

    # Imported here (not module level) to keep this module importable without
    # dragging the full dashboard service graph in at worker boot.
    from kait_os_main.services.system.dashboard_metrics_service import _build_client_bucket_case_sql
    from kait_os_main.services.system.dashboard_usage_sql import (
        build_conversation_turn_condition_sql,
        build_witnessed_usage_tokens_sql,
    )

    turn_sql = build_conversation_turn_condition_sql(dialect=dialect, column="cm.message_metadata")
    client_sql = _build_client_bucket_case_sql(dialect=dialect, column="cm.message_metadata")
    witnessed_input, witnessed_output = build_witnessed_usage_tokens_sql(
        dialect=dialect, column="cm.message_metadata"
    )
    user_filter = "AND cm.user_id = :user_id" if scoped_to_user else ""
    # NULLIF(..., 0) keeps "nothing left to witness" as NULL rather than a zero that a
    # reader could mistake for a measured value.
    return f"""
        WITH candidate AS (
            SELECT cm.message_id
            FROM chat_messages cm
            WHERE {build_message_projection_stale_where_sql(alias="cm")}
              {user_filter}
            ORDER BY cm.message_id
            LIMIT :batch_size
        )
        UPDATE chat_messages AS cm
        SET is_conversation_turn = CASE
                WHEN cm.sender_type = 'user' THEN ({turn_sql})
                ELSE NULL
            END,
            analytics_client = CASE
                WHEN cm.sender_type = 'user' THEN ({client_sql})
                ELSE NULL
            END,
            witnessed_input_tokens = CASE
                WHEN cm.sender_type IN ('assistant', 'ai') THEN NULLIF({witnessed_input}, 0)
                ELSE NULL
            END,
            witnessed_output_tokens = CASE
                WHEN cm.sender_type IN ('assistant', 'ai') THEN NULLIF({witnessed_output}, 0)
                ELSE NULL
            END,
            analytics_rules_version = :rules_version
        FROM candidate
        WHERE cm.message_id = candidate.message_id
    """


async def _count_stale_message_rows(conn: AsyncConnection, *, user_id: object | None) -> int:
    sql = (
        "SELECT COUNT(*) FROM chat_messages cm "
        f"WHERE {build_message_projection_stale_where_sql(alias='cm')}"
        + (" AND cm.user_id = :user_id" if user_id is not None else "")
    )
    params: dict[str, object] = {"rules_version": ANALYTICS_PROJECTION_RULES_VERSION}
    if user_id is not None:
        params["user_id"] = user_id
    return int((await conn.execute(text(sql), params)).scalar() or 0)


async def backfill_message_projection(
    conn: AsyncConnection,
    *,
    dialect: str,
    batch_size: int = 5000,
    max_rows: int = 0,
    user_id: object | None = None,
    on_batch: Callable[[int, int, float], None] | None = None,
) -> int:
    """PK-batched projection backfill with a commit per batch; returns rows written.

    The statement never holds a long transaction, and re-running resumes where
    it stopped. ``max_rows=0`` means run to completion.

    Progress uses the driver's rowcount when it is trustworthy (PostgreSQL).
    SQLite applies a CTE-driven ``UPDATE ... FROM`` but reports rowcount -1, so
    there progress is measured as the DROP in the remaining-stale count — exact
    when nothing else writes stale rows concurrently, and merely conservative
    (an early stop the next pass repairs) when something does.
    """

    remaining_before = await _count_stale_message_rows(conn, user_id=user_id)
    if remaining_before <= 0:
        return 0

    update_sql = build_message_projection_update_sql(
        dialect=dialect, scoped_to_user=user_id is not None
    )
    params: dict[str, object] = {
        "rules_version": ANALYTICS_PROJECTION_RULES_VERSION,
        "batch_size": max(1, int(batch_size)),
    }
    if user_id is not None:
        params["user_id"] = user_id

    total = 0
    while True:
        batch_started = perf_counter()
        result = await conn.execute(text(update_sql), params)
        await conn.commit()
        reported = result.rowcount
        if reported is not None and reported >= 0:
            written = reported
        else:
            remaining_now = await _count_stale_message_rows(conn, user_id=user_id)
            written = max(0, remaining_before - remaining_now - total)
        if written <= 0:
            break
        total += written
        if on_batch is not None:
            on_batch(written, total, (perf_counter() - batch_started) * 1000)
        if max_rows and total >= max_rows:
            break
    return total


# ---------------------------------------------------------------------------
# token_ledger pricing projection — shared statements
# ---------------------------------------------------------------------------

def build_ledger_projection_stale_where_sql(*, alias: str = "tl") -> str:
    """Rows needing work: never processed, or stamped under other rules.

    ``cache_creation_tokens`` is stamped by every processing path, so NULL there
    = untouched row. Deliberately NOT ``pricing_rules_version IS NULL`` — a
    processed row whose partition is unresolvable keeps a NULL version BY DESIGN
    (that is the reader's unresolved signal), and re-decompressing it on every
    run can never change the answer.
    """

    return (
        f"({alias}.cache_creation_tokens IS NULL "
        f"OR ({alias}.pricing_rules_version IS NOT NULL "
        f"AND {alias}.pricing_rules_version <> :rules_version))"
    )


def build_ledger_projection_select_sql(*, scoped_to_user: bool) -> str:
    """Keyset-cursor candidate batch, moved verbatim from the manual script."""

    user_filter = "AND tl.user_id = :user_id" if scoped_to_user else ""
    return f"""
        SELECT tl.ledger_id, tl.input_tokens, tl.output_tokens, tl.cached_tokens,
               tl.reasoning_tokens, tl.token_usage
        FROM token_ledger tl
        WHERE {build_ledger_projection_stale_where_sql(alias="tl")}
          AND tl.ledger_id > :cursor
          {user_filter}
        ORDER BY tl.ledger_id
        LIMIT :batch_size
    """


LEDGER_PROJECTION_UPDATE_SQL: Final[str] = """
    UPDATE token_ledger
    SET usage_model = :usage_model,
        cache_creation_tokens = :cache_creation_tokens,
        long_context_input_tokens = :long_context_input_tokens,
        long_context_output_tokens = :long_context_output_tokens,
        long_context_cached_tokens = :long_context_cached_tokens,
        long_context_request_count = :long_context_request_count,
        pricing_conditions_at_base = :pricing_conditions_at_base,
        pricing_rules_version = :pricing_rules_version
    WHERE ledger_id = :ledger_id
"""


def ledger_cursor_value(raw: object, *, is_postgres: bool) -> object:
    """Keyset cursor in the column's native type — PG compares uuid to uuid."""

    import uuid

    if is_postgres:
        return raw if isinstance(raw, uuid.UUID) else uuid.UUID(str(raw))
    return str(raw)


def parse_ledger_token_usage(raw: object) -> dict | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (str, bytes)):
        import json

        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


async def backfill_ledger_projection(
    conn: AsyncConnection,
    *,
    is_postgres: bool,
    batch_size: int = 2000,
    max_rows: int = 0,
    user_id: object | None = None,
    on_batch: Callable[[int, int, int, float], None] | None = None,
) -> tuple[int, int]:
    """Keyset-batched pricing backfill; returns (rows processed, unresolved this run).

    Each row's projection is computed with ``build_token_ledger_pricing_projection``
    — the exact function the live write path stamps with. Rows whose partition is
    UNRESOLVABLE still advance the cursor: they keep a NULL rules version by
    design and must not trap the scan in a loop. ``max_rows=0`` runs to completion.
    """

    import uuid

    select_sql = build_ledger_projection_select_sql(scoped_to_user=user_id is not None)
    base_params: dict[str, object] = {
        "rules_version": TOKEN_LEDGER_PRICING_RULES_VERSION,
        "batch_size": max(1, int(batch_size)),
    }
    if user_id is not None:
        base_params["user_id"] = user_id

    total = 0
    unresolved = 0
    cursor = ledger_cursor_value(uuid.UUID(int=0), is_postgres=is_postgres)
    while True:
        batch_started = perf_counter()
        rows = (
            await conn.execute(text(select_sql), {**base_params, "cursor": cursor})
        ).mappings().all()
        if not rows:
            break

        updates: list[dict[str, object]] = []
        for row in rows:
            usage = {
                "input_tokens": int(row["input_tokens"] or 0),
                "output_tokens": int(row["output_tokens"] or 0),
                "cached_tokens": int(row["cached_tokens"] or 0),
                "reasoning_tokens": int(row["reasoning_tokens"] or 0),
            }
            projection = build_token_ledger_pricing_projection(
                usage=usage,
                token_usage=parse_ledger_token_usage(row["token_usage"]),
            )
            if projection.get("pricing_rules_version") is None:
                unresolved += 1
            updates.append({"ledger_id": row["ledger_id"], **projection})

        await conn.execute(text(LEDGER_PROJECTION_UPDATE_SQL), updates)
        await conn.commit()
        cursor = ledger_cursor_value(rows[-1]["ledger_id"], is_postgres=is_postgres)
        total += len(rows)
        if on_batch is not None:
            on_batch(len(rows), total, unresolved, (perf_counter() - batch_started) * 1000)
        if max_rows and total >= max_rows:
            break
    return total, unresolved


# ---------------------------------------------------------------------------
# Census: staleness count per carried version, with newest-row recency
# ---------------------------------------------------------------------------

_MESSAGE_CENSUS_SQL: Final[str] = f"""
    SELECT COALESCE(cm.analytics_rules_version, '') AS version_key,
           COUNT(*) AS row_count,
           MAX(cm.timestamp) AS latest_row_at
    FROM chat_messages cm
    WHERE {build_message_projection_stale_where_sql(alias="cm")}
    GROUP BY 1
"""

# Within stale rows, ``cache_creation_tokens IS NULL`` identifies the
# never-processed/hookless group ('' key); every other stale row carries a
# non-NULL foreign version by construction of the stale predicate.
_LEDGER_CENSUS_SQL: Final[str] = f"""
    SELECT CASE WHEN tl.cache_creation_tokens IS NULL THEN ''
                ELSE COALESCE(tl.pricing_rules_version, '') END AS version_key,
           COUNT(*) AS row_count,
           MAX(tl.created_at) AS latest_row_at
    FROM token_ledger tl
    WHERE {build_ledger_projection_stale_where_sql(alias="tl")}
    GROUP BY 1
"""


async def _census(conn: AsyncConnection, sql: str, *, rules_version: str) -> list[dict[str, Any]]:
    rows = (await conn.execute(text(sql), {"rules_version": rules_version})).mappings().all()
    census: list[dict[str, Any]] = []
    for row in rows:
        census.append(
            {
                "version": str(row["version_key"] or "") or None,
                "rows": int(row["row_count"] or 0),
                "latest_row_at": _coerce_row_datetime(row["latest_row_at"]),
            }
        )
    census.sort(key=lambda item: item["rows"], reverse=True)
    return census


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------

@dataclass
class _ProjectionSpec:
    name: str
    table: str
    rules_version: str
    census_sql: str
    backfill: Callable[..., Awaitable[dict[str, int]]]


async def _run_message_backfill(
    conn: AsyncConnection, *, dialect: str, batch_size: int, max_rows: int
) -> dict[str, int]:
    healed = await backfill_message_projection(
        conn, dialect=dialect, batch_size=batch_size, max_rows=max_rows
    )
    return {"healed_rows": healed}


async def _run_ledger_backfill(
    conn: AsyncConnection, *, dialect: str, batch_size: int, max_rows: int
) -> dict[str, int]:
    healed, unresolved = await backfill_ledger_projection(
        conn,
        is_postgres=dialect == "postgresql",
        batch_size=batch_size,
        max_rows=max_rows,
    )
    return {"healed_rows": healed, "unresolved_rows_marked": unresolved}


def _projection_specs(config: Any) -> list[_ProjectionSpec]:
    message_batch = int(getattr(config, "PROJECTION_SELF_HEAL_MESSAGE_BATCH_SIZE", 5000))
    ledger_batch = int(getattr(config, "PROJECTION_SELF_HEAL_LEDGER_BATCH_SIZE", 2000))

    async def message_backfill(conn: AsyncConnection, *, dialect: str, max_rows: int) -> dict[str, int]:
        return await _run_message_backfill(
            conn, dialect=dialect, batch_size=message_batch, max_rows=max_rows
        )

    async def ledger_backfill(conn: AsyncConnection, *, dialect: str, max_rows: int) -> dict[str, int]:
        return await _run_ledger_backfill(
            conn, dialect=dialect, batch_size=ledger_batch, max_rows=max_rows
        )

    return [
        _ProjectionSpec(
            name="chat_messages_analytics",
            table="chat_messages",
            rules_version=ANALYTICS_PROJECTION_RULES_VERSION,
            census_sql=_MESSAGE_CENSUS_SQL,
            backfill=message_backfill,
        ),
        _ProjectionSpec(
            name="token_ledger_pricing",
            table="token_ledger",
            rules_version=TOKEN_LEDGER_PRICING_RULES_VERSION,
            census_sql=_LEDGER_CENSUS_SQL,
            backfill=ledger_backfill,
        ),
    ]


_STALE_COUNT_SQL: Final[dict[str, str]] = {
    "chat_messages_analytics": (
        "SELECT COUNT(*) FROM chat_messages cm "
        f"WHERE {build_message_projection_stale_where_sql(alias='cm')}"
    ),
    "token_ledger_pricing": (
        "SELECT COUNT(*) FROM token_ledger tl "
        f"WHERE {build_ledger_projection_stale_where_sql(alias='tl')}"
    ),
}


async def _count_stale(conn: AsyncConnection, spec: _ProjectionSpec) -> int:
    value = (
        await conn.execute(
            text(_STALE_COUNT_SQL[spec.name]), {"rules_version": spec.rules_version}
        )
    ).scalar()
    return int(value or 0)


async def _vacuum_analyze(engine: AsyncEngine, table: str) -> str:
    """VACUUM (ANALYZE) after a large backfill — PostgreSQL only.

    A mass UPDATE clears visibility-map bits, which silently converts the
    projections' index-only scans back into heap fetches; ANALYZE additionally
    refreshes stats over the rewritten columns. Must run outside a transaction,
    hence the AUTOCOMMIT option-engine (shares the pool; never dispose it).
    """

    if engine.dialect.name != "postgresql":
        return "skipped_dialect"
    autocommit_engine = engine.execution_options(isolation_level="AUTOCOMMIT")
    async with autocommit_engine.connect() as conn:
        await conn.execute(text(f"VACUUM (ANALYZE) {table}"))
    return "completed"


async def _heal_projection(
    engine: AsyncEngine,
    spec: _ProjectionSpec,
    *,
    stale_threshold: int,
    max_rows: int,
    vacuum_min_rows: int,
    conflict_cutoff: datetime,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "rules_version": spec.rules_version,
        "status": "healthy",
        "stale_rows": 0,
        "healed_rows": 0,
        "remaining_stale_rows": 0,
        "stale_versions": [],
        "writer_version_conflict": False,
        "active_stale_writer": False,
        "vacuum": "not_needed",
        "error": None,
    }
    try:
        dialect = engine.dialect.name
        async with engine.connect() as conn:
            census = await _census(conn, spec.census_sql, rules_version=spec.rules_version)
            stale_total = sum(item["rows"] for item in census)
            entry["stale_rows"] = stale_total
            entry["stale_versions"] = [
                {
                    "version": item["version"],
                    "rows": item["rows"],
                    "latest_row_at": item["latest_row_at"].isoformat()
                    if item["latest_row_at"]
                    else None,
                }
                for item in census
            ]
            if stale_total <= 0:
                return entry

            def _is_recent(item: dict[str, Any]) -> bool:
                latest = item["latest_row_at"]
                return latest is not None and latest >= conflict_cutoff

            # NULL/'' = never stamped (hookless writer or legacy backlog);
            # a non-NULL foreign version means another process's rules stamped it.
            entry["active_stale_writer"] = any(
                _is_recent(item) for item in census if item["version"] is None
            )
            conflicting = [
                item for item in census if item["version"] is not None and _is_recent(item)
            ]
            entry["writer_version_conflict"] = bool(conflicting)

            if stale_total < stale_threshold:
                entry["status"] = "below_threshold"
                return entry
            if conflicting:
                # A live process is stamping under DIFFERENT rules right now.
                # Backfilling would rewrite its rows and it would rewrite ours —
                # unbounded churn with no convergence. Hold, disclose, retry on
                # the next pass (deployments converge; the conflict then clears).
                entry["status"] = "held_writer_version_conflict"
                return entry

            entry["status"] = "backfilled"
            result = await spec.backfill(conn, dialect=dialect, max_rows=max_rows)
            entry.update(result)
            entry["remaining_stale_rows"] = await _count_stale(conn, spec)

        if int(entry.get("healed_rows") or 0) >= max(1, vacuum_min_rows):
            entry["vacuum"] = await _vacuum_analyze(engine, spec.table)
        elif int(entry.get("healed_rows") or 0) > 0:
            entry["vacuum"] = "skipped_small"
    except Exception as exc:  # noqa: BLE001 — a heal pass must never take a process down
        entry["status"] = "error"
        entry["error"] = f"{exc.__class__.__name__}: {exc}"
    return entry


class _AdvisoryLock:
    """Session-scoped PG advisory lock held on a dedicated AUTOCOMMIT connection.

    AUTOCOMMIT so the lock holder is never idle-in-transaction for the minutes a
    large backfill runs. On SQLite there is nothing to acquire: deployments are
    single-host, writes serialize, and the statements are idempotent.
    """

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._conn: AsyncConnection | None = None
        self.state = "none"

    async def __aenter__(self) -> "_AdvisoryLock":
        if self._engine.dialect.name != "postgresql":
            self.state = "not_applicable"
            return self
        autocommit_engine = self._engine.execution_options(isolation_level="AUTOCOMMIT")
        self._conn = await autocommit_engine.connect()
        acquired = (
            await self._conn.execute(
                text("SELECT pg_try_advisory_lock(:key)"),
                {"key": PROJECTION_SELF_HEAL_ADVISORY_LOCK_KEY},
            )
        ).scalar()
        self.state = "acquired" if bool(acquired) else "busy"
        if not acquired:
            await self._conn.close()
            self._conn = None
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._conn is None:
            return
        try:
            await self._conn.execute(
                text("SELECT pg_advisory_unlock(:key)"),
                {"key": PROJECTION_SELF_HEAL_ADVISORY_LOCK_KEY},
            )
        finally:
            await self._conn.close()
            self._conn = None


_last_report: dict[str, Any] | None = None
# Serializes passes within one process (startup pass vs anything else); the
# advisory lock covers cross-process overlap.
_process_pass_lock = asyncio.Lock()


def get_last_projection_self_heal_report() -> dict[str, Any] | None:
    """Most recent pass report from THIS process, for health/diagnostic surfaces."""

    return _last_report


async def run_projection_self_heal(
    *,
    trigger: str,
    engine: AsyncEngine | None = None,
    config: Any | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run one self-heal pass over both projections; never raises.

    Returns a full report (also retrievable via
    ``get_last_projection_self_heal_report``) so callers — the deferred startup
    step and the graph-worker cron — can log/expose outcomes without owning any
    of the logic.
    """

    global _last_report
    started = perf_counter()
    now_utc = now or get_utc_now()
    if config is None:
        from kait_os_main.core.config import Config as config  # noqa: N813

    report: dict[str, Any] = {
        "trigger": trigger,
        "started_at": now_utc.isoformat(),
        "enabled": bool(getattr(config, "PROJECTION_SELF_HEAL_ENABLED", True)),
        "lock": "none",
        "projections": {},
        "error": None,
    }
    try:
        if not report["enabled"]:
            report["lock"] = "skipped_disabled"
            return report

        if engine is None:
            # Read through the module so test-time engine rebinds are honored.
            from kait_os_main.db_models import database as database_module

            engine = database_module.engine

        stale_threshold = max(1, int(getattr(config, "PROJECTION_SELF_HEAL_STALE_THRESHOLD", 1)))
        max_rows = max(0, int(getattr(config, "PROJECTION_SELF_HEAL_MAX_ROWS_PER_PASS", 0)))
        vacuum_min_rows = max(
            1, int(getattr(config, "PROJECTION_SELF_HEAL_VACUUM_MIN_ROWS", 10_000))
        )
        conflict_window = timedelta(
            minutes=max(
                1,
                int(
                    getattr(
                        config, "PROJECTION_SELF_HEAL_WRITER_CONFLICT_WINDOW_MINUTES", 30
                    )
                ),
            )
        )
        conflict_cutoff = max(now_utc - conflict_window, _HEALER_LOADED_AT_UTC)

        async with _process_pass_lock:
            async with _AdvisoryLock(engine) as lock:
                report["lock"] = lock.state
                if lock.state == "busy":
                    # Another process is mid-pass; its outcome will land in its
                    # own report/logs. Nothing to do here.
                    return report
                for spec in _projection_specs(config):
                    report["projections"][spec.name] = await _heal_projection(
                        engine,
                        spec,
                        stale_threshold=stale_threshold,
                        max_rows=max_rows,
                        vacuum_min_rows=vacuum_min_rows,
                        conflict_cutoff=conflict_cutoff,
                    )
    except Exception as exc:  # noqa: BLE001 — a heal pass must never take a process down
        report["error"] = f"{exc.__class__.__name__}: {exc}"
    finally:
        report["duration_ms"] = round((perf_counter() - started) * 1000, 2)
        report["finished_at"] = get_utc_now().isoformat()
        _last_report = report
        _log_report(report)
    return report


def _log_report(report: dict[str, Any]) -> None:
    projections: dict[str, dict[str, Any]] = report.get("projections") or {}
    healed = sum(int(p.get("healed_rows") or 0) for p in projections.values())
    stale = sum(int(p.get("stale_rows") or 0) for p in projections.values())
    conflicts = [name for name, p in projections.items() if p.get("writer_version_conflict")]
    stale_writers = [name for name, p in projections.items() if p.get("active_stale_writer")]
    errors = {
        name: p.get("error") for name, p in projections.items() if p.get("error")
    }
    if report.get("error"):
        errors["__pass__"] = report["error"]

    summary = (
        "[ProjectionSelfHeal] trigger=%s lock=%s stale_rows=%s healed_rows=%s "
        "writer_version_conflicts=%s active_stale_writers=%s errors=%s duration_ms=%s"
    )
    args = (
        report.get("trigger"),
        report.get("lock"),
        stale,
        healed,
        conflicts or "none",
        stale_writers or "none",
        errors or "none",
        report.get("duration_ms"),
    )
    if errors or conflicts:
        logger.error(summary, *args)
    elif healed or stale or stale_writers:
        logger.info(summary, *args)
    else:
        logger.debug(summary, *args)


__all__ = [
    "PROJECTION_SELF_HEAL_ADVISORY_LOCK_KEY",
    "LEDGER_PROJECTION_UPDATE_SQL",
    "backfill_ledger_projection",
    "backfill_message_projection",
    "build_ledger_projection_select_sql",
    "build_ledger_projection_stale_where_sql",
    "build_message_projection_stale_where_sql",
    "build_message_projection_update_sql",
    "get_last_projection_self_heal_report",
    "ledger_cursor_value",
    "parse_ledger_token_usage",
    "run_projection_self_heal",
]
