"""Script node execution-context builders."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kait_os_main.core.orchestration.graph.execution.context_keys import PIPELINE_RUN_CACHE

if TYPE_CHECKING:
    from ...execution_context import ExecutionContext


def build_script_execution_context(
    ctx: "ExecutionContext",
    variables: dict[str, Any],
    *,
    node_id: str | None = None,
) -> dict[str, Any]:
    """스크립트 런타임에 주입할 컨텍스트를 구성합니다."""
    await_outputs = ctx.get_await_outputs(node_id) if node_id else {}
    return {
        "session_id": str(ctx.session_id) if ctx.session_id else None,
        "user_id": str(ctx.user_id) if ctx.user_id else None,
        "ai_instance_id": str(ctx.ai_instance_id) if ctx.ai_instance_id else None,
        "step": ctx.current_step,
        "total_steps": ctx.total_steps,
        "node_outputs": ctx.get_node_outputs(),
        PIPELINE_RUN_CACHE: ctx.cache_dict(),
        "variables": variables,
        "await_outputs": await_outputs,
    }
