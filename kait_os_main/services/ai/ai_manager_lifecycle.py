"""Non-authoritative post-commit delivery for AI Manager resource changes.

The plan store owns the durable commit and receipt. This adapter runs only after
that commit, rechecks owner-scoped resource visibility, and best-effort delivers
memory indexing plus Organic Sync events. Failures become bounded warnings and
must never roll back the authoritative mutation.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Mapping
from uuid import UUID

from kait_os_main.core.common.state_emitter import StateEmitter, get_global_channel
from kait_os_main.core.memory import enqueue_ai_instance_indexing, enqueue_processor_indexing
from kait_os_main.crud.ai import crud_cognitive_architecture

GetAI = Callable[..., Awaitable[Any]]
GetProcessors = Callable[..., Awaitable[list[Any]]]
IndexResource = Callable[..., Awaitable[bool]]
ChannelGetter = Callable[[], Any]
EmitterFactory = Callable[..., Any]

_RESOURCE_TYPES = {"ai_instance", "processor"}
_ACTIONS = {"created", "updated"}
_MAX_CHANGES = 20


logger = logging.getLogger(__name__)


def lifecycle_change(*, resource_type: str, action: str, resource_id: UUID | str) -> dict[str, str]:
    """Build the internal safe lifecycle marker stored in an apply receipt."""

    return {
        "resource_type": str(resource_type).strip(),
        "action": str(action).strip(),
        "resource_id": str(UUID(str(resource_id))),
    }


def _warning(code: str, resource_type: str, resource_id: str, detail: Any = None) -> str:
    value = f"{code}:{resource_type}:{resource_id}"
    if detail is not None:
        value += f":{type(detail).__name__}"
    return value[:1000]


def _normalize_changes(receipt: Mapping[str, Any]) -> tuple[list[dict[str, str]], list[str]]:
    warnings: list[str] = []
    result = receipt.get("result") if isinstance(receipt.get("result"), Mapping) else {}
    raw_changes = result.get("lifecycle") if isinstance(result, Mapping) else None
    if raw_changes is None:
        return [], warnings
    if not isinstance(raw_changes, list):
        return [], ["post_commit_lifecycle_invalid:result.lifecycle must be a list"]

    normalized: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for index, raw in enumerate(raw_changes[:_MAX_CHANGES]):
        if not isinstance(raw, Mapping):
            warnings.append(f"post_commit_lifecycle_invalid:index={index}")
            continue
        resource_type = str(raw.get("resource_type") or "").strip()
        action = str(raw.get("action") or "").strip()
        try:
            resource_id = str(UUID(str(raw.get("resource_id"))))
        except (TypeError, ValueError, AttributeError):
            warnings.append(f"post_commit_lifecycle_invalid:index={index}")
            continue
        if resource_type not in _RESOURCE_TYPES or action not in _ACTIONS:
            warnings.append(f"post_commit_lifecycle_invalid:index={index}")
            continue
        identity = (resource_type, action, resource_id)
        if identity in seen:
            continue
        seen.add(identity)
        normalized.append(
            {
                "resource_type": resource_type,
                "action": action,
                "resource_id": resource_id,
            }
        )
    if len(raw_changes) > _MAX_CHANGES:
        warnings.append(f"post_commit_lifecycle_truncated:max={_MAX_CHANGES}")
    return normalized, warnings


async def deliver_ai_manager_post_commit(
    *,
    db: Any,
    user_id: UUID | str,
    receipt: Mapping[str, Any],
    get_ai: GetAI = crud_cognitive_architecture.get_ai_instance,
    get_processors: GetProcessors = crud_cognitive_architecture.get_processor_units_batch,
    enqueue_ai: IndexResource = enqueue_ai_instance_indexing,
    enqueue_processor: IndexResource = enqueue_processor_indexing,
    channel_getter: ChannelGetter = get_global_channel,
    emitter_factory: EmitterFactory = StateEmitter,
) -> list[str]:
    """Deliver post-commit projections and return non-authoritative warnings."""

    owner_user_id = UUID(str(user_id))
    changes, warnings = _normalize_changes(receipt)
    channel = channel_getter()
    emitter = emitter_factory(user_id=str(owner_user_id), global_channel=channel) if channel else None

    for change in changes:
        resource_type = change["resource_type"]
        action = change["action"]
        resource_id = change["resource_id"]
        parsed_id = UUID(resource_id)

        if resource_type == "ai_instance":
            resource = await get_ai(
                db=db,
                ai_instance_id=parsed_id,
                user_id=owner_user_id,
            )
        else:
            rows = await get_processors(
                db=db,
                processor_ids=[parsed_id],
                user_id=owner_user_id,
            )
            resource = next(
                (item for item in rows if str(getattr(item, "processor_id", "")) == resource_id),
                None,
            )

        if resource is None:
            warnings.append(_warning("post_commit_resource_unavailable", resource_type, resource_id))
            continue

        try:
            if resource_type == "ai_instance":
                enqueued = await enqueue_ai(parsed_id, "upsert")
            else:
                enqueued = await enqueue_processor(parsed_id, "upsert")
            if enqueued is False:
                warnings.append(_warning("post_commit_indexing_not_enqueued", resource_type, resource_id))
        except Exception as exc:  # non-authoritative delivery
            logger.warning(
                "AI Manager post-commit indexing failed for %s %s",
                resource_type,
                resource_id,
                exc_info=True,
            )
            warnings.append(_warning("post_commit_indexing_failed", resource_type, resource_id, exc))

        if emitter is None:
            continue
        try:
            if resource_type == "ai_instance":
                await emitter.emit_ai_instance_event(
                    action=action,
                    ai_instance_id=resource_id,
                    data={
                        "resource_id": resource_id,
                        "name": getattr(resource, "name", None),
                        "description": getattr(resource, "description", None),
                        "purpose": getattr(resource, "purpose", None),
                        "profile_image_url": getattr(resource, "profile_image_url", None),

                        "profile_image_urls": getattr(resource, "profile_image_urls", None) or [],
                        "category": getattr(resource, "category", None),
                    },
                )
            else:
                await emitter.emit_processor_event(
                    action=action,
                    processor_id=resource_id,
                    data={
                        "name": getattr(resource, "name", None),
                        "processor_type": getattr(resource, "processor_type", None),
                    },
                )
        except Exception as exc:  # non-authoritative delivery
            logger.warning(
                "AI Manager post-commit event delivery failed for %s %s",
                resource_type,
                resource_id,
                exc_info=True,
            )
            warnings.append(_warning("post_commit_event_failed", resource_type, resource_id, exc))

    return warnings[:20]


__all__ = [
    "deliver_ai_manager_post_commit",
    "lifecycle_change",
]
