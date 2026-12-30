from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from kait_os_main.services.governance.contracts import ParsedDecisionResult
from kait_os_main.services.governance.decision_parser import parse_supervisor_decision

SupervisorEvaluator = Callable[[dict[str, Any]], Awaitable[Any]]


async def run_supervisor_decision(
    *,
    context: dict[str, Any],
    evaluator: SupervisorEvaluator,
    decision_config: dict[str, Any] | None = None,
) -> ParsedDecisionResult:
    """Run supervisor decision through an injected evaluator seam.

    The seam deliberately does not import ConversationService and does not
    persist supervisor chat history. A future adapter may call a model/provider,
    but the output must still pass through parse_supervisor_decision.
    """

    raw_output = await evaluator(context)
    return parse_supervisor_decision(raw_output, config=decision_config)
