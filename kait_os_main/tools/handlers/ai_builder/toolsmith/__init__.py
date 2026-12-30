"""
Toolsmith - 도구 발견, 워크플로우 적용, 바인딩 모듈

에이전트가 스스로 도구를 발견하고, workflow 기반으로 적용하고,
자신에게 바인딩할 수 있도록 지원하는 핸들러입니다.

주요 모듈:
- discovery: 카테고리/도구 탐색, 환경변수 조회
- creation: 사용자 도구 삭제
- binding: 프로세서에 도구 바인딩/조회
"""

from .binding import (
    bind_tool_to_processor,
    get_processor_tools,
)
from .contracts import (
    TS_BIND_FAILED,
    TS_DB_UNAVAILABLE,
    TS_ENV_MISSING,
    TS_INTERNAL_ERROR,
    TS_TOOL_ALREADY_EXISTS,
    TS_TOOL_NOT_FOUND,
    TS_VALIDATION_FAILED,
)
from .creation import (
    delete_user_tool,
)
from .discovery import (
    check_env_available,
    get_tool_info,
    list_tool_categories,
    list_tool_tree,
    list_tools,
    list_user_env_keys,
)
from .goal_loop import (
    toolsmith_goal_loop,
)
from .workflow import (
    toolsmith_apply_tool,
    toolsmith_plan_tool,
)
from .unified import (
    tool_manager,
    toolsmith,
)

__all__ = [
    # Discovery
    "list_tool_categories",
    "list_tool_tree",
    "list_tools",
    "get_tool_info",
    "list_user_env_keys",
    "check_env_available",
    # Contracts
    "TS_VALIDATION_FAILED",
    "TS_TOOL_NOT_FOUND",
    "TS_TOOL_ALREADY_EXISTS",
    "TS_ENV_MISSING",
    "TS_BIND_FAILED",
    "TS_DB_UNAVAILABLE",
    "TS_INTERNAL_ERROR",
    # Creation
    "delete_user_tool",
    # Binding
    "bind_tool_to_processor",
    "get_processor_tools",
    # Workflow
    "toolsmith_plan_tool",
    "toolsmith_apply_tool",
    "toolsmith_goal_loop",
    # Unified Entrypoints
    "tool_manager",
    "toolsmith",
]
