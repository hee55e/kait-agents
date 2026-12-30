"""ContextBuilder response assembly and utility responsibilities."""

from __future__ import annotations

import base64
import logging
from typing import TYPE_CHECKING, Any
from uuid import UUID

from kait_os_main.core.common.token_usage import estimate_content_tokens
from kait_os_main.core.context.filter_params import FilterParamRegistry
from kait_os_main.schemas.context import BuildContextResponse, ContextPart
from kait_os_main.schemas.filter_manifest import FilterManifest

logger = logging.getLogger("kait_os_main.core.context.builder")

if TYPE_CHECKING:
    from kait_os_main.schemas.cognitive_architecture import PerceptionConfig, ProcessorUnit


def _history_trace_counting_payload(content: Any) -> Any:
    """Exclude ciphertext from diagnostics only; keep original replay bytes for assembly."""
    def project_message(message: Any) -> Any:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            return message
        parts = message.get("content")
        if not isinstance(parts, list):
            return message
        projected = [
            {key: value for key, value in part.items() if key != "encrypted_content"}
            if isinstance(part, dict)
            and part.get("type") in {"thinking", "reasoning", "compaction"}
            and isinstance(part.get("encrypted_content"), str)
            else part
            for part in parts
        ]
        return {**message, "content": projected}

    return [project_message(message) for message in content] if isinstance(content, list) else project_message(content)


class ContextBuilderResponseMixin:
    @staticmethod
    def _to_perception_config_dict(perception_config: PerceptionConfig | dict[str, Any] | None) -> dict[str, Any] | None:
        if perception_config is None:
            return None
        if hasattr(perception_config, "model_dump"):
            return perception_config.model_dump()
        if hasattr(perception_config, "dict"):
            return perception_config.dict()
        if isinstance(perception_config, dict):
            return perception_config
        return None

    def _load_manifest_model(self, filter_name: str) -> FilterManifest | None:
        manifest = self.available_filters.get(filter_name)
        if not manifest:
            return None
        try:
            return FilterManifest.model_validate(manifest)
        except Exception as exc:
            logger.warning(
                "[ContextBuilder] Failed to parse manifest for '%s': %s",
                filter_name,
                exc,
            )
            return None

    def _sanitize_for_logging(self, data: Any) -> Any:
        """
        로깅을 위해 데이터에서 민감하거나 긴 정보를 재귀적으로 제거합니다.
        Base64 인코딩된 문자열을 placeholder로 바꿉니다.
        """
        if isinstance(data, dict):
            return {k: self._sanitize_for_logging(v) for k, v in data.items()}
        if isinstance(data, list):
            return [self._sanitize_for_logging(v) for v in data]
        if isinstance(data, str) and len(data) > 100:
            try:
                padding = "=" * (-len(data) % 4)
                decoded = base64.b64decode(data + padding)
                if all(c < 128 for c in decoded[:100]):
                    return f"[base64 data of length {len(data)}]"
            except (ValueError, TypeError):
                return data
        return data

    def _create_cache_key(
        self,
        filter_name: str,
        processor: ProcessorUnit,
        pipeline_state: dict[str, Any],
        manifest_model: FilterManifest | None = None,
        user_id: UUID | None = None,
    ) -> tuple:
        """
        필터와 프로세서에 대한 고유한 캐시 키 생성

        KAIT 원칙: 하드코딩 없이, 모든 프로세서는 독립적
        """
        if manifest_model and manifest_model.caching.cache_key_includes:
            context = {
                "filter_manifest": manifest_model,
                "processor": processor,
                "pipeline_state": pipeline_state,
                "user_id": user_id if user_id is not None else pipeline_state.get("user_id"),
                "session_id": pipeline_state.get("session_id"),
                "ai_instance_id": pipeline_state.get("ai_instance_id"),
            }
            parts = [filter_name]
            for key in manifest_model.caching.cache_key_includes:
                value = FilterParamRegistry.resolve_params([key], context).get(key)
                parts.append(f"{key}:{value}")
            return tuple(parts)

        processor_id = str(processor.processor_id) if processor else "unknown"
        current_step = pipeline_state.get("current_step", 0)

        cache_key = [filter_name, processor_id, f"step_{current_step}"]

        if processor and hasattr(processor, "perception_config"):
            perception_hash = hash(str(processor.perception_config))
            cache_key.append(f"perception_{perception_hash}")

        ai_instance_id = pipeline_state.get("ai_instance_id")
        if ai_instance_id:
            cache_key.append(f"instance_{ai_instance_id}")

        session_id = pipeline_state.get("session_id")
        if session_id:
            cache_key.append(f"session_{session_id}")

        return tuple(cache_key)

    def _add_filter_result(self, context_parts: list[ContextPart], result):
        """필터 결과를 컨텍스트 파트 리스트에 추가"""
        if result is None:
            return

        if isinstance(result, list):
            context_parts.extend(result)
        elif isinstance(result, ContextPart):
            context_parts.append(result)

    def _build_current_context(self, context_parts: list[ContextPart]) -> str:
        """현재까지의 컨텍스트를 문자열로 조합"""
        text_parts = []
        for part in context_parts:
            if part.type in ["system_prompt", "chat_history_summary", "user_prompt", "late_context", "generic_text", "world_session"]:
                text_parts.append(str(part.content))
        return "\n\n".join(text_parts)

    def _assemble_response(self, context_parts: list[ContextPart]) -> BuildContextResponse:
        """컨텍스트 파트들을 최종 응답으로 조립"""
        final_text_entries: list[tuple[ContextPart, str]] = []
        history_messages: list[dict[str, Any]] = []
        history_metadata: dict[str, Any] = {}
        user_prompt_content = None
        user_prompt_sources: list[str] = []
        late_context_entries: list[tuple[ContextPart, str]] = []
        pre_input_context_entries: list[tuple[ContextPart, str]] = []
        system_prompt_entries: list[tuple[ContextPart, str]] = []
        context_trace_parts: list[dict[str, Any]] = []
        context_by_source: dict[str, int] = {}
        context_by_type: dict[str, int] = {}
        context_total_tokens = 0

        for order, part in enumerate(context_parts, start=1):
            source = self.context_xml_renderer.infer_source(part)
            counting_payload = (
                _history_trace_counting_payload(part.content)
                if part.type == "chat_history_messages"
                else part.content
            )
            estimated_tokens = estimate_content_tokens(counting_payload)
            context_trace_parts.append(
                {
                    "order": order,
                    "type": part.type,
                    "source": source,
                    "estimated_tokens": estimated_tokens,
                    "metadata": self._build_context_part_trace_metadata(part.metadata),
                }
            )
            context_by_source[source] = context_by_source.get(source, 0) + estimated_tokens
            context_by_type[part.type] = context_by_type.get(part.type, 0) + estimated_tokens
            context_total_tokens += estimated_tokens

            if part.type == "user_prompt":
                user_prompt_sources.append(source)
                if len(user_prompt_sources) > 1:
                    raise ValueError(
                        "ContextBuilder user_prompt_parts singleton invariant violated: "
                        f"received {len(user_prompt_sources)} parts from {user_prompt_sources}. "
                        "Select exactly one user_prompt_parts filter."
                    )
                if isinstance(part.content, list):
                    user_prompt_content = part.content
                content_summary = f"{len(user_prompt_content)} parts" if user_prompt_content else "None"
                logger.debug("Extracted structured user prompt from filter: %s", content_summary)
            elif part.type == "late_context":
                late_context_entries.append((part, source))
            elif part.type == "pre_input_context":
                pre_input_context_entries.append((part, source))
            elif part.type == "system_prompt":
                system_prompt_entries.append((part, source))
            elif part.type in ["chat_history_summary", "generic_text", "processor_output", "world_session"]:
                final_text_entries.append((part, source))
            elif part.type == "chat_history_messages":
                if isinstance(part.content, list):
                    history_messages.extend(part.content)
                elif part.content:
                    history_messages.append(part.content)
                if part.metadata:
                    history_metadata.update(part.metadata)

        user_prompt_parts_count = len(user_prompt_content) if isinstance(user_prompt_content, list) else 0
        rendered_late_context = self._render_xml_sections(late_context_entries)
        late_context_content = (
            [
                {
                    "type": "text",
                    "text": f"<late_context>\n{rendered_late_context}\n</late_context>",
                }
            ]
            if rendered_late_context
            else []
        )
        rendered_pre_input_context = self._render_xml_sections(pre_input_context_entries)
        pre_input_context_content = (
            [
                {
                    "type": "text",
                    "text": f"<pre_input_context>\n{rendered_pre_input_context}\n</pre_input_context>",
                }
            ]
            if rendered_pre_input_context
            else []
        )
        assembly_counts = {
            "system_prompt_sections": len(system_prompt_entries),
            "history_messages": len(history_messages),
            "pre_input_context_parts": len(pre_input_context_entries),
            "user_prompt_parts": user_prompt_parts_count,
            "late_context_parts": len(late_context_entries),
        }

        rendered_final_text = self._render_xml_sections(final_text_entries)
        if rendered_final_text:
            final_text_prompt = "\n\n".join([self.context_xml_renderer.render_contract(**assembly_counts), rendered_final_text])
        else:
            final_text_prompt = ""

        rendered_system_prompt = self._render_xml_sections(system_prompt_entries)
        # Per-turn counters are diagnostics, not instructions. Putting them before
        # stable policy invalidates a shared request prefix as history grows.
        system_prompt_content = rendered_system_prompt or None

        context_token_trace: dict[str, Any] = {
            "version": "v2",
            "owner": "ContextBuilder",
            "basis": "context_part_content_local_estimate",
            "scope": "context_builder_parts_before_provider_request",
            "assembly_counts": assembly_counts,
            "billing_equivalent": False,
            "counting": {
                "method": "estimate_content_tokens",
                "basis": "ContextPart.content counted locally before provider request serialization",
            },
            "parts": context_trace_parts,
            "totals": {
                "estimated_tokens": context_total_tokens,
                "part_count": len(context_trace_parts),
            },
            "by_source": context_by_source,
            "by_type": context_by_type,
        }
        if "chat_history_messages" in context_by_type:
            context_token_trace["counting"]["history_opaque_replay_ciphertext"] = "excluded_from_local_estimate"

        return BuildContextResponse(
            final_text_prompt=final_text_prompt,
            history_messages=history_messages,
            history_metadata=history_metadata if history_metadata else None,
            pre_input_context=pre_input_context_content,
            user_prompt=user_prompt_content,
            late_context=late_context_content,
            system_prompt=system_prompt_content,
            context_token_trace=context_token_trace,
        )

    @staticmethod
    def _build_context_part_trace_metadata(metadata: Any) -> dict[str, Any]:
        if not isinstance(metadata, dict):
            return {}
        excluded_keys = {
            "content",
            "body",
            "payload",
            "raw",
            "result_payload",
            "text",
        }
        trace_metadata: dict[str, Any] = {}
        for key, value in metadata.items():
            normalized_key = str(key or "").strip()
            if not normalized_key or normalized_key in excluded_keys:
                continue
            if isinstance(value, (str, int, float, bool)) or value is None:
                if isinstance(value, str) and len(value) > 512:
                    trace_metadata[normalized_key] = value[:509] + "..."
                else:
                    trace_metadata[normalized_key] = value
                continue
            if isinstance(value, list):
                if len(value) <= 50 and all(
                    isinstance(item, (str, int, float, bool)) or item is None
                    for item in value
                ):
                    trace_metadata[normalized_key] = list(value)
                continue
            if isinstance(value, dict):
                nested = ContextBuilderResponseMixin._build_context_part_trace_metadata(value)
                if nested:
                    trace_metadata[normalized_key] = nested
        return trace_metadata

    def _render_xml_sections(self, entries: list[tuple[ContextPart, str]]) -> str:
        """ContextPart 엔트리를 공통 XML 구분자 포맷으로 렌더링합니다."""
        if not entries:
            return ""

        total = len(entries)
        rendered_sections: list[str] = []
        for order, (part, source) in enumerate(entries, start=1):
            rendered_sections.append(
                self.context_xml_renderer.render_section(
                    part_type=part.type,
                    source=source,
                    order=order,
                    total=total,
                    content=str(part.content),
                )
            )

        return "\n\n".join(rendered_sections)
