"""Chat Completions tool_call synthesis from KAIT assistant content."""
# quality-gate: allow-any because=provider wire payloads are untyped JSON at this boundary; code moved verbatim from formatter.py (openai_formatter split), annotation-level Any count unchanged

import copy
from typing import Any

from kait_os_main.core.common.session_compaction_runtime import normalize_occurrence_expected_rows
from kait_os_main.core.common.tool_turn_repair import tool_call_semantic_signature
from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import safe_json_dumps


def _restore_batch(rows: list[Message], batch: dict) -> list[Message] | None:
    """Invert only an attested expansion; occurrence indexes alone lost arrival order."""
    calls, results = batch.get("calls"), batch.get("results")
    if not (
        isinstance(calls, list) and isinstance(results, list) and len(calls) == len(results) > 1
        and all(isinstance(key, str) and key.strip() for key in (*calls, *results))
        and len(set(calls)) == len(calls) and set(calls) == set(results)
        and len(rows) in (2 * len(calls), 2 * len(calls) + 1)
    ):
        return None
    first = rows[0].metadata or {}
    group = first.get("recursion_occurrence_group")
    expected = normalize_occurrence_expected_rows(first.get("recursion_occurrence_expected_rows"))
    if not isinstance(group, str) or not group.strip() or not expected or len(expected) != len(rows):
        return None
    if len({mid for mid, _ in expected}) != len(rows):
        return None
    parts, tools, outputs = [], [], {}
    for index, row in enumerate(rows):
        meta = row.metadata or {}
        if (
            meta.get("recursion_occurrence_group") != group
            or type(meta.get("recursion_occurrence_index")) is not int
            or meta["recursion_occurrence_index"] != index
            or type(meta.get("history_message_order")) is not int
            or (meta.get("history_message_id"), meta["history_message_order"]) != expected[index]
            or expected[index][1] != expected[0][1] + index
            or normalize_occurrence_expected_rows(meta.get("recursion_occurrence_expected_rows")) != expected
            or (index and "recursion_tool_batch" in meta)
            or meta.get("synthetic") or meta.get("durable_actor_input_boundary") or meta.get("durable_owner_input_boundary")
        ):
            return None
        if index % 2:
            key = calls[index // 2]
            if row.role != "tool" or row.tool_call_id != key or row.tool_calls:
                return None
            outputs[key] = row
            continue
        if row.role != "assistant" or not isinstance(row.content, list) or row.name != rows[0].name:
            return None
        embedded = [p for p in row.content if isinstance(p, dict) and p.get("type") == "tool_use"]
        if index == 2 * len(calls):
            if row.tool_calls or embedded:
                return None
        else:
            if not isinstance(row.tool_calls, list) or len(row.tool_calls) != 1:
                return None
            call = row.tool_calls[0]
            if not isinstance(call, dict) or call.get("id") != calls[index // 2]:
                return None
            if embedded and (len(embedded) != 1 or tool_call_semantic_signature(embedded[0]) != tool_call_semantic_signature(call)):
                return None
            tools.append(call)
        parts.extend(row.content)
    assistant = copy.copy(rows[0])
    assistant.content, assistant.tool_calls = parts, tools
    return [assistant, *(outputs[key] for key in results)]


def restore_responses_batches(messages: list[Message]) -> list[Message]:
    """Work on the Responses transport copy, never live execution or history rows."""
    restored = []
    pos = 0
    while pos < len(messages):
        row = messages[pos]
        meta = row.metadata or {}
        batch = meta.get("recursion_tool_batch")
        expected = meta.get("recursion_occurrence_expected_rows")
        if row.role == "assistant" and isinstance(batch, dict) and isinstance(expected, list) and expected:
            end = pos + len(expected)
            if end <= len(messages):
                block = _restore_batch(messages[pos:end], batch)
                if block is not None:
                    restored.extend(block)
                    pos = end
                    continue
        restored.append(row)
        pos += 1
    return restored


def replay_arguments(call: dict, canonical: str) -> str:
    raw = call.get("replay_arguments")
    if isinstance(raw, str) and isinstance(call.get("function"), dict):
        candidate = {**call, "function": {**call["function"], "arguments": raw}}
        signature = tool_call_semantic_signature(call)
        if signature is not None and signature == tool_call_semantic_signature(candidate):
            return raw
    return canonical


class OpenAIChatToolCallMixin:
    """Recover ``tool_calls`` from ``tool_use`` content parts and coerce arguments."""

    @classmethod
    def _extract_assistant_tool_calls_from_content(
        cls,
        content: Any,
    ) -> list[dict[str, Any]] | None:
        if not isinstance(content, list):
            return None

        tool_calls: list[dict[str, Any]] = []
        seen_tool_call_ids: set[str] = set()
        for part in content:
            if not isinstance(part, dict):
                continue
            if str(part.get("type") or "").strip().lower() != "tool_use":
                continue

            tool_call_id = str(part.get("id") or part.get("tool_use_id") or "").strip()
            tool_name = str(part.get("name") or "").strip()
            if not tool_call_id or not tool_name or tool_call_id in seen_tool_call_ids:
                continue

            raw_tool_args = part.get("input")
            if raw_tool_args is None:
                raw_tool_args = (
                    part.get("tool_args") or part.get("args") or part.get("arguments")
                )
            if isinstance(raw_tool_args, (str, dict)):
                serialized_tool_args = cls._coerce_tool_arguments_to_json_string(raw_tool_args)
            else:
                serialized_tool_args = "{}"

            seen_tool_call_ids.add(tool_call_id)
            extracted_tool_call: dict[str, Any] = {
                "id": tool_call_id,
                "type": "function",
                "function": {
                    "name": tool_name,
                    "arguments": serialized_tool_args,
                },
            }
            # GPT-5.6 Programmatic Tool Calling: program-issued call의 caller
            # 링크는 replay에서 그대로 유지되어야 한다.
            caller = part.get("caller")
            if caller:
                extracted_tool_call["caller"] = caller
            tool_calls.append(extracted_tool_call)

        return tool_calls or None

    def _synthesize_assistant_tool_calls(self, message: Any) -> Any:
        if isinstance(message, dict):
            role = str(message.get("role") or "").strip().lower()
            existing_tool_calls = message.get("tool_calls")
            content = message.get("content")
        else:
            role = str(getattr(message, "role", "") or "").strip().lower()
            existing_tool_calls = getattr(message, "tool_calls", None)
            content = getattr(message, "content", None)

        if role != "assistant" and role != "assistant_message":
            return message
        if isinstance(existing_tool_calls, list) and existing_tool_calls:
            return message

        synthesized_tool_calls = self._extract_assistant_tool_calls_from_content(
            content
        )
        if not synthesized_tool_calls:
            return message

        cloned_message = copy.copy(message)
        if isinstance(cloned_message, dict):
            cloned_message["tool_calls"] = synthesized_tool_calls
        else:
            cloned_message.tool_calls = synthesized_tool_calls
        return cloned_message

    @staticmethod
    def _coerce_tool_arguments_to_json_string(arguments: Any) -> str:
        if isinstance(arguments, str):
            return arguments
        if arguments is None:
            return "{}"
        if isinstance(arguments, dict):
            # Match ResponseProcessor's canonical tool_use replay on the first
            # send too. Already serialized arguments above are opaque wire data.
            return safe_json_dumps(arguments, ensure_ascii=False, sort_keys=True)
        if isinstance(arguments, (list, int, float, bool)):
            return safe_json_dumps(arguments, ensure_ascii=False)
        raise ValueError(
            "OpenAI tool call function.arguments must be a JSON string, dict, list, number, boolean, or null."
        )
