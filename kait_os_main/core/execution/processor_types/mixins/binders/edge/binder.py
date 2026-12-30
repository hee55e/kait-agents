"""
EdgeBinder - Graph Navigation Binder

Dynamically generates navigation tools based on connected SelectiveEdges.
This allows the AI to "see" available paths as tools (e.g., goto_search, goto_end)
and select the next node by calling them.
"""

import logging
from typing import Any, List, Dict

from ..base import BaseBinder

logger = logging.getLogger(__name__)

class EdgeBinder(BaseBinder):
    """
    Binds dynamic tools for graph navigation based on SelectiveEdges.
    """
    
    @property
    def name(self) -> str:
        return "edge_binder"

    async def get_tools(self, context: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Generate tools from 'selective_edge_info' in context.
        """
        tools = []
        
        # Log keys for debugging
        logger.debug(f"[EdgeBinder] get_tools called. Context keys: {list(context.keys())}")
        
        # 1. Try direct key (from ToolExecutionContext during execution)
        edge_infos = context.get("selective_edge_info")
        sel_options = context.get("selective_options")
        
        # 2. Try pipeline_state (from ProcessorRouter during binding)
        pipeline_state = context.get("pipeline_state", {})
        if not edge_infos:
            edge_infos = pipeline_state.get("_edge_info", [])
            logger.debug(f"[EdgeBinder] Found {len(edge_infos)} edge_infos in pipeline_state")
            
        if not sel_options:
            sel_options = pipeline_state.get("_selective_options", [])
            logger.debug(f"[EdgeBinder] Found {len(sel_options)} sel_options in pipeline_state")
            
        if not edge_infos:
            logger.debug("[EdgeBinder] No edge_info found in context or pipeline_state. Skipping tool generation.")
            return []

        # Create a lookup map for rich metadata {option_name: metadata}
        option_meta_map = {}
        if sel_options:
            for opt in sel_options:
                key = opt.get("option", "")
                if key:
                    option_meta_map[key] = opt
            
        for edge_info in edge_infos:
            # Only generate tools if mode is 'tool' (or auto/default)
            selection_mode = edge_info.get("mode", "tool")
            logger.debug(f"[EdgeBinder] Processing edge from {edge_info.get('source')} with mode {selection_mode}")
            
            if selection_mode != "tool":
                continue
                
            options = edge_info.get("options", [])
            for option in options:
                option_name = option.get("name")
                if not option_name:
                    continue
                    
                # Normalize tool name: goto_{option_name}
                tool_name = f"goto_{option_name}"
                
                # Enrich description (Strongly directive for LLM)
                description = f"[NAVIGATION] Move to the next step: '{option_name}'."
                meta = option_meta_map.get(option_name)
                
                if meta:
                    target_name = meta.get("processor_name") or meta.get("node_id") or "Target Node"
                    target_desc = meta.get("description")
                    if target_desc:
                        description = (
                            f"[NAVIGATION] Route to '{option_name}' ({target_name}). "
                            f"Description: {target_desc}. "
                            f"Use this tool when your response or user intent matches this path."
                        )
                    else:
                        description = f"[NAVIGATION] Route to '{option_name}' ({target_name})."
                
                # Dynamic Tool Definition (Canonical UTCP format)
                tool_def = {
                    "name": tool_name,
                    "description": description,
                    "inputs": {
                        "type": "object",
                        "properties": {
                            "reason": {
                                "type": "string",
                                "description": "Mandatory: Explanation for selecting this path."
                            }
                        },
                        "required": ["reason"]
                    },
                    "__binder__": {
                        "type": "edge_navigation",
                        "target_option": option_name,
                        "edge_source": edge_info.get("source")
                    }
                }
                tools.append(tool_def)
                
        if tools:
            logger.info(f"[EdgeBinder] Generated {len(tools)} navigation tools: {[t['name'] for t in tools]}")
            
        return tools