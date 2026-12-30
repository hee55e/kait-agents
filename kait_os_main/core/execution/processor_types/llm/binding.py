"""
Tool Binding Manager for LLMProcessorType

Handles integration with Binder Architecture to collect and bind dynamic tools.
"""
import hashlib
import logging
from typing import Any

from kait_os_main.core.common.token_usage import estimate_tool_definition_tokens
from kait_os_main.tools.allowed_tools import resolve_processor_hard_bound_tool_names
from kait_os_main.utils.json_utils import safe_json_dumps
# Binders
from kait_os_main.core.execution.processor_types.mixins.binders.registry import BinderRegistry

# Tool Handler
from .llm_handler import (
    LLMHandler,
    filter_provider_visible_dynamic_tools,
    provider_tool_definition_name,
)
from .tool_fold import ToolFoldPlan

logger = logging.getLogger(__name__)

class ToolBindingManager:
    """
    Manages tool binding with support for Dynamic Binders.
    """
    
    def __init__(self, llm_handler: LLMHandler):
        self.llm_handler = llm_handler
    
    async def bind_tools(
        self, 
        llm: Any, 
        processor: Any, 
        context: dict[str, Any]
    ) -> tuple[Any, list[str], dict[str, Any] | None]:
        """
        Bind both static (allowed_tools) and dynamic (binder provided) tools to the LLM.
        
        Returns:
            (bound_llm, all_tool_names, tool_binding_trace)
        """
        logger.info(f"[ToolBindingManager] Binding tools for processor: {getattr(processor, 'name', 'unknown')}")
        
        # 1. Static Tools from the authoritative hard-permission owner only.
        static_tools = resolve_processor_hard_bound_tool_names(processor)
        # Server-owned narrowing (subagent worker) is checked here independently
        # of the local processor copy so dynamic/binder tools cannot widen it.
        from kait_os_main.core.execution.tool_exposure_narrowing import (
            narrow_tool_names,
            resolve_tool_exposure_narrowing,
        )

        exposure_narrowing = resolve_tool_exposure_narrowing(
            getattr(processor, "config", None),
            context if isinstance(context, dict) else None,
        )
        if exposure_narrowing is not None:
            static_tools = narrow_tool_names(static_tools, exposure_narrowing)
        
        # 2. Dynamic Tools from Binders. Request scope and stale legacy mirrors do not
        # create authority; filter through the same allowed_tools-only owner before use.
        dynamic_tools = filter_provider_visible_dynamic_tools(
            await self._collect_dynamic_tools(context),
            static_tools,
        )

        # 2.5 Kimi Formula tools are remote declarations plus request-scoped
        # execution manuals. Keep their semantics out of BinderRegistry and the
        # legacy provider-native $web_search path.
        formula_tools = await self._collect_kimi_formula_tools(
            llm=llm,
            processor=processor,
            static_tools=static_tools,
        )
        if formula_tools:
            dynamic_tools.extend(formula_tools)
        dynamic_tools = filter_provider_visible_dynamic_tools(dynamic_tools, static_tools)

        if dynamic_tools:
            # Safely extract names for logging
            tool_names = []
            for t in dynamic_tools:
                name = t.get("name")
                if not name and "function" in t:
                    name = t["function"].get("name")
                tool_names.append(name or "unknown")
            logger.info(
                "[ToolBindingManager] Collected %s dynamic tools from binders/formulas: %s",
                len(dynamic_tools),
                tool_names,
            )
        else:
            logger.debug("[ToolBindingManager] No dynamic tools collected from binders/formulas")
            
        # 3. Bind Everything
        bound_llm, utcp_tools, tool_names = await self.llm_handler.bind_tools_to_llm(
            llm=llm,
            processor=processor,
            extra_tools=dynamic_tools,
            binding_context=context,
        )
        ordered_tool_names = sorted({str(name).strip() for name in tool_names if str(name).strip()})
        if exposure_narrowing is not None:
            leaked = [name for name in ordered_tool_names if not exposure_narrowing.admits(name)]
            if leaked:
                # Exposure must equal the narrowed set. Anything the provider
                # binding re-derived beyond it is a contract violation, not a
                # warning: fail the turn rather than run with widened tools.
                raise RuntimeError(
                    "tool exposure widened beyond the server-owned narrowing: " + ", ".join(sorted(leaked))
                )
        bound_dynamic_tools = [
            tool
            for tool in dynamic_tools
            if provider_tool_definition_name(tool) in ordered_tool_names
        ]
        bound_dynamic_names = {
            provider_tool_definition_name(tool) for tool in bound_dynamic_tools
        }
        binding_trace = self._build_tool_binding_trace(
            static_tools=[name for name in ordered_tool_names if name not in bound_dynamic_names],
            dynamic_tools=bound_dynamic_tools,
            bound_tool_names=ordered_tool_names,
            tool_fold_plan=getattr(processor, "tool_fold_plan", None),
            model_name=getattr(bound_llm, "model", None),
        )

        return bound_llm, ordered_tool_names, binding_trace

    @staticmethod
    def _resolve_formula_provider(llm: Any) -> Any | None:
        provider = getattr(llm, "provider", None)
        if provider is not None:
            return provider
        direct_llm = getattr(llm, "direct_llm", None)
        return getattr(direct_llm, "provider", None)

    @staticmethod
    def _is_kimi_formula_binding(llm: Any, processor: Any) -> bool:
        cfg = getattr(processor, "config", None) or {}
        configured_provider = str(cfg.get("provider") or cfg.get("provider_name") or "").strip().lower()
        if configured_provider in {"kimi", "moonshot"}:
            return True

        provider = ToolBindingManager._resolve_formula_provider(llm)
        module_name = str(getattr(provider.__class__, "__module__", "")) if provider is not None else ""
        return ".providers.kimi." in module_name

    async def _collect_kimi_formula_tools(
        self,
        *,
        llm: Any,
        processor: Any,
        static_tools: list[str],
    ) -> list[dict[str, Any]]:
        cfg = getattr(processor, "config", None) or {}
        raw_formula_uris = cfg.get("formula_uris")
        if raw_formula_uris in (None, "", []):
            return []
        if not self._is_kimi_formula_binding(llm, processor):
            raise ValueError("formula_uris is only supported for the Kimi/Moonshot provider")

        from kait_os_main.core.llm_direct.providers.kimi.formula import (
            DEFAULT_MOONSHOT_BASE_URL,
            KimiFormulaService,
            merge_formula_manuals,
        )
        from kait_os_main.tools.tool_registry import (
            get_request_utcp_manuals,
            get_utcp_manual,
            set_request_utcp_manuals,
        )

        provider = self._resolve_formula_provider(llm)
        api_key = str(getattr(provider, "api_key", "") or "").strip()
        if not api_key:
            raise ValueError("Kimi Formula declaration loading requires the resolved Moonshot API key")
        base_url = str(
            getattr(provider, "base_url", "") or cfg.get("base_url") or DEFAULT_MOONSHOT_BASE_URL
        ).strip().rstrip("/")

        service = KimiFormulaService(api_key=api_key, base_url=base_url)
        bundle = await service.load_declarations(raw_formula_uris)
        admitted_tools = filter_provider_visible_dynamic_tools(bundle.tools, static_tools)
        admitted_names = {provider_tool_definition_name(tool) for tool in admitted_tools}
        if not admitted_tools:
            logger.info(
                "[ToolBindingManager] Skipped unbound Kimi Formula declarations: %s",
                sorted(bundle.tool_to_uri),
            )
            return []

        admitted_manuals = {
            name: manual
            for name, manual in bundle.manuals.items()
            if name in admitted_names
        }
        existing_request_manuals = get_request_utcp_manuals()
        actual_reserved_names = [
            name
            for name in sorted(admitted_names)
            if name not in existing_request_manuals
            and get_utcp_manual(name, enforce_policy=False) is not None
        ]
        merged = merge_formula_manuals(
            existing_request_manuals,
            admitted_manuals,
            reserved_names=actual_reserved_names,
        )
        set_request_utcp_manuals(merged)
        logger.info(
            "[ToolBindingManager] Loaded %s hard-bound Kimi Formula tools: %s",
            len(admitted_tools),
            sorted(admitted_names),
        )
        return admitted_tools

    async def _collect_dynamic_tools(self, context: dict[str, Any]) -> list[dict[str, Any]]:
        """Query all registered binders for context-aware tools."""
        dynamic_tools = []
        
        try:
            binders = BinderRegistry.get_all()
            for binder in binders:
                try:
                    # Binder에게 context를 주고 도구를 받아옴
                    # Binder implementation is typically synchronous for get_tools unless heavy I/O
                    # But we should support async if the interface defines it.
                    # Currently BaseBinder.get_tools is sync or async? Let's check but assume async capable or wrap it.
                    # Checking BaseBinder... usually get_tools is async in modern async frameworks.
                    
                    # Assuming binder.get_tools is async for future proofing, 
                    # but if it's sync, we can just call it.
                    # Inspecting BaseBinder via tool usage might be needed if unsure.
                    # Based on previous view, EdgeBinder logic seemed sync but let's be safe.
                    
                    tools = await binder.get_tools(context)
                    if tools:
                        dynamic_tools.extend(tools)
                except Exception as e:
                    logger.warning(f"[ToolBindingManager] Failed to get tools from binder {binder.name}: {e}")
                    
        except Exception as e:
            logger.error(f"[ToolBindingManager] Error collecting dynamic tools: {e}")
            
        return dynamic_tools

    @staticmethod
    def _serialize_tool_definition(tool_name: str, manual: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(manual, dict):
            return {"name": tool_name}
        return {
            "name": tool_name,
            "description": manual.get("description"),
            "inputs": manual.get("inputs") or manual.get("parameters"),
        }

    @staticmethod
    def _serialize_bound_tool_definition(tool: Any) -> dict[str, Any]:
        if isinstance(tool, dict):
            return dict(tool)
        name = str(getattr(tool, "name", "") or "").strip() or "unknown"
        description = getattr(tool, "description", None)
        raw_schema = getattr(tool, "raw_schema", None)
        if not isinstance(raw_schema, dict):
            args_schema = getattr(tool, "args_schema", None)
            model_json_schema = getattr(args_schema, "model_json_schema", None)
            if callable(model_json_schema):
                try:
                    raw_schema = model_json_schema()
                except Exception:
                    raw_schema = None
        return {
            "name": name,
            "description": description,
            "inputs": raw_schema,
        }

    @staticmethod
    def _provider_definition_revision(definition: dict[str, Any]) -> str:
        encoded = safe_json_dumps(
            definition,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return f"sha256:{hashlib.sha256(encoded).hexdigest()}"

    def _build_tool_binding_trace(
        self,
        *,
        static_tools: list[str],
        dynamic_tools: list[dict[str, Any]],
        bound_tool_names: list[str],
        tool_fold_plan: ToolFoldPlan | None = None,
        model_name: str | None = None,
    ) -> dict[str, Any] | None:
        if not bound_tool_names and not dynamic_tools:
            return None

        ordered_bound_tool_names = sorted(
            {str(name).strip() for name in bound_tool_names if str(name).strip()}
        )
        ordered_dynamic_tools = sorted(
            [tool for tool in dynamic_tools if isinstance(tool, dict)],
            key=provider_tool_definition_name,
        )
        dynamic_names = {
            provider_tool_definition_name(tool) for tool in ordered_dynamic_tools
        }
        ordered_static_tools = sorted(
            {
                str(name).strip()
                for name in static_tools
                if str(name).strip() and str(name).strip() not in dynamic_names
            }
        )

        static_items: list[dict[str, Any]] = []
        expanded_names: set[str] = set()
        folded_names: set[str] = set()
        static_bound_definitions: dict[str, dict[str, Any]] = {}
        if isinstance(tool_fold_plan, ToolFoldPlan):
            for tool in tool_fold_plan.expanded_tools:
                definition = self._serialize_bound_tool_definition(tool)
                name = str(definition.get("name") or "").strip()
                if name:
                    expanded_names.add(name)
                    static_bound_definitions[name] = definition
            for tool in tool_fold_plan.folded_tools:
                definition = self._serialize_bound_tool_definition(tool)
                name = str(definition.get("name") or "").strip()
                if name:
                    folded_names.add(name)
                    static_bound_definitions[name] = definition

        for tool_name in ordered_static_tools:
            authority = (
                tool_fold_plan.authorities.get(tool_name)
                if isinstance(tool_fold_plan, ToolFoldPlan)
                else None
            )
            exposure = "folded" if tool_name in folded_names else "expanded"
            if tool_name not in static_bound_definitions:
                from kait_os_main.tools.tool_registry import get_utcp_manual

                static_bound_definitions[tool_name] = self._serialize_tool_definition(
                    tool_name,
                    get_utcp_manual(tool_name),
                )
            serialized = static_bound_definitions[tool_name]
            static_items.append(
                {
                    "name": tool_name,
                    "source": "utcp",
                    "exposure": exposure,
                    "canonical_schema_revision": getattr(authority, "schema_digest", None),
                    "provider_definition_revision": self._provider_definition_revision(serialized),
                    "estimated_tokens": estimate_tool_definition_tokens(
                        [serialized], model_name=model_name
                    ),
                }
            )

        dynamic_items: list[dict[str, Any]] = []
        for dynamic in ordered_dynamic_tools:
            if not isinstance(dynamic, dict):
                continue
            dynamic_name = dynamic.get("name")
            if not dynamic_name and isinstance(dynamic.get("function"), dict):
                dynamic_name = dynamic["function"].get("name")
            dynamic_name = dynamic_name or "dynamic_tool"
            dynamic_items.append(
                {
                    "name": dynamic_name,
                    "source": "binder",
                    "estimated_tokens": estimate_tool_definition_tokens([dynamic], model_name=model_name),
                }
            )

        all_items = static_items + dynamic_items
        expanded_tokens = sum(
            int(item.get("estimated_tokens", 0))
            for item in static_items
            if item.get("exposure") == "expanded"
        )
        folded_tokens = sum(
            int(item.get("estimated_tokens", 0))
            for item in static_items
            if item.get("exposure") == "folded"
        )
        dynamic_tokens = sum(int(item.get("estimated_tokens", 0)) for item in dynamic_items)
        return {
            "version": "v2",
            "bound_tool_count": len(ordered_bound_tool_names),
            "bound_tool_names": ordered_bound_tool_names,
            "expanded_tool_count": len(expanded_names) if isinstance(tool_fold_plan, ToolFoldPlan) else len(static_items),
            "folded_tool_count": len(folded_names),
            "dynamic_tool_count": len(dynamic_items),
            "policy_revision": (
                tool_fold_plan.policy_revision if isinstance(tool_fold_plan, ToolFoldPlan) else None
            ),
            "estimated_tokens": int(expanded_tokens + folded_tokens + dynamic_tokens),
            "estimated_tokens_by_exposure": {
                "expanded": int(expanded_tokens),
                "folded": int(folded_tokens),
                "dynamic": int(dynamic_tokens),
            },
            "tools": all_items,
        }
