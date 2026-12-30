"""Explicit from-scratch AI assembly for the native AI Manager.

The service does not inspect or clone a caller ProcessorUnit, AI profile, or
existing graph.  It validates explicit owner input, stages one ProcessorUnit,
builds a one-node processor graph, and stages the AIInstance through the
canonical schemas/CRUD functions.  The caller owns the surrounding transaction
so the validated plan receipt can commit atomically with these rows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping
from uuid import UUID

from kait_os_main.contracts.intelligence_taxonomy import UNCATEGORIZED_CATEGORY
from kait_os_main.crud.ai.crud_cognitive_architecture import (
    create_ai_instance,
    create_processor_unit,
)
from kait_os_main.schemas.cognitive_architecture import AIInstanceCreate, ProcessorUnitCreate
from kait_os_main.schemas.jsonb_validation import validate_cognitive_pipeline
from kait_os_main.services.ai.ai_manager_plan_store import credential_mutation_path

CreateProcessor = Callable[..., Awaitable[Any]]
CreateAIInstance = Callable[..., Awaitable[Any]]


class AIManagerAssemblyError(ValueError):
    """Explicit from-scratch assembly request is invalid."""


@dataclass(frozen=True)
class AIManagerAssemblyResult:
    ai_instance_id: str
    processor_ids: tuple[str, ...]
    entry_node_id: str
    cognitive_pipeline: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "ai_instance_id": self.ai_instance_id,
            "processor_ids": list(self.processor_ids),
            "entry_node_id": self.entry_node_id,
            "cognitive_pipeline": self.cognitive_pipeline,
        }


def _normalize_user_id(value: UUID | str) -> UUID:
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise AIManagerAssemblyError("A valid authenticated user_id is required") from exc


def _clean_text(value: Any, *, field: str, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise AIManagerAssemblyError(f"{field} is required")
        return None
    text = str(value).strip()
    if required and not text:
        raise AIManagerAssemblyError(f"{field} is required")
    return text or None


def _node_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")
    return f"processor_{slug or 'main'}"


def _reject_clone_fields(spec: Mapping[str, Any]) -> None:
    forbidden = {
        "source_ai_instance_id",
        "source_processor_id",
        "clone_from_ai_instance_id",
        "clone_from_processor_id",
        "caller_ai_instance_id",
        "caller_processor_id",
        "profile_source_ai_instance_id",
    }
    present = sorted(key for key in forbidden if spec.get(key) not in (None, ""))
    if present:
        raise AIManagerAssemblyError(
            "From-scratch assembly does not read or clone caller state: " + ", ".join(present)
        )


def normalize_from_scratch_spec(spec: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the explicit from-scratch input without querying existing rows."""

    if not isinstance(spec, Mapping):
        raise AIManagerAssemblyError("assembly spec must be an object")
    _reject_clone_fields(spec)
    credential_field = credential_mutation_path(spec)
    if credential_field:
        raise AIManagerAssemblyError(f"Credential mutation is excluded: {credential_field}")

    ai_value = spec.get("ai")
    processor_value = spec.get("processor")
    if not isinstance(ai_value, Mapping):
        raise AIManagerAssemblyError("spec.ai must be an object")
    if not isinstance(processor_value, Mapping):
        raise AIManagerAssemblyError("spec.processor must be an object")

    ai = dict(ai_value)
    processor = dict(processor_value)
    if spec.get("processors") is not None:
        raise AIManagerAssemblyError("Simple from-scratch create accepts exactly one explicit processor")

    normalized_ai = {
        "name": _clean_text(ai.get("name"), field="ai.name", required=True),
        "description": _clean_text(ai.get("description"), field="ai.description"),
        "purpose": _clean_text(ai.get("purpose"), field="ai.purpose"),
        "profile_image_url": _clean_text(ai.get("profile_image_url"), field="ai.profile_image_url"),
        "category": ai.get("category", UNCATEGORIZED_CATEGORY),
        "tags": list(ai.get("tags") or []),
    }
    normalized_processor = {
        "name": _clean_text(processor.get("name"), field="processor.name", required=True),
        "description": _clean_text(processor.get("description"), field="processor.description"),
        "processor_type": _clean_text(
            processor.get("processor_type"), field="processor.processor_type", required=True
        ),
        "config": dict(processor.get("config") or {}),
        "perception_config": processor.get("perception_config"),
        "perception_pipeline": list(processor.get("perception_pipeline") or []),
        "allowed_tools": list(processor.get("allowed_tools") or []),
        "exclude_from_final_context": bool(processor.get("exclude_from_final_context", False)),
        "category": processor.get("category", UNCATEGORIZED_CATEGORY),
    }
    if "allowed_tools" not in processor:
        normalized_processor.pop("allowed_tools", None)
    return {"ai": normalized_ai, "processor": normalized_processor}


class AIManagerAssemblyService:
    """Stage an explicit ProcessorUnit and simple AI graph without committing."""

    def __init__(
        self,
        db: Any,
        *,
        create_processor: CreateProcessor = create_processor_unit,
        create_ai: CreateAIInstance = create_ai_instance,
    ):
        self.db = db
        self._create_processor = create_processor
        self._create_ai = create_ai

    async def assemble_from_scratch(
        self,
        *,
        user_id: UUID | str,
        spec: Mapping[str, Any],
    ) -> AIManagerAssemblyResult:
        """Stage both rows; do not commit and do not perform projection side effects."""

        owner_user_id = _normalize_user_id(user_id)
        normalized = normalize_from_scratch_spec(spec)
        processor_input = normalized["processor"]
        ai_input = normalized["ai"]

        processor_schema_payload = {
            key: value
            for key, value in processor_input.items()
            if not (key == "perception_config" and value is None)
        }
        processor_schema = ProcessorUnitCreate.model_validate(processor_schema_payload)
        processor = await self._create_processor(
            db=self.db,
            user_id=owner_user_id,
            processor_data=processor_schema,
        )
        processor_id = str(processor.processor_id)

        entry_node_id = _node_id(processor_schema.name)
        graph = validate_cognitive_pipeline(
            {
                "schema_version": "1.0",
                "nodes": {
                    entry_node_id: {
                        "type": "processor",
                        "processor_id": processor_id,
                        "name": processor_schema.name,
                        "description": processor_schema.description,
                    }
                },
                "edges": [],
                "entry_node_id": entry_node_id,
            }
        ).model_dump(mode="json", exclude_none=True)

        ai_schema = AIInstanceCreate.model_validate(
            {
                **ai_input,
                "cognitive_pipeline": graph,
            }
        )
        ai_instance = await self._create_ai(
            db=self.db,
            user_id=owner_user_id,
            ai_data=ai_schema,
        )

        return AIManagerAssemblyResult(
            ai_instance_id=str(ai_instance.ai_instance_id),
            processor_ids=(processor_id,),
            entry_node_id=entry_node_id,
            cognitive_pipeline=graph,
        )


async def assemble_ai_from_scratch(
    *,
    db: Any,
    user_id: UUID | str,
    spec: Mapping[str, Any],
) -> dict[str, Any]:
    """Convenience mutator suitable for ``AIManagerPlanStore.apply``."""

    result = await AIManagerAssemblyService(db).assemble_from_scratch(user_id=user_id, spec=spec)
    return result.as_dict()


__all__ = [
    "AIManagerAssemblyError",
    "AIManagerAssemblyResult",
    "AIManagerAssemblyService",
    "assemble_ai_from_scratch",
    "normalize_from_scratch_spec",
]
