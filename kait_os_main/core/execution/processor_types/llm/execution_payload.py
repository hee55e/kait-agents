"""Payload/serialization helpers for LLM execution flow."""

import base64
import copy
import json
import logging
from datetime import date, datetime, time
from typing import Any
from uuid import UUID

from kait_os_main.core.common.metadata_persistence import canonicalize_message_metadata_contract
from kait_os_main.utils.json_utils import safe_json_dumps

logger = logging.getLogger(__name__)


class LLMExecutionPayloadMixin:
    """Helpers for processor-end and internal-result payload construction."""

    @staticmethod
    def _build_processor_end_event(
        *,
        streaming_enabled: bool,
        step: int,
        processor: Any,
        output_length: int,
        pipeline_state: dict[str, Any],
    ) -> str | None:
        if not streaming_enabled:
            return None

        processor_end_data = {
            "step": step,
            "name": processor.name,
            "output_length": output_length,
        }
        if pipeline_state.get("parallel_group_id"):
            processor_end_data["group_id"] = pipeline_state.get("parallel_group_id")
        if pipeline_state.get("node_id"):
            processor_end_data["node_id"] = pipeline_state.get("node_id")
        return json.dumps({"event": "processor_end", "data": processor_end_data})

    @staticmethod
    def _sanitize_for_json(value: Any) -> Any:
        return LLMExecutionPayloadMixin._sanitize_for_json_with_paths(value=value, path="$", normalized_paths=None)

    @staticmethod
    def _sanitize_for_json_with_paths(
        *,
        value: Any,
        path: str,
        normalized_paths: list[str] | None,
    ) -> Any:
        if value is None or isinstance(value, (str, int, float, bool)):
            return value

        if isinstance(value, (datetime, date, time)):
            return value.isoformat()

        if isinstance(value, UUID):
            return str(value)

        if isinstance(value, bytes):
            try:
                return value.decode("utf-8")
            except UnicodeDecodeError:
                return base64.b64encode(value).decode("utf-8")

        if isinstance(value, dict):
            sanitized: dict[str, Any] = {}
            for key, item in value.items():
                if isinstance(key, str):
                    sanitized_key = key
                else:
                    sanitized_key = str(key)
                    if normalized_paths is not None:
                        normalized_paths.append(f"{path}.[key:{type(key).__name__}]")
                child_path = f"{path}.{sanitized_key}" if sanitized_key else f"{path}['']"
                sanitized[sanitized_key] = LLMExecutionPayloadMixin._sanitize_for_json_with_paths(
                    value=item,
                    path=child_path,
                    normalized_paths=normalized_paths,
                )
            return sanitized

        if isinstance(value, (list, tuple, set)):
            return [
                LLMExecutionPayloadMixin._sanitize_for_json_with_paths(
                    value=item,
                    path=f"{path}[{index}]",
                    normalized_paths=normalized_paths,
                )
                for index, item in enumerate(value)
            ]

        if hasattr(value, "model_dump"):
            try:
                dumped = value.model_dump()
                return LLMExecutionPayloadMixin._sanitize_for_json_with_paths(
                    value=dumped,
                    path=path,
                    normalized_paths=normalized_paths,
                )
            except Exception:
                pass

        if hasattr(value, "to_dict"):
            try:
                dumped = value.to_dict()
                return LLMExecutionPayloadMixin._sanitize_for_json_with_paths(
                    value=dumped,
                    path=path,
                    normalized_paths=normalized_paths,
                )
            except Exception:
                pass

        if hasattr(value, "__dict__"):
            try:
                raw = {k: v for k, v in value.__dict__.items() if not str(k).startswith("_")}
                return LLMExecutionPayloadMixin._sanitize_for_json_with_paths(
                    value=raw,
                    path=path,
                    normalized_paths=normalized_paths,
                )
            except Exception:
                pass

        if normalized_paths is not None:
            normalized_paths.append(f"{path} ({type(value).__name__})")
        return {"_non_serializable_type": type(value).__name__}

    def _build_internal_result_payload(
        self,
        *,
        structured_output: dict[str, Any],
        response_metadata: dict[str, Any] | None,
        canonical_turn_transcript: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        normalized_paths: list[str] = []
        payload = {
            "output": self._sanitize_for_json_with_paths(
                value=structured_output,
                path="data.output",
                normalized_paths=normalized_paths,
            ),
        }
        if canonical_turn_transcript:
            payload["canonical_turn_transcript"] = self._sanitize_for_json_with_paths(
                value=copy.deepcopy(canonical_turn_transcript),
                path="data.canonical_turn_transcript",
                normalized_paths=normalized_paths,
            )
        if response_metadata:
            payload_metadata = self._sanitize_for_json_with_paths(
                value=copy.deepcopy(response_metadata),
                path="data.metadata",
                normalized_paths=normalized_paths,
            )
            payload["metadata"] = canonicalize_message_metadata_contract(payload_metadata)
        if normalized_paths:
            preview_count = 8
            preview = ", ".join(normalized_paths[:preview_count])
            extra = len(normalized_paths) - preview_count
            if extra > 0:
                preview = f"{preview} (+{extra} more)"
            logger.warning(
                "[LLMExecutionPayload] Normalized non-JSON fields in _internal_result payload: %s",
                preview,
            )
        return payload

    @staticmethod
    def _build_internal_result_event(*, result_payload: dict[str, Any]) -> str:
        return safe_json_dumps({"event": "_internal_result", "data": result_payload}, ensure_ascii=False)
