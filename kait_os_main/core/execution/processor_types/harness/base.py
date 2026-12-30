"""Base contract for processors that delegate the agent loop to an external harness.

A harness processor does not run KAIT's own LLM recursion loop. It adapts an
external harness (Claude Agent SDK, Codex app server, ...) to the
``ProcessorType`` interface: prompt in, normalized KAIT events out. Context
filters, UTCP tool binding and compaction stay with the harness for that node.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import Any

from kait_os_main.core.common.events import InternalEventType

from ..base import ProcessorType


async def consume_terminal_stream(stream: AsyncGenerator[Any, None]) -> dict[str, Any]:
    """Resolve the terminal ``_internal_result`` envelope of a harness stream.

    Mirrors ``LLMTurnOwner.consume_terminal_stream``: the non-streaming
    ``execute`` path must return the same ``{output, metadata}`` envelope the
    streaming path ends with, and a stream that ends without one is a failure.
    """
    final_result: dict[str, Any] | None = None
    async for event in stream:
        data = json.loads(event) if isinstance(event, str) else event
        if not isinstance(data, dict):
            continue
        if data.get("event") == InternalEventType.RESULT.value:
            payload = data.get("data")
            if isinstance(payload, dict):
                final_result = payload
    if final_result is None:
        raise RuntimeError("Harness stream ended without a terminal result.")
    return final_result


class HarnessProcessorType(ProcessorType):
    """Shared contract for external-harness processors."""

    harness_name: str = ""

    def supports_streaming(self) -> bool:
        return True

    async def execute(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> dict[str, Any]:
        return await consume_terminal_stream(self.stream(input_data, context, config))

    async def stream(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> AsyncGenerator[Any, None]:
        raise NotImplementedError("Harness processors implement stream()")
        yield  # pragma: no cover - keeps the generator contract explicit
