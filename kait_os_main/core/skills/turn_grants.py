"""Turn-scoped invocation grants produced by ``skill_search``.

A catalog search hit is discovery metadata. Within the same execution the model
may act on what it just found, so the search records the exact name+revision it
returned in the execution-owned ``run_cache``. The grant is deliberately narrow:

- it lives only in that execution's ``run_cache`` (one turn), never in the
  processor profile, the request snapshot or the system prompt, so the provider
  prefix stays byte-identical and prompt caching is untouched;
- it pins the revision the search returned; a changed revision needs a new search;
- structural gates (revision exists, no ``disable_model_invocation``, no
  hooks/shell, valid source) still apply at invocation time.
"""
from __future__ import annotations

from typing import Any

SEARCH_GRANTS_BUCKET = "turn_skill_grants_v1"
MAX_GRANTS = 50


def _bucket(run_cache: Any) -> dict[str, dict[str, str]] | None:
    if not isinstance(run_cache, dict):
        return None
    bucket = run_cache.get(SEARCH_GRANTS_BUCKET)
    if not isinstance(bucket, dict):
        bucket = {}
        run_cache[SEARCH_GRANTS_BUCKET] = bucket
    return bucket


def record_search_grants(
    run_cache: Any,
    *,
    user_id: Any,
    processor_id: Any,
    execution_id: Any = None,
    hits: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
) -> int:
    """Record the exact hits one catalog search returned for this execution."""
    bucket = _bucket(run_cache)
    if bucket is None:
        return 0
    written = 0
    for hit in hits or ():
        if not isinstance(hit, dict):
            continue
        name = str(hit.get("name") or "").strip()
        revision = str(hit.get("revision") or "").strip()
        if not name or not revision:
            continue
        if name not in bucket and len(bucket) >= MAX_GRANTS:
            continue
        bucket[name] = {
            "revision": revision,
            "user_id": str(user_id),
            "processor_id": str(processor_id),
            "execution_id": str(execution_id or ""),
        }
        written += 1
    return written


def search_grant(
    run_cache: Any,
    *,
    name: str,
    user_id: Any,
    processor_id: Any,
    execution_id: Any = None,
) -> str | None:
    """Return the pinned revision this turn's search returned for ``name``."""
    bucket = run_cache.get(SEARCH_GRANTS_BUCKET) if isinstance(run_cache, dict) else None
    if not isinstance(bucket, dict):
        return None
    entry = bucket.get(name)
    if not isinstance(entry, dict):
        return None
    if str(entry.get("user_id")) != str(user_id) or str(entry.get("processor_id")) != str(processor_id):
        return None
    recorded_execution = str(entry.get("execution_id") or "")
    current_execution = str(execution_id or "")
    if recorded_execution and current_execution and recorded_execution != current_execution:
        return None
    revision = str(entry.get("revision") or "")
    return revision or None


def search_grants_snapshot(run_cache: Any) -> dict[str, dict[str, str]]:
    """Detached copy of this execution's grant bucket, for durable projection."""
    bucket = run_cache.get(SEARCH_GRANTS_BUCKET) if isinstance(run_cache, dict) else None
    if not isinstance(bucket, dict):
        return {}
    return {str(name): dict(entry) for name, entry in bucket.items() if isinstance(entry, dict)}


def merge_search_grants(
    run_cache: Any,
    grants: Any,
    *,
    execution_id: Any = None,
) -> int:
    """Merge durable grants into a run_cache, re-stamping the execution pin.

    A restart continuation is a new execution id. It inherits the grants of the
    execution it continues, re-stamped so the pin still names the live execution
    and the owner/processor fences keep their meaning.
    """
    bucket = _bucket(run_cache)
    if bucket is None or not isinstance(grants, dict):
        return 0
    written = 0
    for name, entry in grants.items():
        if not isinstance(entry, dict):
            continue
        clean_name = str(name or "").strip()
        revision = str(entry.get("revision") or "").strip()
        if not clean_name or not revision:
            continue
        if clean_name not in bucket and len(bucket) >= MAX_GRANTS:
            continue
        bucket[clean_name] = {
            "revision": revision,
            "user_id": str(entry.get("user_id") or ""),
            "processor_id": str(entry.get("processor_id") or ""),
            "execution_id": str(execution_id or entry.get("execution_id") or ""),
        }
        written += 1
    return written


async def project_search_grants(execution_id: Any, run_cache: Any) -> int:
    """Persist this execution's grants into ``execution_states.run_cache``.

    Same row-locked projection the pending-input queue uses: a separate session,
    ``SELECT ... FOR UPDATE``, merge, commit. Failure is swallowed by the caller:
    the in-memory grant still governs the current turn, and a search must never
    fail because durability was unavailable.
    """
    grants = search_grants_snapshot(run_cache)
    if not grants or not execution_id:
        return 0
    from uuid import UUID

    from sqlalchemy import select

    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.db_models.execution_state import ExecutionState

    execution_uuid = execution_id if isinstance(execution_id, UUID) else UUID(str(execution_id))
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(ExecutionState)
            .where(ExecutionState.execution_id == execution_uuid)
            # nowait: a search inside a live turn must never stall on a row lock.
            .with_for_update(nowait=True)
            .execution_options(populate_existing=True)
        )
        state = result.scalar_one_or_none()
        if state is None:
            return 0
        from kait_os_main.services.execution.run_cache_store import is_external_run_cache_metadata

        if is_external_run_cache_metadata(state.run_cache):
            # The row points at an externalized payload; writing a bucket into the
            # metadata stub would corrupt it, so leave that shape alone.
            return 0
        current = dict(state.run_cache) if isinstance(state.run_cache, dict) else {}
        written = merge_search_grants(current, grants, execution_id=str(execution_uuid))
        if not written:
            return 0
        state.run_cache = current
        await db.commit()
        return written


async def load_durable_search_grants(execution_id: Any) -> dict[str, dict[str, str]]:
    """Read back the grants this execution already earned, if any.

    A restart continuation is a new execution id linked by
    ``recovery_source_execution_id``; it continues the predecessor's unfinished
    turn, so it inherits the predecessor's grants. The chain is walked a few
    hops only, and the caller re-stamps the execution pin on merge.
    """
    if not execution_id:
        return {}
    from uuid import UUID

    from sqlalchemy import select

    from kait_os_main.db_models.database import AsyncSessionLocal
    from kait_os_main.db_models.execution_state import ExecutionState

    try:
        current = execution_id if isinstance(execution_id, UUID) else UUID(str(execution_id))
    except (TypeError, ValueError):
        return {}
    seen: set[UUID] = set()
    for _ in range(4):
        if current in seen:
            break
        seen.add(current)
        async with AsyncSessionLocal() as db:
            result = await db.execute(
                select(
                    ExecutionState.run_cache,
                    ExecutionState.recovery_source_execution_id,
                ).where(ExecutionState.execution_id == current)
            )
            row = result.one_or_none()
        if row is None:
            return {}
        stored_run_cache, source_execution_id = row
        grants = search_grants_snapshot(stored_run_cache)
        if grants:
            return grants
        if source_execution_id is None:
            return {}
        current = source_execution_id
    return {}
