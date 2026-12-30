"""Streaming tool-call accumulation utilities."""

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)


def resolve_streaming_tool_names(tools: Any) -> set[str]:
    """Extract function-style tool names that should emit tool_call_partial updates."""

    names: set[str] = set()

    def _walk(tool: Any) -> None:
        if not isinstance(tool, dict):
            return

        tool_type = str(tool.get("type") or "").strip().lower()
        if tool_type == "namespace":
            raw_children = tool.get("tools")
            if isinstance(raw_children, list):
                for child in raw_children:
                    _walk(child)
            return

        function_block = tool.get("function")
        if isinstance(function_block, dict):
            raw_name = function_block.get("name")
        else:
            raw_name = tool.get("name")

        if isinstance(raw_name, str) and raw_name.strip():
            names.add(raw_name.strip())

    if isinstance(tools, list):
        for tool in tools:
            _walk(tool)

    return names


class ToolCallAccumulator:
    """
    OpenAI-compatible streaming tool call accumulator.

    Tool calls arrive in fragments across multiple chunks. This class
    accumulates the fragments and yields complete tool calls immediately
    when all required fields are present.

    Features:
    - Emits tool_call_start immediately when tool name is known
    - Emits tool_call_partial periodically for streaming display
    - Emits tool_call when arguments form complete JSON

    Usage:
        accumulator = ToolCallAccumulator()

        async for chunk in stream:
            # Process content...
            if hasattr(delta, 'tool_calls') and delta.tool_calls:
                for tc_delta in delta.tool_calls:
                    tool_call = accumulator.process_delta(tc_delta)
                    if tool_call:
                        yield tool_call
    """

    # Minimum characters between partial updates (to avoid flooding)
    PARTIAL_UPDATE_THRESHOLD = 100

    def __init__(
        self, provider_name: str = "unknown", streaming_tools: set | None = None, partial_update_threshold: int = 100
    ):
        """
        Args:
            provider_name: Provider name for logging
            streaming_tools: Set of tool names that benefit from partial streaming.
                           If None, no tools will emit tool_call_partial events.
            partial_update_threshold: Min chars between partial updates
        """
        self.provider_name = provider_name
        self._tool_calls: dict[int, dict[str, Any]] = {}
        self._streaming_tools = streaming_tools or set()
        self._partial_update_threshold = partial_update_threshold

    @staticmethod
    def _get_attr_or_item(value: Any, key: str) -> Any:
        if isinstance(value, dict):
            return value.get(key)
        return getattr(value, key, None)

    @staticmethod
    def _build_invalid_tool_arguments_payload(
        raw_arguments: str,
        *,
        error: str,
        reason: str = "invalid_json",
    ) -> dict[str, Any]:
        return {
            "reason": reason,
            "raw": raw_arguments,
            "wrapped": {"INVALID_JSON": raw_arguments},
            "error": error,
        }

    def process_delta(self, tc_delta: Any) -> list:
        """
        Process a tool call delta fragment.

        Args:
            tc_delta: Tool call delta from streaming chunk
                      (expects .index, .id, .function.name, .function.arguments)

        Returns:
            List of event dicts (tool_call_start, tool_call_partial, tool_call).
            May return multiple events from a single delta.
        """
        events = []
        index = self._get_attr_or_item(tc_delta, "index")
        if not isinstance(index, int):
            index = 0

        if index not in self._tool_calls:
            self._tool_calls[index] = {
                "id": None,
                "name": None,
                "arguments": "",
                "start_yielded": False,  # tool_call_start sent
                "yielded": False,  # tool_call (complete) sent
                "last_partial_length": 0,  # length at last partial update
            }

        tc_data = self._tool_calls[index]

        # Accumulate ID
        tool_call_id = self._get_attr_or_item(tc_delta, "id")
        if tool_call_id:
            tc_data["id"] = tool_call_id

        # Accumulate function data
        func = self._get_attr_or_item(tc_delta, "function")
        if func:
            function_name = self._get_attr_or_item(func, "name")
            if function_name:
                tc_data["name"] = function_name

            # Handle arguments - some APIs send empty string, null, or no field at all
            args_value = self._get_attr_or_item(func, "arguments")
            if args_value is not None:
                # Accumulate even empty strings (might be intentional)
                tc_data["arguments"] += str(args_value)
                logger.debug(
                    f"[{self.provider_name}] Accumulated args for index {index}: +{len(str(args_value))} chars"
                )

        # Early notification: Send tool_call_start as soon as we have the name
        # This allows frontend to show skeleton while arguments are streaming
        if tc_data["id"] and tc_data["name"] and not tc_data["start_yielded"]:
            tc_data["start_yielded"] = True
            logger.info(f"[{self.provider_name}] Tool call starting: {tc_data['name']}")
            events.append(
                {
                    "type": "tool_call_start",
                    "id": tc_data["id"],
                    "name": tc_data["name"],
                }
            )
            # Don't return early! Continue to check for partial/complete

        # Partial update for streaming tools (configurable via streaming_tools parameter)
        # Send partial arguments periodically so frontend can display content as it's written
        if (
            tc_data["id"]
            and tc_data["name"]
            and tc_data["name"] in self._streaming_tools
            and not tc_data["yielded"]
            and tc_data["start_yielded"]
        ):
            current_length = len(tc_data["arguments"])
            chars_since_last = current_length - tc_data["last_partial_length"]

            if chars_since_last >= self._partial_update_threshold:
                emitted_offset = tc_data["last_partial_length"]
                tc_data["last_partial_length"] = current_length
                logger.debug(f"[{self.provider_name}] Partial update for {tc_data['name']}: {current_length} chars")
                events.append(
                    {
                        "type": "tool_call_partial",
                        "id": tc_data["id"],
                        "name": tc_data["name"],
                        "partial_arguments": tc_data["arguments"],
                        # Only the characters added since the previous emit. The
                        # snapshot above re-sends everything each time, which
                        # grows the wire cost with the square of the argument
                        # size; the delta is what the live UI appends.
                        "partial_arguments_delta": tc_data["arguments"][emitted_offset:],
                        "partial_arguments_length": current_length,
                    }
                )

        # Check if complete and not yet yielded
        # Tool call is complete when arguments form valid JSON
        if tc_data["id"] and tc_data["name"] and not tc_data["yielded"]:
            # Only try parsing if we have some arguments accumulated
            if tc_data["arguments"]:
                try:
                    parsed_args = json.loads(tc_data["arguments"])
                    tc_data["yielded"] = True
                    logger.info(f"[{self.provider_name}] Tool call complete: {tc_data['name']}")
                    if isinstance(parsed_args, dict):
                        events.append(
                            {"type": "tool_call", "id": tc_data["id"], "name": tc_data["name"], "args": parsed_args}
                        )
                    else:
                        events.append(
                            {
                                "type": "tool_call",
                                "id": tc_data["id"],
                                "name": tc_data["name"],
                                "args": {},
                                "invalid_tool_arguments": self._build_invalid_tool_arguments_payload(
                                    tc_data["arguments"],
                                    reason="invalid_shape",
                                    error=(
                                        "Tool arguments must decode to a JSON object during streaming; "
                                        f"got {type(parsed_args).__name__}."
                                    ),
                                ),
                            }
                        )
                except json.JSONDecodeError:
                    # Incomplete JSON is expected while argument fragments are still streaming,
                    # regardless of size. Terminal invalidity is classified only when the
                    # provider ends the stream and get_pending_tool_calls() flushes the call.
                    pass

        return events

    def get_pending_tool_calls(self) -> list:
        """
        Get any tool calls that weren't yielded (e.g., incomplete at stream end).

        IMPORTANT: Always yields pending tool calls, even with invalid/empty arguments.
        Some APIs send empty arguments or the stream ends before JSON is complete.
        Returns raw_arguments for higher layer to handle parsing/recovery.
        """
        pending = []
        for tc_data in self._tool_calls.values():
            if not tc_data["yielded"] and tc_data["id"] and tc_data["name"]:
                args: dict[str, Any] = {}
                raw_args = tc_data["arguments"]
                incomplete = False
                invalid_tool_arguments: dict[str, Any] | None = None

                if raw_args:
                    try:
                        parsed_args = json.loads(raw_args)
                        if isinstance(parsed_args, dict):
                            args = parsed_args
                        else:
                            invalid_tool_arguments = self._build_invalid_tool_arguments_payload(
                                raw_args,
                                reason="invalid_shape",
                                error=(
                                    "Tool arguments must decode to a JSON object during streaming; "
                                    f"got {type(parsed_args).__name__}."
                                ),
                            )
                    except json.JSONDecodeError as exc:
                        # Return raw arguments - let higher layer handle recovery
                        logger.warning(
                            f"[{self.provider_name}] Tool call '{tc_data['name']}' has incomplete JSON ({len(raw_args)} chars)"
                        )
                        incomplete = True
                        invalid_tool_arguments = self._build_invalid_tool_arguments_payload(
                            raw_args,
                            error=str(exc),
                        )

                logger.info(
                    f"[{self.provider_name}] Flushing pending tool call: {tc_data['name']} "
                    f"(has_args={bool(args)}, incomplete={incomplete}, invalid={bool(invalid_tool_arguments)})"
                )

                result = {"type": "tool_call", "id": tc_data["id"], "name": tc_data["name"], "args": args}
                if incomplete and raw_args:
                    result["raw_arguments"] = raw_args
                    result["incomplete"] = True
                if invalid_tool_arguments:
                    result["invalid_tool_arguments"] = invalid_tool_arguments
                pending.append(result)
        return pending

    def reset(self):
        """Reset accumulator state."""
        self._tool_calls.clear()
