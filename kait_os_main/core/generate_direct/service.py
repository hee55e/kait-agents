from __future__ import annotations

from copy import deepcopy

import asyncio
import json
import os
from collections.abc import Mapping
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.exc import ProgrammingError

from kait_os_main.core.common.uuid_utils import extract_user_id_candidate
from kait_os_main.core.exceptions import ToolExecutionError
from kait_os_main.core.execution.tool_background_task_contract import (
    TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
    build_tool_background_task_ack,
)
from kait_os_main.core.runtime.service_ports import load_generate_config
from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
from kait_os_main.schemas.generate_binding import GenerateBindingSetCreate
from kait_os_main.tools.tool_context import get_tool_execution_context, set_tool_execution_context
from kait_os_main.tools.tool_executor import ToolExecutorService
from kait_os_main.tools.tool_registry import get_utcp_manual

from .actions import GENERATE_DISPATCH_ACTIONS
from .binding_sets import (
    DEFAULT_BINDING_SET_NAME,
    binding_set_to_payload,
    build_default_binding_set_payload,
    infer_slot_selections_from_legacy_bindings,
)
from .capability_matrix import build_generate_capability_matrix
from .configuration import ResolvedGenerateConfiguration, resolve_generate_configuration
from .adapters import map_generate_dependency_args
from .credential_requirements import (
    build_env_alias_overrides_for_engine, dependency_key_scope, encrypted_owner,
    isolate_dependency_env, load_encrypted_dependency_key, resolve_generate_credential_readiness,
)
from .materialize import GenerateOutputMaterializeError, materialize_generate_output_payload
from .output import (
    generate_multimodal_output_enabled,
    generate_output_detail,
    has_generate_output,
    normalize_generate_output,
    project_generate_output_payload,
)
from .registry import get_generate_registry
from .task_contracts import GenerateTaskStorageError
from .task_lifecycle import (
    handle_cancel_task,
    handle_get_task,
    handle_list_tasks,
    handle_mark_task_seen,
    handle_retry_task,
    handle_wait_task,
    project_generate_task_error,
    serialize_generate_task,
)

DEFAULT_SYNC_OR_TASK_WAIT_TIMEOUT_SECONDS_BY_QUALITY: dict[str, float] = {
    "low": 30.0,
    "medium": 45.0,
    "auto": 45.0,
    "high": 90.0,
}


def _generation_quality(value: object) -> str:
    params = _ensure_generate_payload(value, name="params")
    raw_options = params.get("options")
    options = raw_options if isinstance(raw_options, dict) else {}
    raw_quality = str(options.get("quality") or params.get("quality") or "auto").strip().lower() or "auto"
    return raw_quality if raw_quality in DEFAULT_SYNC_OR_TASK_WAIT_TIMEOUT_SECONDS_BY_QUALITY else "auto"


def _default_sync_or_task_wait_timeout_seconds(params: dict[str, object]) -> float:
    return DEFAULT_SYNC_OR_TASK_WAIT_TIMEOUT_SECONDS_BY_QUALITY[_generation_quality(params)]


def _ensure_generate_payload(value: object, *, name: str = "payload") -> dict[str, object]:
    if isinstance(value, Mapping):
        return dict(value)
    raise TypeError(f"generate {name} must be a mapping")


def _ensure_optional_generate_payload(value: object, *, name: str = "payload") -> dict[str, object] | None:
    if value is None:
        return None
    return _ensure_generate_payload(value, name=name)


def _dependency_failure_info(
    value: object,
    *,
    fallback_code: object = "provider_dependency_failed",
    fallback_message: object = "backend dependency failed",
) -> dict[str, object]:
    payload = _ensure_optional_generate_payload(value, name="dependency failure") or {}
    nested_error = payload.get("error")
    error_payload = dict(nested_error) if isinstance(nested_error, Mapping) else {}

    code = (
        error_payload.get("code")
        or error_payload.get("error_code")
        or payload.get("error_code")
        or payload.get("code")
        or fallback_code
    )
    message = error_payload.get("message") or error_payload.get("error_message")
    if message in (None, "") and not isinstance(nested_error, Mapping):
        message = nested_error
    message = message or payload.get("message") or fallback_message

    raw_details = error_payload.get("details")
    if not isinstance(raw_details, Mapping):
        raw_details = error_payload.get("detail")
    if not isinstance(raw_details, Mapping):
        raw_details = payload.get("detail")
    if not isinstance(raw_details, Mapping):
        raw_details = payload.get("details")
    if isinstance(raw_details, Mapping):
        details: dict[str, object] = dict(raw_details)
    elif raw_details not in (None, ""):
        details = {"provider_detail": raw_details}
    else:
        details = {}

    status_code = payload.get("status_code")
    if status_code not in (None, ""):
        details.setdefault("status_code", status_code)
    else:
        status = payload.get("status")
        if status not in (None, ""):
            details.setdefault("status", status)
    action = payload.get("action")
    if action not in (None, ""):
        details.setdefault("action", action)

    return {
        "code": str(code),
        "message": str(message),
        "details": details,
    }


class GenerateService:
    def __init__(self) -> None:
        self._registry = get_generate_registry()

    def _dependency_error(
        self,
        *,
        route: object,
        payload: object,
        fallback_code: object = "provider_dependency_failed",
        fallback_message: object = "backend dependency failed",
    ) -> dict[str, object]:
        failure = _dependency_failure_info(
            payload,
            fallback_code=fallback_code,
            fallback_message=fallback_message,
        )
        details = dict(failure.get("details") or {})
        route_id = getattr(route, "route_id", None)
        if route_id not in (None, ""):
            details.setdefault("route_id", route_id)
        target_ref = getattr(route, "target_ref", None)
        if target_ref not in (None, ""):
            details.setdefault("target_ref", target_ref)
        return self._error(
            "run",
            str(failure["code"]),
            str(failure["message"]),
            detail=details,
        )

    def _is_missing_generate_binding_table_error(self, exc: Exception) -> bool:
        message = str(exc)
        if "generate_binding_sets" not in message:
            return False
        lowered = message.lower()
        return (
            "undefinedtableerror" in lowered
            or "relation" in lowered
            or "does not exist" in lowered
            or "no such table" in lowered
        )

    def _storage_unavailable_error(self, action: str) -> dict[str, object]:
        return self._error(
            action,
            "storage_unavailable",
            "generate binding set storage is unavailable because database schema is not applied",
            detail={"table": "generate_binding_sets"},
        )

    async def dispatch(self, params: dict[str, object] | None, *, context: dict[str, object] | None = None) -> dict[str, object]:
        payload = dict(params or {})
        action = str(payload.get("action") or "").strip().lower()
        if action not in GENERATE_DISPATCH_ACTIONS:
            return self._error(action, "invalid_action", f"unsupported generate action: {action or '<empty>'}")

        if action == "run":
            return await self._run(payload, context=context)
        if action == "capabilities":
            return await self._capabilities(payload, context=context)
        if action == "resolve":
            return self._text_source_conflict("resolve", payload) or await self._resolve(payload, context=context)
        if action == "list_engine_options":
            return await self._list_engine_options(payload, context=context)
        if action == "list_binding_sets":
            return await self._list_binding_sets(payload, context=context)
        if action == "get_binding_set":
            return await self._get_binding_set(payload, context=context)
        if action == "upsert_binding_set":
            return await self._upsert_binding_set(payload, context=context)
        if action == "delete_binding_set":
            return await self._delete_binding_set(payload, context=context)
        if action == "activate_binding_set":
            return await self._activate_binding_set(payload, context=context)
        if action == "get_task":
            return await handle_get_task(payload, context=self._tool_context(context))
        if action == "list_tasks":
            return await handle_list_tasks(payload, context=self._tool_context(context))
        if action == "wait_task":
            return await handle_wait_task(payload, context=self._tool_context(context))
        if action == "mark_task_seen":
            return await handle_mark_task_seen(payload, context=self._tool_context(context))
        if action == "cancel_task":
            return await handle_cancel_task(payload, context=self._tool_context(context))
        if action == "retry_task":
            return await handle_retry_task(payload, context=self._tool_context(context))
        return self._error(action, "invalid_action", f"unsupported generate action: {action}")

    def _tool_context(self, context: dict[str, object] | None = None) -> dict[str, object]:
        merged = dict(get_tool_execution_context() or {})
        if isinstance(context, dict):
            merged.update(context)
        return merged

    def _extract_user_id(self, context: dict[str, object] | None) -> object:
        resolved = self._tool_context(context)
        candidate = extract_user_id_candidate(resolved.get("user") or resolved.get("user_id"))
        if candidate is not None:
            return candidate
        raw_user_id = resolved.get("user_id")
        if raw_user_id not in (None, ""):
            return raw_user_id
        return None

    def _extract_db(self, context: dict[str, object] | None) -> object:
        return self._tool_context(context).get("db")

    def _build_binding_set_payload(self, record: object) -> dict[str, object]:
        return binding_set_to_payload(record)

    @staticmethod
    def _with_binding_resolution(
        payload: dict[str, object],
        *,
        source: str,
        requested: str | None = None,
        processor_id: object = None,
    ) -> dict[str, object]:
        resolved = dict(payload)
        resolution: dict[str, object] = {"source": source}
        if requested:
            resolution["requested_binding_set"] = requested
        if processor_id not in (None, ""):
            resolution["processor_id"] = str(processor_id)
        resolved["binding_resolution"] = resolution
        return resolved

    @staticmethod
    def _normalize_preferred_binding_set(value: object) -> str:
        normalized = str(value or "").strip()
        if normalized and (len(normalized) > 255 or any(character.isspace() for character in normalized)):
            raise ValueError("preferred_binding_set must be a binding-set name without whitespace")
        return normalized

    def _preferred_binding_set_from_config(
        self,
        generate_config: object,
        *,
        context: dict[str, object] | None,
    ) -> str:
        """Read the typed field, with a bounded mixed-version fallback.

        A long-lived backend can briefly hold the pre-field GenerateConnectorConfig
        class while a freshly loaded Generate service already consumes the new
        contract. Connector Profile execution still projects the authoritative raw
        ``generate_config`` mapping into tool context, so recover only this exact
        secret-free field instead of dropping the preference or relaxing to legacy
        Processor/default selection.
        """

        missing = object()
        typed_value = getattr(generate_config, "preferred_binding_set", missing)
        if typed_value is not missing:
            return self._normalize_preferred_binding_set(typed_value)

        runtime_context = self._tool_context(context)
        raw_candidates: list[object] = [
            runtime_context.get("generate_config"),
            runtime_context.get("generate_config_json"),
        ]
        user_env_cache = runtime_context.get("_user_env_cache")
        if isinstance(user_env_cache, Mapping):
            raw_candidates.append(user_env_cache.get("GENERATE_CONFIG"))
        raw_candidates.append(os.getenv("GENERATE_CONFIG"))

        for candidate in raw_candidates:
            source: object = candidate
            if isinstance(candidate, str):
                raw = candidate.strip()
                if not raw:
                    continue
                try:
                    source = json.loads(raw)
                except (TypeError, ValueError):
                    continue
            if isinstance(source, Mapping) and "preferred_binding_set" in source:
                return self._normalize_preferred_binding_set(source.get("preferred_binding_set"))
        return ""

    async def _resolve_runtime_binding_payload(self, value: object, *, context: dict[str, object] | None) -> dict[str, object] | None:
        params = _ensure_generate_payload(value, name="params")
        db = self._extract_db(context)
        user_id = self._extract_user_id(context)
        requested = str(params.get("binding_set") or "").strip()

        inline_slots = self._coerce_slot_selections_from_params(params)
        inline_refs = params.get("engine_env_key_refs") if isinstance(params.get("engine_env_key_refs"), Mapping) else None
        inline_engine_options = params.get("engine_options") if isinstance(params.get("engine_options"), Mapping) else None
        if inline_slots or inline_refs is not None or inline_engine_options is not None:
            base_payload = self._build_binding_set_payload(_InMemoryBindingSet())
            if inline_slots:
                base_payload["slot_selections"] = inline_slots
            if inline_refs is not None:
                base_payload["engine_env_key_refs"] = dict(inline_refs)
            if inline_engine_options is not None:
                base_payload["engine_options"] = dict(inline_engine_options)
            return self._with_binding_resolution(base_payload, source="inline")
        if db is None or user_id is None:
            if requested and requested != DEFAULT_BINDING_SET_NAME:
                return None
            return self._with_binding_resolution(
                self._build_binding_set_payload(_InMemoryBindingSet()),
                source="in_memory_default",
                requested=requested or None,
            )

        from kait_os_main.crud.user import crud_generate_binding_sets

        try:
            if requested:
                record = await crud_generate_binding_sets.get_binding_set(db, user_id, requested)
                return (
                    self._with_binding_resolution(
                        self._build_binding_set_payload(record),
                        source="explicit_binding_set",
                        requested=requested,
                    )
                    if record is not None
                    else None
                )

            generate_config = await load_generate_config(self._tool_context(context))
            preferred_binding_set = self._preferred_binding_set_from_config(
                generate_config,
                context=context,
            )
            if preferred_binding_set:
                record = await crud_generate_binding_sets.get_binding_set(db, user_id, preferred_binding_set)
                return (
                    self._with_binding_resolution(
                        self._build_binding_set_payload(record),
                        source="connector_profile_preferred_binding",
                        requested=preferred_binding_set,
                    )
                    if record is not None
                    else None
                )

            processor_record = await self._resolve_current_processor(db=db, user_id=user_id, context=context)
            if processor_record is not None:
                generate_cfg = dict((processor_record.config or {}).get("generate") or {})
                active_binding_set_id = str(generate_cfg.get("active_binding_set_id") or "").strip()
                if active_binding_set_id:
                    # Activation persists UUIDs as JSON strings; CRUD deliberately
                    # treats strings as names and UUID objects as primary keys.
                    try:
                        active_binding_ref = UUID(active_binding_set_id)
                    except ValueError:
                        active_binding_ref = active_binding_set_id
                    record = await crud_generate_binding_sets.get_binding_set(db, user_id, active_binding_ref)
                    if record is not None:
                        return self._with_binding_resolution(
                            self._build_binding_set_payload(record),
                            source="processor_active_binding",
                            processor_id=getattr(processor_record, "processor_id", None),
                        )

            records = await crud_generate_binding_sets.get_binding_sets(db, user_id, active_only=True)
            default_record = next((item for item in records if bool(getattr(item, "is_default", False))), None)
            if default_record is not None:
                return self._with_binding_resolution(
                    self._build_binding_set_payload(default_record),
                    source="user_default",
                )

            record = await crud_generate_binding_sets.get_binding_set(db, user_id, DEFAULT_BINDING_SET_NAME)
            if record is not None:
                return self._with_binding_resolution(
                    self._build_binding_set_payload(record),
                    source="named_default_fallback",
                    requested=DEFAULT_BINDING_SET_NAME,
                )
        except ProgrammingError as exc:
            if self._is_missing_generate_binding_table_error(exc):
                if requested and requested != DEFAULT_BINDING_SET_NAME:
                    return None
                return self._with_binding_resolution(
                    self._build_binding_set_payload(_InMemoryBindingSet()),
                    source="in_memory_default",
                    requested=requested or None,
                )
            raise

        return self._with_binding_resolution(
            self._build_binding_set_payload(_InMemoryBindingSet()),
            source="in_memory_default",
        )

    async def _resolve_current_processor(self, *, db: object, user_id: object, context: dict[str, object] | None) -> ProcessorUnit | None:
        runtime_context = self._tool_context(context)
        processor_id = runtime_context.get("processor_id") or runtime_context.get("current_processor_id")
        if not processor_id:
            processor = runtime_context.get("processor")
            processor_id = getattr(processor, "processor_id", None) if processor is not None else None
        if not processor_id:
            return None
        stmt = select(ProcessorUnit).where(and_(ProcessorUnit.user_id == user_id, ProcessorUnit.processor_id == processor_id))
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    def _capability_view(value: object) -> str:
        params = _ensure_generate_payload(value, name="params")
        options = params.get("options") if isinstance(params.get("options"), dict) else {}
        view = str(options.get("view") or "summary").strip().lower()
        if view in {"full", "debug"}:
            return "full"
        return "summary"

    @staticmethod
    def _requested_operation(value: object) -> str | None:
        params = _ensure_generate_payload(value, name="params")
        options = params.get("options") if isinstance(params.get("options"), dict) else {}
        operation = str(options.get("operation") or "").strip().lower()
        return operation or None

    @staticmethod
    def _xbrush_image_edit_operation_inference(value: object) -> str | None:
        """Infer only the unambiguous XBRUSH IMAGE->IMAGE edit shorthand.

        XBRUSH multiplexes edit, upscale, and background removal behind one
        logical IMAGE engine. A non-empty prompt plus exactly one primary image
        is the narrow shorthand for edit. Empty prompts stay ambiguous so the
        destructive/specialized operations still require explicit selection.
        """

        params = _ensure_generate_payload(value, name="params")
        if GenerateService._requested_operation(params) is not None:
            return None
        if str(params.get("from") or "").strip().upper() != "IMAGE":
            return None
        if str(params.get("to") or "").strip().upper() != "IMAGE":
            return None
        prompt = str(params.get("prompt") or "").strip()
        if not prompt:
            return None
        normalized_prompt = " ".join(prompt.lower().replace("_", " ").replace("-", " ").split())
        specialized_intent_markers = (
            "upscale",
            "increase resolution",
            "higher resolution",
            "enhance resolution",
            "super resolution",
            "scale up",
            "remove background",
            "background removal",
            "background remove",
            "transparent background",
            "make the background transparent",
            "cut out",
            "업스케일",
            "해상도 높",
            "해상도 향상",
            "배경 제거",
            "배경제거",
            "투명 배경",
            "누끼",
        )
        if any(marker in normalized_prompt for marker in specialized_intent_markers):
            return None

        raw_sources = params.get("sources")
        if not isinstance(raw_sources, list) or len(raw_sources) != 1:
            return None
        source = raw_sources[0]
        if not isinstance(source, Mapping):
            return None
        if not str(source.get("value") or source.get("url") or "").strip():
            return None
        source_role = str(source.get("role") or "primary").strip().lower()
        if source_role != "primary":
            return None
        source_target_type = str(source.get("target_type") or "auto").strip().lower()
        if source_target_type not in {"", "auto", "image"}:
            return None
        return "image_edit"

    @staticmethod
    def _selected_engine_id(binding_payload: object, *, slot: str) -> str | None:
        payload = _ensure_generate_payload(binding_payload, name="binding set")
        selections = payload.get("slot_selections")
        if not isinstance(selections, Mapping):
            return None
        engine_id = str(selections.get(slot) or "").strip()
        return engine_id or None

    def _effective_resolve_operation(
        self,
        params: dict[str, object],
        *,
        binding_payload: dict[str, object],
    ) -> str | None:
        explicit_operation = self._requested_operation(params)
        if explicit_operation is not None:
            return explicit_operation
        if self._selected_engine_id(binding_payload, slot="IMAGE") != "xbrush":
            return None
        return self._xbrush_image_edit_operation_inference(params)

    @staticmethod
    def _compact_engine_identity(value: object) -> dict[str, object] | None:
        if not isinstance(value, dict):
            return None
        return {
            "engine_id": value.get("engine_id"),
            "slot": value.get("slot"),
            "display_name": value.get("display_name"),
        }

    @staticmethod
    def _compact_capability_row(value: object) -> dict[str, object]:
        row = _ensure_generate_payload(value, name="capability row")
        effective = row.get("effective_configuration")
        compact_effective = None
        if isinstance(effective, dict):
            compact_effective = {
                key: effective.get(key)
                for key in ("engine_id", "model", "auth_mode", "operation", "model_selection_mode", "model_selection_verified")
                if effective.get(key) not in (None, "")
            } or None
            if compact_effective is not None and "served_image_model" in effective:
                compact_effective["served_image_model"] = effective["served_image_model"]
        return {
            "transform": row.get("transform"),
            "from": row.get("from"),
            "to": row.get("to"),
            "slot": row.get("slot"),
            "status": row.get("status"),
            "reason_code": row.get("reason_code"),
            "reason": row.get("reason"),
            "prompt_required": row.get("prompt_required"),
            "selected_engine": GenerateService._compact_engine_identity(row.get("selected_engine")),
            "output_modality": row.get("output_modality"),
            "credential_readiness": (
                {key: row["credential_readiness"].get(key) for key in
                 ("required", "satisfied", "status", "provider", "selected_source", "runtime_validation_required", "validation_status")
                 if row["credential_readiness"].get(key) is not None}
                if isinstance(row.get("credential_readiness"), dict) else row.get("credential_readiness")
            ),
            "option_readiness": row.get("option_readiness"),
            "configure_action": row.get("configure_action"),
            "effective_configuration": compact_effective,
        }

    @staticmethod
    def _compact_capability_slot(value: object) -> dict[str, object]:
        row = _ensure_generate_payload(value, name="capability slot")
        candidate_engines = row.get("candidate_engines") if isinstance(row.get("candidate_engines"), list) else []
        return {
            "slot": row.get("slot"),
            "selected_engine_id": row.get("selected_engine_id"),
            "selected_engine": GenerateService._compact_engine_identity(row.get("selected_engine")),
            "candidate_engine_count": len(candidate_engines),
        }

    @staticmethod
    def _compact_capability_binding(value: object) -> dict[str, object]:
        binding_set = _ensure_generate_payload(value, name="binding set")
        return {
            "name": binding_set.get("name"),
            "display_name": binding_set.get("display_name"),
            "is_default": binding_set.get("is_default"),
            "is_active": binding_set.get("is_active"),
            "slot_selections": binding_set.get("slot_selections") or {},
            "binding_resolution": binding_set.get("binding_resolution") or {},
        }

    async def _capabilities(self, params: dict[str, object], *, context: dict[str, object] | None) -> dict[str, object]:
        binding_payload = await self._resolve_runtime_binding_payload(params, context=context)
        if binding_payload is None:
            binding_payload = self._build_binding_set_payload(_InMemoryBindingSet())
        matrix = await build_generate_capability_matrix(
            binding_payload=binding_payload,
            db=self._extract_db(context),
            user_id=self._extract_user_id(context),
            operation=self._requested_operation(params),
            request_options=params.get("options"),
        )
        rows = matrix["transforms"]
        from_modality = str(params.get("from") or "").strip().upper()
        to_modality = str(params.get("to") or "").strip().upper()
        if from_modality or to_modality:
            rows = [
                row
                for row in rows
                if (not from_modality or row.get("from") == from_modality)
                and (not to_modality or row.get("to") == to_modality)
            ]
        status_counts: dict[str, int] = {}
        for row in rows:
            status = str(row.get("status") or "unknown")
            status_counts[status] = status_counts.get(status, 0) + 1

        if self._capability_view(params) == "full":
            grouped = {
                "view": "full",
                "transforms": rows,
                "slots": matrix["slots"],
                "binding_set": matrix["binding_set"],
                "status_counts": status_counts,
            }
            return self._success("capabilities", grouped, summary="resolved full GENERATE capability matrix")

        grouped = {
            "transforms": [self._compact_capability_row(row) for row in rows],
            "slots": [self._compact_capability_slot(row) for row in matrix["slots"]],
            "binding_set": self._compact_capability_binding(matrix["binding_set"]),
            "status_counts": status_counts,
        }
        return self._success("capabilities", grouped, summary="resolved compact GENERATE capability summary; use options.view='full' for candidate engine details")

    async def _resolve(self, value: object, *, context: dict[str, object] | None, _binding_payload: dict[str, object] | None = None) -> dict[str, object]:
        params = _ensure_generate_payload(value, name="params")
        from_modality = str(params.get("from") or "").strip().upper()
        to_modality = str(params.get("to") or "").strip().upper()
        if not from_modality or not to_modality:
            return self._error("resolve", "missing_transform", "resolve requires from and to")
        binding_payload = _binding_payload if _binding_payload is not None else await self._resolve_runtime_binding_payload(params, context=context)
        if binding_payload is None:
            return self._error("resolve", "no_binding", f"binding set not found: {params.get('binding_set')}")
        operation = self._effective_resolve_operation(
            params,
            binding_payload=binding_payload,
        )
        matrix = await build_generate_capability_matrix(
            binding_payload=binding_payload,
            db=self._extract_db(context),
            user_id=self._extract_user_id(context),
            operation=operation,
            request_options=params.get("options"),
        )
        transform = f"{from_modality}->{to_modality}"
        row = next((item for item in matrix["transforms"] if item["transform"] == transform), None)
        if row is None:
            return self._error("resolve", "unsupported_transform", f"unsupported generate transform: {transform}")
        if row.get("reason_code") in {"missing_operation", "invalid_operation"}:
            return self._error(
                "resolve",
                str(row.get("reason_code")),
                str(row.get("reason") or "XBRUSH operation selection is required"),
                detail=row,
            )
        if self._capability_view(params) == "full":
            return self._success("resolve", row, summary=f"resolved {transform}")
        return self._success("resolve", self._compact_capability_row(row), summary=f"resolved {transform}")

    async def _list_engine_options(self, value: object, *, context: dict[str, object] | None) -> dict[str, object]:
        params = _ensure_generate_payload(value, name="params")
        engine_id = str(params.get("engine_id") or "").strip()
        option_name = str(params.get("option_name") or "").strip()
        engine = self._registry.get_engine(engine_id)
        engine_metadata = dict(getattr(engine, "metadata", {}) or {}) if engine is not None else {}
        if engine_metadata.get("provider") == "xbrush" and option_name == "model":
            catalog_options = dict(params.get("options") or {}) if isinstance(params.get("options"), Mapping) else {}
            operation = str(catalog_options.pop("operation", None) or engine_metadata.get("operation") or "").strip().lower()
            if not operation:
                return self._error(
                    "list_engine_options",
                    "missing_operation",
                    f"XBRUSH model catalog requires options.operation: {engine_id}",
                    detail={
                        "engine_id": engine_id,
                        "option_name": option_name,
                        "available_operations": [
                            "image_background_remove",
                            "image_edit",
                            "image_generate",
                            "image_upscale",
                            "video_generate",
                            "video_upscale",
                        ],
                    },
                )
            try:
                from kait_os_main.tools.handlers.xbrush_public_api import handler as xbrush_public_api

                catalog_result = await xbrush_public_api.xbrush_list_models(
                    {"operation": operation, **catalog_options},
                    context=self._tool_context(context),
                )
            except Exception as exc:
                return self._error("list_engine_options", "runtime_unavailable", str(exc))
            if not isinstance(catalog_result, Mapping) or catalog_result.get("success") is False:
                error = catalog_result.get("error") if isinstance(catalog_result, Mapping) else None
                message = error.get("message") if isinstance(error, Mapping) else error
                return self._error(
                    "list_engine_options",
                    str(catalog_result.get("error_code") or "runtime_unavailable") if isinstance(catalog_result, Mapping) else "runtime_unavailable",
                    str(message or "XBRUSH model catalog is unavailable"),
                )
            catalog_data = catalog_result.get("data") if isinstance(catalog_result.get("data"), Mapping) else {}
            projected_options: list[dict[str, object]] = []
            for model in list(catalog_data.get("models") or []):
                if not isinstance(model, Mapping):
                    continue
                model_id = str(model.get("id") or "").strip()
                if not model_id:
                    continue
                metadata = {
                    key: model.get(key)
                    for key in ("featureType", "domain", "pricing", "params")
                    if model.get(key) not in (None, "", [], {})
                }
                projected: dict[str, object] = {
                    "value": model_id,
                    "label": str(model.get("displayName") or model_id).strip() or model_id,
                }
                if metadata:
                    projected["metadata"] = metadata
                projected_options.append(projected)
            return self._success(
                "list_engine_options",
                {
                    "engine_id": engine_id,
                    "option_name": option_name,
                    "options": projected_options,
                    "operation": operation,
                    "catalog": {
                        key: catalog_data.get(key)
                        for key in ("fetched_at", "source", "cache")
                        if catalog_data.get(key) not in (None, "")
                    },
                    "pagination": {"has_more": False, "next_page_token": None},
                },
            )
        if engine_id != "elevenlabs_tts" or option_name != "voice_id":
            return self._error(
                "list_engine_options",
                "engine_option_catalog_not_supported",
                f"unsupported Generate engine option catalog: {engine_id or '<empty>'}.{option_name or '<empty>'}",
            )
        raw_options = params.get("options")
        options = dict(raw_options) if isinstance(raw_options, Mapping) else {}
        search = str(options.get("search") or "").strip() or None
        page_token = str(options.get("page_token") or "").strip() or None
        try:
            page_size = max(1, min(int(options.get("page_size") or 100), 100))
        except (TypeError, ValueError):
            page_size = 100
        try:
            from kait_os_main.core.tts_direct.providers.elevenlabs.provider import ElevenLabsAPIError
            from kait_os_main.tools.handlers.elevenlabs_tts import handler as elevenlabs_tts

            catalog = await elevenlabs_tts.list_elevenlabs_tts_voices(
                context=self._tool_context(context),
                search=search,
                page_size=page_size,
                page_token=page_token,
            )
        except ElevenLabsAPIError as exc:
            if exc.is_missing_permission("voices_read"):
                return self._error(
                    "list_engine_options",
                    "voice_catalog_permission_missing",
                    "The ElevenLabs API key is missing the voices_read permission, so the voice catalog cannot be listed. "
                    "Enable Voices (Read) for this key in the ElevenLabs dashboard under Developers > API Keys, "
                    "or enter a known voice_id manually.",
                    detail={
                        "engine_id": engine_id,
                        "option_name": option_name,
                        "required_permission": "voices_read",
                        "manual_voice_id_supported": True,
                    },
                )
            return self._error("list_engine_options", "runtime_unavailable", str(exc))
        except Exception as exc:
            return self._error("list_engine_options", "runtime_unavailable", str(exc))
        raw_voices = catalog.get("voices") if isinstance(catalog, Mapping) else None
        projected_options: list[dict[str, object]] = []
        if isinstance(raw_voices, list):
            for voice in raw_voices:
                if not isinstance(voice, Mapping):
                    continue
                voice_id = str(voice.get("voice_id") or "").strip()
                if not voice_id:
                    continue
                name = str(voice.get("name") or voice_id).strip() or voice_id
                metadata = {
                    str(key): value
                    for key, value in voice.items()
                    if key not in {"voice_id", "name"} and value not in (None, "", [], {})
                }
                projected: dict[str, object] = {"value": voice_id, "label": name}
                if metadata:
                    projected["metadata"] = metadata
                projected_options.append(projected)
        return self._success(
            "list_engine_options",
            {
                "engine_id": engine_id,
                "option_name": option_name,
                "options": projected_options,
                "pagination": {
                    "has_more": bool(catalog.get("has_more")) if isinstance(catalog, Mapping) else False,
                    "next_page_token": catalog.get("next_page_token") if isinstance(catalog, Mapping) else None,
                },
            },
        )


    @staticmethod
    def _build_runtime_attachments(sources: list[dict[str, object]]) -> list[dict[str, object]]:
        attachments: list[dict[str, object]] = []
        for index, source in enumerate(sources):
            if not isinstance(source, dict):
                continue
            value = str(source.get("value") or "").strip()
            if not value:
                continue
            target_type = str(source.get("target_type") or "auto").strip().lower()
            if target_type not in {"image", "video", "audio"}:
                continue
            mime = {
                "image": "image/png",
                "video": "video/mp4",
                "audio": "audio/mpeg",
            }.get(target_type, "application/octet-stream")
            attachments.append(
                {
                    "filename": f"generate-source-{index}.{target_type}",
                    "url": value,
                    "mime": mime,
                    "mime_type": mime,
                }
            )
        return attachments

    @contextmanager
    def _temporary_tool_context(self, extra: dict[str, object] | None):
        if not extra:
            yield
            return
        previous = dict(get_tool_execution_context() or {})
        merged = dict(previous)
        merged.update(extra)
        set_tool_execution_context(merged)
        try:
            yield
        finally:
            set_tool_execution_context(previous)

    def _runtime_options(self, value: object) -> dict[str, object]:
        params = _ensure_generate_payload(value, name="params")
        options = params.get("options")
        if not isinstance(options, dict):
            return {}
        runtime = options.get("runtime")
        return dict(runtime) if isinstance(runtime, dict) else {}

    @staticmethod
    def _credential_error_detail_from_readiness(readiness: object, *, row: Mapping[str, object]) -> dict[str, object]:
        detail = dict(row)
        if isinstance(readiness, Mapping):
            detail["credential_readiness"] = dict(readiness)
            missing = readiness.get("missing_env_keys")
            if isinstance(missing, list):
                detail["missing_env_keys"] = list(missing)
        return detail

    async def _resolve_route_credential_readiness(
        self,
        *,
        row: Mapping[str, object],
        route: object,
        binding_payload: Mapping[str, object],
        context: dict[str, object] | None,
    ) -> dict[str, object]:
        cached = row.get("credential_readiness")
        if isinstance(cached, Mapping):
            return dict(cached)
        return await resolve_generate_credential_readiness(
            route=route,
            binding_payload=binding_payload,
            db=self._extract_db(context),
            user_id=self._extract_user_id(context),
        )

    async def _task_mode_credential_gate(
        self,
        *,
        row: Mapping[str, object],
        route: object,
        binding_payload: Mapping[str, object],
        context: dict[str, object] | None,
    ) -> dict[str, object] | None:
        readiness = await self._resolve_route_credential_readiness(
            row=row,
            route=route,
            binding_payload=binding_payload,
            context=context,
        )
        if readiness.get("satisfied") is not False:
            return None
        missing = readiness.get("missing_env_keys") or []
        message = "Missing Generate credential env key(s): " + ", ".join(str(item) for item in missing)
        return self._error(
            "run",
            "required_env_missing",
            message,
            detail=self._credential_error_detail_from_readiness(readiness, row=row),
        )

    @staticmethod
    def _env_alias_overrides_from_capability_row(row: dict[str, object]) -> dict[str, str]:
        credential_readiness = row.get("credential_readiness")
        if not isinstance(credential_readiness, Mapping):
            return {}
        refs = credential_readiness.get("engine_env_key_refs")
        if not isinstance(refs, Mapping):
            return {}
        return {str(key): str(value) for key, value in refs.items() if str(key or "").strip() and str(value or "").strip()}

    @staticmethod
    def _runtime_tool_context_extra(
        *,
        attachments: list[dict[str, object]] | None = None,
        env_alias_overrides: dict[str, str] | None = None,
    ) -> dict[str, object] | None:
        extra: dict[str, object] = {}
        if attachments:
            extra["attachments"] = attachments
        if env_alias_overrides:
            extra["_env_key_alias_overrides"] = dict(env_alias_overrides)
            extra["env_key_alias_overrides"] = dict(env_alias_overrides)
        return extra or None

    def _execution_mode(self, params: dict[str, object]) -> str:
        # Generate is API-backed and can exceed the foreground turn budget; default to
        # task-backed observation when the resolved route supports it, then fall back
        # to direct sync only for routes that do not declare task_runtime support.
        mode = str(self._runtime_options(params).get("execution_mode") or "sync_or_task").strip().lower()
        if mode not in {"sync", "async", "sync_or_task"}:
            raise ValueError(f"unsupported GenerateTask execution_mode: {mode}")
        return mode

    def _task_runtime_metadata(self, route: object) -> dict[str, object] | None:
        metadata = getattr(route, "metadata", None)
        if not isinstance(metadata, dict):
            return None
        task_runtime = metadata.get("task_runtime")
        return dict(task_runtime) if isinstance(task_runtime, dict) else None

    def _validate_task_runtime_route(self, route: object) -> dict[str, object] | None:
        task_runtime = self._task_runtime_metadata(route)
        if not task_runtime:
            return None
        durability = str(task_runtime.get("durability") or "").strip().lower()
        if not durability or durability == "sync_only":
            return None
        return task_runtime

    def _source_snapshot_is_durable(self, sources: object) -> tuple[bool, dict[str, object] | None]:
        if sources in (None, ""):
            return True, None
        if not isinstance(sources, list):
            return False, {"reason": "sources must be an array"}
        durable_kinds = {"attachment_url", "runtime_asset_url", "files_url", "http_url"}
        for index, source in enumerate(sources):
            if isinstance(source, str):
                if source.startswith(("/files/", "/api/v1/", "assets://", "http://", "https://")):
                    continue
                return False, {"index": index, "kind": "string", "value": source}
            if not isinstance(source, dict):
                return False, {"index": index, "reason": "source must be object or durable URL string"}
            kind = str(source.get("kind") or "").strip()
            value = str(source.get("value") or source.get("url") or "").strip()
            if kind == "data_url":
                return False, {"index": index, "kind": kind, "reason": "data_url must be materialized before async task enqueue"}
            if kind in {"local_path", "workspace_path"}:
                return False, {"index": index, "kind": kind, "reason": "local/workspace paths must be materialized before async task enqueue"}
            if kind and kind not in durable_kinds:
                return False, {"index": index, "kind": kind, "reason": "unsupported async source kind"}
            if not kind and not value.startswith(("/files/", "/api/v1/", "assets://", "http://", "https://")):
                return False, {"index": index, "kind": kind, "value": value}
        return True, None

    async def _prepare_task_sources(
        self, sources: list[dict[str, object]], *, context: dict[str, object] | None,
    ) -> list[dict[str, object]]:
        """Snapshot local inputs through Assets before persisting a resumable task."""
        from kait_os_main.services.assets.contracts import AssetContractError
        from kait_os_main.services.assets.ingest import (
            persist_resolved_asset_to_files, preflight_asset_persistence,
        )
        from kait_os_main.services.assets.source_resolver import resolve_source

        prepared = []
        for index, source in enumerate(sources):
            if source.get("kind") not in {"local_path", "workspace_path"}:
                prepared.append(dict(source))
                continue
            try:
                workspace_dir = "generated/generate-inputs"
                await preflight_asset_persistence(workspace_dir=workspace_dir, context=context)
                resolved = await resolve_source(
                    source_kind=str(source["kind"]),
                    source_value=str(source.get("value") or source.get("url") or ""),
                    context=context,
                )
                expected = str(source.get("target_type") or "auto")
                if expected != "auto" and resolved.asset_kind != expected:
                    raise AssetContractError("source is not the requested media type", error_code="invalid_source")
                persisted = await persist_resolved_asset_to_files(
                    resolved, workspace_dir=workspace_dir, context=context,
                    collision_mode="reuse_or_hash_suffix",
                )
                if not persisted.canonical_url:
                    raise AssetContractError("source snapshot has no managed URL", error_code="invalid_canonical_url")
                prepared.append({
                    **{key: value for key, value in source.items() if key not in {"url", "value", "kind"}},
                    "kind": "files_url", "value": persisted.canonical_url,
                })
            except (PermissionError, FileNotFoundError) as exc:
                raise AssetContractError(
                    str(exc), error_code="permission_denied" if isinstance(exc, PermissionError) else "asset_not_found",
                    detail={"index": index}, status_code=403 if isinstance(exc, PermissionError) else 404,
                ) from exc
            except AssetContractError as exc:
                raise AssetContractError(
                    str(exc), error_code=exc.error_code,
                    detail={**dict(exc.detail or {}), "index": index},
                    status_code=exc.status_code,
                ) from exc
        return prepared

    async def _run_task_mode(
        self,
        params: object,
        *,
        context: dict[str, object] | None,
        resolved_result: object,
        route: object,
        binding_payload: dict[str, object],
        mapped_args: dict[str, object],
        execution_mode: str,
    ) -> dict[str, object]:
        params = _ensure_generate_payload(params, name="params")
        resolved_result = _ensure_generate_payload(resolved_result, name="resolved result")
        db = self._extract_db(context)
        user_id = self._extract_user_id(context)
        if db is None or user_id is None:
            return self._error(
                "run",
                "task_storage_required",
                "async Generate task mode requires durable user/db context",
                detail={"requires": ["db", "user_id"]},
            )
        task_runtime = self._validate_task_runtime_route(route)
        if task_runtime is None:
            return self._error(
                "run",
                "generate_task_route_not_supported",
                "resolved Generate route does not declare task_runtime support",
                detail={"route_id": route.route_id},
            )
        from kait_os_main.services.assets.contracts import AssetContractError

        try:
            sources = await self._prepare_task_sources(params.get("sources") or [], context=context)
            params = {**params, "sources": sources}
            configuration = resolve_generate_configuration(
                route, binding_payload=binding_payload,
                request_options=params.get("options") if isinstance(params.get("options"), dict) else {},
            )
            mapped_args = self._map_run_args(route, params, configuration=configuration)
        except AssetContractError as exc:
            return self._error(
                "run", "generate_task_source_preparation_failed", str(exc),
                detail={"cause_code": exc.error_code, **dict(exc.detail or {})},
            )
        if route.target_ref == "openai_generate_image" and "markup" in mapped_args:
            markup_source = mapped_args["markup"]
            if isinstance(markup_source, dict) and set(markup_source) == {"file_id"}:
                markup_durable = True  # Provider-owned durable file identity.
            else:
                if isinstance(markup_source, dict) and "image_url" in markup_source:
                    markup_source = markup_source["image_url"]
                markup_durable, _ = self._source_snapshot_is_durable([markup_source])
            if not markup_durable:
                return self._error("run", "generate_task_source_not_durable", "async markup must be a managed URL or provider file_id; materialize local/data overlays or select sync execution", detail={"field": "markup"})
        durable, durable_detail = self._source_snapshot_is_durable(params.get("sources") or [])
        if not durable:
            return self._error(
                "run",
                "generate_task_source_not_durable",
                "async Generate task sources must be durable before enqueue",
                detail=durable_detail,
            )

        runtime_options = self._runtime_options(params)
        selected_engine_payload = resolved_result["data"].get("selected_engine") or resolved_result["data"].get("engine") or {}
        selected_engine_id = selected_engine_payload.get("engine_id") if isinstance(selected_engine_payload, dict) else None
        env_alias_overrides = build_env_alias_overrides_for_engine(
            binding_payload=binding_payload,
            engine_id=str(selected_engine_id or ""),
        )
        resolved_snapshot = {
            "selected_engine_id": selected_engine_id,
            "route_id": route.route_id,
            "target_type": route.target_type,
            "target_ref": route.target_ref,
            "dependency_manual_name": route.dependency_manual_name,
            "route_snapshot": {**dict(getattr(route, "metadata", {}) or {}), "task_runtime": task_runtime},
            "binding_snapshot": binding_payload,
            "mapped_args_snapshot": mapped_args,
        }
        if env_alias_overrides:
            resolved_snapshot["env_key_alias_overrides"] = env_alias_overrides
        # Only the server's active tool scope proves the originating processor
        # and call. Handler context/request options may contain caller-supplied
        # routing hints; never promote those to terminal-notification identity.
        origin_scope = get_tool_execution_context() or {}
        origin_processor = origin_scope.get("processor")
        origin_identity = {}
        for key, value in (
            ("processor_id", getattr(origin_processor, "processor_id", None)),
            ("tool_call_id", origin_scope.get("tool_call_id")),
        ):
            if isinstance(value, (str, UUID)) and str(value).strip():
                origin_identity[key] = str(value).strip()
        resolved_snapshot["route_snapshot"]["origin_tool_context"] = origin_identity
        runtime_context = self._tool_context(context)
        for target_key, source_key in (
            ("session_id", "session_id"),
            ("ai_instance_id", "ai_instance_id"),
            ("execution_id", "execution_id"),
            ("ai_instance_id", "current_ai_instance_id"),
            ("execution_id", "current_execution_id"),
        ):
            if source_key in runtime_context and runtime_context[source_key] not in (None, ""):
                resolved_snapshot.setdefault(target_key, runtime_context[source_key])

        try:
            from kait_os_main.core.generate_direct.task_backend import enqueue_generate_task
            from kait_os_main.core.generate_direct.task_runner import wait_for_generate_task_state
            from kait_os_main.crud.user.crud_generate_tasks import create_generate_task, update_generate_task_status

            record = await create_generate_task(
                db,
                user_id=user_id,
                request=params,
                resolved_snapshot=resolved_snapshot,
                source_snapshot=params.get("sources") or [],
            )
            await db.commit()
            if record.status == "accepted":
                try:
                    await enqueue_generate_task(str(record.task_id))
                    queued = await update_generate_task_status(
                        db,
                        task_id=record.task_id,
                        expected_statuses={"accepted"},
                        status="queued",
                    )
                    if queued is not None:
                        record = queued
                    await db.commit()
                except Exception as exc:
                    await db.rollback()
                    await update_generate_task_status(
                        db,
                        task_id=record.task_id,
                        status="failed",
                        patch={"error_info": {"code": "generate_task_queue_unavailable", "message": str(exc)}},
                    )
                    await db.commit()
                    if isinstance(exc, GenerateTaskStorageError):
                        payload = exc.to_payload()
                        payload["action"] = "run"
                        payload.setdefault("detail", {})["task_id"] = str(record.task_id)
                        return payload
                    return self._error("run", "generate_task_queue_unavailable", str(exc), detail={"task_id": str(record.task_id)})

            if execution_mode == "async":
                ack = build_tool_background_task_ack(
                    tool_task_id=str(record.task_id),
                    tool_name="generate",
                    handle_field="task_id",
                    message="Generate task queued; terminal result will auto-wake when available.",
                )
                ack.update({
                    "action": "run",
                    "data": {
                        "task_id": str(record.task_id),
                        "status": record.status,
                        "wait_completed": False,
                        "background_continues": True,
                        "next_step": "Use generate(action='get_task', task_id=...) only for manual inspection/recovery detail.",
                    },
                    "summary": "Generate task queued.",
                    "contract_version": TOOL_BACKGROUND_TASK_CONTRACT_VERSION,
                    "manual_inspection": {
                        "action": "get_task",
                        "task_id": str(record.task_id),
                        "role": "manual_inspection_recovery_detail",
                    },
                })
                return ack

            raw_wait_timeout = runtime_options.get("wait_timeout_seconds")
            wait_timeout = float(
                _default_sync_or_task_wait_timeout_seconds(params)
                if raw_wait_timeout in (None, "")
                else raw_wait_timeout
            )
            raw_poll_interval = runtime_options.get("poll_interval_seconds")
            poll_interval = float(1 if raw_poll_interval in (None, "") else raw_poll_interval)
            observed = await wait_for_generate_task_state(
                db,
                task_id=str(record.task_id),
                user_id=user_id,
                timeout_seconds=wait_timeout,
                poll_interval_seconds=poll_interval,
            )
            if observed is None:
                return self._error("run", "generate_task_not_found", "GenerateTask disappeared during wait", detail={"task_id": str(record.task_id)})
            terminal = str(observed.status) == "completed"
            if terminal and isinstance(observed.result_payload, dict):
                from kait_os_main.utils.datetime_utils import get_utc_now

                now = get_utc_now()
                observed.delivered_at = now
                observed.result_seen_at = now
                await db.flush()
                await db.refresh(observed)
                data = project_generate_output_payload(dict(observed.result_payload), options=params.get("options"))
                data["task_id"] = str(observed.task_id)
                data["status"] = observed.status
                data["wait_completed"] = True
                data["background_continues"] = False
                return self._success("run", data, summary="Generate task completed.")
            status = str(observed.status)
            terminal_statuses = {"completed", "failed", "timeout", "cancelled", "expired"}
            data = {
                "task_id": str(observed.task_id),
                "status": observed.status,
                "wait_completed": False,
                "background_continues": status not in terminal_statuses,
                "task": serialize_generate_task(observed, view="summary"),
                "next_step": "Use generate(action='get_task', task_id=...) or generate(action='wait_task', task_id=...).",
            }
            if status in {"failed", "timeout", "cancelled", "expired"}:
                error = project_generate_task_error(
                    getattr(observed, "error_info", None),
                    status=status,
                )
                if error is not None:
                    data["error"] = error
            return self._success(
                "run",
                data,
                summary="Generate task is still running." if status not in terminal_statuses else "Generate task reached a terminal state.",
            )
        except GenerateTaskStorageError as exc:
            payload = exc.to_payload()
            payload["action"] = "run"
            return payload
        except Exception as exc:
            return self._error("run", "generate_task_storage_unavailable", str(exc), detail={"error_type": type(exc).__name__})

    @staticmethod
    def _merge_run_batch_item_params(params: object, item: object) -> dict[str, object]:
        base_params = _ensure_generate_payload(params, name="params")
        item_payload = _ensure_generate_payload(item, name="batch item")
        merged = {key: value for key, value in base_params.items() if key != "items"}
        if isinstance(item_payload.get("options"), dict):
            base_options = dict(merged.get("options") or {}) if isinstance(merged.get("options"), dict) else {}
            item_options = dict(item_payload.get("options") or {})
            if isinstance(base_options.get("output"), dict) or isinstance(item_options.get("output"), dict):
                merged_output = dict(base_options.get("output") or {}) if isinstance(base_options.get("output"), dict) else {}
                merged_output.update(dict(item_options.get("output") or {}) if isinstance(item_options.get("output"), dict) else {})
                base_options["output"] = merged_output
                item_options.pop("output", None)
            base_options.update(item_options)
            merged["options"] = base_options
        for key in ("prompt", "sources", "binding_set"):
            if key in item_payload:
                merged[key] = item_payload[key]
        return merged

    @staticmethod
    def _compact_batch_failure(*, index: int, result: object) -> dict[str, object]:
        result_payload = _ensure_generate_payload(result, name="item result")
        error = result_payload.get("error") if isinstance(result_payload.get("error"), dict) else {}
        if error:
            return {"index": index, "error": error}
        return {
            "index": index,
            "error": {
                "code": str(result_payload.get("error_code") or "generate_item_failed"),
                "message": str(result_payload.get("error") or result_payload.get("summary") or "Generate item failed"),
                "details": dict(result_payload.get("detail") or {}) if isinstance(result_payload.get("detail"), dict) else {},
            },
        }

    @staticmethod
    def _coerce_positive_int(value: object, *, default: int) -> int:
        try:
            parsed = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return default
        return parsed if parsed > 0 else default

    def _run_batch_max_concurrency(self, params: dict[str, object], *, item_count: int) -> int:
        if item_count <= 1:
            return 1
        try:
            from kait_os_main.config.runtime.executor import ExecutorConfig as RuntimeExecutorConfig

            parallel_enabled = bool(getattr(RuntimeExecutorConfig, "ENABLE_PARALLEL_TOOLS", True))
            configured_cap = self._coerce_positive_int(
                getattr(RuntimeExecutorConfig, "MAX_PARALLEL_TOOL_BATCH_SIZE", 10),
                default=10,
            )
        except Exception:
            parallel_enabled = True
            configured_cap = 10
        if not parallel_enabled:
            return 1

        runtime_options = self._runtime_options(params)
        explicit = (
            runtime_options.get("max_concurrency")
            or runtime_options.get("batch_concurrency")
            or runtime_options.get("parallelism")
        )
        requested = (
            self._coerce_positive_int(explicit, default=configured_cap)
            if explicit not in (None, "")
            else configured_cap
        )
        return max(1, min(item_count, configured_cap, requested))

    @staticmethod
    def _run_batch_should_isolate_db(context: dict[str, object] | None, *, max_concurrency: int) -> bool:
        return max_concurrency > 1 and isinstance(context, dict) and context.get("db") is not None

    async def _run_batch_item(
        self,
        *,
        index: int,
        item: object,
        params: dict[str, object],
        context: dict[str, object] | None,
        isolate_db: bool,
    ) -> tuple[int, dict[str, object]]:
        if not isinstance(item, dict):
            return index, self._error(
                "run",
                "invalid_item",
                "generate run item must be an object",
                detail={"index": index},
            )

        item_params = self._merge_run_batch_item_params(params, item)
        base_context = dict(context) if isinstance(context, dict) else None

        async def _invoke(run_context: dict[str, object] | None) -> dict[str, object]:
            previous_context = dict(get_tool_execution_context() or {})
            scoped_context = dict(previous_context)
            if isinstance(run_context, dict):
                scoped_context.update(run_context)
            set_tool_execution_context(scoped_context)
            try:
                result = await self._run(item_params, context=run_context)
            finally:
                set_tool_execution_context(previous_context)
            if isinstance(result, dict):
                return result
            return self._error(
                "run",
                "generate_item_invalid_result",
                "Generate item returned a non-object result",
                detail={"index": index, "result_type": type(result).__name__},
            )

        try:
            if isolate_db:
                from kait_os_main.db_models.database import AsyncSessionLocal

                async with AsyncSessionLocal() as isolated_db:
                    isolated_context = dict(base_context or {})
                    isolated_context["db"] = isolated_db
                    try:
                        result = await _invoke(isolated_context)
                        if result.get("success") is True:
                            await isolated_db.commit()
                        else:
                            await isolated_db.rollback()
                        return index, result
                    except Exception:
                        await isolated_db.rollback()
                        raise
            return index, await _invoke(base_context)
        except Exception as exc:
            return index, self._error(
                "run",
                "generate_item_failed",
                str(exc),
                detail={"index": index, "error_type": type(exc).__name__},
            )

    async def _run_batch(self, value: object, *, context: dict[str, object] | None) -> dict[str, object]:
        params = _ensure_generate_payload(value, name="params")
        raw_items = params.get("items")
        items = list(raw_items) if isinstance(raw_items, list) else []
        outputs: list[dict[str, object]] = []
        failures: list[dict[str, object]] = []
        max_concurrency = self._run_batch_max_concurrency(params, item_count=len(items))
        isolate_db = self._run_batch_should_isolate_db(context, max_concurrency=max_concurrency)

        async def _run_guarded_item(
            semaphore: asyncio.Semaphore,
            index: int,
            item: object,
        ) -> tuple[int, dict[str, object]]:
            async with semaphore:
                return await self._run_batch_item(
                    index=index,
                    item=item,
                    params=params,
                    context=context,
                    isolate_db=isolate_db,
                )

        if max_concurrency <= 1:
            item_results = [
                await self._run_batch_item(
                    index=index,
                    item=item,
                    params=params,
                    context=context,
                    isolate_db=False,
                )
                for index, item in enumerate(items)
            ]
        else:
            semaphore = asyncio.Semaphore(max_concurrency)
            item_results = await asyncio.gather(
                *[_run_guarded_item(semaphore, index, item) for index, item in enumerate(items)]
            )

        for index, result in sorted(item_results, key=lambda item_result: item_result[0]):
            if result.get("success") is True:
                outputs.append(
                    {
                        "index": index,
                        "success": True,
                        "data": result.get("data") if isinstance(result.get("data"), dict) else {},
                        "summary": result.get("summary"),
                    }
                )
            else:
                failures.append(self._compact_batch_failure(index=index, result=result))

        succeeded = len(outputs)
        failed = len(failures)
        data = {
            "batch": {
                "kind": "run",
                "count": len(items),
                "succeeded": succeeded,
                "failed": failed,
                "max_items": 10,
            },
            "items": outputs,
            "partial_success": bool(succeeded and failed),
            "failures": failures,
        }
        result: dict[str, object] = {
            "success": succeeded > 0,
            "ok": succeeded > 0,
            "action": "run",
            "data": data,
            "summary": "Generate batch completed." if failed == 0 else "Generate batch completed with item failures.",
        }
        if succeeded == 0 and failures:
            first_failure = failures[0].get("error") if isinstance(failures[0], dict) else None
            first_error = dict(first_failure) if isinstance(first_failure, Mapping) else {}
            code = str(first_error.get("code") or "generate_batch_failed")
            message = str(first_error.get("message") or "All Generate batch items failed")
            result["error"] = {
                "code": "generate_batch_failed",
                "message": f"All {failed} Generate batch items failed. First failure: {message}",
                "details": {"failure_count": failed, "first_failure_code": code},
            }
        return result

    def _text_source_conflict(self, action: str, params: dict[str, object]) -> dict[str, object] | None:
        sources = params.get("sources")
        if str(params.get("from") or "").strip().upper() != "TEXT" or not isinstance(sources, list) or not sources:
            return None
        return self._error(
            action,
            "invalid_source_shape",
            "from=TEXT does not accept media in sources. Use from=IMAGE for image references "
            "or from=VIDEO for video inputs, and keep the media in sources.",
            detail={"field": "sources", "from": "TEXT", "source_count": len(sources)},
        )

    async def _run(self, value: object, *, context: dict[str, object] | None) -> dict[str, object]:
        params = _ensure_generate_payload(value, name="params")
        if isinstance(params.get("items"), list):
            return await self._run_batch(params, context=context)
        if source_error := self._text_source_conflict("run", params):
            return source_error

        resolve_params = dict(params)
        resolve_options = dict(params.get("options") or {}) if isinstance(params.get("options"), dict) else {}
        resolve_options["view"] = "full"
        resolve_params["options"] = resolve_options
        # One private storage snapshot owns route, env aliases, readiness and
        # executable options for this invocation. Never mix concurrent edits.
        binding_payload_for_execution = await self._resolve_runtime_binding_payload(params, context=context)
        if binding_payload_for_execution is None:
            return self._error("run", "no_binding", f"binding set not found: {params.get('binding_set')}")
        binding_payload_for_execution = deepcopy(binding_payload_for_execution)
        resolved = await self._resolve(resolve_params, context=context, _binding_payload=binding_payload_for_execution)
        if resolved.get("success") is False:
            return resolved
        row = resolved["data"]
        prompt = str(params.get("prompt") or "").strip()
        try:
            execution_mode = self._execution_mode(params)
        except ValueError as exc:
            return self._error("run", "generate_task_invalid_request", str(exc), detail={"field": "options.runtime.execution_mode"})
        resolved_route = row.get("resolved_route") or {}
        route = self._registry.get_route(str(resolved_route.get("route_id") or ""))
        task_runtime_route = self._validate_task_runtime_route(route) if route is not None else None
        if row["status"] != "available":
            return self._error("run", row.get("reason_code") or "runtime_unavailable", row.get("reason") or "transform unavailable", detail=row)
        if row.get("prompt_required") and not prompt:
            return self._error("run", "invalid_source_shape", "prompt is required for selected route", detail={"field": "prompt"})
        if prompt and route is not None and not route.prompt_supported:
            return self._error("run", "invalid_source_shape", "This transform does not take a prompt", detail={"field": "prompt"})
        if route is not None and route.output_modality == "TEXT":
            output_options = resolve_options.get("output")
            if isinstance(output_options, dict) and output_options.get("destination"):
                return self._error("run", "invalid_output_destination", "Transcripts return inline as primary_output.text; omit output.destination")
        raw_sources = params.get("sources") or []
        if not isinstance(raw_sources, list):
            return self._error(
                "run",
                "invalid_source_shape",
                "sources must be an array",
                detail={"field": "sources", "received_type": type(raw_sources).__name__},
            )
        invalid_source_index = next(
            (
                index
                for index, item in enumerate(raw_sources)
                if not isinstance(item, dict) or not str(item.get("value") or item.get("url") or "").strip()
            ),
            None,
        )
        if invalid_source_index is not None:
            return self._error(
                "run",
                "invalid_source_shape",
                "each source must be an object with a non-empty value",
                detail={"field": "sources", "index": invalid_source_index},
            )
        sources = [dict(item) for item in raw_sources]
        expected_source_target_type = str(getattr(route, "from_modality", params.get("from") or "")).strip().lower()
        if expected_source_target_type in {"image", "video", "audio"}:
            for index, source in enumerate(sources):
                received_target_type = str(source.get("target_type") or "auto").strip().lower()
                if received_target_type not in {"", "auto", expected_source_target_type}:
                    return self._error(
                        "run",
                        "invalid_source_shape",
                        "source target_type does not match the selected route input modality",
                        detail={
                            "field": "sources",
                            "index": index,
                            "expected_target_type": expected_source_target_type,
                            "received_target_type": received_target_type,
                        },
                    )
                source["target_type"] = expected_source_target_type
        params = {**params, "sources": sources}
        if self._is_xbrush_video_upscale_route(route) and sources:
            return self._error(
                "run",
                "invalid_source_shape",
                "XBRUSH video upscale accepts only options.provider_request_id; generic media sources are not allowed",
                detail={"field": "sources", "route_id": route.route_id, "source_count": len(sources)},
            )
        if (
            str(params.get("from") or "").strip().upper() != "TEXT"
            and not sources
            and not self._is_xbrush_video_upscale_route(route)
        ):
            return self._error("run", "invalid_source_shape", "sources are required when from != TEXT", detail={"field": "sources"})
        options = params.get("options") if isinstance(params.get("options"), dict) else {}
        # Resolve executable options directly from storage/request, never from a
        # capability diagnostic or a public (secret-free) projection.
        configuration = resolve_generate_configuration(
            route, binding_payload=binding_payload_for_execution, request_options=options,
        )
        if configuration.errors:
            return self._error("run", "invalid_configuration", "Invalid Generate options", detail={"errors": configuration.errors})

        if route is None:
            return self._error("run", "provider_dependency_missing", "resolved route is not registered")
        dependency_manual_name = route.dependency_manual_name or route.target_ref
        dependency_manual = get_utcp_manual(dependency_manual_name, enforce_policy=False)
        if dependency_manual is None:
            return self._error("run", "provider_dependency_missing", f"backend dependency manual not found: {dependency_manual_name}")

        try:
            mapped_args = self._map_run_args(route, {**params, "sources": sources}, configuration=configuration)
        except ValueError as exc:
            return self._error(
                "run",
                "invalid_source_shape",
                str(exc),
                detail={
                    "field": "sources",
                    "route_id": route.route_id,
                    "source_count": len(sources),
                    "max_source_count": self._route_max_source_count(route),
                },
            )
        execution_context = self._tool_context(context)
        encrypted_only = bool((route.metadata or {}).get("user_env_only"))
        if encrypted_only and encrypted_owner(execution_context) is None:
            return self._error("run", "owner_context_required", "A single authenticated user is required")
        env_alias_overrides = self._env_alias_overrides_from_capability_row(row)
        if env_alias_overrides:
            execution_context = dict(execution_context)
            execution_context["_env_key_alias_overrides"] = dict(env_alias_overrides)
            execution_context["env_key_alias_overrides"] = dict(env_alias_overrides)
        direct_executor = execution_context.get("tool_executor")
        has_direct_executor = direct_executor is not None
        use_task_mode = execution_mode == "async" or (
            execution_mode == "sync_or_task"
            and not has_direct_executor
            and task_runtime_route is not None
        )
        binding_payload_for_gate = None
        if use_task_mode or direct_executor is None or isinstance(direct_executor, ToolExecutorService) or route.target_ref == "openai_generate_image":
            binding_payload_for_gate = binding_payload_for_execution
            if binding_payload_for_gate is None:
                return self._error("run", "no_binding", f"binding set not found: {params.get('binding_set')}")
            if route.target_ref == "openai_generate_image":
                expected_auth = configuration.options
                if str(expected_auth.get("auth_mode") or "").lower() in {"oauth", "device_code"}:
                    drift = [
                        key for key in ("auth_mode", "oauth_profile_id", "oauth_responses_model")
                        if expected_auth.get(key) not in (None, "") and mapped_args.get(key) != expected_auth[key]
                    ]
                    if drift:
                        return self._error(
                            "run", "generate_auth_configuration_drift",
                            "Saved OpenAI OAuth settings did not reach execution; no provider request was sent",
                            detail={"engine_id": route.engine_id, "fields": drift},
                        )
            credential_error = await self._task_mode_credential_gate(
                row=row,
                route=route,
                binding_payload={**binding_payload_for_gate, "engine_options": {**(binding_payload_for_gate.get("engine_options") or {}), route.engine_id: configuration.options}},
                context=context,
            )
            if credential_error is not None:
                return credential_error
        if use_task_mode:
            binding_payload = binding_payload_for_gate or await self._resolve_runtime_binding_payload(params, context=context)
            if binding_payload is None:
                return self._error("run", "no_binding", f"binding set not found: {params.get('binding_set')}")
            return await self._run_task_mode(
                params,
                context=context,
                resolved_result=resolved,
                route=route,
                binding_payload=binding_payload,
                mapped_args=mapped_args,
                execution_mode=execution_mode,
            )

        executor = execution_context.get("tool_executor")
        if executor is None:
            executor = ToolExecutorService(
                db=execution_context.get("db"),
                user=execution_context.get("user") or execution_context.get("user_id"),
                session_id=execution_context.get("session_id"),
                ai_instance_id=execution_context.get("ai_instance_id"),
            )

        owner_manual = get_utcp_manual("generate", enforce_policy=False)
        runtime_attachments = self._build_runtime_attachments(sources)
        extra = self._runtime_tool_context_extra(attachments=runtime_attachments, env_alias_overrides=env_alias_overrides)
        key = None
        if encrypted_only:
            key = await load_encrypted_dependency_key(
                route, execution_context.get("db"), encrypted_owner(execution_context), env_alias_overrides,
            )
            if key is None:
                return self._error("run", "required_env_missing", "The encrypted speech key is unavailable")
            extra = extra or {}
            isolate_dependency_env(extra)
            execution_context.update(extra)
        try:
            from kait_os_main.core.permissions.generation_consent import mapped_generation_dependency

            with (self._temporary_tool_context(extra), dependency_key_scope(key),
                  mapped_generation_dependency(dependency_manual, mapped_args)):
                dependency_result = await executor.execute_internal_dependency(
                    permission_owner_manual=owner_manual or {"name": "generate"},
                    dependency_manual=dependency_manual,
                    args=mapped_args,
                    context=execution_context,
                )
        except ToolExecutionError as exc:
            exception_context = exc.context if isinstance(exc.context, Mapping) else {}
            result_payload = exception_context.get("result")
            if isinstance(result_payload, Mapping):
                return self._dependency_error(
                    route=route,
                    payload=result_payload,
                    fallback_code=exception_context.get("error_code") or "provider_dependency_failed",
                    fallback_message=str(exc),
                )
            return self._error("run", "runtime_unavailable", str(exc), detail={"route_id": route.route_id, "target_ref": route.target_ref})
        except Exception as exc:
            return self._error("run", "runtime_unavailable", str(exc), detail={"route_id": route.route_id, "target_ref": route.target_ref})

        if isinstance(dependency_result, Mapping) and dependency_result.get("success") is False:
            return self._dependency_error(route=route, payload=dependency_result)

        normalized = normalize_generate_output(
            descriptor=route,
            result=dependency_result,
            include_multimodal=generate_multimodal_output_enabled(options),
            detail=generate_output_detail(options),
        )
        primary_output = normalized.get("primary_output")
        if not has_generate_output(primary_output):
            return self._error(
                "run",
                "provider_output_missing",
                "backend dependency completed without the expected generated output",
                detail={"route_id": route.route_id, "target_ref": route.target_ref},
            )

        data = {
            "transform": row["transform"],
            "status": "completed",
            "selected_engine": row.get("selected_engine"),
            **normalized,
        }
        try:
            data = await materialize_generate_output_payload(data, options=options, context=execution_context)
        except GenerateOutputMaterializeError as exc:
            return self._error("run", exc.code, str(exc), detail=exc.detail)
        return self._success("run", data, summary=f"generated {row['to']} via {row['transform']}")

    @staticmethod
    def _is_xbrush_video_upscale_route(route: object) -> bool:
        metadata = getattr(route, "metadata", None)
        if not isinstance(metadata, dict):
            return False
        return (
            str(getattr(route, "target_ref", "")).startswith("xbrush_submit_")
            and str(metadata.get("operation") or "").strip() == "video_upscale"
        )

    @staticmethod
    def _route_max_source_count(route: object) -> int | None:
        metadata = getattr(route, "metadata", None)
        if not isinstance(metadata, dict):
            return None
        for key in ("max_source_count", "max_source_images", "max_image_count"):
            raw_limit = metadata.get(key)
            try:
                limit = int(raw_limit) if raw_limit is not None else 0
            except (TypeError, ValueError):
                continue
            if limit > 0:
                return limit
        return None

    @classmethod
    def _normalized_run_sources(cls, route: object, value: object) -> list[dict[str, object]]:
        params = _ensure_generate_payload(value, name="params")
        raw_sources = params.get("sources") or []
        if not isinstance(raw_sources, list):
            raise ValueError("sources must be an array")
        sources: list[dict[str, object]] = []
        for index, source in enumerate(raw_sources):
            if isinstance(source, dict):
                if not str(source.get("value") or source.get("url") or "").strip():
                    raise ValueError(f"source at index {index} must include a non-empty value")
                sources.append(dict(source))
            elif isinstance(source, str) and source.strip():
                sources.append({"value": source.strip()})
            else:
                raise ValueError(f"source at index {index} must be an object with a non-empty value")
        max_source_count = cls._route_max_source_count(route)
        if max_source_count is not None and len(sources) > max_source_count:
            raise ValueError(
                f"route {getattr(route, 'route_id', '<unknown>')} accepts at most "
                f"{max_source_count} sources; received {len(sources)}"
            )
        return sources

    def _map_run_args(self, route: object, value: object, *, configuration: ResolvedGenerateConfiguration | None = None) -> dict[str, object]:
        params = _ensure_generate_payload(value, name="params")
        sources = self._normalized_run_sources(route, params)
        request_options = dict(params.get("options") or {})
        for key in ("model", "number_of_images", "aspect_ratio", "image_size", "person_generation", "duration_seconds", "lyrics", "instruments", "response_mime_type"):
            if key in params:
                request_options.setdefault(key, params[key])
        configuration = configuration or resolve_generate_configuration(route, request_options=request_options)
        if configuration.errors:
            raise ValueError("Invalid Generate options: " + "; ".join(
                item["field"] + ": " + item["message"] for item in configuration.errors
            ))
        return map_generate_dependency_args(route, {**params, "sources": sources, "options": configuration.options})

    async def _list_binding_sets(self, params: dict[str, object], *, context: dict[str, object] | None) -> dict[str, object]:
        del params
        db = self._extract_db(context)
        user_id = self._extract_user_id(context)
        if db is None or user_id is None:
            payload = [self._build_binding_set_payload(_InMemoryBindingSet())]
            return self._success("list_binding_sets", {"binding_sets": payload, "total": len(payload)})
        from kait_os_main.crud.user import crud_generate_binding_sets
        try:
            records = await crud_generate_binding_sets.get_binding_sets(db, user_id)
        except ProgrammingError as exc:
            if self._is_missing_generate_binding_table_error(exc):
                payload = [self._build_binding_set_payload(_InMemoryBindingSet())]
                return self._success(
                    "list_binding_sets",
                    {"binding_sets": payload, "total": len(payload), "storage_status": "missing_table"},
                )
            raise
        payload = [self._build_binding_set_payload(item) for item in records]
        return self._success("list_binding_sets", {"binding_sets": payload, "total": len(payload)})

    async def _get_binding_set(self, value: object, *, context: dict[str, object] | None) -> dict[str, object]:
        params = _ensure_generate_payload(value, name="params")
        requested = str(params.get("binding_set") or "").strip()
        if not requested:
            return self._error("get_binding_set", "missing_binding_set", "binding_set is required")
        db = self._extract_db(context)
        user_id = self._extract_user_id(context)
        if db is None or user_id is None:
            if requested != DEFAULT_BINDING_SET_NAME:
                return self._error("get_binding_set", "binding_set_not_found", f"binding set not found: {requested}")
            return self._success("get_binding_set", self._build_binding_set_payload(_InMemoryBindingSet()))
        from kait_os_main.crud.user import crud_generate_binding_sets
        try:
            record = await crud_generate_binding_sets.get_binding_set(db, user_id, requested)
        except ProgrammingError as exc:
            if self._is_missing_generate_binding_table_error(exc):
                if requested == DEFAULT_BINDING_SET_NAME:
                    return self._success("get_binding_set", self._build_binding_set_payload(_InMemoryBindingSet()))
                return self._storage_unavailable_error("get_binding_set")
            raise
        if record is None and requested == DEFAULT_BINDING_SET_NAME:
            return self._success("get_binding_set", self._build_binding_set_payload(_InMemoryBindingSet()))
        if record is None:
            return self._error("get_binding_set", "binding_set_not_found", f"binding set not found: {requested}")
        return self._success("get_binding_set", self._build_binding_set_payload(record))

    def _coerce_slot_selections_from_params(self, value: object) -> dict[str, str]:
        params = _ensure_generate_payload(value, name="params")
        raw_slot_selections = params.get("slot_selections")
        normalized: dict[str, str] = {}
        if isinstance(raw_slot_selections, dict):
            for slot, value in raw_slot_selections.items():
                slot_key = str(slot or "").strip().upper()
                engine_id = None
                if isinstance(value, str):
                    engine_id = value.strip() or None
                elif isinstance(value, dict):
                    engine_id = str(value.get("engine_id") or "").strip() or None
                    if engine_id is None:
                        target_ref = str(value.get("target_ref") or "").strip()
                        if target_ref:
                            engine_id = self._registry.engine_id_for_target_ref(target_ref)
                if slot_key and engine_id:
                    normalized[slot_key] = engine_id
        if normalized:
            return normalized
        legacy_bindings = params.get("bindings")
        return infer_slot_selections_from_legacy_bindings(legacy_bindings)

    async def _upsert_binding_set(self, value: object, *, context: dict[str, object] | None) -> dict[str, object]:
        params = _ensure_generate_payload(value, name="params")
        if params.get("user_id"):
            return self._error("upsert_binding_set", "owner_override_forbidden", "binding owner is derived from current authenticated user")
        db = self._extract_db(context)
        user_id = self._extract_user_id(context)
        slot_selections = self._coerce_slot_selections_from_params(params)
        payload_kwargs: dict[str, object] = {
            "name": str(params.get("binding_set") or params.get("name") or DEFAULT_BINDING_SET_NAME),
            "display_name": params.get("display_name"),
            "description": params.get("description"),
        }
        if "is_default" in params:
            payload_kwargs["is_default"] = bool(params.get("is_default"))
        if "is_active" in params:
            payload_kwargs["is_active"] = bool(params.get("is_active"))
        if slot_selections or "slot_selections" in params or "bindings" in params:
            payload_kwargs["slot_selections"] = slot_selections
        elif db is None or user_id is None:
            payload_kwargs["slot_selections"] = build_default_binding_set_payload().slot_selections
        if "engine_env_key_refs" in params:
            payload_kwargs["engine_env_key_refs"] = params.get("engine_env_key_refs")
        if "engine_options" in params:
            payload_kwargs["engine_options"] = params.get("engine_options")
        payload = GenerateBindingSetCreate(**payload_kwargs)
        if db is None or user_id is None:
            return self._success("upsert_binding_set", payload.model_dump(mode="json"), summary="generated in-memory binding set payload")
        from kait_os_main.crud.user import crud_generate_binding_sets
        try:
            record = await crud_generate_binding_sets.upsert_binding_set(db, user_id, payload)
        except ProgrammingError as exc:
            if self._is_missing_generate_binding_table_error(exc):
                return self._storage_unavailable_error("upsert_binding_set")
            raise
        return self._success("upsert_binding_set", self._build_binding_set_payload(record))

    async def _delete_binding_set(self, value: object, *, context: dict[str, object] | None) -> dict[str, object]:
        params = _ensure_generate_payload(value, name="params")
        requested = str(params.get("binding_set") or "").strip()
        if not requested:
            return self._error("delete_binding_set", "missing_binding_set", "binding_set is required")
        db = self._extract_db(context)
        user_id = self._extract_user_id(context)
        if db is None or user_id is None:
            return self._success("delete_binding_set", {"deleted": requested != DEFAULT_BINDING_SET_NAME})
        from kait_os_main.crud.user import crud_generate_binding_sets
        try:
            deleted = await crud_generate_binding_sets.delete_binding_set(db, user_id, requested)
        except ProgrammingError as exc:
            if self._is_missing_generate_binding_table_error(exc):
                return self._storage_unavailable_error("delete_binding_set")
            raise
        return self._success("delete_binding_set", {"deleted": bool(deleted)})

    async def _activate_binding_set(self, value: object, *, context: dict[str, object] | None) -> dict[str, object]:
        params = _ensure_generate_payload(value, name="params")
        requested = str(params.get("binding_set") or "").strip()
        scope = str(params.get("scope") or "").strip().lower()
        if not requested:
            return self._error("activate_binding_set", "missing_binding_set", "binding_set is required")
        if scope not in {"processor", "user_default"}:
            return self._error("activate_binding_set", "missing_scope", "activate_binding_set requires explicit scope=processor|user_default")
        db = self._extract_db(context)
        user_id = self._extract_user_id(context)
        if db is None or user_id is None:
            return self._success("activate_binding_set", {"binding_set": requested, "scope": scope})
        from kait_os_main.crud.user import crud_generate_binding_sets
        try:
            record = await crud_generate_binding_sets.get_binding_set(db, user_id, requested)
        except ProgrammingError as exc:
            if self._is_missing_generate_binding_table_error(exc):
                return self._storage_unavailable_error("activate_binding_set")
            raise
        if record is None:
            return self._error("activate_binding_set", "binding_set_not_found", f"binding set not found: {requested}")
        try:
            if scope == "user_default":
                updated = await crud_generate_binding_sets.activate_binding_set_as_user_default(db, user_id, record.binding_set_id)
                return self._success("activate_binding_set", {"scope": scope, "binding_set": self._build_binding_set_payload(updated)})
            processor_record = await self._resolve_current_processor(db=db, user_id=user_id, context=context)
            if processor_record is None:
                runtime_context = self._tool_context(context)
                processor_id = runtime_context.get("processor_id") or runtime_context.get("current_processor_id")
                return self._error("activate_binding_set", "processor_not_found", f"processor not found: {processor_id}")
            updated = await crud_generate_binding_sets.activate_binding_set_for_processor(db, user_id, processor_record.processor_id, record.binding_set_id)
        except ProgrammingError as exc:
            if self._is_missing_generate_binding_table_error(exc):
                return self._storage_unavailable_error("activate_binding_set")
            raise
        if updated is None:
            return self._error("activate_binding_set", "processor_not_found", f"processor not found: {processor_record.processor_id}")
        return self._success("activate_binding_set", {"scope": scope, **updated})

    def _success(self, action: str, data: dict[str, object], summary: str | None = None) -> dict[str, object]:
        return {
            "success": True,
            "ok": True,
            "action": action,
            "data": data,
            "summary": summary or f"generate {action} succeeded",
        }

    def _error(self, action: str, code: str, message: str, detail: dict[str, object] | None = None) -> dict[str, object]:
        result: dict[str, object] = {
            "success": False,
            "ok": False,
            "action": action,
            "error_code": code,
            "error": message,
        }
        if detail:
            result["detail"] = detail
        return result


class _InMemoryBindingSet:
    binding_set_id = "00000000-0000-0000-0000-000000000000"
    name = DEFAULT_BINDING_SET_NAME
    display_name = "Generate Default"
    description = None
    slot_selections = dict(build_default_binding_set_payload().slot_selections)
    engine_options: dict[str, dict[str, object]] = {}
    is_default = True
    is_active = True


_SERVICE = GenerateService()


def get_generate_service() -> GenerateService:
    return _SERVICE
