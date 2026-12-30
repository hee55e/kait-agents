# 파일명: crud/user/crud_user_agents.py
# 프로세서 서브에이전트 승인 CRUD — ProcessorUnit.config["agents"]

"""Owner approval writes for the subagent surface.

Sibling of ``crud_user_skills``' binding half, and deliberately *only* that half:
an agent type is a file-backed definition with no DB row, so there is nothing here
to create, update, or delete. What an owner owns is the approval — whether the
surface is on, and which discovered types may run — and that lives in
``ProcessorUnit.config["agents"]``.

One rule this module exists to keep, learned from the Skill binding path it
mirrors: **never derive ``enabled`` from the roster being empty.** The Skill CRUD
sets ``skills.enabled = bool(allowed_skills)``, and while the subagent surface was
reading that flag, removing an owner's last Skill silently killed subagents. Here
``enabled`` moves in one direction implicitly — approving a type may turn the
surface on, removing one never turns it off — so a roster edit can never take the
surface away. Turning it off is an explicit call.

CRUD layer flushes only. Caller owns commit/rollback.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.agents.contracts import (
    ProcessorAgentProfile,
    normalize_fork_agent_allow_list,
)
from kait_os_main.utils.logger import get_logger

logger = get_logger("crud.user_agents")

BULK_BINDING_MODES = frozenset({"enable", "disable", "replace"})


async def _load_processor(db: AsyncSession, user_id: UUID, processor_id: UUID):
    """Fetch the owner's ProcessorUnit, or None.

    Imported inline to match ``crud_user_skills``: importing the cognitive
    architecture models at module scope pulls a large graph into any module that
    merely touches agent approvals.
    """
    from kait_os_main.db_models.cognitive_architecture import ProcessorUnit

    result = await db.execute(
        select(ProcessorUnit).where(
            ProcessorUnit.user_id == user_id,
            ProcessorUnit.processor_id == processor_id,
        )
    )
    return result.scalar_one_or_none()


def _read_profile(processor) -> ProcessorAgentProfile:
    """Current profile for a loaded processor.

    Goes through ``from_processor_config`` so a pre-split config that kept its
    approvals under ``skills.allowed_fork_agents`` is read here exactly as the
    runtime reads it. Without that, the first write an owner made would silently
    discard approvals the runtime was still honouring.
    """
    return ProcessorAgentProfile.from_processor_config(getattr(processor, "config", None) or {})


_SUBAGENT_TOOL_NAME = "subagent"


def _reconcile_subagent_hard_binding(current: object, *, enabled: bool) -> list[str]:
    """Return allowed_tools with the `subagent` hard binding matching the surface switch."""
    names: list[str] = []
    if isinstance(current, (list, tuple)):
        names = [str(item).strip() for item in current if str(item).strip()]
    without = [name for name in names if name != _SUBAGENT_TOOL_NAME]
    if enabled:
        return [*without, _SUBAGENT_TOOL_NAME] if _SUBAGENT_TOOL_NAME not in names else names
    return without


async def _write_profile(
    db: AsyncSession, processor, profile: ProcessorAgentProfile
) -> dict[str, object]:
    config = dict(getattr(processor, "config", None) or {})
    config.update(profile.to_processor_config_fragment())
    # Reassignment rather than mutation: the column is JSON, and SQLAlchemy only
    # sees a change when the attribute itself is set.
    processor.config = config
    # The hard-bound exposure owner (provider binding / Tool Fold) reads
    # ProcessorUnit.allowed_tools only, never config flags. Activation therefore
    # reconciles that column here: the surface toggle adds or removes exactly
    # the `subagent` entry and leaves every other binding as the owner set it.
    processor.allowed_tools = _reconcile_subagent_hard_binding(
        getattr(processor, "allowed_tools", None), enabled=profile.enabled
    )
    await db.flush()
    await db.refresh(processor)
    return {
        "processor_id": str(processor.processor_id),
        "agents": profile.model_dump(mode="json"),
    }


async def get_processor_agent_profile(
    db: AsyncSession, *, user_id: UUID, processor_id: UUID
) -> dict[str, object] | None:
    """Read the effective subagent approval profile for one processor."""
    processor = await _load_processor(db, user_id, processor_id)
    if processor is None:
        return None
    return {
        "processor_id": str(processor.processor_id),
        "agents": _read_profile(processor).model_dump(mode="json"),
    }


async def set_processor_agent_surface(
    db: AsyncSession, *, user_id: UUID, processor_id: UUID, enabled: bool
) -> dict[str, object] | None:
    """Turn the subagent surface on or off, leaving the roster intact.

    Keeping the roster on an off switch is deliberate: an owner cutting the surface
    for now should not have to rebuild their approvals to restore it.
    """
    processor = await _load_processor(db, user_id, processor_id)
    if processor is None:
        return None

    current = _read_profile(processor)
    result = await _write_profile(
        db,
        processor,
        current.model_copy(update={"enabled": bool(enabled)}),
    )
    logger.info(
        "Subagent surface %s for processor %s (user %s, approved=%s)",
        "enabled" if enabled else "disabled",
        processor_id,
        user_id,
        len(current.allowed_fork_agents),
    )
    return result


async def replace_processor_agent_profile(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    profile: ProcessorAgentProfile,
) -> dict[str, object] | None:
    """Replace the whole profile with a validated one."""
    processor = await _load_processor(db, user_id, processor_id)
    if processor is None:
        return None
    return await _write_profile(db, processor, profile)


async def set_processor_agent_binding(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    agent_type: str,
    enabled: bool = True,
) -> dict[str, object] | None:
    """Approve or revoke one agent type on one processor.

    ``agent_type`` may be a bare name (``reviewer``) or source-qualified
    (``user:reviewer``). Revoking matches the stored spelling, so revoking
    ``reviewer`` does not silently remove a narrower ``user:reviewer`` approval.
    """
    entries = normalize_fork_agent_allow_list([agent_type])
    if not entries:
        raise ValueError(f"Invalid agent type: {agent_type!r}")
    entry = entries[0]

    processor = await _load_processor(db, user_id, processor_id)
    if processor is None:
        return None

    current = _read_profile(processor)
    allowed = list(current.allowed_fork_agents)
    surface_enabled = current.enabled

    if enabled:
        if entry not in allowed:
            allowed.append(entry)
        # Monotone: approving a type is an owner saying they want it usable.
        surface_enabled = True
    else:
        allowed = [item for item in allowed if item != entry]
        # Note what does NOT happen here: an empty roster does not disable the
        # surface. An empty allow-list already approves nothing, so deriving an
        # off switch from it buys nothing and costs the owner a surface they never
        # asked to lose.

    return await _write_profile(
        db,
        processor,
        current.model_copy(update={"enabled": surface_enabled, "allowed_fork_agents": allowed}),
    )


async def set_processor_agent_bindings_bulk(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    agent_types: Iterable[str],
    mode: str = "enable",
    enable_surface: bool | None = None,
) -> dict[str, object] | None:
    """Apply one binding mode to a normalized type set in a single flush.

    ``enable_surface`` overrides the implicit rule when supplied, which is how an
    owner replaces the roster and closes the surface in one call.
    """
    if mode not in BULK_BINDING_MODES:
        raise ValueError(f"Unsupported bulk agent binding mode: {mode}")
    normalized = normalize_fork_agent_allow_list(agent_types)

    processor = await _load_processor(db, user_id, processor_id)
    if processor is None:
        return None

    current = _read_profile(processor)
    existing = list(current.allowed_fork_agents)

    if mode == "replace":
        allowed = normalized
    elif mode == "enable":
        allowed = list(existing)
        for entry in normalized:
            if entry not in allowed:
                allowed.append(entry)
    else:
        revoked = set(normalized)
        allowed = [entry for entry in existing if entry not in revoked]

    if enable_surface is not None:
        surface_enabled = bool(enable_surface)
    elif mode in {"enable", "replace"} and allowed:
        surface_enabled = True
    else:
        surface_enabled = current.enabled

    result = await _write_profile(
        db,
        processor,
        current.model_copy(
            update={"enabled": surface_enabled, "allowed_fork_agents": allowed}
        ),
    )
    return {**result, "mode": mode, "affected": normalized}
