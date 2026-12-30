"""
AI Builder Handlers

AI 인스턴스 구축을 위한 핸들러 모듈들:

- toolsmith/: 도구 발견, 워크플로우 적용, 바인딩
- graph_editor/: 그래프 편집 및 검증
"""

from importlib import import_module
from typing import Any

__all__ = [
    # Toolsmith - Discovery
    "list_tool_categories",
    "list_tools",
    "get_tool_info",
    "list_user_env_keys",
    "check_env_available",
    # Toolsmith - Creation
    "delete_user_tool",
    # Toolsmith - Binding
    "bind_tool_to_processor",
    "get_processor_tools",
    "tool_manager",
    "toolsmith_plan_tool",
    "toolsmith_apply_tool",
    # Graph Editor
    "GraphEditorHandler",
    "graph_add_node",
    "graph_update_node",
    "graph_remove_node",
    "graph_add_edge",
    "graph_remove_edge",
    "graph_get_current",
    "graph_set_entry_node",
    "graph_check_edge_compatibility",
    "graph_get_node_schema",
    "graph_search",
    # Corpus Manager
    "CorpusManagerHandler",
    # AI Profile Manager
    "AiProfileManagerHandler",
    # AI Instance Creator
    "AiInstanceCreatorHandler",
    # Agent Creator
    "AgentCreatorHandler",
    # Workspace Manager
    "WorkspaceManagerHandler",
]

_EXPORT_MAP: dict[str, tuple[str, str]] = {
    "list_tool_categories": (".toolsmith", "list_tool_categories"),
    "list_tools": (".toolsmith", "list_tools"),
    "get_tool_info": (".toolsmith", "get_tool_info"),
    "list_user_env_keys": (".toolsmith", "list_user_env_keys"),
    "check_env_available": (".toolsmith", "check_env_available"),
    "delete_user_tool": (".toolsmith", "delete_user_tool"),
    "bind_tool_to_processor": (".toolsmith", "bind_tool_to_processor"),
    "get_processor_tools": (".toolsmith", "get_processor_tools"),
    "tool_manager": (".toolsmith", "tool_manager"),
    "toolsmith_plan_tool": (".toolsmith", "toolsmith_plan_tool"),
    "toolsmith_apply_tool": (".toolsmith", "toolsmith_apply_tool"),
    "GraphEditorHandler": (".graph_editor", "GraphEditorHandler"),
    "graph_add_node": (".graph_editor", "graph_add_node"),
    "graph_update_node": (".graph_editor", "graph_update_node"),
    "graph_remove_node": (".graph_editor", "graph_remove_node"),
    "graph_add_edge": (".graph_editor", "graph_add_edge"),
    "graph_remove_edge": (".graph_editor", "graph_remove_edge"),
    "graph_get_current": (".graph_editor", "graph_get_current"),
    "graph_set_entry_node": (".graph_editor", "graph_set_entry_node"),
    "graph_check_edge_compatibility": (".graph_editor", "graph_check_edge_compatibility"),
    "graph_get_node_schema": (".graph_editor", "graph_get_node_schema"),
    "graph_search": (".graph_editor", "graph_search"),
    "CorpusManagerHandler": (".corpus_manager", "CorpusManagerHandler"),
    "AiProfileManagerHandler": (".ai_profile_manager", "AiProfileManagerHandler"),
    "AiInstanceCreatorHandler": (".ai_instance_creator", "AiInstanceCreatorHandler"),
    "AgentCreatorHandler": (".agent_creator", "AgentCreatorHandler"),
    "WorkspaceManagerHandler": (".workspace_manager", "WorkspaceManagerHandler"),
}


def __getattr__(name: str) -> Any:
    target = _EXPORT_MAP.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    module_name, attribute_name = target
    module = import_module(module_name, __name__)
    value = getattr(module, attribute_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
