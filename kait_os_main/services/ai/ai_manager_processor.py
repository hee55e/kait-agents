"""Owner-scoped, transaction-neutral ProcessorUnit mutation for AI Manager.

Public ref resolution is intentionally outside this module. The caller supplies a
concrete ProcessorUnit update only after provider/filter/tool/Skill readiness has
been validated. This service proves authenticated ownership and target graph
membership before invoking the existing CRUD staging owner; it never commits.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping
from uuid import UUID

from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.schemas.cognitive_architecture import ProcessorUnitUpdate
from kait_os_main.services.ai.ai_manager_plan_store import credential_mutation_path
from kait_os_main.services.ai.ai_manager_projection import graph_processor_ids

GetProcessors = Callable[..., Awaitable[list[Any]]]
UpdateProcessor = Callable[..., Awaitable[Any]]

_ALLOWED_UPDATE_FIELDS = frozenset(ProcessorUnitUpdate.model_fields)


class AIManagerProcessorError(ValueError):
    """Concrete processor update is invalid or outside owner authority."""

    def __init__(self, message: str, *, code: str = "ai_manager_processor_update_invalid"):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class AIManagerProcessorUpdateResult:
    processor_id: str
    changed_fields: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "processor_id": self.processor_id,
            "changed_fields": list(self.changed_fields),
        }


def _uuid(value: UUID | str, *, field: str) -> UUID:
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise AIManagerProcessorError(
            f"{field} must be a valid UUID.",
            code="ai_manager_processor_unavailable",
        ) from exc


def normalize_concrete_processor_changes(
    *,
    processor: Any,
    changes: Mapping[str, Any],
) -> tuple[ProcessorUnitUpdate, tuple[str, ...]]:
    """Validate concrete owner payload without resolving public references."""

    if not isinstance(changes, Mapping):
        raise AIManagerProcessorError("processor changes must be an object.")
    unexpected = sorted(str(key) for key in set(changes) - _ALLOWED_UPDATE_FIELDS)
    if unexpected:
        raise AIManagerProcessorError(
            "Unexpected processor fields: " + ", ".join(unexpected),
            code="ai_manager_processor_fields_invalid",
        )
    if not changes:
        raise AIManagerProcessorError(
            "At least one concrete processor field is required.",
            code="ai_manager_processor_fields_missing",
        )

    credential_field = credential_mutation_path(changes)
    if credential_field:
        raise AIManagerProcessorError(
            f"Credential mutation is excluded: {credential_field}",
            code="ai_manager_credential_mutation_denied",
        )

    if "processor_type" in changes:
        requested_type = str(changes.get("processor_type") or "").strip().lower()
        current_type = str(getattr(processor, "processor_type", "") or "").strip().lower()
        if requested_type != current_type:
            raise AIManagerProcessorError(
                "AI Manager v1 does not change processor_type.",
                code="ai_manager_processor_type_change_denied",
            )

    payload = ProcessorUnitUpdate.model_validate(dict(changes))
    changed_fields = tuple(sorted(payload.model_fields_set))
    return payload, changed_fields


class AIManagerProcessorMutationService:
    """Resolve one owned graph member and stage its concrete update."""

    def __init__(
        self,
        db: Any,
        *,
        get_processors: GetProcessors = crud_cognitive_architecture.get_processor_units_batch,
        update_processor: UpdateProcessor = crud_cognitive_architecture.update_processor_unit,
    ):
        self.db = db
        self._get_processors = get_processors
        self._update_processor = update_processor

    async def stage_update(
        self,
        *,
        user_id: UUID | str,
        ai_instance: Any,
        processor_id: UUID | str,
        changes: Mapping[str, Any],
    ) -> AIManagerProcessorUpdateResult:
        owner_user_id = _uuid(user_id, field="user_id")
        requested_id = _uuid(processor_id, field="processor_id")
        ai_owner_id = _uuid(getattr(ai_instance, "user_id", None), field="ai_instance.user_id")
        if ai_owner_id != owner_user_id:
            raise AIManagerProcessorError(
                "The processor was not found or is not authorized.",
                code="ai_manager_processor_unavailable",
            )

        member_ids = graph_processor_ids(ai_instance)
        if requested_id not in member_ids:
            raise AIManagerProcessorError(
                "The processor was not found or is not authorized.",
                code="ai_manager_processor_unavailable",
            )

        processors = await self._get_processors(
            db=self.db,
            processor_ids=[requested_id],
            user_id=owner_user_id,
        )
        processor = next(
            (
                item
                for item in processors
                if _uuid(getattr(item, "processor_id", None), field="processor.processor_id")
                == requested_id
            ),
            None,
        )
        if processor is None or _uuid(getattr(processor, "user_id", None), field="processor.user_id") != owner_user_id:
            raise AIManagerProcessorError(
                "The processor was not found or is not authorized.",
                code="ai_manager_processor_unavailable",
            )

        processor_data, changed_fields = normalize_concrete_processor_changes(
            processor=processor,
            changes=changes,
        )
        updated = await self._update_processor(
            db=self.db,
            processor_id=requested_id,
            processor_data=processor_data,
            merge_jsonb=True,
        )
        if updated is None:
            raise AIManagerProcessorError(
                "Processor update staging failed.",
                code="ai_manager_processor_update_failed",
            )
        return AIManagerProcessorUpdateResult(
            processor_id=str(requested_id),
            changed_fields=changed_fields,
        )


async def stage_owned_processor_update(
    *,
    db: Any,
    user_id: UUID | str,
    ai_instance: Any,
    processor_id: UUID | str,
    changes: Mapping[str, Any],
) -> dict[str, Any]:
    result = await AIManagerProcessorMutationService(db).stage_update(
        user_id=user_id,
        ai_instance=ai_instance,
        processor_id=processor_id,
        changes=changes,
    )
    return result.as_dict()


__all__ = [
    "AIManagerProcessorError",
    "AIManagerProcessorMutationService",
    "AIManagerProcessorUpdateResult",
    "normalize_concrete_processor_changes",
    "stage_owned_processor_update",
]
