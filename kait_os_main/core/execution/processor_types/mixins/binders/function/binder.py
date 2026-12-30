"""
Function Binder Implementation

Responsibility:
- Fetch allowed tools from Processor Config.
- Retrieve UTCP Schemas from ToolRegistry.
- Bind them for LLM usage.
"""

from typing import Any, Dict, List, Optional

from ..base import BaseBinder


class FunctionBinder(BaseBinder):
    @property
    def name(self) -> str:
        return "function_binder"

    async def get_tools(self, context: Any) -> List[Dict[str, Any]]:
        """
        Binds 'allowed_tools' from Processor to LLM.
        
        Expected Context:
        - context.processor (object with .allowed_tools)
        """
        processor = getattr(context, "processor", None)
        if not processor:
            return []

        allowed_tools = getattr(processor, "allowed_tools", []) or []
        tools = []
        
        # Avoid circular imports by importing inside method if needed
        from kait_os_main.tools.tool_registry import get_tool_definition_for_llm
        
        for tool_name in allowed_tools:
            try:
                # Get schema from Registry
                # (Assuming standard registry function exists)
                tool_def = get_tool_definition_for_llm(tool_name)
                if tool_def:
                    tools.append(tool_def)
            except Exception:
                # Log warning in production
                continue
                
        return tools

    async def resolve_tool(self, tool_name: str, context: Any) -> Optional[Any]:
        # Function tools are usually handled by ToolExecutor separately.
        # This binder just provides the definition.
        return None
