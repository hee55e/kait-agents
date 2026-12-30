"""Provider-native Responses item replay normalization (shell, computer, program, ...)."""
# quality-gate: allow-any because=provider wire payloads are untyped JSON at this boundary; code moved verbatim from formatter.py (openai_formatter split), annotation-level Any count unchanged

from typing import Any, cast

from kait_os_main.utils.json_utils import clone_json_value, to_json_compatible


class OpenAIResponsesReplayItemMixin:
    """Normalize provider-native input items that must be replayed verbatim.

    Every normalizer is fail-fast: a malformed item raises ``ValueError``
    instead of being serialized into an arbitrary string.
    """

    _UNSUPPORTED_LEGACY_LOCAL_SHELL_PART_TYPES = frozenset(
        {"local_shell_call", "local_shell_call_output"}
    )

    @classmethod
    def _raise_for_unsupported_legacy_local_shell(cls, item_type: Any) -> None:
        if item_type not in cls._UNSUPPORTED_LEGACY_LOCAL_SHELL_PART_TYPES:
            return
        raise ValueError(
            "OpenAI legacy local_shell is deprecated and not supported by this provider. "
            "Use the Responses shell tool with environment.type='local' and shell_call_output instead."
        )

    @staticmethod
    def _build_responses_reasoning_input_item_from_thinking_part(
        part: dict[str, Any],
    ) -> dict[str, Any] | None:
        if not isinstance(part, dict):
            return None
        if part.get("openai_input_item_type") != "reasoning":
            return None

        item: dict[str, Any] = {"type": "reasoning"}
        for key in ("id", "status", "encrypted_content"):
            value = part.get(key)
            if isinstance(value, str) and value:
                item[key] = value.strip() if key != "encrypted_content" else value

        summary = part.get("summary")
        if summary not in (None, "", []):
            item["summary"] = to_json_compatible(summary)

        if len(item) == 1:
            return None
        # Responses requires summary even when no visible reasoning was returned.
        # Add it after the empty-item guard without changing stored history.
        item.setdefault("summary", [])
        return item

    @staticmethod
    def _extract_responses_message_replay_fields(part: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(part, dict):
            return {}
        if part.get("openai_input_item_type") != "message" and "openai_message_phase" not in part:
            return {}

        fields: dict[str, Any] = {}
        for source_key, target_key in (
            ("openai_message_id", "id"),
            ("openai_message_status", "status"),
            ("openai_message_phase", "phase"),
        ):
            value = part.get(source_key)
            if isinstance(value, str) and value.strip():
                fields[target_key] = value.strip()
        return fields

    def _normalize_web_search_call_input(
        self, raw_item: dict[str, Any]
    ) -> dict[str, Any]:
        """Replay public Responses web-search fields, never UI event projections."""
        item_id = raw_item.get("id")
        status = raw_item.get("status")
        action = raw_item.get("action")
        if not isinstance(item_id, str) or not item_id.strip():
            raise ValueError("OpenAI web_search_call input requires id:str")
        if status not in {"in_progress", "searching", "completed", "failed"}:
            raise ValueError("OpenAI web_search_call input requires a valid status")
        if not isinstance(action, dict) or action.get("type") not in {
            "search", "open_page", "find_in_page"
        }:
            raise ValueError("OpenAI web_search_call input requires a valid action")
        if action["type"] == "find_in_page" and any(
            not isinstance(action.get(key), str) for key in ("url", "pattern")
        ):
            raise ValueError("OpenAI web_search_call find_in_page requires url and pattern")
        return {
            "type": "web_search_call",
            "id": item_id,
            "status": status,
            "action": clone_json_value(action),
        }

    def _normalize_shell_call_output_input(
        self, raw_item: dict[str, Any]
    ) -> dict[str, Any]:
        call_id = raw_item.get("call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError("OpenAI shell_call_output input requires call_id:str")

        raw_output = raw_item.get("output")
        if not isinstance(raw_output, list):
            raise ValueError("OpenAI shell_call_output input requires output:list")

        normalized_output: list[dict[str, Any]] = []
        for raw_entry in raw_output:
            if not isinstance(raw_entry, dict):
                raise ValueError("OpenAI shell_call_output output entries must be dict")

            normalized_entry: dict[str, Any] = {}
            for key in ("stdout", "stderr", "created_by"):
                value = raw_entry.get(key)
                if isinstance(value, str):
                    normalized_entry[key] = value

            outcome = raw_entry.get("outcome")
            outcome_type = outcome.get("type") if isinstance(outcome, dict) else None
            if (
                isinstance(outcome, dict)
                and isinstance(outcome_type, str)
                and outcome_type.strip()
            ):
                normalized_outcome: dict[str, Any] = {"type": outcome_type.strip()}
                exit_code = outcome.get("exit_code")
                if isinstance(exit_code, int):
                    normalized_outcome["exit_code"] = exit_code
                normalized_entry["outcome"] = normalized_outcome

            if not normalized_entry:
                raise ValueError(
                    "OpenAI shell_call_output output entries must include stdout/stderr/outcome"
                )

            normalized_output.append(normalized_entry)

        normalized_item: dict[str, Any] = {
            "type": "shell_call_output",
            "call_id": call_id.strip(),
            "output": normalized_output,
        }
        for key in ("id", "status", "created_by"):
            value = raw_item.get(key)
            if isinstance(value, str) and value.strip():
                normalized_item[key] = value.strip()
        max_output_length = raw_item.get("max_output_length")
        if isinstance(max_output_length, int):
            normalized_item["max_output_length"] = max_output_length

        return normalized_item

    def _normalize_computer_call_output_input(
        self, raw_item: dict[str, Any]
    ) -> dict[str, Any]:
        call_id = raw_item.get("call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError("OpenAI computer_call_output input requires call_id:str")

        raw_output = raw_item.get("output")
        if not isinstance(raw_output, dict):
            raise ValueError("OpenAI computer_call_output input requires output:dict")

        output_type = raw_output.get("type")
        if output_type is not None and output_type != "computer_screenshot":
            raise ValueError(
                "OpenAI computer_call_output input requires output.type='computer_screenshot'"
            )

        normalized_output: dict[str, Any] = {"type": "computer_screenshot"}

        file_id = raw_output.get("file_id")
        if isinstance(file_id, str) and file_id.strip():
            normalized_output["file_id"] = file_id.strip()

        image_url = raw_output.get("image_url")
        if isinstance(image_url, dict):
            image_url = image_url.get("url")
        if isinstance(image_url, str) and image_url.strip():
            normalized_output["image_url"] = image_url.strip()

        if "file_id" not in normalized_output and "image_url" not in normalized_output:
            raise ValueError(
                "OpenAI computer_call_output input requires output.file_id or output.image_url"
            )

        normalized_item: dict[str, Any] = {
            "type": "computer_call_output",
            "call_id": call_id.strip(),
            "output": normalized_output,
        }

        raw_safety_checks = raw_item.get("acknowledged_safety_checks")
        if isinstance(raw_safety_checks, list):
            normalized_checks: list[dict[str, Any]] = []
            for raw_check in raw_safety_checks:
                if not isinstance(raw_check, dict):
                    raise ValueError(
                        "OpenAI computer_call_output acknowledged_safety_checks entries must be dict"
                    )
                check_id = raw_check.get("id")
                if not isinstance(check_id, str) or not check_id.strip():
                    raise ValueError(
                        "OpenAI computer_call_output acknowledged_safety_checks entries require id:str"
                    )
                normalized_check: dict[str, Any] = {"id": check_id.strip()}
                for key in ("code", "message"):
                    value = raw_check.get(key)
                    if isinstance(value, str) and value.strip():
                        normalized_check[key] = value.strip()
                normalized_checks.append(normalized_check)
            if normalized_checks:
                normalized_item["acknowledged_safety_checks"] = normalized_checks

        for key in ("id", "status"):
            value = raw_item.get(key)
            if isinstance(value, str) and value.strip():
                normalized_item[key] = value.strip()

        return normalized_item

    def _normalize_tool_search_output_input(
        self, raw_item: dict[str, Any]
    ) -> dict[str, Any]:
        call_id = raw_item.get("call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError("OpenAI tool_search_output input requires call_id:str")

        raw_tools = raw_item.get("tools")
        if not isinstance(raw_tools, list):
            raise ValueError("OpenAI tool_search_output input requires tools:list")

        normalized_tools: list[dict[str, Any]] = []
        for raw_tool in raw_tools:
            if not isinstance(raw_tool, dict):
                raise ValueError("OpenAI tool_search_output tools entries must be dict")
            normalized_tools.append(cast(dict[str, Any], clone_json_value(raw_tool)))

        normalized_item: dict[str, Any] = {
            "type": "tool_search_output",
            "call_id": call_id.strip(),
            "tools": normalized_tools,
        }

        for key in ("id", "status", "execution"):
            value = raw_item.get(key)
            if isinstance(value, str) and value.strip():
                normalized_item[key] = value.strip()

        return normalized_item

    def _normalize_apply_patch_call_output_input(
        self, raw_item: dict[str, Any]
    ) -> dict[str, Any]:
        call_id = raw_item.get("call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError(
                "OpenAI apply_patch_call_output input requires call_id:str"
            )

        status = raw_item.get("status")
        if not isinstance(status, str) or not status.strip():
            raise ValueError("OpenAI apply_patch_call_output input requires status:str")

        normalized_item: dict[str, Any] = {
            "type": "apply_patch_call_output",
            "call_id": call_id.strip(),
            "status": status.strip(),
        }

        output = raw_item.get("output")
        if output is not None:
            if not isinstance(output, str):
                raise ValueError(
                    "OpenAI apply_patch_call_output input output must be str when provided"
                )
            normalized_item["output"] = output

        item_id = raw_item.get("id")
        if isinstance(item_id, str) and item_id.strip():
            normalized_item["id"] = item_id.strip()

        return normalized_item

    def _normalize_code_interpreter_output_entry(
        self, raw_output: Any
    ) -> dict[str, Any]:
        if not isinstance(raw_output, dict):
            raise ValueError(
                "OpenAI code_interpreter_call outputs entries must be dict"
            )

        output_type = raw_output.get("type")
        if not isinstance(output_type, str) or not output_type.strip():
            raise ValueError(
                "OpenAI code_interpreter_call output entry requires type:str"
            )

        normalized_output: dict[str, Any] = {"type": output_type.strip()}
        if normalized_output["type"] == "logs":
            logs = raw_output.get("logs")
            if not isinstance(logs, str):
                raise ValueError(
                    "OpenAI code_interpreter_call logs output requires logs:str"
                )
            normalized_output["logs"] = logs
            return normalized_output

        if normalized_output["type"] == "image":
            url = raw_output.get("url")
            if not isinstance(url, str) or not url.strip():
                raise ValueError(
                    "OpenAI code_interpreter_call image output requires url:str"
                )
            normalized_output["url"] = url.strip()
            return normalized_output

        raise ValueError(
            f"Unsupported OpenAI code_interpreter_call output type: {normalized_output['type']!r}"
        )

    def _normalize_code_interpreter_call_input(
        self, raw_item: dict[str, Any]
    ) -> dict[str, Any]:
        item_id = raw_item.get("id")
        if not isinstance(item_id, str) or not item_id.strip():
            raise ValueError("OpenAI code_interpreter_call input requires id:str")

        normalized_item: dict[str, Any] = {
            "type": "code_interpreter_call",
            "id": item_id.strip(),
        }

        for key in ("status", "container_id", "code"):
            value = raw_item.get(key)
            if isinstance(value, str) and value.strip():
                normalized_item[key] = value.strip()

        raw_outputs = raw_item.get("outputs")
        if raw_outputs is not None:
            if not isinstance(raw_outputs, list):
                raise ValueError(
                    "OpenAI code_interpreter_call input outputs must be list when provided"
                )
            normalized_item["outputs"] = [
                self._normalize_code_interpreter_output_entry(raw_output)
                for raw_output in raw_outputs
            ]

        return normalized_item

    def _normalize_compaction_input(self, raw_item: dict[str, Any]) -> dict[str, Any]:
        """Responses `compaction` item replay 입력 (xAI context compaction 등).

        encrypted_content는 opaque blob 계약이므로 파싱/수정 없이 원문 그대로
        되돌려준다. 새 turn은 이 item 뒤에 와야 한다.
        """
        encrypted_content = raw_item.get("encrypted_content")
        if not isinstance(encrypted_content, str) or not encrypted_content:
            raise ValueError("OpenAI-compatible compaction input requires encrypted_content:str")

        normalized_item: dict[str, Any] = {
            "type": "compaction",
            "encrypted_content": encrypted_content,
        }

        item_id = raw_item.get("id")
        if isinstance(item_id, str) and item_id.strip():
            normalized_item["id"] = item_id.strip()

        return normalized_item

    def _normalize_program_call_input(self, raw_item: dict[str, Any]) -> dict[str, Any]:
        """GPT-5.6 Programmatic Tool Calling `program` item replay 입력.

        store=false stateless continuation에서는 program item(생성 코드 +
        opaque fingerprint)을 그대로 되돌려줘야 프로그램이 재개/재생된다.
        """
        call_id = raw_item.get("call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError("OpenAI program input requires call_id:str")

        normalized_item: dict[str, Any] = {
            "type": "program",
            "call_id": call_id.strip(),
        }

        for key in ("id", "status", "fingerprint"):
            value = raw_item.get(key)
            if isinstance(value, str) and value.strip():
                normalized_item[key] = value.strip()

        # 코드는 trim하지 않고 원문 그대로 보존한다 (replay 무결성).
        code = raw_item.get("code")
        if isinstance(code, str) and code:
            normalized_item["code"] = code

        return normalized_item

    def _normalize_image_generation_call_input(
        self, raw_item: dict[str, Any]
    ) -> dict[str, Any]:
        item_id = raw_item.get("id")
        if not isinstance(item_id, str) or not item_id.strip():
            raise ValueError("OpenAI image_generation_call input requires id:str")

        normalized_item: dict[str, Any] = {
            "type": "image_generation_call",
            "id": item_id.strip(),
        }

        for key in ("status", "result", "revised_prompt", "action"):
            value = raw_item.get(key)
            if isinstance(value, str) and value.strip():
                normalized_item[key] = value.strip()

        return normalized_item

    @staticmethod
    def _strip_none_json_values(value: Any) -> Any:
        """Recursively drop dict keys whose value is None.

        The SDK serializes hosted Multi-agent items with null placeholders
        (annotations/text/logprobs on encrypted_content parts). Replaying those
        nulls is rejected with `Unknown parameter`. Empty lists are kept because
        the official examples carry annotations: [] on output_text parts.
        """
        if isinstance(value, dict):
            return {
                key: OpenAIResponsesReplayItemMixin._strip_none_json_values(item)
                for key, item in value.items()
                if item is not None
            }
        if isinstance(value, list):
            return [OpenAIResponsesReplayItemMixin._strip_none_json_values(item) for item in value]
        return value

    def _normalize_multi_agent_item_input(
        self, raw_item: dict[str, Any]
    ) -> dict[str, Any]:
        """hosted Multi-agent item replay 입력 (store=false stateless continuation).

        multi_agent_call / multi_agent_call_output / agent_message는 애플리케이션이
        실행하지 않는 hosted 항목이지만, 공식 문서는 모든 output item을 output
        순서대로 되돌려 보내라고 요구한다. arguments와 content는 opaque/암호문일
        수 있으므로 trim·수정 없이 원문 그대로 보존한다.
        """
        item_type = raw_item.get("type")
        if item_type not in {"multi_agent_call", "multi_agent_call_output", "agent_message"}:
            raise ValueError(f"OpenAI multi-agent input requires a Multi-agent item type, got {item_type!r}")

        item_id = raw_item.get("id")
        if not isinstance(item_id, str) or not item_id.strip():
            raise ValueError(f"OpenAI {item_type} input requires id:str")

        normalized_item: dict[str, Any] = {"type": item_type, "id": item_id.strip()}

        if item_type in {"multi_agent_call", "multi_agent_call_output"}:
            call_id = raw_item.get("call_id")
            if not isinstance(call_id, str) or not call_id.strip():
                raise ValueError(f"OpenAI {item_type} input requires call_id:str")
            normalized_item["call_id"] = call_id.strip()

        if item_type == "agent_message":
            for key in ("author", "recipient"):
                value = raw_item.get(key)
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"OpenAI agent_message input requires {key}:str")
                normalized_item[key] = value.strip()

        action = raw_item.get("action")
        if isinstance(action, str) and action.strip():
            normalized_item["action"] = action.strip()

        # arguments는 JSON 문자열 원문 그대로 보존한다 (replay 무결성).
        arguments = raw_item.get("arguments")
        if isinstance(arguments, str) and arguments:
            normalized_item["arguments"] = arguments

        for key in ("output", "content", "agent"):
            value = raw_item.get(key)
            if value in (None, "", []):
                continue
            normalized_item[key] = self._strip_none_json_values(clone_json_value(value))

        return normalized_item
