# 파일명: services/context_filters/user_prompt_filter.py
"""
UserPromptFilter - 사용자 입력을 풍부한 컨텍스트로 변환

✅ 리팩토링 완료:
- 실제 사용자 정보 표시 (이름, 세션 정보)
- 첨부파일 상세 정보
- 멀티모달 콘텐츠 세부 표시
- 입력 시간 및 메타데이터 포함
- ChatHistoryFilter와 일관된 포맷
"""

import asyncio
import logging
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.attachment_asset_uri import compact_attachment_asset_uri
from kait_os_main.core.common.attachment_parsing_policy import (
    MIN_ATTACHMENT_TEXT_LIMIT_CHARS,
    apply_attachment_text_limit,
    extract_url_hint_from_base64,
    extract_url_hint_from_text,
    extract_url_hints_from_text,
    is_url_hint_candidate,
    resolve_parser_key,
    should_parse_attachment,
    should_parse_text_url,
)
from kait_os_main.core.common.content import extract_text, reorder_image_like_parts_before_text, to_content_parts
from kait_os_main.core.common.timestamps import utc_now_iso
from kait_os_main.core.common.url_content_parser import parse_url_content
from kait_os_main.core.execution.executor_config_access import get_executor_config_value
from kait_os_main.db_models.user_executor_config import UserExecutorConfig
from kait_os_main.schemas.cognitive_architecture import ProcessorUnit
from kait_os_main.schemas.context import ContextPart

from kait_os_main.core.context.attachment_transport_limits import (
    AI_NETWORK_PARSED_ATTACHMENT_CHARS_DEFAULT,
    AI_NETWORK_PARSED_ATTACHMENT_CHARS_MAXIMUM,
)
from kait_os_main.core.common.handlers.multimodal import MultimodalHandler

from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.utils.text_truncation import truncate_text_middle

logger = logging.getLogger(__name__)


class UserPromptFilter(BaseContextFilter):
    """
    사용자 입력을 풍부한 컨텍스트로 변환하는 필터

    ChatHistoryFilter처럼 실제 사용자 정보와 상세 메타데이터를 포함합니다.
    필터 위치에 따라 컨텍스트에 배치되며, 풍부한 정보를 제공합니다.
    """
    filter_type = "user_prompt"

    @classmethod
    def requires_database_for(
        cls,
        *,
        pipeline_state: dict[str, Any],
        **_kwargs: Any,
    ) -> bool:
        """Only attachment/URL fallback without a config snapshot needs DB."""

        if not isinstance(pipeline_state, dict):
            return True
        if pipeline_state.get("_executor_config") is not None:
            return False

        parsed_input = pipeline_state.get("_parsed_input")
        attachments = pipeline_state.get("attachments", [])
        parsed_attachments = getattr(parsed_input, "attachments", None) if parsed_input is not None else None
        if (not isinstance(attachments, list) or not attachments) and isinstance(parsed_attachments, list):
            attachments = parsed_attachments

        original_input = pipeline_state.get("original_user_input")
        parsed_text = str(getattr(parsed_input, "text", "") or "") if parsed_input is not None else ""
        input_text = parsed_text or (extract_text(original_input) if original_input else "")
        has_url_candidate = bool(input_text and ("http://" in input_text or "https://" in input_text))
        return bool(attachments or has_url_candidate)

    def __init__(self, db_connection):
        super().__init__(db_connection)

    @staticmethod
    def _content_has_media_parts(content_parts: list[dict[str, Any]]) -> bool:
        for part in content_parts:
            if not isinstance(part, dict):
                continue
            part_type = str(part.get("type") or "")
            if part_type in {"image", "image_url", "audio", "audio_url", "video", "video_url"}:
                return True
            if part_type == "inline_data":
                mime = str(part.get("mime_type") or part.get("mime") or "")
                if mime.startswith("image/") or mime.startswith("audio/") or mime.startswith("video/"):
                    return True
        return False

    @staticmethod
    def _attachment_is_media(attachment: Any) -> bool:
        mime = ""
        if hasattr(attachment, "mime"):
            mime = str(getattr(attachment, "mime") or getattr(attachment, "mime_type") or "")
        elif isinstance(attachment, dict):
            mime = str(attachment.get("mime") or attachment.get("mime_type") or "")
        return mime.startswith("image/") or mime.startswith("audio/") or mime.startswith("video/")

    @staticmethod
    def _compact_attachment_asset_uri(value: str) -> str:
        """Return one model-safe durable handle for a persisted user attachment."""
        return compact_attachment_asset_uri(value)

    @staticmethod
    def _build_media_attachment_metadata_parts(attachments: list[Any]) -> list[dict[str, Any]]:
        lines: list[str] = []
        seen: set[tuple[str, str, str, str]] = set()

        for idx, attachment in enumerate(attachments):
            if hasattr(attachment, "filename"):
                filename = str(getattr(attachment, "filename") or "").strip()
                mime = str(getattr(attachment, "mime") or getattr(attachment, "mime_type") or "").strip()
                raw_url = str(getattr(attachment, "url", "") or getattr(attachment, "reference", "") or "")
                content_base64 = str(getattr(attachment, "content_base64", "") or "")
            elif isinstance(attachment, dict):
                filename = str(attachment.get("filename") or attachment.get("file_name") or "").strip()
                mime = str(attachment.get("mime") or attachment.get("mime_type") or "").strip()
                raw_url = str(attachment.get("url") or attachment.get("reference") or "")
                content_base64 = str(attachment.get("content_base64") or "")
            else:
                continue

            url = UserPromptFilter._normalize_hint_url(raw_url)
            if url and not UserPromptFilter._is_model_actionable_source_url(url):
                url = ""

            asset_uri = UserPromptFilter._compact_attachment_asset_uri(raw_url)
            if not url and is_url_hint_candidate(filename, mime):
                url = UserPromptFilter._normalize_hint_url(
                    extract_url_hint_from_base64(content_base64) or ""
                )
                if url and not UserPromptFilter._is_model_actionable_source_url(url):
                    url = ""

            if not (filename or mime or url or asset_uri):
                continue

            if mime.startswith("image/"):
                kind = "image"
            elif mime.startswith("audio/"):
                kind = "audio"
            elif mime.startswith("video/"):
                kind = "video"
            elif url and is_url_hint_candidate(filename, mime):
                kind = "link"
            else:
                kind = "media"

            key = (filename, mime, url, asset_uri)
            if key in seen:
                continue
            seen.add(key)

            resolved_filename = filename or f"{kind}_{idx + 1}"
            line = f"- {kind}: filename={resolved_filename}"
            if mime:
                line += f", mime={mime}"
            if url:
                line += f", url={url}"

            if asset_uri:
                line += f", asset_uri={asset_uri}"
            lines.append(line)

        if not lines:
            return []

        return [
            {
                "type": "text",
                "text": "\n\n--- 📎 Media Metadata ---\n" + "\n".join(lines),
            }
        ]

    @staticmethod
    def _normalize_hint_url(value: str) -> str:
        normalized = value.strip()
        if not normalized:
            return ""
        if normalized.startswith("data:"):
            return ""
        if len(normalized) > 512:
            return " ".join(truncate_text_middle(normalized, max_chars=512).split())
        return normalized

    @staticmethod
    def _is_model_actionable_source_url(value: str) -> bool:
        """Return whether a source hint is safe and actionable in model-visible text."""

        normalized = str(value or "").strip().lower()
        return normalized.startswith(("https://", "http://"))

    @classmethod
    def _sanitize_model_visible_attachment_parts(
        cls,
        parts: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        sanitized_parts: list[dict[str, Any]] = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if str(part.get("type") or "").strip().lower() != "text":
                sanitized_parts.append(part)
                continue

            text = str(part.get("text") or "")
            lines = text.splitlines()
            sanitized_lines = [
                line
                for line in lines
                if not (
                    line.strip().startswith("📍 URL:")
                    and not cls._is_model_actionable_source_url(
                        line.strip().partition("📍 URL:")[2].strip()
                    )
                )
            ]
            sanitized_part = dict(part)
            sanitized_part["text"] = "\n".join(sanitized_lines)
            sanitized_parts.append(sanitized_part)
        return sanitized_parts

    @staticmethod
    def _collect_attachment_url_hints(attachments: list[Any]) -> set[str]:
        hints: set[str] = set()
        for attachment in attachments or []:
            if isinstance(attachment, dict):
                filename = str(attachment.get("filename") or attachment.get("file_name") or "")
                mime = str(attachment.get("mime") or attachment.get("mime_type") or "")
                url_value = str(attachment.get("url") or attachment.get("reference") or "")
                content_base64 = str(attachment.get("content_base64") or "")
            else:
                filename = str(getattr(attachment, "filename", "") or "")
                mime = str(getattr(attachment, "mime", "") or getattr(attachment, "mime_type", "") or "")
                url_value = str(getattr(attachment, "url", "") or getattr(attachment, "reference", "") or "")
                content_base64 = str(getattr(attachment, "content_base64", "") or "")

            url_hint = extract_url_hint_from_text(url_value)
            if not url_hint and is_url_hint_candidate(filename, mime):
                url_hint = extract_url_hint_from_base64(content_base64)
            if url_hint:
                hints.add(url_hint)
        return hints

    @staticmethod
    def _normalize_parsed_attachment_entry(item: Any, *, fallback_index: int) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None

        raw_index = item.get("attachment_index")
        attachment_index = raw_index if isinstance(raw_index, int) and raw_index >= 0 else fallback_index

        filename_raw = item.get("filename")
        filename = str(filename_raw).strip() if filename_raw else ""
        if not filename:
            filename = f"attachment_{attachment_index + 1}"

        status_raw = str(item.get("status") or "completed").strip().lower()
        status = status_raw if status_raw in {"completed", "skipped", "error"} else "completed"

        parsed_text_raw = item.get("parsed_text")
        parsed_text = parsed_text_raw if isinstance(parsed_text_raw, str) else ""

        raw_char_count = item.get("char_count")
        char_count = raw_char_count if isinstance(raw_char_count, int) and raw_char_count >= 0 else len(parsed_text)

        normalized: dict[str, Any] = {
            "attachment_index": attachment_index,
            "filename": filename,
            "status": status,
            "parsed_text": parsed_text,
            "char_count": char_count,
            "truncated": bool(item.get("truncated", False)),
        }

        skip_reason = item.get("skip_reason")
        if isinstance(skip_reason, str) and skip_reason:
            normalized["skip_reason"] = skip_reason

        url = item.get("url")
        if isinstance(url, str) and url:
            normalized["url"] = url

        mime = item.get("mime")
        if isinstance(mime, str) and mime:
            normalized["mime"] = mime

        parser_name = item.get("parser") or item.get("parser_used")
        if isinstance(parser_name, str) and parser_name:
            normalized["parser"] = parser_name

        return normalized

    @classmethod
    def _merge_parsed_attachment_history(
        cls,
        *,
        existing: list[Any] | None,
        incoming: list[Any] | None,
    ) -> list[dict[str, Any]]:
        merged: list[dict[str, Any]] = []
        seen: set[tuple[int, str, str, str, int]] = set()

        def append_entries(entries: list[Any] | None):
            if not isinstance(entries, list):
                return
            for idx, item in enumerate(entries):
                normalized = cls._normalize_parsed_attachment_entry(item, fallback_index=idx)
                if normalized is None:
                    continue
                dedup_key = (
                    int(normalized.get("attachment_index", idx)),
                    str(normalized.get("filename") or ""),
                    str(normalized.get("status") or "completed"),
                    str(normalized.get("url") or ""),
                    int(normalized.get("char_count") or 0),
                )
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                merged.append(normalized)

        append_entries(existing)
        append_entries(incoming)
        return merged

    @classmethod
    def _record_parsed_attachments(
        cls,
        *,
        pipeline_state: dict[str, Any],
        parsed_history: list[Any],
    ) -> None:
        if not parsed_history:
            return

        existing_pipeline = pipeline_state.get("parsed_attachments")
        execution_ctx = pipeline_state.get("_execution_context")
        existing_context = (
            getattr(execution_ctx, "parsed_attachments", None)
            if execution_ctx is not None and hasattr(execution_ctx, "parsed_attachments")
            else None
        )

        merged = cls._merge_parsed_attachment_history(
            existing=existing_pipeline if isinstance(existing_pipeline, list) else existing_context,
            incoming=parsed_history,
        )
        if not merged:
            return

        pipeline_state["parsed_attachments"] = [dict(item) for item in merged]
        if execution_ctx is not None and hasattr(execution_ctx, "parsed_attachments"):
            execution_ctx.parsed_attachments = [dict(item) for item in merged]

    @classmethod
    def _build_delegated_attachment_executor_config(
        cls,
        *,
        executor_config: UserExecutorConfig | None,
        attachments: list[Any],
        request_metadata: dict[str, Any] | None = None,
    ) -> Any:
        """Project explicit delegated work inputs independently of parser preferences.

        Parser toggles control passive user-upload ingestion. An attachment explicitly
        named in an AI Network delegation is part of the worker's task contract, so a
        disabled per-user parser toggle must not silently remove that current-turn
        input. Preserve all other custom settings, including text limits, and enable
        only the parser keys required by the delegated attachments.
        """

        raw_custom_settings = (
            get_executor_config_value(executor_config, "custom_settings")
            if executor_config is not None
            else None
        )
        custom_settings = dict(raw_custom_settings) if isinstance(raw_custom_settings, dict) else {}
        raw_parser_settings = custom_settings.get("parser_settings")
        parser_settings = dict(raw_parser_settings) if isinstance(raw_parser_settings, dict) else {}

        for attachment in attachments:
            if isinstance(attachment, dict):
                filename = str(attachment.get("filename") or attachment.get("file_name") or "")
                mime = str(attachment.get("mime") or attachment.get("mime_type") or "")
                url_value = str(attachment.get("url") or attachment.get("reference") or "")
                content_base64 = str(attachment.get("content_base64") or "")
            else:
                filename = str(getattr(attachment, "filename", "") or "")
                mime = str(getattr(attachment, "mime", "") or getattr(attachment, "mime_type", "") or "")
                url_value = str(getattr(attachment, "url", "") or getattr(attachment, "reference", "") or "")
                content_base64 = str(getattr(attachment, "content_base64", "") or "")

            url_hint = extract_url_hint_from_text(url_value)
            if not url_hint and is_url_hint_candidate(filename, mime):
                url_hint = extract_url_hint_from_base64(content_base64)
            parser_key = resolve_parser_key(filename, mime, url_hint=url_hint)
            if parser_key:
                parser_settings[parser_key] = True

        document_count = sum(
            1
            for attachment in attachments
            if not cls._attachment_is_media(attachment)
        )
        if document_count > 0:
            delegation = request_metadata.get("delegation") if isinstance(request_metadata, dict) else None
            transport = delegation.get("attachment_transport") if isinstance(delegation, dict) else None
            aggregate_max_chars = (
                transport.get("max_parsed_attachment_chars")
                if isinstance(transport, dict)
                else None
            )
            if isinstance(aggregate_max_chars, bool):
                aggregate_max_chars = AI_NETWORK_PARSED_ATTACHMENT_CHARS_DEFAULT
            else:
                try:
                    aggregate_max_chars = int(aggregate_max_chars)
                except (TypeError, ValueError):
                    aggregate_max_chars = AI_NETWORK_PARSED_ATTACHMENT_CHARS_DEFAULT
            if not (
                MIN_ATTACHMENT_TEXT_LIMIT_CHARS
                <= aggregate_max_chars
                <= AI_NETWORK_PARSED_ATTACHMENT_CHARS_MAXIMUM
            ):
                raise ValueError(
                    "Delegated parsed attachment cap is outside the supported policy range."
                )
            max_parseable_document_count = (
                aggregate_max_chars // MIN_ATTACHMENT_TEXT_LIMIT_CHARS
            )
            if document_count > max_parseable_document_count:
                raise ValueError(
                    "Delegated parsed attachment cap cannot safely represent "
                    f"{document_count} document(s) without exceeding the aggregate limit."
                )
            per_document_limit = aggregate_max_chars // document_count
            raw_attachment_parsing = custom_settings.get("attachment_parsing")
            attachment_parsing = (
                dict(raw_attachment_parsing)
                if isinstance(raw_attachment_parsing, dict)
                else {}
            )
            current_limit = attachment_parsing.get("max_chars")
            try:
                current_limit = int(current_limit)
            except (TypeError, ValueError):
                current_limit = None
            if current_limit is None or current_limit < MIN_ATTACHMENT_TEXT_LIMIT_CHARS:
                effective_limit = per_document_limit
            else:
                effective_limit = min(current_limit, per_document_limit)
            attachment_parsing["max_chars"] = effective_limit
            attachment_parsing["max_output_chars"] = effective_limit
            custom_settings["attachment_parsing"] = attachment_parsing

        custom_settings["parser_settings"] = parser_settings
        return SimpleNamespace(custom_settings=custom_settings)

    async def _get_executor_config(self, user_id: UUID | None) -> UserExecutorConfig | None:
        """데이터베이스에서 사용자 executor config를 조회합니다."""
        if not user_id or not isinstance(self.db, AsyncSession):
            return None
        try:
            if isinstance(user_id, str):
                user_id = UUID(user_id)
            result = await self.db.execute(select(UserExecutorConfig).where(UserExecutorConfig.user_id == user_id))
            return result.scalar_one_or_none()
        except Exception as e:
            logger.warning(f"[UserPromptFilter] Failed to get executor config: {e}")
            return None

    async def _parse_text_urls(
        self,
        *,
        original_input: Any,
        persist_attachments: bool,
        executor_config: UserExecutorConfig | None,
        attachment_index_offset: int,
        exclude_urls: set[str] | None = None,
        max_concurrency: int = 3,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """본문 텍스트 내 URL(YouTube/웹문서)을 파싱해 컨텍스트 파트로 확장한다."""
        if not persist_attachments:
            return [], []

        text_value = extract_text(original_input)
        urls = extract_url_hints_from_text(text_value, max_urls=5)
        if exclude_urls:
            urls = [url for url in urls if url not in exclude_urls]
        if not urls:
            return [], []

        custom_settings = get_executor_config_value(executor_config, "custom_settings") if executor_config else None
        semaphore = asyncio.Semaphore(max(1, min(max_concurrency, 5)))

        async def _parse_one(idx: int, url: str) -> tuple[int, dict[str, Any], dict[str, Any]] | None:
            entry_index = attachment_index_offset + idx
            if not should_parse_text_url(
                persist_attachments=persist_attachments,
                custom_settings=custom_settings,
                url_hint=url,
            ):
                return None

            status = "completed"
            async with semaphore:
                try:
                    parsed_text, _mime_hint = await asyncio.wait_for(
                        asyncio.to_thread(parse_url_content, url),
                        timeout=30.0,
                    )
                    parsed_text = (parsed_text or "").strip()
                    if not parsed_text:
                        status = "error"
                        parsed_text = "[URL parsing returned empty content]"
                except asyncio.TimeoutError:
                    status = "error"
                    parsed_text = "[URL parsing timeout]"
                except Exception as exc:
                    status = "error"
                    parsed_text = f"[URL parsing failed] {exc}"

            parsed_text, truncated = apply_attachment_text_limit(parsed_text, custom_settings=custom_settings)
            return (
                idx,
                {"type": "text", "text": f"\n\n--- 🔗 URL {idx + 1}: {url} ---\n{parsed_text}"},
                {
                    "filename": url,
                    "parsed_text": parsed_text,
                    "char_count": len(parsed_text),
                    "attachment_index": entry_index,
                    "status": status,
                    "url": url,
                    "truncated": truncated,
                    "parser": "url_parser",
                    "mime": "text/plain",
                },
            )

        tasks = [asyncio.create_task(_parse_one(idx, url)) for idx, url in enumerate(urls)]
        results = [item for item in await asyncio.gather(*tasks) if item is not None]
        results.sort(key=lambda item: item[0])

        parsed_parts = [part for _, part, _ in results if isinstance(part, dict) and part]
        parsed_history = [history for _, _, history in results]
        return parsed_parts, parsed_history

    # _process_attachments_concurrent 및 관련 헬퍼 메서드들은 MultimodalHandler로 이관되어 제거됨

    async def apply(self, processor: ProcessorUnit, pipeline_state: dict[str, Any]) -> list[ContextPart]:
        """
        Processes the current user input and returns it as a structured ContextPart.
        This is the modern, refactored way, similar to ChatHistoryFilter.

        NOTE: Filter activation is controlled by presence in perception_pipeline.
        No need to check context_visibility - if this filter is called, it should run.
        """
        logger.debug("[UserPromptFilter] Applying modern filter logic.")

        # ✅ 수정: 'original_user_input'을 참조하여 항상 원본 사용자 메시지를 가져옵니다.
        original_input = pipeline_state.get("original_user_input")
        parsed_input = pipeline_state.get("_parsed_input")

        attachments = pipeline_state.get("attachments", [])
        parsed_attachments = getattr(parsed_input, "attachments", None) if parsed_input is not None else None
        if (not isinstance(attachments, list) or len(attachments) == 0) and isinstance(parsed_attachments, list):
            attachments = parsed_attachments

        parsed_text = str(getattr(parsed_input, "text", "") or "") if parsed_input is not None else ""

        # 텍스트가 없어도 첨부파일이 있으면 프롬프트 생성
        if not original_input and not parsed_text and not attachments:
            return []

        input_text = parsed_text or (extract_text(original_input) if original_input else "")
        has_url_candidate = bool(input_text and ("http://" in input_text or "https://" in input_text))

        executor_config: UserExecutorConfig | None = None
        persist_attachments = True
        preloaded_executor_config = pipeline_state.get("_executor_config")
        if preloaded_executor_config is not None:
            executor_config = preloaded_executor_config
            preloaded_persist_attachments = get_executor_config_value(executor_config, "persist_attachments")
            if isinstance(preloaded_persist_attachments, bool):
                persist_attachments = preloaded_persist_attachments

        if attachments or has_url_candidate:
            # 첨부 또는 URL 입력이 있으면 사용자별 파싱 정책 조회
            if executor_config is None:
                user_id = pipeline_state.get("user_id")
                executor_config = await self._get_executor_config(user_id)
                resolved_persist_attachments = get_executor_config_value(executor_config, "persist_attachments")
                if isinstance(resolved_persist_attachments, bool):
                    persist_attachments = resolved_persist_attachments

        # Convert the raw input into a structured list of content parts (UCF)
        content_source = original_input if original_input is not None else parsed_text
        content_parts = to_content_parts(content_source) if content_source else []
        if not content_parts and parsed_text:
            content_parts = [{"type": "text", "text": parsed_text}]

        # ✅ 첨부파일에서 이미 파싱된 텍스트 추출
        attachment_texts = []
        attachments_for_prompt = attachments
        skipped_media_attachments: list[Any] = []

        if attachments and self._content_has_media_parts(content_parts):
            skipped_media_attachments = [att for att in attachments if self._attachment_is_media(att)]
            attachments_for_prompt = [att for att in attachments if not self._attachment_is_media(att)]
            skipped_media_count = len(attachments) - len(attachments_for_prompt)
            if skipped_media_count > 0:
                logger.info(
                    "[UserPromptFilter] Skipping %d media attachment(s) already represented in content parts",
                    skipped_media_count,
                )
                attachment_texts.extend(self._build_media_attachment_metadata_parts(skipped_media_attachments))

        # Keep source identity model-visible even when URL-like attachments are
        # represented by parsed text or another content part.  A parser/read-model
        # metadata row alone does not prove that the current model can identify the
        # source it may later need to cite or delegate.
        source_metadata_attachments = [
            att
            for att in attachments_for_prompt
            if not self._attachment_is_media(att)
        ]
        attachment_texts.extend(self._build_media_attachment_metadata_parts(source_metadata_attachments))

        attachment_task: asyncio.Task | None = None
        url_task: asyncio.Task | None = None
        parsed_history_to_record: list[dict[str, Any]] = []

        request_metadata = pipeline_state.get("request_metadata")
        delegated_attachments = (
            isinstance(request_metadata, dict)
            and (
                str(request_metadata.get("source") or "").strip().lower() == "agent_delegate_tool"
                or isinstance(request_metadata.get("delegation"), dict)
            )
        )
        should_process_attachments = bool(
            attachments_for_prompt and (persist_attachments or delegated_attachments)
        )
        if should_process_attachments:
            logger.info(
                "[UserPromptFilter] Processing %d attachments via MultimodalHandler%s...",
                len(attachments_for_prompt),
                " (delegation override)" if delegated_attachments and not persist_attachments else "",
            )
            attachment_executor_config = executor_config
            if delegated_attachments:
                attachment_executor_config = self._build_delegated_attachment_executor_config(
                    executor_config=executor_config,
                    attachments=attachments_for_prompt,
                    request_metadata=request_metadata,
                )
            attachment_task = asyncio.create_task(
                MultimodalHandler.process_attachments(
                    attachments_for_prompt,
                    pipeline_state=pipeline_state,
                    executor_config=attachment_executor_config,
                    persist_attachments=True,
                    processor=processor,
                )
            )

        if has_url_candidate and persist_attachments:
            logger.info("[UserPromptFilter] Processing URLs embedded in user text...")
            excluded_urls = self._collect_attachment_url_hints(attachments_for_prompt)
            raw_url_parse_concurrency = pipeline_state.get("url_parse_concurrency", 3)
            try:
                parsed_url_parse_concurrency = int(raw_url_parse_concurrency)
            except Exception:
                parsed_url_parse_concurrency = 3
            url_parse_concurrency = max(1, min(parsed_url_parse_concurrency, 5))
            url_task = asyncio.create_task(
                self._parse_text_urls(
                    original_input=input_text,
                    persist_attachments=persist_attachments,
                    executor_config=executor_config,
                    attachment_index_offset=len(attachments or []),
                    exclude_urls=excluded_urls,
                    max_concurrency=url_parse_concurrency,
                )
            )

        if attachment_task is not None:
            try:
                processed_attachment_texts, parsed_attachment_history = await attachment_task
                attachment_texts.extend(
                    self._sanitize_model_visible_attachment_parts(processed_attachment_texts)
                )
                if isinstance(parsed_attachment_history, list):
                    parsed_history_to_record.extend(parsed_attachment_history)
            except Exception as exc:
                logger.warning("[UserPromptFilter] Attachment processing task failed: %s", exc)

        if url_task is not None:
            try:
                url_texts, url_parsed_history = await url_task
                attachment_texts.extend(url_texts)
                if isinstance(url_parsed_history, list):
                    parsed_history_to_record.extend(url_parsed_history)
            except Exception as exc:
                logger.warning("[UserPromptFilter] URL parsing task failed: %s", exc)

        self._record_parsed_attachments(
            pipeline_state=pipeline_state,
            parsed_history=parsed_history_to_record,
        )

        # 최종 콘텐츠 조합
        if not content_parts:
            # 텍스트 없이 첨부파일만 있는 경우
            final_content = [{"type": "text", "text": "[Attachment only - no text input]\n"}] + attachment_texts
        else:
            # 텍스트 + 첨부파일
            final_content = content_parts + attachment_texts

        final_content = reorder_image_like_parts_before_text(final_content)

        if not final_content:
            return []

        metadata = {
            "source": "UserPromptFilter",
            "source_filter": "user_prompt_filter",
            "timestamp": utc_now_iso(),
        }

        logger.info("[UserPromptFilter] Returning structured user prompt with %s parts.", len(final_content))

        return [ContextPart(type="user_prompt", content=final_content, metadata=metadata)]
