from __future__ import annotations

import re

from typing import Any

from kait_os_main.core.common.attachment_asset_uri import compact_attachment_asset_uri
from kait_os_main.core.common.content import to_content_parts
from kait_os_main.core.common.enums import SegmentType
from kait_os_main.core.common.message_actor import get_actor_metadata, get_ingress_payload_metadata
from kait_os_main.core.common.segment_registry import normalize_segment_type
from kait_os_main.core.context.message_timestamps import TIMING_SECTION

_HISTORY_ACTOR_PREFIX = "[history_actor "
_USER_INPUT_BLOCK_RE = re.compile(
    r"<user_input\b[^>]*>(?P<body>.*?)</user_input>",
    flags=re.IGNORECASE | re.DOTALL,
)
_INGRESS_ACTOR_TAG_RE = re.compile(r"\s*<ingress_actor\b[^>]*/>\s*", flags=re.IGNORECASE | re.DOTALL)
_TIME_BLOCK_RE = re.compile(r"\s*<time\b[^>]*>.*?</time>\s*", flags=re.IGNORECASE | re.DOTALL)
_RUNTIME_PLANNING_STATE_RE = re.compile(
    r"\s*<runtime_planning_state\b[^>]*>.*?</runtime_planning_state>\s*",
    flags=re.IGNORECASE | re.DOTALL,
)


def extract_attachment_parse_results(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []

    standalone = metadata.get("attachment_parse_results")
    if isinstance(standalone, list):
        for item in standalone:
            if isinstance(item, dict):
                results.append(item)

    user_segments = metadata.get("user_input_segments")
    if isinstance(user_segments, list):
        for segment in user_segments:
            if not isinstance(segment, dict):
                continue
            if normalize_segment_type(segment.get("type")) != "attachment_parse_result":
                continue
            content = segment.get("content")
            if not isinstance(content, list):
                continue
            for item in content:
                if isinstance(item, dict):
                    results.append(item)

    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(results):
        filename = str(item.get("filename") or "unknown")
        status = str(item.get("status") or "completed")
        url = str(item.get("url") or "")
        attachment_index = item.get("attachment_index")
        index_key = str(attachment_index) if isinstance(attachment_index, int) else str(idx)
        key = f"{index_key}|{filename}|{status}|{url}"
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def _strip_current_input_runtime_text(text: str) -> str:
    cleaned = str(text or "")
    if not cleaned:
        return ""

    stripped = cleaned.strip()
    if stripped in {"<user_input>", "</user_input>"}:
        return ""

    user_input_matches = [match.group("body").strip() for match in _USER_INPUT_BLOCK_RE.finditer(cleaned)]
    if user_input_matches:
        cleaned = "\n".join(match for match in user_input_matches if match)
    else:
        cleaned = _USER_INPUT_BLOCK_RE.sub(lambda match: match.group("body").strip(), cleaned)

    previous = None
    while cleaned and cleaned != previous:
        previous = cleaned
        cleaned = _INGRESS_ACTOR_TAG_RE.sub(" ", cleaned)
        cleaned = _TIME_BLOCK_RE.sub(" ", cleaned)
        cleaned = _RUNTIME_PLANNING_STATE_RE.sub(" ", cleaned)

    # The historical user payload is not a summary. Preserve its exact spacing
    # unless we actually removed a legacy runtime wrapper. In particular, do
    # not turn code, Markdown, or multiline input into a different prefix.
    return cleaned.strip() if cleaned != text else cleaned


_REQUEST_SUFFIX_BLOCK_RE = re.compile(
    rf"\s*<(?P<tag>late_context|unchecked_generate_tasks|unchecked_delegated_workers|{TIMING_SECTION})"
    r"\b[^>]*>.*?</(?P=tag)>\s*",
    flags=re.IGNORECASE | re.DOTALL,
)


_MESSAGE_RECEIVED_AT_RE = re.compile(
    r'\s*<kait_message_metadata received_at="\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z"\s*/>\s*'
)


def _is_request_suffix_part(part: Any) -> bool:
    text = _standalone_text(part)
    return text is not None and any(
        pattern.fullmatch(text)
        for pattern in (
            _REQUEST_SUFFIX_BLOCK_RE, _INGRESS_ACTOR_TAG_RE, _TIME_BLOCK_RE,
            _RUNTIME_PLANNING_STATE_RE, _MESSAGE_RECEIVED_AT_RE,
        )
    )


def _standalone_text(part: Any) -> str | None:
    if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
        return part["text"]
    return None


def strip_current_input_envelope_from_history_parts(content_parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove transient current-input wrappers from persisted history content.

    Actor/source/time remain available through message metadata/history actor
    rendering.  The literal ``<user_input>`` envelope is admission-time state and
    must not be replayed as historical user content.
    """

    # The builder emits the two delimiters as distinct parts, followed by
    # request-scoped context. Strip only recognized suffix blocks in that shape;
    # preserve opaque/unknown parts and never scan the enclosed user payload.
    if content_parts and _standalone_text(content_parts[0]) == "<user_input>":
        for index in range(len(content_parts) - 1, 0, -1):
            if _standalone_text(content_parts[index]) == "</user_input>":
                suffix = [part for part in content_parts[index + 1 :] if not _is_request_suffix_part(part)]
                return [*content_parts[1:index], *suffix]

    stripped_parts: list[dict[str, Any]] = []
    for part in content_parts:
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "text":
            stripped_parts.append(part)
            continue

        next_text = _strip_current_input_runtime_text(str(part.get("text") or ""))
        if not next_text:
            continue
        next_part = dict(part)
        next_part["text"] = next_text
        stripped_parts.append(next_part)
    return stripped_parts


def extract_user_content_parts_from_segments(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    user_segments = metadata.get("user_input_segments")
    if not isinstance(user_segments, list):
        return []

    extracted: list[dict[str, Any]] = []
    for segment in user_segments:
        if not isinstance(segment, dict):
            continue
        if normalize_segment_type(segment.get("type")) != SegmentType.CONTENT.value:
            continue

        segment_content = segment.get("content")
        for part in to_content_parts(segment_content):
            if isinstance(part, dict):
                extracted.append(part)
    return extracted


def inject_user_attachment_parse_results(
    *,
    content_parts: list[dict[str, Any]],
    metadata: dict[str, Any],
) -> list[dict[str, Any]]:
    parse_results = extract_attachment_parse_results(metadata)
    if not parse_results:
        return content_parts

    injected_parts = list(content_parts)
    for idx, result in enumerate(parse_results):
        if not isinstance(result, dict):
            continue

        filename = str(result.get("filename") or "unknown")
        status = str(result.get("status") or "completed")
        parsed_text_raw = result.get("parsed_text")
        parsed_text = parsed_text_raw if isinstance(parsed_text_raw, str) else ""
        char_count = result.get("char_count")
        if not isinstance(char_count, int) or char_count < 0:
            char_count = len(parsed_text)

        url = result.get("url")
        model_url = compact_attachment_asset_uri(url) or url if isinstance(url, str) else ""
        url_line = f"\nURL: {model_url}" if model_url else ""
        parser_name = result.get("parser")
        parser_line = f"\nParser: {parser_name}" if isinstance(parser_name, str) and parser_name else ""
        truncated = bool(result.get("truncated", False))
        truncated_line = "\nTruncated: true" if truncated else ""

        if status == "completed" and not parsed_text.strip() and char_count <= 0:
            # Legacy rows may still contain empty completed parse-result entries for
            # media-only attachments. They add no semantic text and should not mint a
            # synthetic history text block on rebuild.
            continue

        if status == "completed":
            body = parsed_text if parsed_text else "[No parsed text]"
        else:
            body = parsed_text if parsed_text else f"[{status}]"

        text_block = (
            f"\n\n--- 📎 Attachment Parse {idx + 1}: {filename} ({status}) ---"
            f"{url_line}{parser_line}{truncated_line}\n"
            f"{body}"
        )
        injected_parts.append({"type": "text", "text": text_block})

    return injected_parts


def build_user_actor_identity_prefix(
    metadata: dict[str, Any],
    *,
    include_owner: bool = False,
) -> str | None:
    actor = get_actor_metadata(metadata)
    payload = get_ingress_payload_metadata(metadata)
    if not isinstance(actor, dict):
        return None

    actor_kind = str(actor.get("kind") or "").strip().lower()
    if actor_kind == "":
        return None
    if actor_kind == "owner_user" and not include_owner:
        # owner_user는 role=user 자체로 구분되므로 기본은 생략한다.
        return None

    fields = [f"kind={actor_kind}"]
    payload_kind = str(payload.get("payload_kind") or "").strip().lower() if isinstance(payload, dict) else ""
    if payload_kind:
        fields.append(f"payload={payload_kind}")
    if isinstance(payload, dict) and payload.get("synthetic") is True:
        fields.append("synthetic=true")

    source = str(metadata.get("source") or "").strip().lower()
    if source == "delegation_worker_completion_report":
        actor_origin = str(actor.get("origin") or "").strip().lower()
        if actor_origin:
            fields.append(f"origin={actor_origin}")
        ticket_id = str(metadata.get("ticket_id") or metadata.get("worker_execution_id") or "").strip()
        if ticket_id:
            fields.append(f"ticket_id={ticket_id}")
        result_delivery = metadata.get("result_delivery")
        if isinstance(result_delivery, dict):
            delivery_surface = str(result_delivery.get("expected_primary_surface") or "").strip()
            if delivery_surface:
                fields.append(f"delivery_surface={delivery_surface}")
        report_kind = str(metadata.get("completion_report_kind") or "").strip()
        if report_kind:
            fields.append(f"report={report_kind}")
    elif source == "worker_fact_terminal_parent_continuation":
        actor_origin = str(actor.get("origin") or "").strip().lower()
        if actor_origin:
            fields.append(f"origin={actor_origin}")
        worker_fact_meta = metadata.get("worker_fact_terminal_parent_continuation")
        worker_fact_dict = worker_fact_meta if isinstance(worker_fact_meta, dict) else {}
        ticket_id = str(worker_fact_dict.get("ticket_id") or actor.get("id") or "").strip()
        if ticket_id:
            fields.append(f"ticket_id={ticket_id}")
        tool_call_id = str(worker_fact_dict.get("tool_call_id") or "").strip()
        if tool_call_id:
            fields.append(f"tool_call_id={tool_call_id}")
        worker_status = str(worker_fact_dict.get("worker_status") or "").strip()
        if worker_status:
            fields.append(f"worker_status={worker_status}")

    actor_name = str(actor.get("name") or "").strip()
    actor_id = str(actor.get("id") or "").strip()
    if payload_kind != "summary_context":
        if actor_name:
            fields.append(f"name={actor_name}")
        elif actor_id:
            fields.append(f"id={actor_id}")

    return f"{_HISTORY_ACTOR_PREFIX}{' '.join(fields)}]"


def inject_user_actor_identity(
    *,
    content_parts: list[dict[str, Any]],
    metadata: dict[str, Any],
    include_owner: bool = False,
) -> list[dict[str, Any]]:
    actor = get_actor_metadata(metadata)
    if _has_external_speaker_prefix(content_parts=content_parts, actor=actor):
        return content_parts

    prefix = build_user_actor_identity_prefix(metadata, include_owner=include_owner)
    if not prefix:
        return content_parts

    for part in content_parts:
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "text":
            continue
        text = str(part.get("text") or "").lstrip()
        if text.startswith(_HISTORY_ACTOR_PREFIX):
            return content_parts
        break

    return [{"type": "text", "text": f"{prefix}\n"}] + content_parts


def _has_external_speaker_prefix(
    *,
    content_parts: list[dict[str, Any]],
    actor: dict[str, Any] | None,
) -> bool:
    if not isinstance(actor, dict):
        return False
    if str(actor.get("kind") or "").strip().lower() != "external_user":
        return False

    speaker = str(actor.get("name") or actor.get("id") or "").strip()
    if not speaker:
        return False

    for part in content_parts:
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "text":
            continue
        text = str(part.get("text") or "").lstrip()
        if not text:
            return False
        return text.startswith(f"{speaker}:")
    return False
