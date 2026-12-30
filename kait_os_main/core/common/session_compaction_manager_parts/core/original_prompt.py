"""Original user prompt and origin-request resolution for compaction summaries, including attachment metadata."""

# quality-gate: allow-any because=pure relocation from core/common/session_compaction_manager.py (2026-09-03); the compaction payload boundary is untyped upstream

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit, urlunsplit

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.payload_sanitizer import redact_sensitive_payload, sanitize_text_payload
from kait_os_main.core.common.session_compaction_manager_parts.core.actor_metadata import _HISTORY_ACTOR_PREFIX
from kait_os_main.core.common.session_compaction_runtime import is_compaction_summary_prompt_message
from kait_os_main.core.common.session_compaction_summary_prompt import (
    CompactionOriginRequest,
    extract_compaction_origin_request_from_summary_content,
    has_compaction_summary_content,
    is_eligible_preserved_compaction_origin_request,
    normalize_compaction_origin_request,
    normalize_compaction_original_user_prompt_text,
)
from kait_os_main.schemas.message import Message
from kait_os_main.utils.json_utils import safe_json_dumps
from kait_os_main.utils.logger import redact_sensitive_text

_ORIGINAL_PROMPT_ATTACHMENT_METADATA_LABEL = "[Attached content metadata]"


_ORIGINAL_PROMPT_ATTACHMENT_LIMIT = 12


def _sanitize_original_prompt_attachment_reference(value: Any) -> str:
    """Preserve endpoint identity while dropping URL credentials, query, and fragment."""
    reference = sanitize_text_payload(value, max_len=512).strip()
    if not reference or reference.startswith("[data-url"):
        return reference
    try:
        parsed = urlsplit(reference)
        hostname = parsed.hostname
        if hostname:
            rendered_host = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
            try:
                port = parsed.port
            except ValueError:
                port = None
            netloc = f"{rendered_host}:{port}" if port is not None else rendered_host
            reference = urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
        else:
            reference = urlunsplit((parsed.scheme, "", parsed.path, "", ""))
    except Exception:
        reference = reference.split("?", 1)[0].split("#", 1)[0]
    return redact_sensitive_text(reference)


def _original_prompt_attachment_reference_identity(value: Any) -> str:
    """Collapse temporary and promoted forms of the same internal attachment URL."""
    reference = str(value or "").strip()
    if not reference or reference.startswith("[data-url"):
        return reference
    try:
        parsed = urlsplit(reference)
        canonical_path = parsed.path.replace("/_preupload/", "/")
        return urlunsplit((parsed.scheme, parsed.netloc, canonical_path, "", ""))
    except Exception:
        return reference.replace("/_preupload/", "/")


def _is_temporary_original_prompt_attachment_reference(value: Any) -> bool:
    try:
        return "/_preupload/" in urlsplit(str(value or "")).path
    except Exception:
        return "/_preupload/" in str(value or "")


class OriginalPromptMixin:
    @classmethod
    def _normalize_original_prompt_attachment(cls, source: Any) -> dict[str, Any] | None:
        if not isinstance(source, dict):
            return None

        source_type = str(source.get("type") or source.get("kind") or "").strip().lower()
        mime = str(
            source.get("mime_type")
            or source.get("mime")
            or source.get("content_type")
            or source.get("media_type")
            or ""
        ).strip()
        filename = str(
            source.get("filename")
            or source.get("file_name")
            or source.get("name")
            or ""
        ).strip()
        image_payload = source.get("image_url") if isinstance(source.get("image_url"), dict) else {}
        reference = str(
            image_payload.get("url")
            or source.get("file_url")
            or source.get("audio_url")
            or source.get("video_url")
            or source.get("reference")
            or source.get("url")
            or source.get("path")
            or ""
        ).strip()

        attachment_type = source_type
        if source_type in {"image_url", "input_image"}:
            attachment_type = "image"
        elif source_type in {"audio_url", "input_audio"}:
            attachment_type = "audio"
        elif source_type in {"video_url", "input_video"}:
            attachment_type = "video"
        elif source_type in {"file_url", "input_file", "inline_data"}:
            attachment_type = "file"
        if mime.startswith("image/"):
            attachment_type = "image"
        elif mime.startswith("audio/"):
            attachment_type = "audio"
        elif mime.startswith("video/"):
            attachment_type = "video"
        elif mime and not attachment_type:
            attachment_type = "file"
        if attachment_type not in {"image", "audio", "video", "file"}:
            return None

        payload: dict[str, Any] = {"type": attachment_type}
        if filename:
            payload["filename"] = sanitize_text_payload(filename, max_len=240, preserve_semantic_text=True)
        if mime:
            payload["mime_type"] = sanitize_text_payload(mime, max_len=120, preserve_semantic_text=True)
        for key in ("attachment_id", "file_id", "asset_id"):
            value = str(source.get(key) or "").strip()
            if value:
                payload[key] = sanitize_text_payload(value, max_len=160, preserve_semantic_text=True)
        if reference:
            sanitized_reference = _sanitize_original_prompt_attachment_reference(reference)
            if sanitized_reference:
                payload["reference"] = sanitized_reference
        for output_key, source_keys in (
            ("size_bytes", ("size_bytes", "file_size", "size")),
            ("width", ("width",)),
            ("height", ("height",)),
        ):
            for source_key in source_keys:
                value = source.get(source_key)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    payload[output_key] = value
                    break
        detail = str(image_payload.get("detail") or source.get("detail") or "").strip()
        if detail:
            payload["detail"] = sanitize_text_payload(detail, max_len=40, preserve_semantic_text=True)
        if source_type == "inline_data" and "reference" not in payload:
            payload["inline_payload"] = "omitted"

        if len(payload) == 1:
            return None
        return payload

    @classmethod
    def _collect_original_prompt_attachment_metadata(
        cls,
        *,
        content: Any,
        metadata: Any = None,
    ) -> list[dict[str, Any]]:
        sources: list[Any] = []
        if isinstance(metadata, dict):
            attachments = metadata.get("attachments")
            if isinstance(attachments, list):
                sources.extend(attachments)
            segments = metadata.get("user_input_segments")
            if isinstance(segments, list):
                for segment in segments:
                    if not isinstance(segment, dict):
                        continue
                    if str(segment.get("type") or "").strip().lower() != "content":
                        continue
                    segment_content = segment.get("content")
                    if isinstance(segment_content, list):
                        sources.extend(segment_content)
                    elif isinstance(segment_content, dict):
                        sources.append(segment_content)
        if isinstance(content, list):
            sources.extend(content)
        elif isinstance(content, dict):
            sources.append(content)

        collected: list[dict[str, Any]] = []
        strong_identities: dict[str, int] = {}
        reference_identities: dict[str, set[int]] = {}
        strong_descriptor_indexes: dict[str, set[int]] = {}
        weak_descriptor_indexes: dict[str, int] = {}

        def _descriptor(item: dict[str, Any]) -> str:
            return "|".join(
                (
                    str(item.get("type") or ""),
                    str(item.get("filename") or ""),
                    str(item.get("mime_type") or ""),
                )
            )

        def _strong_aliases(item: dict[str, Any]) -> list[str]:
            return [
                f"{key}:{item[key]}"
                for key in ("attachment_id", "file_id", "asset_id")
                if item.get(key)
            ]

        def _reference_identity(item: dict[str, Any]) -> str:
            return _original_prompt_attachment_reference_identity(item.get("reference"))

        def _merge_into(index: int, item: dict[str, Any]) -> None:
            existing = collected[index]
            for key, value in item.items():
                if (
                    key == "reference"
                    and value
                    and _is_temporary_original_prompt_attachment_reference(existing.get(key))
                    and not _is_temporary_original_prompt_attachment_reference(value)
                ):
                    existing[key] = value
                    continue
                if key not in existing or existing.get(key) in (None, ""):
                    existing[key] = value

        def _register_identities(index: int, item: dict[str, Any]) -> None:
            for alias in _strong_aliases(item):
                strong_identities[alias] = index
            reference_identity = _reference_identity(item)
            if reference_identity:
                reference_identities.setdefault(reference_identity, set()).add(index)

        for source in sources:
            normalized = cls._normalize_original_prompt_attachment(source)
            if not normalized:
                continue
            descriptor = _descriptor(normalized)
            aliases = _strong_aliases(normalized)
            reference_identity = _reference_identity(normalized)
            matching_indexes = {
                strong_identities[alias]
                for alias in aliases
                if alias in strong_identities
            }
            if not matching_indexes and reference_identity:
                reference_matches = reference_identities.get(reference_identity, set())
                if aliases:
                    reference_matches = {
                        index
                        for index in reference_matches
                        if not _strong_aliases(collected[index])
                    }
                if len(reference_matches) == 1:
                    matching_indexes = set(reference_matches)
            if matching_indexes:
                existing_index = min(matching_indexes)
                _merge_into(existing_index, normalized)
                _register_identities(existing_index, collected[existing_index])
                continue

            if aliases:
                weak_index = weak_descriptor_indexes.pop(descriptor, None)
                if weak_index is not None:
                    _merge_into(weak_index, normalized)
                    _register_identities(weak_index, collected[weak_index])
                    strong_descriptor_indexes.setdefault(descriptor, set()).add(weak_index)
                    continue
            else:
                descriptor_matches = strong_descriptor_indexes.get(descriptor, set())
                if len(descriptor_matches) == 1:
                    _merge_into(next(iter(descriptor_matches)), normalized)
                    continue
                if len(descriptor_matches) > 1:
                    # The weak carrier cannot identify which distinct stable
                    # attachment it describes. Do not invent a third duplicate.
                    continue
                existing_index = weak_descriptor_indexes.get(descriptor)
                if existing_index is not None:
                    _merge_into(existing_index, normalized)
                    continue

            if len(collected) >= _ORIGINAL_PROMPT_ATTACHMENT_LIMIT:
                continue
            new_index = len(collected)
            collected.append(normalized)
            if aliases:
                _register_identities(new_index, normalized)
                strong_descriptor_indexes.setdefault(descriptor, set()).add(new_index)
            else:
                if reference_identity:
                    reference_identities.setdefault(reference_identity, set()).add(new_index)
                weak_descriptor_indexes[descriptor] = new_index
        return collected

    @classmethod
    def _render_original_user_prompt(cls, *, content: Any, metadata: Any = None) -> str:
        text = normalize_compaction_original_user_prompt_text(extract_text(content)).strip()
        if text.startswith(_HISTORY_ACTOR_PREFIX) and "]" in text:
            text = text.split("]", 1)[1].lstrip()
        attachments = cls._collect_original_prompt_attachment_metadata(
            content=content,
            metadata=metadata,
        )
        if not attachments:
            return text
        metadata_text = safe_json_dumps(
            redact_sensitive_payload(attachments),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        combined = "\n\n".join(
            part
            for part in (
                text,
                f"{_ORIGINAL_PROMPT_ATTACHMENT_METADATA_LABEL}\n{metadata_text}",
            )
            if part
        )
        return normalize_compaction_original_user_prompt_text(combined).strip()

    @classmethod
    def _build_origin_request(
        cls,
        *,
        content: Any,
        metadata: Any = None,
    ) -> CompactionOriginRequest | None:
        rendered = cls._render_original_user_prompt(content=content, metadata=metadata)
        if not rendered:
            return None
        actor = cls._trusted_calling_ai_actor(metadata)
        if actor is None:
            return CompactionOriginRequest(kind="human", content=rendered)
        return normalize_compaction_origin_request(
            {
                "kind": "calling_ai",
                "content": rendered,
                "actor_name": actor.get("name"),
                "actor_id": actor.get("id"),
                "actor_kind": actor.get("kind") or actor.get("type"),
                "actor_origin": actor.get("origin"),
            }
        )

    @classmethod
    def _is_eligible_preserved_origin_request(
        cls,
        origin_request: CompactionOriginRequest | None,
    ) -> bool:
        return is_eligible_preserved_compaction_origin_request(origin_request)

    @classmethod
    def _extract_latest_origin_request(
        cls,
        rows: list[tuple[int | None, str, Any]],
        *,
        candidate_items: list[dict[str, Any]] | None = None,
    ) -> CompactionOriginRequest | None:
        if candidate_items:
            for item in reversed(candidate_items):
                if str(item.get("role") or "").strip().lower() != "user":
                    continue
                metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
                if cls._is_runtime_internal_metadata(metadata):
                    continue
                content = item.get("content")
                summary_origin = extract_compaction_origin_request_from_summary_content(content)
                if cls._is_eligible_preserved_origin_request(summary_origin):
                    return summary_origin
                if has_compaction_summary_content(content):
                    continue
                trusted_actor = cls._trusted_calling_ai_actor(metadata)
                if cls._is_synthetic_history_actor_prompt(content) and trusted_actor is None:
                    continue
                origin_request = cls._build_origin_request(content=content, metadata=metadata)
                if origin_request:
                    return origin_request
            return None

        for _order, role, content in reversed(rows):
            if str(role or "").strip().lower() != "user":
                continue
            summary_origin = extract_compaction_origin_request_from_summary_content(content)
            if cls._is_eligible_preserved_origin_request(summary_origin):
                return summary_origin
            if has_compaction_summary_content(content):
                continue
            if cls._is_synthetic_history_actor_prompt(content):
                continue
            origin_request = cls._build_origin_request(content=content)
            if origin_request:
                return origin_request
        return None

    @classmethod
    def _extract_latest_preserved_summary_origin_request(
        cls,
        messages: list[Message],
    ) -> CompactionOriginRequest | None:
        for message in reversed(messages):
            if not is_compaction_summary_prompt_message(message):
                continue
            origin_request = extract_compaction_origin_request_from_summary_content(
                getattr(message, "content", [])
            )
            if cls._is_eligible_preserved_origin_request(origin_request):
                return origin_request
        return None

    @classmethod
    def _extract_latest_raw_origin_request(
        cls,
        messages: list[Message],
    ) -> CompactionOriginRequest | None:
        for message in reversed(messages):
            if str(getattr(message, "role", "") or "").strip().lower() != "user":
                continue
            if cls._is_runtime_internal_message(message):
                continue
            content = getattr(message, "content", [])
            if has_compaction_summary_content(content):
                continue
            metadata = getattr(message, "metadata", None)
            trusted_actor = cls._trusted_calling_ai_actor(metadata)
            if cls._is_synthetic_history_actor_prompt(content) and trusted_actor is None:
                continue
            origin_request = cls._build_origin_request(content=content, metadata=metadata)
            if origin_request:
                return origin_request
        return None

    @classmethod
    def _resolve_compaction_origin_request(
        cls,
        *,
        candidate_rows: list[tuple[int | None, str, Any]],
        history_window: list[Message],
        candidate_items: list[dict[str, Any]] | None = None,
        fallback_history_window: list[Message] | None = None,
    ) -> CompactionOriginRequest | None:
        raw_live_request = cls._extract_latest_raw_origin_request(history_window)
        if raw_live_request:
            return raw_live_request

        # Only raw ingress AFTER the latest canonical summary can supersede its
        # origin. Pre-summary fallback rows may describe a completed older task.
        fallback_window = fallback_history_window or []
        latest_summary = max(
            (index for index, message in enumerate(fallback_window)
             if is_compaction_summary_prompt_message(message)), default=-1,
        )
        fallback_current_request = cls._extract_latest_raw_origin_request(
            fallback_window[latest_summary + 1:]
        )
        if fallback_current_request:
            return fallback_current_request

        candidate_request = cls._extract_latest_origin_request(
            candidate_rows,
            candidate_items=candidate_items,
        )
        if candidate_request:
            return candidate_request

        preserved_request = cls._extract_latest_preserved_summary_origin_request(history_window)
        if preserved_request:
            return preserved_request

        # Repeated compaction normally carries the active request in the latest
        # summary wrapper. The unprojected runtime window is only a final repair
        # source and is subject to the same trusted actor/runtime guards. Prefer
        # a newer raw Owner ingress there, then recover the typed origin from the
        # latest runtime-owned completed summary when projection omitted it.
        fallback_window = fallback_history_window or []
        fallback_raw_request = cls._extract_latest_raw_origin_request(fallback_window)
        if fallback_raw_request:
            return fallback_raw_request
        return cls._extract_latest_preserved_summary_origin_request(fallback_window)

    @classmethod
    def _resolve_original_user_prompt(
        cls,
        *,
        candidate_rows: list[tuple[int | None, str, Any]],
        history_window: list[Message],
        candidate_items: list[dict[str, Any]] | None = None,
        fallback_history_window: list[Message] | None = None,
    ) -> str | None:
        """Compatibility shim returning only the selected active request text."""
        origin_request = cls._resolve_compaction_origin_request(
            candidate_rows=candidate_rows,
            history_window=history_window,
            candidate_items=candidate_items,
            fallback_history_window=fallback_history_window,
        )
        return origin_request.content if origin_request else None

    @classmethod
    def _normalize_active_prompt_identity(cls, value: Any) -> str:
        origin_request = normalize_compaction_origin_request(value)
        if not origin_request:
            return ""
        fields = (
            origin_request.kind,
            origin_request.actor_id or "",
            origin_request.actor_kind or "",
            origin_request.actor_origin or "",
            " ".join(origin_request.content.split()),
        )
        return "|".join(fields)

    @classmethod
    def _count_active_prompt_compactions(
        cls,
        messages: list[Message],
        active_origin_request: CompactionOriginRequest | str | None,
    ) -> int:
        prompt_identity = cls._normalize_active_prompt_identity(active_origin_request)
        if not prompt_identity:
            return 0
        count = 0
        for message in messages:
            if not is_compaction_summary_prompt_message(message):
                continue
            origin_request = extract_compaction_origin_request_from_summary_content(
                getattr(message, "content", [])
            )
            if cls._normalize_active_prompt_identity(origin_request) == prompt_identity:
                count += 1
        return count
