"""
Agent Creator Handler

목표:
- 기본 호출은 현재 AI 프로필과 active processor를 복제해 즉시 실행 가능한 AI를 생성
- ProcessorUnit + 단일 노드 graph + AIInstance를 하나의 트랜잭션 경계에서 생성
- caller-owned profile and processor state are cloned without public runtime overrides
"""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from typing import Any
from uuid import UUID


from kait_os_main.contracts.ai_profile_limits import (
    AI_PROFILE_CATEGORY_MAX_LENGTH,
    AI_PROFILE_DESCRIPTION_MAX_LENGTH,
    AI_PROFILE_NAME_MAX_LENGTH,
    AI_PROFILE_PURPOSE_MAX_LENGTH,
)
from kait_os_main.contracts.intelligence_taxonomy import normalize_category_path
from kait_os_main.core.common.state_emitter import StateEmitter, get_global_channel
from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.execution.processor_type_normalizer import CONTEXT_FREE_PROCESSOR_TYPES
from kait_os_main.core.llm_direct.providers.openai.compatibility import OpenAICompatibility
from kait_os_main.core.memory import enqueue_ai_instance_indexing, enqueue_processor_indexing
from kait_os_main.crud.ai import crud_cognitive_architecture, crud_context_filter
from kait_os_main.kait_sdk.builders_presets import create_simple_graph
from kait_os_main.schemas.ai_export import (
    ConnectorProfilePortabilityMarker,
    strip_nonportable_connector_state,
)
from kait_os_main.schemas.cognitive_architecture import AIInstanceCreate, ProcessorUnitCreate
from kait_os_main.schemas.provider_oauth_profile import (
    normalize_oauth_profile_id,
    validate_sticky_oauth_profile_ring,
)
from kait_os_main.services.ai.processor_update_support import normalize_llm_config
from kait_os_main.services.system.provider_credentials_projection import build_provider_availability_index
from kait_os_main.services.system.provider_manifest_catalog import load_provider_manifest
from kait_os_main.services.tools.allowed_tools_reconciler import split_valid_invalid_allowed_tools
from kait_os_main.tools.handlers.ai_builder.ai_manager_policy import enforce_ai_manager_action_policy
from kait_os_main.tools.handlers.ai_builder.shared import RuntimeContextMixin
from kait_os_main.tools.handlers.base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)

_DEFAULT_FILTER_NAMES = (
    "System Prompt Filter",
    "Chat History Filter",
    "User Prompt Filter",
)
_PUBLIC_CREATE_FIELDS = frozenset({"name", "description", "purpose", "category"})

_CONNECTOR_PROFILE_PORTABILITY_RECEIPT = ConnectorProfilePortabilityMarker().model_dump(mode="json")


class ProviderUnavailableError(ValueError):
    """Selected provider/model exists in manifest but cannot run in the current environment."""


class AgentCreatorHandler(RuntimeContextMixin, BaseHandler):
    """현재 실행 컨텍스트의 사용자 범위에서 실행 가능한 agent를 생성하는 핸들러."""

    PROVIDER_TYPES: set[str] = {"agent_creator"}
    CATEGORY: str = "context"
    REQUIRED_EXTRAS: set[str] = set()

    @staticmethod
    def _normalize_tool_names(raw_tools: Any) -> list[str]:
        if not isinstance(raw_tools, list):
            return []
        resolved: list[str] = []
        for item in raw_tools:
            tool_name = str(item).strip()
            if tool_name and tool_name not in resolved:
                resolved.append(tool_name)
        return resolved

    async def execute(
        self, provider: dict[str, Any], args: dict[str, Any], manual: dict[str, Any], context: HandlerContext
    ) -> str:
        del provider, manual

        validation_error = self._validate_args(args)
        if validation_error is not None:
            return self._error(validation_error, "invalid_request")

        ctx = self._get_context_with_fallback(context)
        request_db = ctx.get("db")
        if request_db is None:
            return self._error("데이터베이스 세션이 필요합니다.", "missing_db")

        user_id = coerce_uuid(ctx.get("user_id"))
        if user_id is None:
            return self._error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")

        _config, policy_error = await enforce_ai_manager_action_policy(
            action="agent_create",
            args=args,
            context=ctx,
            tool_name="agent_create",
        )
        if policy_error is not None:
            return self._error(policy_error["error"], policy_error["error_code"])

        db = request_db
        runtime_ctx = dict(ctx)
        runtime_ctx["db"] = db
        try:
            template_processor = await self._resolve_creation_source(
                runtime_ctx=runtime_ctx,
                user_id=user_id,
            )
            template_ai_instance = None
            if template_processor is not None:
                template_ai_instance = await self._resolve_caller_ai_instance(
                    runtime_ctx=runtime_ctx,
                    user_id=user_id,
                )
            processor_data = await self._build_processor_create(
                args=args,
                db=db,
                user_id=user_id,
                template_processor=template_processor,
            )
            await self._validate_provider_availability(
                db=db,
                user_id=user_id,
                config=processor_data.config,
                processor_type=processor_data.processor_type,
            )
            processor = await crud_cognitive_architecture.create_processor_unit(
                db=db,
                user_id=user_id,
                processor_data=processor_data,
            )

            ai_data = self._build_ai_instance_create(
                args=args,
                processor_id=processor.processor_id,
                template_processor=template_processor,
                template_ai_instance=template_ai_instance,
            )
            ai_instance = await crud_cognitive_architecture.create_ai_instance(
                db=db,
                user_id=user_id,
                ai_data=ai_data,
            )

            await db.commit()

            warnings = await self._run_post_commit_side_effects(
                db=db,
                user_id=user_id,
                processor=processor,
                ai_instance=ai_instance,
            )
            payload: dict[str, Any] = {
                "agent": self._to_agent_payload(
                    ai_instance=ai_instance,
                    processor=processor,
                ),
            }
            if warnings:
                payload["warnings"] = warnings
            return self._ok(payload)
        except Exception as e:
            if isinstance(e, ProviderUnavailableError):
                error_code = "provider_unavailable"
            elif isinstance(e, ValueError):
                error_code = "invalid_request"
            else:
                error_code = "internal_error"
                logger.error("[AgentCreator] create failed: %s", e, exc_info=True)
            try:
                await db.rollback()
            except Exception as rollback_error:
                return self._error(
                    f"{e}; transaction rollback failed: {rollback_error}",
                    "transaction_rollback_failed",
                )
            return self._error(str(e), error_code)

    @staticmethod
    def _validate_args(args: dict[str, Any]) -> str | None:
        if not isinstance(args, dict):
            return "입력은 객체여야 합니다."
        unexpected = sorted(str(key) for key in args if key not in _PUBLIC_CREATE_FIELDS)
        if unexpected:
            return f"지원하지 않는 필드입니다: {', '.join(unexpected)}"
        if "name" not in args:
            return "name은 필수입니다."

        field_specs = {
            "name": (AI_PROFILE_NAME_MAX_LENGTH, False),
            "description": (AI_PROFILE_DESCRIPTION_MAX_LENGTH, False),
            "purpose": (AI_PROFILE_PURPOSE_MAX_LENGTH, True),
            "category": (AI_PROFILE_CATEGORY_MAX_LENGTH, False),
        }
        for field, (max_length, allow_none) in field_specs.items():
            if field not in args:
                continue
            value = args.get(field)
            if value is None and allow_none:
                continue
            if not isinstance(value, str):
                return f"{field}은 문자열이어야 합니다."
            normalized = value.strip()
            if not normalized:
                return f"{field}은 비어 있을 수 없습니다."
            if len(normalized) > max_length:
                return f"{field} 길이는 {max_length}자를 초과할 수 없습니다."
        return None

    @staticmethod
    def _resolve_manifest_entries(manifest: dict[str, Any], key: str) -> list[Any]:
        entries: list[Any] = []
        raw = manifest.get(key)
        if isinstance(raw, list):
            entries.extend(raw)
        by_mode = manifest.get(f"{key}_by_auth_mode")
        if isinstance(by_mode, dict):
            for mode_entries in by_mode.values():
                if isinstance(mode_entries, list):
                    entries.extend(mode_entries)
        deduped: list[Any] = []
        seen: set[str] = set()
        for item in entries:
            if isinstance(item, dict):
                marker_value = item.get("id") or item.get("key") or item.get("type") or item.get("name")
                marker = str(marker_value or json.dumps(item, ensure_ascii=False, sort_keys=True))
            else:
                marker = str(item)
            if marker and marker not in seen:
                seen.add(marker)
                deduped.append(item)
        return deduped

    @classmethod
    def _project_reasoning_options(
        cls,
        manifest: dict[str, Any],
        *,
        selected_model: str,
        provider_name: str | None = None,
    ) -> dict[str, Any] | None:
        options = cls._resolve_manifest_entries(manifest, "config_options")
        candidates: list[dict[str, Any]] = []
        for option in options:
            if not isinstance(option, dict) or option.get("key") != "reasoning":
                continue
            applies = option.get("applies_to_models")
            if isinstance(applies, list) and applies and selected_model not in applies:
                continue
            candidates.append(option)
        if not candidates:
            return None
        nested: dict[str, Any] = {}
        for candidate in candidates:
            for raw in candidate.get("nested_options") or []:
                if not isinstance(raw, dict) or not raw.get("key"):
                    continue
                values = [entry.get("value") for entry in raw.get("options") or [] if isinstance(entry, dict)]
                entry = {"default": raw.get("default")}
                if values:
                    entry["values"] = values
                nested[str(raw["key"])] = {key: value for key, value in entry.items() if value is not None}
        return cls._refine_reasoning_options(provider_name, selected_model, nested) or None

    @staticmethod
    def _refine_reasoning_options(
        provider_name: str | None,
        selected_model: str,
        options: dict[str, Any],
    ) -> dict[str, Any]:
        if str(provider_name or "").strip().lower() != "openai":
            return options
        refined = {
            key: dict(value) if isinstance(value, dict) else value
            for key, value in options.items()
        }
        effort = refined.get("effort")
        if isinstance(effort, dict):
            values: list[str] = ["low", "medium", "high"]
            if OpenAICompatibility.supports_none_effort(selected_model):
                values.insert(0, "none")
            if OpenAICompatibility.is_gpt5_minimal_model(selected_model):
                values.insert(0, "minimal")
            if OpenAICompatibility.supports_xhigh_effort(selected_model):
                values.append("xhigh")
            if OpenAICompatibility.supports_max_effort(selected_model):
                values.append("max")
            effort["values"] = values
            effort["default"] = OpenAICompatibility.get_model_capabilities(selected_model).get(
                "default_reasoning_effort",
                effort.get("default"),
            )
        mode = refined.get("mode")
        if isinstance(mode, dict):
            mode_values = ["default"]
            if OpenAICompatibility.supports_reasoning_mode_pro(selected_model):
                mode_values.append("pro")
            if OpenAICompatibility.supports_reasoning_mode_ultra(selected_model):
                mode_values.append("ultra")
            mode["values"] = mode_values
        context = refined.get("context")
        if isinstance(context, dict) and not OpenAICompatibility.supports_reasoning_context(selected_model):
            refined.pop("context", None)
        return refined

    async def _run_post_commit_side_effects(
        self,
        *,
        db: Any,
        user_id: UUID,
        processor: Any,
        ai_instance: Any,
    ) -> list[dict[str, Any]]:
        """Run retryable projections after authoritative agent creation has committed."""

        warnings: list[dict[str, Any]] = []

        async def _capture(code: str, operation: Any) -> None:
            try:
                await operation()
            except Exception as exc:  # pragma: no cover - exact providers vary
                logger.warning("[AgentCreator] post-commit side effect failed (%s): %s", code, exc, exc_info=True)
                warnings.append(
                    {
                        "code": code,
                        "message": str(exc) or exc.__class__.__name__,
                        "retryable": True,
                    }
                )

        await _capture("processor_refresh_failed", lambda: db.refresh(processor))
        await _capture("ai_instance_refresh_failed", lambda: db.refresh(ai_instance))
        await _capture(
            "processor_indexing_failed",
            lambda: enqueue_processor_indexing(processor.processor_id, "upsert"),
        )
        await _capture(
            "ai_instance_indexing_failed",
            lambda: enqueue_ai_instance_indexing(ai_instance.ai_instance_id, "upsert"),
        )
        event_error = await self._emit_created_events(
            user_id=user_id,
            processor=processor,
            ai_instance=ai_instance,
        )
        if event_error is not None:
            warnings.append(
                {
                    "code": "created_event_emission_failed",
                    "message": event_error,
                    "retryable": True,
                }
            )
        return warnings

    async def _resolve_creation_source(
        self,
        *,
        runtime_ctx: dict[str, Any],
        user_id: UUID,
    ) -> Any:
        template_processor, processor_err = await self._resolve_active_processor(runtime_ctx, user_id)
        if processor_err or template_processor is None:
            raise ValueError("현재 호출자 AI의 active processor를 템플릿으로 사용해야 합니다. 하지만 active processor를 확인할 수 없습니다.")
        return template_processor

    @staticmethod
    async def _resolve_caller_ai_instance(
        *,
        runtime_ctx: dict[str, Any],
        user_id: UUID,
    ) -> Any | None:
        """Resolve the caller profile when the execution context identifies an AI instance.

        Missing ai_instance_id keeps the older active-processor fallback usable for internal
        contexts, while an explicit but invalid identity fails closed before any mutation.
        """

        raw_ai_instance_id = runtime_ctx.get("ai_instance_id")
        if raw_ai_instance_id is None or not str(raw_ai_instance_id).strip():
            return None
        ai_instance_id = coerce_uuid(raw_ai_instance_id)
        if ai_instance_id is None:
            raise ValueError("유효한 ai_instance_id 실행 컨텍스트가 필요합니다.")
        ai_instance = await crud_cognitive_architecture.get_ai_instance(
            db=runtime_ctx.get("db"),
            ai_instance_id=ai_instance_id,
            user_id=user_id,
        )
        if ai_instance is None:
            raise ValueError(
                f"현재 호출자 AI 프로필을 찾을 수 없거나 접근 권한이 없습니다: {ai_instance_id}"
            )
        return ai_instance

    @staticmethod
    def _normalize_cloned_reasoning_profile(config: dict[str, Any]) -> None:
        """Preserve the effective runtime profile outside manifest-owned reasoning options.

        ``reasoning.profile`` is an internal ReasoningMapper routing hint, while provider
        manifests own public reasoning fields such as effort/mode/context. Active
        processors may legitimately contain the internal hint, so cloning must retain
        its effective precedence without asking provider-option validation to accept it.
        """

        reasoning = config.get("reasoning")
        if not isinstance(reasoning, dict) or "profile" not in reasoning:
            return
        cloned_reasoning = dict(reasoning)
        profile = cloned_reasoning.pop("profile")
        if profile:
            # A non-empty nested profile currently wins; falsy values fall back to
            # the existing top-level profile in ReasoningMapper._resolve_profile().
            config["reasoning_profile"] = profile
        if cloned_reasoning:
            config["reasoning"] = cloned_reasoning
        else:
            config.pop("reasoning", None)

    @staticmethod
    def _preserve_cloned_oauth_account_policy(
        source_config: dict[str, Any],
        cloned_config: dict[str, Any],
    ) -> None:
        """Restore the caller-owned OAuth policy removed by generic portability stripping.

        ``agent_create`` clones a processor inside the same user scope, so its durable
        OAuth selection policy remains part of the runnable processor contract. Generic
        AI export portability intentionally removes local profile identities; this clone
        boundary must restore the source policy and keep a sticky ring's normalized
        profile/anchor identity intact before JSONB validation.
        """

        raw_policy = source_config.get("oauth_account_policy")
        if not isinstance(raw_policy, dict):
            return

        cloned_policy = deepcopy(raw_policy)
        strategy = str(cloned_policy.get("strategy") or "fixed").strip().lower()
        if strategy == "sticky_failover":
            normalized_profiles: list[dict[str, Any]] = []
            profile_ids: list[str] = []
            for raw_profile in cloned_policy.get("profiles") or []:
                if not isinstance(raw_profile, dict) or not raw_profile.get("profile_id"):
                    continue
                profile = deepcopy(raw_profile)
                profile_id = normalize_oauth_profile_id(str(profile["profile_id"]))
                profile["profile_id"] = profile_id
                normalized_profiles.append(profile)
                profile_ids.append(profile_id)
            cloned_policy["profiles"] = normalized_profiles
            cloned_policy["anchor_profile_id"] = validate_sticky_oauth_profile_ring(
                profile_ids,
                cloned_policy.get("anchor_profile_id"),
            )

        cloned_config["oauth_account_policy"] = cloned_policy

    async def _build_processor_create(
        self,
        *,
        args: dict[str, Any],
        db: Any,
        user_id: UUID,
        template_processor: Any | None,
    ) -> ProcessorUnitCreate:
        agent_name = self._require_name(args)
        processor_name = f"{agent_name} Processor"
        if template_processor is None:
            raise ValueError("active processor 템플릿이 없습니다.")
        processor_type = str(getattr(template_processor, "processor_type", "")).strip()
        if not processor_type:
            raise ValueError("active processor의 processor_type을 확인할 수 없습니다.")
        base_description = getattr(template_processor, "description", None)
        source_config = deepcopy(getattr(template_processor, "config", None) or {})
        raw_config = strip_nonportable_connector_state(source_config)
        self._preserve_cloned_oauth_account_policy(source_config, raw_config)
        self._normalize_cloned_reasoning_profile(raw_config)
        template_allowed_tools = self._normalize_tool_names(getattr(template_processor, "allowed_tools", None) or [])
        legacy_config_tools = self._normalize_tool_names(raw_config.get("tools", []))
        # allowed_tools is the canonical owner for cloned processors. A harness
        # owns its tool list inside config (Claude Code tool names, not UTCP
        # bindings), so its config.tools is not a legacy mirror to promote.
        is_context_free = processor_type in CONTEXT_FREE_PROCESSOR_TYPES
        base_allowed_tools = template_allowed_tools or ([] if is_context_free else legacy_config_tools)
        base_perception_pipeline = list(getattr(template_processor, "perception_pipeline", None) or [])
        if not base_perception_pipeline and not is_context_free:
            base_perception_pipeline = await self._resolve_default_perception_pipeline(db)
        source_perception_config = getattr(template_processor, "perception_config", None)
        base_category = getattr(template_processor, "category", None)
        exclude_from_final_context = bool(getattr(template_processor, "exclude_from_final_context", False))

        processor_description = base_description or f"Runnable processor for {agent_name}"
        category = normalize_category_path(base_category)

        if processor_type == "llm":
            self._validate_runtime_model(raw_config)

        merged_tools = list(base_allowed_tools)
        if merged_tools and not is_context_free:
            valid_tools, invalid_tools = await split_valid_invalid_allowed_tools(
                merged_tools,
                db=db,
                user_id=user_id,
            )
            if invalid_tools:
                raise ValueError(f"사용할 수 없는 tools입니다: {', '.join(invalid_tools)}")
        else:
            valid_tools = merged_tools if is_context_free else []

        if processor_type == "llm" or (not is_context_free and ("tools" in raw_config or valid_tools)):
            raw_config["tools"] = valid_tools
        normalized_config = normalize_llm_config(raw_config) if processor_type == "llm" else raw_config

        processor_fields: dict[str, Any] = {
            "name": processor_name,
            "description": processor_description,
            "processor_type": processor_type,
            "config": normalized_config,
            "perception_pipeline": base_perception_pipeline,
            "allowed_tools": valid_tools,
            "exclude_from_final_context": exclude_from_final_context,
            "category": category,
        }
        if source_perception_config is not None:
            processor_fields["perception_config"] = strip_nonportable_connector_state(
                deepcopy(source_perception_config)
            )
        return ProcessorUnitCreate(**processor_fields)

    def _build_ai_instance_create(
        self,
        *,
        args: dict[str, Any],
        processor_id: Any,
        template_processor: Any | None,
        template_ai_instance: Any | None,
    ) -> AIInstanceCreate:
        agent_name = self._require_name(args)
        explicit_description = self._resolve_description(args)
        profile_source = template_ai_instance or template_processor
        base_description = getattr(profile_source, "description", None) if profile_source is not None else None
        base_purpose = getattr(template_ai_instance, "purpose", None) if template_ai_instance is not None else None
        base_category = getattr(profile_source, "category", None) if profile_source is not None else None
        base_profile_image_url = (
            getattr(template_ai_instance, "profile_image_url", None)
            if template_ai_instance is not None
            else None
        )
        base_tags = [str(item) for item in (getattr(template_ai_instance, "tags", None) or [])]
        processor_type = str(getattr(template_processor, "processor_type", "")).strip() or None
        description = explicit_description or base_description
        purpose = self._resolve_purpose(args) if "purpose" in args else base_purpose
        category = self._resolve_category(args) or normalize_category_path(base_category)
        graph = create_simple_graph(processor_id, processor_type=processor_type)
        return AIInstanceCreate(
            name=agent_name,
            description=description,
            purpose=purpose,
            profile_image_url=base_profile_image_url,
            category=category,
            tags=base_tags,
            cognitive_pipeline=graph,
        )

    async def _resolve_default_perception_pipeline(self, db: Any) -> list[Any]:
        ids: list[Any] = []
        for name in _DEFAULT_FILTER_NAMES:
            filter_obj = await crud_context_filter.get_filter_by_name(db, name=name)
            if filter_obj is not None:
                ids.append(filter_obj.filter_id)
        return ids

    @staticmethod
    def _require_name(args: dict[str, Any]) -> str:
        raw_name = args.get("name")
        if raw_name is None:
            raise ValueError("name은 필수입니다.")
        name = str(raw_name).strip()
        if not name:
            raise ValueError("name은 비어 있을 수 없습니다.")
        if len(name) > 255:
            raise ValueError("name 길이는 255자를 초과할 수 없습니다.")
        return name

    @staticmethod
    def _resolve_description(args: dict[str, Any]) -> str | None:
        raw_description = args.get("description")
        if raw_description is None:
            return None
        description = str(raw_description).strip()
        if not description:
            return None
        if len(description) > 4000:
            raise ValueError("description 길이는 4000자를 초과할 수 없습니다.")
        return description

    @staticmethod
    def _resolve_purpose(args: dict[str, Any]) -> str | None:
        raw_purpose = args.get("purpose")
        if raw_purpose is None:
            return None
        purpose = str(raw_purpose).strip()
        if not purpose:
            return None
        if len(purpose) > AI_PROFILE_PURPOSE_MAX_LENGTH:
            raise ValueError(f"purpose 길이는 {AI_PROFILE_PURPOSE_MAX_LENGTH}자를 초과할 수 없습니다.")
        return purpose

    @staticmethod
    def _resolve_category(args: dict[str, Any]) -> str | None:
        raw_category = args.get("category")
        if raw_category is None:
            return None
        category = str(raw_category).strip()
        if len(category) > AI_PROFILE_CATEGORY_MAX_LENGTH:
            raise ValueError(f"category 길이는 {AI_PROFILE_CATEGORY_MAX_LENGTH}자를 초과할 수 없습니다.")
        return normalize_category_path(category)

    @staticmethod
    def _validate_runtime_model(config: dict[str, Any]) -> None:
        provider_name = str(config.get("provider") or "").strip().lower()
        model_name = str(config.get("model") or "").strip()
        if not provider_name or not model_name:
            raise ValueError("LLM agent에는 provider와 model이 필요합니다.")
        manifest = load_provider_manifest(provider_name, "llm")
        if not manifest:
            raise ValueError(f"알 수 없는 provider입니다: {provider_name}")
        supported = AgentCreatorHandler._resolve_manifest_entries(manifest, "supported_models")
        selected = next(
            (item for item in supported if isinstance(item, dict) and str(item.get("id") or "").strip() == model_name),
            None,
        )
        if selected is None:
            # A user-defined endpoint provider (custom) accepts any OpenAI-compatible
            # model id; the manifest's "custom" entry is the capability contract for
            # those models. Rejecting an id merely because it is not enumerated made
            # an already-running owner configuration impossible to reproduce.
            if str(manifest.get("api_endpoint") or "").strip().lower() == "user_defined":
                selected = next(
                    (
                        item
                        for item in supported
                        if isinstance(item, dict) and str(item.get("id") or "").strip() == "custom"
                    ),
                    None,
                )
            if selected is None:
                raise ValueError(f"provider manifest에 없는 model입니다: {provider_name}/{model_name}")
        reasoning = config.get("reasoning")
        if reasoning is None:
            return
        supports = {str(value).strip().lower() for value in selected.get("supports") or []}
        if not ({"reasoning", "thinking"} & supports):
            raise ValueError(f"reasoning을 지원하지 않는 model입니다: {provider_name}/{model_name}")
        allowed = AgentCreatorHandler._project_reasoning_options(
            manifest,
            selected_model=model_name,
            provider_name=provider_name,
        )
        if not allowed:
            raise ValueError(f"reasoning manifest 설정이 없는 model입니다: {provider_name}/{model_name}")
        unknown = sorted(str(key) for key in reasoning if key not in allowed)
        if unknown:
            raise ValueError(f"reasoning에서 지원하지 않는 필드입니다: {', '.join(unknown)}")
        for key, value in reasoning.items():
            values = allowed.get(key, {}).get("values") if isinstance(allowed.get(key), dict) else None
            if values and value not in values:
                raise ValueError(f"reasoning.{key} 값은 다음 중 하나여야 합니다: {', '.join(str(item) for item in values)}")

    @staticmethod
    async def _validate_provider_availability(
        *,
        db: Any,
        user_id: UUID,
        config: dict[str, Any],
        processor_type: str,
    ) -> None:
        if processor_type != "llm":
            return
        provider_name = str(config.get("provider") or "").strip().lower()
        availability = await build_provider_availability_index(db, user_id, [provider_name])
        state = availability.get(provider_name, {"status": "setup_required"})
        selected_auth = str(config.get("auth_mode") or config.get("auth_method") or "").strip()
        ready_auth = {str(item) for item in state.get("auth") or []}
        if state.get("status") == "available" and (not selected_auth or selected_auth in ready_auth):
            return
        setup = ", ".join(str(item) for item in state.get("setup") or [])
        auth_note = f" 선택된 인증 방식: {selected_auth}." if selected_auth else ""
        setup_note = f" 필요한 설정: {setup}." if setup else ""
        raise ProviderUnavailableError(
            f"현재 실행할 수 없는 provider입니다: {provider_name}.{auth_note}{setup_note}"
        )

    async def _emit_created_events(self, *, user_id: UUID, processor: Any, ai_instance: Any) -> str | None:
        channel = get_global_channel()
        if not channel:
            return None
        try:
            emitter = StateEmitter(user_id=str(user_id), global_channel=channel)
            await emitter.emit_processor_event(
                action="created",
                processor_id=str(processor.processor_id),
                data={
                    "name": processor.name,
                    "processor_type": processor.processor_type,
                },
            )
            await emitter.emit_ai_instance_event(
                action="created",
                ai_instance_id=str(ai_instance.ai_instance_id),
                data={
                    "resource_id": str(ai_instance.ai_instance_id),
                    "name": ai_instance.name,
                    "description": ai_instance.description,
                    "purpose": getattr(ai_instance, "purpose", None),
                    "profile_image_url": getattr(ai_instance, "profile_image_url", None),
                    "category": ai_instance.category,
                },
            )
        except Exception as e:  # pragma: no cover - defensive
            logger.warning("[AgentCreator] failed to emit created events: %s", e)
            return str(e) or e.__class__.__name__
        return None

    @staticmethod
    def _to_agent_payload(
        *,
        ai_instance: Any,
        processor: Any,
    ) -> dict[str, Any]:
        payload = {
            "ai_instance_id": str(ai_instance.ai_instance_id),
            "processor_id": str(processor.processor_id),
            "name": ai_instance.name,
            "category": ai_instance.category,
            "description": ai_instance.description,
            "purpose": getattr(ai_instance, "purpose", None),
        }
        return {key: value for key, value in payload.items() if value is not None}

    @staticmethod
    def _ok(payload: dict[str, Any]) -> str:
        return json.dumps(
            {
                "success": True,
                **payload,
                "connector_profile_portability": deepcopy(_CONNECTOR_PROFILE_PORTABILITY_RECEIPT),
            },
            ensure_ascii=False,
        )

    @staticmethod
    def _error(message: str, code: str) -> str:
        return json.dumps(
            {"success": False, "error": {"code": code, "message": message}},
            ensure_ascii=False,
        )
