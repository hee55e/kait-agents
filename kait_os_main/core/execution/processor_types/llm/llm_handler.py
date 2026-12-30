"""
LLM Handler - LLM 인스턴스 초기화 및 설정 관리

Native Tools vs UTCP Tools:
==========================

1. Native Tools (Provider 내장 기능)
   - 예: Google Search, Code Execution, Web Fetch 등
   - 활성화: config flags (use_google_search: true, use_code_execution: true)
   - 처리: 각 Provider가 _build_tools() 메서드에서 자체 처리
   - UI: ProcessorEditor의 "Provider Native Tools" 섹션 (체크박스)

2. UTCP Tools (KAIT 범용 도구)
   - 예: bash, file_read, web_search (UTCP 버전) 등
   - 활성화: allowed_tools 배열
   - 처리: LLMHandler가 로드하여 LLM에 바인딩
   - UI: ProcessorEditor의 "허용 도구 (UTCP)" 섹션 (도구 선택기)

IMPORTANT: allowed_tools에는 UTCP 도구만 넣어야 합니다!
Native tools는 config flags로 활성화하세요.
"""

import logging
from typing import Any

from kait_os_main.core.runtime.service_ports import get_llm_for_processor
from kait_os_main.tools.allowed_tools import (
    is_tool_name_allowed,
    resolve_processor_hard_bound_tool_names,
)
from kait_os_main.tools.tool_aliases import normalize_tool_name_list

logger = logging.getLogger(__name__)


def get_tools_by_names(names: list[str]) -> list[callable]:
    """Lazy seam preserved for contract tests and import-cycle safety."""
    from kait_os_main.tools.tool_registry import get_tools_by_names as _get_tools_by_names

    return _get_tools_by_names(names)


def get_manuals_by_tool_names(names: list[str]) -> dict[str, dict[str, Any]]:
    """Resolve the actual request/runtime/package manual selected for each tool."""
    from kait_os_main.tools.tool_registry import _resolve_utcp_manual_with_candidate

    manuals: dict[str, dict[str, Any]] = {}
    for name in names:
        resolved_name, manual = _resolve_utcp_manual_with_candidate(name)
        if isinstance(manual, dict):
            manuals[str(resolved_name or name)] = manual
    return manuals


def provider_tool_definition_name(tool: Any) -> str:
    """Return the provider-visible function name from a dynamic tool declaration."""
    if isinstance(tool, dict):
        value = tool.get("name")
        if isinstance(value, str) and value.strip():
            return value.strip()
        function_payload = tool.get("function")
        if isinstance(function_payload, dict):
            value = function_payload.get("name")
            if isinstance(value, str) and value.strip():
                return value.strip()
    raise ValueError("[LLMHandler] dynamic tool definition requires a non-empty name")


def filter_provider_visible_dynamic_tools(
    extra_tools: list[dict[str, Any]] | None,
    allowed_names: list[str] | None,
) -> list[dict[str, Any]]:
    """Admit only hard-bound dynamic definitions and canonicalize provider order."""
    normalized_allowed = normalize_tool_name_list(allowed_names or [])
    allow_all = "*" in normalized_allowed
    admitted: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()
    for tool in extra_tools or []:
        name = provider_tool_definition_name(tool)
        if not allow_all and not is_tool_name_allowed(name, normalized_allowed):
            continue
        if name in seen:
            raise ValueError(f"duplicate provider-visible dynamic tool definition: {name}")
        seen.add(name)
        admitted.append((name, tool))
    admitted.sort(key=lambda item: item[0])
    return [tool for _, tool in admitted]


class LLMHandler:
    """LLM 초기화 및 설정을 담당하는 핸들러"""

    @staticmethod
    def _resolve_bindable_tool_name(tool: Any) -> str | None:
        if hasattr(tool, "name"):
            value = getattr(tool, "name", None)
            if isinstance(value, str) and value.strip():
                return value.strip()

        if isinstance(tool, dict):
            value = tool.get("name")
            if isinstance(value, str) and value.strip():
                return value.strip()
            function_payload = tool.get("function")
            if isinstance(function_payload, dict):
                function_name = function_payload.get("name")
                if isinstance(function_name, str) and function_name.strip():
                    return function_name.strip()

        return None

    @classmethod
    def _require_bindable_tool_name(cls, tool: Any, *, source: str) -> str:
        tool_name = cls._resolve_bindable_tool_name(tool)
        if tool_name:
            return tool_name
        raise ValueError(f"[LLMHandler] {source} tool definition requires a non-empty name")

    @staticmethod
    async def prepare_llm_instance(processor, db: Any = None) -> tuple[Any, str, bool, dict]:
        """
        LLM 인스턴스를 준비하고 설정을 반환

        Returns:
            tuple: (llm, model_name, streaming_enabled, processor_config)
        """
        processor_config = getattr(processor, "config", None) or {}

        # LLM 인스턴스 가져오기
        llm = get_llm_for_processor(processor, db=db)

        # 모델 이름 추출
        model_name = processor_config.get("model", "gpt-4")
        logger.info(f"[LLMHandler] Using model: {model_name}")

        # 스트리밍 설정 - 일관성을 위해 streaming_enabled 사용
        streaming_enabled = processor_config.get("streaming_enabled", True)
        if not streaming_enabled:
            logger.info(f"[LLMHandler] Streaming disabled for {processor.name}")

        return llm, model_name, streaming_enabled, processor_config

    @staticmethod
    def _read_explicit_user_id(value: Any) -> Any | None:
        if value is None:
            return None
        if isinstance(value, dict):
            return value.get("user_id") or value.get("runtime_user_id") or value.get("account_id")
        try:
            return getattr(value, "user_id", None) or getattr(value, "runtime_user_id", None)
        except Exception:
            return None

    @staticmethod
    def _resolve_binding_user_id(processor: Any, binding_context: dict[str, Any] | None) -> Any | None:
        """Resolve user-tool owner for binding fallback from explicit fields only.

        Do not use generic ORM identity extraction here: ProcessorUnit identity is
        processor_id, not owner user_id, and that exact mix-up previously broke
        MCP/UTCP binding in graph-worker proxy paths.
        """
        if isinstance(binding_context, dict):
            for key in ("user_id", "runtime_user_id"):
                value = binding_context.get(key)
                if value:
                    return value

            value = LLMHandler._read_explicit_user_id(binding_context.get("user"))
            if value:
                return value

            pipeline_state = binding_context.get("pipeline_state")
            if isinstance(pipeline_state, dict):
                for key in ("user_id", "runtime_user_id"):
                    value = pipeline_state.get(key)
                    if value:
                        return value

        for attr_name in ("runtime_user_id", "user_id"):
            try:
                value = getattr(processor, attr_name, None)
            except Exception:
                value = None
            if value:
                return value

        metadata = getattr(processor, "metadata", None)
        if isinstance(metadata, dict):
            for key in ("runtime_user_id", "user_id"):
                value = metadata.get(key)
                if value:
                    return value

        config = getattr(processor, "config", None)
        if isinstance(config, dict):
            for key in ("runtime_user_id", "user_id"):
                value = config.get(key)
                if value:
                    return value

        return None

    @staticmethod
    def _resolve_binding_ai_instance_id(binding_context: dict[str, Any] | None) -> Any | None:
        if not isinstance(binding_context, dict):
            return None
        value = binding_context.get("ai_instance_id")
        if value:
            return value
        pipeline_state = binding_context.get("pipeline_state")
        if isinstance(pipeline_state, dict):
            return pipeline_state.get("ai_instance_id")
        return None

    @staticmethod
    async def _retry_user_tool_resolution_for_missing(
        *,
        processor: Any,
        binding_context: dict[str, Any] | None,
        allowed_tool_names: list[str],
        missing_names: list[str],
    ) -> list[callable] | None:
        if not missing_names or not isinstance(binding_context, dict):
            return None

        db = binding_context.get("db")
        user_id = LLMHandler._resolve_binding_user_id(processor, binding_context)
        if not user_id:
            return None

        unit_of_work = binding_context.get("unit_of_work") or binding_context.get("uow")
        if db is None and unit_of_work is None:
            return None

        try:
            from kait_os_main.tools.tool_registry import seed_request_user_utcp_manuals_for_names

            if db is not None:
                seeded_count = await seed_request_user_utcp_manuals_for_names(
                    db,
                    user_id,
                    missing_names,
                )
            else:
                async with unit_of_work.open("llm.user_tool_binding") as binding_db:
                    seeded_count = await seed_request_user_utcp_manuals_for_names(
                        binding_db,
                        user_id,
                        missing_names,
                    )
            if seeded_count <= 0:
                logger.info(
                    "[LLMHandler] No user UTCP manuals were lazy-seeded for missing allowed_tools: user_id=%s missing=%s",
                    user_id,
                    missing_names,
                )
                return None

            logger.info(
                "[LLMHandler] Lazy-seeded %s user UTCP manual(s) for binding: user_id=%s missing_before=%s",
                seeded_count,
                user_id,
                missing_names,
            )
        except Exception as exc:
            logger.warning(
                "[LLMHandler] Failed to lazy-seed user UTCP manuals for binding: user_id=%s missing=%s error=%s",
                user_id,
                missing_names,
                exc,
            )
            return None

        return get_tools_by_names(allowed_tool_names)

    @staticmethod
    async def bind_tools_to_llm(
        llm,
        processor,
        extra_tools: list[dict] | None = None,
        binding_context: dict[str, Any] | None = None,
    ) -> tuple[Any, list, set]:
        """
        LLM에 UTCP 도구 및 동적 도구(Binders)를 바인딩

        IMPORTANT: 이 메서드는 UTCP 도구만 처리합니다!
        Native tools (Google Search, Code Execution 등)는:
        - config flags (use_google_search, use_code_execution)로 활성화
        - 각 Provider가 _build_tools() 메서드에서 자체 처리

        Args:
            llm: LLM 인스턴스
            processor: 프로세서 객체
            extra_tools: 바인더 등에서 생성된 동적 도구 정의 리스트 (JSON Schema)
            binding_context: DB/user/AI runtime scope used only for fail-closed manual re-seeding

        Returns:
            tuple: (llm_with_tools, utcp_tools, all_tool_names)
        """
        # Provider exposure is permission-sensitive: only ProcessorUnit.allowed_tools
        # is authoritative. Legacy config mirrors and dynamic/binder/formula declarations
        # cannot preserve or create provider-visible authority.
        allowed_tool_names = resolve_processor_hard_bound_tool_names(processor)
        provider_dynamic_tools = filter_provider_visible_dynamic_tools(
            extra_tools,
            allowed_tool_names,
        )
        provider_dynamic_names = {
            provider_tool_definition_name(tool) for tool in provider_dynamic_tools
        }
        static_requested_names = [
            name for name in allowed_tool_names if name not in provider_dynamic_names
        ]

        utcp_tools = []
        if static_requested_names:
            utcp_tools = get_tools_by_names(static_requested_names)
            # Request-scoped Formula manuals can also be resolved by the static loader.
            # The admitted dynamic declaration owns that provider name exactly once.
            utcp_tools = [
                tool
                for tool in utcp_tools
                if LLMHandler._require_bindable_tool_name(tool, source="UTCP")
                not in provider_dynamic_names
            ]
            loaded_names = [LLMHandler._require_bindable_tool_name(tool, source="UTCP") for tool in utcp_tools]
            missing_names = [name for name in static_requested_names if name not in loaded_names]
            if missing_names:
                retry_tools = await LLMHandler._retry_user_tool_resolution_for_missing(
                    processor=processor,
                    binding_context=binding_context,
                    allowed_tool_names=static_requested_names,
                    missing_names=missing_names,
                )
                if retry_tools is not None:
                    utcp_tools = [
                        tool
                        for tool in retry_tools
                        if LLMHandler._require_bindable_tool_name(tool, source="UTCP")
                        not in provider_dynamic_names
                    ]
                    loaded_names = [LLMHandler._require_bindable_tool_name(tool, source="UTCP") for tool in utcp_tools]
                    missing_names = [name for name in static_requested_names if name not in loaded_names]
            logger.info(f"[LLMHandler] Loaded {len(utcp_tools)} UTCP tools: {loaded_names}")
            if missing_names:
                logger.warning(f"[LLMHandler] Some allowed_tools were not resolved: {missing_names}")

        # 이름 집합 생성
        all_tool_names = {LLMHandler._require_bindable_tool_name(tool, source="UTCP") for tool in utcp_tools}

        cfg = getattr(processor, "config", None) or {}
        from .tool_fold import build_tool_fold_plan, parse_tool_exposure_policy

        exposure_policy = parse_tool_exposure_policy(cfg)
        tools_to_bind_static = list(utcp_tools)
        if exposure_policy is not None:
            manuals = get_manuals_by_tool_names(
                [LLMHandler._require_bindable_tool_name(tool, source="UTCP") for tool in utcp_tools]
            )
            plan = build_tool_fold_plan(tools=utcp_tools, manuals=manuals, policy=exposure_policy)
            tools_to_bind_static = [*plan.expanded_tools, *plan.folded_tools]
            setattr(processor, "tool_fold_plan", plan)
            logger.info(
                "[LLMHandler] Tool Fold plan bound: expanded=%s folded=%s policy_revision=%s",
                len(plan.expanded_tools),
                len(plan.folded_tools),
                plan.policy_revision,
            )
        else:
            setattr(processor, "tool_fold_plan", None)

        # Hard-bound dynamic definitions remain request-scoped and expanded.
        if provider_dynamic_tools:
            all_tool_names.update(provider_dynamic_names)
            logger.info(
                "[LLMHandler] Added %s hard-bound dynamic tools from Binders/Formulas: %s",
                len(provider_dynamic_tools),
                sorted(provider_dynamic_names),
            )

        # 바인딩할 전체 도구 리스트 구성
        tools_to_bind = [*tools_to_bind_static, *provider_dynamic_tools]

        # 도구를 LLM에 바인딩
        # 기본은 fail-open(운영 안정성), strict_tool_binding=true일 때만 fail-closed.
        if tools_to_bind:
            strict_tool_binding = exposure_policy is not None or bool(cfg.get("strict_tool_binding", False))

            if not hasattr(llm, "bind_tools"):
                msg = (
                    f"[LLMHandler] LLM of type {type(llm).__name__} does not support bind_tools, "
                    f"requested={len(tools_to_bind)}"
                )
                if strict_tool_binding:
                    raise TypeError(msg)
                logger.warning(msg)
                return llm, utcp_tools, all_tool_names

            try:
                bound_llm = llm.bind_tools(tools_to_bind)
                if bound_llm is not None:
                    llm = bound_llm
                logger.info(f"[LLMHandler] Bound {len(tools_to_bind)} tools (UTCP + Dynamic) to LLM")
            except Exception as e:
                if strict_tool_binding:
                    logger.exception("[LLMHandler] Failed to bind tools (strict mode)")
                    raise RuntimeError(
                        f"[LLMHandler] Tool binding failed for model/provider LLM type={type(llm).__name__} "
                        f"with tools={list(all_tool_names)}: {e}"
                    ) from e
                logger.warning(f"[LLMHandler] Failed to bind tools (continuing unbound): {e}")

        return llm, utcp_tools, all_tool_names
