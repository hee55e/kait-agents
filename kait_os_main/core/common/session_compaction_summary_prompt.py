from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.payload_sanitizer import sanitize_text_payload
from kait_os_main.core.common.message_actor import is_synthetic_history_actor_prompt
from kait_os_main.utils.json_utils import clone_json_value

_USER_INPUT_BLOCK_RE = re.compile(
    r"<user_input\b[^>]*>(?P<body>.*?)</user_input>",
    flags=re.IGNORECASE | re.DOTALL,
)
_RUNTIME_INTERNAL_ORIGINAL_PROMPT_BLOCK_RE = re.compile(
    r"\s*<runtime_planning_state\b[^>]*>.*?</runtime_planning_state>\s*",
    flags=re.IGNORECASE | re.DOTALL,
)

SESSION_COMPACTION_SUMMARY_HEADER = "[SESSION_COMPACTION_CONTEXT]"
SESSION_COMPACTION_SUMMARY_KIND = "session_compaction_summary"
SESSION_COMPACTION_STATE_HEADER = "[SESSION_COMPACTION_STATE]"
SESSION_COMPACTION_STATE_KIND = "session_compaction_state"
SESSION_COMPACTION_SUMMARY_PAYLOAD_KIND = "summary_context"
SESSION_COMPACTION_SUMMARY_INSTRUCTION = (
    "Use the following epistemic checkpoint as the authoritative reference for the earlier conversation context. "
    "The active request is still in progress after compaction; continue it directly from this handoff."
)
SESSION_COMPACTION_SUMMARY_INSTRUCTION_KO = (
    "다음 인지 체크포인트를 이전 대화 맥락의 권위 있는 기준으로 사용하세요. "
    "compact 이후에도 활성 요청은 계속 진행 중이므로 이 handoff에서 바로 이어서 수행하세요."
)
SESSION_COMPACTION_ORIGINAL_USER_PROMPT_HEADING = "## Original user prompt"
SESSION_COMPACTION_CALLING_AI_PROMPT_HEADING = "## Calling AI prompt"
SESSION_COMPACTION_CALLING_AI_IDENTITY_LABEL = "[Calling AI identity]"
SESSION_COMPACTION_CALLING_AI_REQUEST_LABEL = "[Request]"
SESSION_COMPACTION_SUMMARY_FOOTER = (
    "Resume the active request now using this checkpoint; do not ask the user to restate already preserved context."
)
SESSION_COMPACTION_SUMMARY_FOOTER_KO = (
    "이 체크포인트를 기준으로 활성 요청을 지금 바로 이어서 수행하세요. 이미 보존된 맥락을 사용자에게 다시 요구하지 마세요."
)
SESSION_COMPACTION_CONTINUATION_NOTE = (
    "- Continue the active request captured in Original user prompt immediately; do not stop, wait, or ask the user to restate it after compaction."
)
SESSION_COMPACTION_CONTINUATION_NOTE_KO = (
    "- compact 이후에도 활성 요청은 계속 진행 중입니다. `Original user prompt`에 보존된 요청을 사용자에게 다시 묻지 말고 즉시 이어서 수행하세요."
)
SESSION_COMPACTION_CALLING_AI_CONTINUATION_NOTE = (
    "- Continue the active request captured in Calling AI prompt immediately; preserve the calling AI's authority and do not ask it to restate the request after compaction."
)
SESSION_COMPACTION_CALLING_AI_CONTINUATION_NOTE_KO = (
    "- compact 이후에도 활성 요청은 계속 진행 중입니다. `Calling AI prompt`에 보존된 호출 AI의 요청과 발신 권위를 유지하고 다시 묻지 말고 즉시 이어서 수행하세요."
)


@dataclass(frozen=True, slots=True)
class CompactionOriginRequest:
    """Model-visible active request authority preserved across compaction."""

    kind: str
    content: str
    actor_name: str | None = None
    actor_id: str | None = None
    actor_kind: str | None = None
    actor_origin: str | None = None


def _normalize_origin_identity_value(value: Any, *, max_len: int = 240) -> str | None:
    normalized = sanitize_text_payload(value, max_len=max_len, preserve_semantic_text=True).strip()
    return normalized or None


def normalize_compaction_origin_request(value: Any) -> CompactionOriginRequest | None:
    if value is None:
        return None
    if isinstance(value, CompactionOriginRequest):
        raw = value
    elif isinstance(value, dict):
        raw = CompactionOriginRequest(
            kind=str(value.get("kind") or value.get("request_kind") or "human"),
            content=str(value.get("content") or value.get("prompt") or ""),
            actor_name=value.get("actor_name") or value.get("name"),
            actor_id=value.get("actor_id") or value.get("id"),
            actor_kind=value.get("actor_kind"),
            actor_origin=value.get("actor_origin") or value.get("origin"),
        )
    else:
        raw = CompactionOriginRequest(kind="human", content=str(value or ""))

    kind = str(raw.kind or "human").strip().lower()
    if kind not in {"human", "calling_ai"}:
        kind = "human"
    if kind == "calling_ai":
        # A trusted caller request is an opaque authority body, not another
        # runtime prompt envelope. Preserve its line structure and marker-looking
        # content while still removing unsafe raw payload bytes.
        content = _sanitize_original_user_prompt_text(str(raw.content or ""))
    else:
        content = normalize_compaction_original_user_prompt_text(raw.content)
    if not content:
        return None
    if kind == "human":
        return CompactionOriginRequest(kind="human", content=content)
    actor_name = _normalize_origin_identity_value(raw.actor_name)
    actor_id = _normalize_origin_identity_value(raw.actor_id)
    actor_kind = _normalize_origin_identity_value(raw.actor_kind, max_len=80)
    actor_origin = _normalize_origin_identity_value(raw.actor_origin, max_len=120)
    if (
        not actor_name
        or not actor_id
        or str(actor_kind or "").lower() != "resident_ai"
        or not actor_origin
    ):
        return None
    return CompactionOriginRequest(
        kind="calling_ai",
        content=content,
        actor_name=actor_name,
        actor_id=actor_id,
        actor_kind=actor_kind,
        actor_origin=actor_origin,
    )


def is_eligible_preserved_compaction_origin_request(value: Any) -> bool:
    """Return whether a typed summary origin may seed later compaction lineage."""

    origin_request = normalize_compaction_origin_request(value)
    if origin_request is None:
        return False
    if origin_request.kind == "calling_ai":
        return True
    return not is_synthetic_history_actor_prompt(origin_request.content)


def _origin_request_from_legacy_prompt(original_user_prompt: Any) -> CompactionOriginRequest | None:
    normalized = normalize_compaction_original_user_prompt_text(original_user_prompt)
    if not normalized:
        return None
    return CompactionOriginRequest(kind="human", content=normalized)


def _resolve_origin_request(
    *,
    origin_request: Any = None,
    original_user_prompt: Any = None,
) -> CompactionOriginRequest | None:
    if origin_request is not None:
        return normalize_compaction_origin_request(origin_request)
    return _origin_request_from_legacy_prompt(original_user_prompt)


def _has_summary_kind(content: Any) -> bool:
    if isinstance(content, list):
        return any(_has_summary_kind(item) for item in content)
    if not isinstance(content, dict):
        return False
    if str(content.get("kind") or "").strip().lower() == SESSION_COMPACTION_SUMMARY_KIND:
        return True
    for key in ("content", "output", "message"):
        if _has_summary_kind(content.get(key)):
            return True
    return False


def has_compaction_summary_content(content: Any) -> bool:
    return _has_summary_kind(content)


def has_compaction_summary_payload_kind(metadata: Any) -> bool:
    if not isinstance(metadata, dict):
        return False
    payload_kind = str(metadata.get("payload_kind") or metadata.get("payloadKind") or "").strip().lower()
    return payload_kind == SESSION_COMPACTION_SUMMARY_PAYLOAD_KIND


def normalize_compaction_summary_payload_metadata(metadata: Any) -> dict[str, Any]:
    normalized = clone_json_value(metadata) if isinstance(metadata, dict) else {}
    normalized["payload_kind"] = SESSION_COMPACTION_SUMMARY_PAYLOAD_KIND
    normalized["synthetic"] = True
    return normalized


def build_compaction_summary_payload_metadata(
    *,
    mode: str,
    cutoff_order: int,
    snapshot_id: str,
    metadata: Any = None,
    active_prompt_compaction_count: int | None = None,
) -> dict[str, Any]:
    normalized = normalize_compaction_summary_payload_metadata(metadata)
    normalized["session_compaction_mode"] = str(mode or "").strip().lower() or str(mode or "")
    normalized["session_compaction_cutoff_order"] = int(cutoff_order)
    normalized["session_compaction_snapshot_id"] = str(snapshot_id or "").strip()
    if isinstance(active_prompt_compaction_count, int) and not isinstance(active_prompt_compaction_count, bool) and active_prompt_compaction_count > 0:
        normalized["session_compaction_active_prompt_count"] = int(active_prompt_compaction_count)
    return normalized


def has_compaction_summary_boundary(*, metadata: Any, content: Any) -> bool:
    _ = metadata
    return has_compaction_summary_content(content)


def is_compaction_summary_payload(*, metadata: Any, content: Any) -> bool:
    return has_compaction_summary_boundary(metadata=metadata, content=content)


def _looks_like_korean_text(value: Any) -> bool:
    text = str(value or "")
    return any("가" <= char <= "힣" for char in text)


def resolve_compaction_summary_language(
    *,
    summary_text: Any = None,
    original_user_prompt: Any = None,
    origin_request: Any = None,
) -> str:
    resolved_origin = _resolve_origin_request(
        origin_request=origin_request,
        original_user_prompt=original_user_prompt,
    )
    if _looks_like_korean_text(resolved_origin.content if resolved_origin else None) or _looks_like_korean_text(summary_text):
        return "ko"
    return "en"


def resolve_compaction_continuation_note(
    *,
    summary_text: Any = None,
    original_user_prompt: Any = None,
    origin_request: Any = None,
) -> str:
    resolved_origin = _resolve_origin_request(
        origin_request=origin_request,
        original_user_prompt=original_user_prompt,
    )
    language = resolve_compaction_summary_language(
        summary_text=summary_text,
        origin_request=resolved_origin,
    )
    if resolved_origin and resolved_origin.kind == "calling_ai":
        if language == "ko":
            return SESSION_COMPACTION_CALLING_AI_CONTINUATION_NOTE_KO
        return SESSION_COMPACTION_CALLING_AI_CONTINUATION_NOTE
    if language == "ko":
        return SESSION_COMPACTION_CONTINUATION_NOTE_KO
    return SESSION_COMPACTION_CONTINUATION_NOTE


def _summary_body_starts_with_heading(text: str) -> bool:
    first_line = str(text or "").splitlines()[0].strip() if str(text or "").splitlines() else ""
    return first_line.startswith("##")


def _indent_summary_headings(text: str) -> str:
    indented_lines: list[str] = []
    for raw_line in str(text or "").splitlines():
        stripped = raw_line.lstrip()
        if stripped.startswith("#"):
            leading = raw_line[: len(raw_line) - len(stripped)]
            indented_lines.append(f"{leading}#{stripped}")
        else:
            indented_lines.append(raw_line)
    return "\n".join(indented_lines).strip()


def _dedent_summary_headings(text: str) -> str:
    dedented_lines: list[str] = []
    for raw_line in str(text or "").splitlines():
        stripped = raw_line.lstrip()
        if stripped.startswith("###"):
            leading = raw_line[: len(raw_line) - len(stripped)]
            dedented_lines.append(f"{leading}{stripped[1:]}")
        else:
            dedented_lines.append(raw_line)
    return "\n".join(dedented_lines).strip()


def build_compaction_summary_text(
    summary_text: str,
    *,
    original_user_prompt: str | None = None,
    origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
) -> str:
    cleaned = str(summary_text or "").strip()
    if not cleaned:
        cleaned = "Compaction summary is empty."
    resolved_origin_request = _resolve_origin_request(
        origin_request=origin_request,
        original_user_prompt=original_user_prompt,
    )
    if resolved_origin_request:
        cleaned = _remove_duplicate_original_prompt_from_current_boundary(
            cleaned,
            resolved_origin_request.content,
            origin_request=resolved_origin_request,
        )
    if _summary_body_starts_with_heading(cleaned):
        cleaned = _indent_summary_headings(cleaned)

    language = resolve_compaction_summary_language(
        summary_text=cleaned,
        origin_request=resolved_origin_request,
    )
    instruction = (
        SESSION_COMPACTION_SUMMARY_INSTRUCTION_KO
        if language == "ko"
        else SESSION_COMPACTION_SUMMARY_INSTRUCTION
    )
    footer = SESSION_COMPACTION_SUMMARY_FOOTER_KO if language == "ko" else SESSION_COMPACTION_SUMMARY_FOOTER

    lines = [
        SESSION_COMPACTION_SUMMARY_HEADER,
        instruction,
        "",
    ]
    if resolved_origin_request:
        if resolved_origin_request.kind == "calling_ai":
            identity = {
                key: value
                for key, value in (
                    ("name", resolved_origin_request.actor_name),
                    ("id", resolved_origin_request.actor_id),
                    ("kind", resolved_origin_request.actor_kind),
                    ("origin", resolved_origin_request.actor_origin),
                )
                if value
            }
            lines.extend(
                [
                    SESSION_COMPACTION_CALLING_AI_PROMPT_HEADING,
                    SESSION_COMPACTION_CALLING_AI_IDENTITY_LABEL,
                    json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                    SESSION_COMPACTION_CALLING_AI_REQUEST_LABEL,
                    _indent_summary_headings(resolved_origin_request.content),
                    "",
                ]
            )
        else:
            lines.extend(
                [
                    SESSION_COMPACTION_ORIGINAL_USER_PROMPT_HEADING,
                    _indent_summary_headings(resolved_origin_request.content),
                    "",
                ]
            )
    lines.extend(
        [
        "## Epistemic checkpoint",
        cleaned,
        "",
        "---",
        footer,
        ]
    )
    return "\n".join(line for line in lines if line).strip()


def _extract_compaction_state_text(text: Any) -> str:
    cleaned = str(text or "").strip()
    if not cleaned or SESSION_COMPACTION_STATE_HEADER not in cleaned:
        return ""
    _prefix, _header, suffix = cleaned.partition(SESSION_COMPACTION_STATE_HEADER)
    return suffix.strip()


def _extract_compaction_state_payload(text: Any) -> dict[str, Any] | None:
    raw_payload = _extract_compaction_state_text(text)
    if not raw_payload:
        return None
    try:
        parsed, _end = json.JSONDecoder().raw_decode(raw_payload)
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) and parsed else None


def _strip_embedded_compaction_state_text(text: Any) -> str:
    cleaned = str(text or "").strip()
    if not cleaned or SESSION_COMPACTION_STATE_HEADER not in cleaned:
        return cleaned
    prefix, _header, suffix = cleaned.partition(SESSION_COMPACTION_STATE_HEADER)
    stripped_suffix = suffix.lstrip()
    try:
        _parsed, consumed = json.JSONDecoder().raw_decode(stripped_suffix)
    except Exception:
        return prefix.rstrip()
    return f"{prefix.rstrip()}\n{stripped_suffix[consumed:].lstrip()}".strip()


def _extract_first_authority_wrapper_once(summary_text: str) -> tuple[str, str] | None:
    """Return the first raw top-level origin wrapper before the checkpoint.

    Wrapper selection is order-sensitive and fail-closed. Escaped headings inside
    opaque request bodies are never promoted into a second authority wrapper.
    """

    cleaned = str(summary_text or "").strip()
    if not cleaned or SESSION_COMPACTION_SUMMARY_HEADER not in cleaned:
        return None

    authority_headings = {
        SESSION_COMPACTION_ORIGINAL_USER_PROMPT_HEADING,
        SESSION_COMPACTION_CALLING_AI_PROMPT_HEADING,
    }
    lines = cleaned.splitlines()
    selected_heading: str | None = None
    start_index: int | None = None
    for index, raw_line in enumerate(lines):
        if raw_line == "## Epistemic checkpoint":
            if selected_heading is None or start_index is None:
                return None
            section = _dedent_summary_headings(
                "\n".join(lines[start_index:index]).strip()
            )
            return selected_heading, section
        if selected_heading is None and raw_line in authority_headings:
            selected_heading = raw_line
            start_index = index + 1
    return None


def _extract_heading_section_once(summary_text: str, heading: str) -> str:
    selected = _extract_first_authority_wrapper_once(summary_text)
    if selected is None or selected[0] != heading:
        return ""
    return selected[1]


def _extract_original_user_prompt_once(summary_text: str) -> str:
    return _extract_heading_section_once(
        summary_text,
        SESSION_COMPACTION_ORIGINAL_USER_PROMPT_HEADING,
    )


def _parse_calling_ai_prompt_section(section: str) -> CompactionOriginRequest | None:
    lines = section.splitlines()
    if len(lines) < 4:
        return None
    if lines[0].strip() != SESSION_COMPACTION_CALLING_AI_IDENTITY_LABEL:
        return None
    if lines[2].strip() != SESSION_COMPACTION_CALLING_AI_REQUEST_LABEL:
        return None
    try:
        identity = json.loads(lines[1].strip())
    except Exception:
        return None
    if not isinstance(identity, dict):
        return None
    # Wrapper structure ends after the first request delimiter. Every remaining
    # line is opaque request content, including marker-looking lines or JSON.
    return normalize_compaction_origin_request(
        {
            "kind": "calling_ai",
            "content": "\n".join(lines[3:]).strip(),
            "actor_name": identity.get("name"),
            "actor_id": identity.get("id"),
            "actor_kind": identity.get("kind"),
            "actor_origin": identity.get("origin"),
        }
    )


def _extract_calling_ai_prompt_once(summary_text: str) -> CompactionOriginRequest | None:
    section = _extract_heading_section_once(
        summary_text,
        SESSION_COMPACTION_CALLING_AI_PROMPT_HEADING,
    )
    return _parse_calling_ai_prompt_section(section) if section else None


def extract_compaction_origin_request_from_summary_text(
    summary_text: str,
) -> CompactionOriginRequest | None:
    selected = _extract_first_authority_wrapper_once(summary_text)
    if selected is None:
        return None
    heading, section = selected
    if heading == SESSION_COMPACTION_CALLING_AI_PROMPT_HEADING:
        return _parse_calling_ai_prompt_section(section)
    return _origin_request_from_legacy_prompt(section)


def extract_compaction_origin_request_from_summary_content(
    content: Any,
) -> CompactionOriginRequest | None:
    if isinstance(content, list):
        for item in content:
            if not isinstance(item, dict):
                continue
            if str(item.get("kind") or "").strip().lower() != SESSION_COMPACTION_SUMMARY_KIND:
                continue
            return extract_compaction_origin_request_from_summary_text(str(item.get("text") or ""))
    if isinstance(content, dict):
        if str(content.get("kind") or "").strip().lower() == SESSION_COMPACTION_SUMMARY_KIND:
            return extract_compaction_origin_request_from_summary_text(str(content.get("text") or ""))
        for key in ("content", "output", "message"):
            extracted = extract_compaction_origin_request_from_summary_content(content.get(key))
            if extracted:
                return extracted
    return None


def extract_original_user_prompt_from_compaction_summary_text(summary_text: str) -> str:
    extracted = _extract_original_user_prompt_once(summary_text)
    return normalize_compaction_original_user_prompt_text(extracted)


def extract_original_user_prompt_from_compaction_summary_content(content: Any) -> str:
    origin_request = extract_compaction_origin_request_from_summary_content(content)
    if not origin_request or origin_request.kind != "human":
        return ""
    return origin_request.content


def unwrap_compaction_summary_text(summary_text: str) -> str:
    cleaned = _strip_embedded_compaction_state_text(summary_text)
    if not cleaned:
        return ""
    if SESSION_COMPACTION_SUMMARY_HEADER not in cleaned:
        return cleaned

    lines = cleaned.splitlines()
    summary_start: int | None = None
    for idx, raw_line in enumerate(lines):
        if raw_line.strip() in {"## Summary", "## Epistemic checkpoint"}:
            summary_start = idx + 1
            break
    if summary_start is None:
        return cleaned

    stripped_lines: list[str] = []
    for raw_line in lines[summary_start:]:
        line = raw_line.strip()
        if line in {"---", SESSION_COMPACTION_SUMMARY_FOOTER}:
            break
        stripped_lines.append(raw_line)
    return _dedent_summary_headings("\n".join(stripped_lines).strip())


def normalize_compaction_summary_body_text(value: Any, *, max_depth: int = 8) -> str:
    cleaned = _strip_embedded_compaction_state_text(value)
    if not cleaned:
        return ""

    current = cleaned
    for _ in range(max_depth):
        if SESSION_COMPACTION_SUMMARY_HEADER not in current:
            break
        next_value = _strip_embedded_compaction_state_text(unwrap_compaction_summary_text(current)).strip()
        if not next_value or next_value == current:
            break
        current = next_value
    return current.strip()


def _normalize_boundary_compare_text(value: Any) -> str:
    normalized = " ".join(str(value or "").strip().split())
    normalized = normalized.lstrip("-* ").strip()
    return normalized


def _boundary_line_duplicates_original_prompt(line: str, original_user_prompt: str) -> bool:
    normalized_line = _normalize_boundary_compare_text(line)
    normalized_prompt = _normalize_boundary_compare_text(original_user_prompt)
    if not normalized_line or not normalized_prompt:
        return False
    candidates = [normalized_line]
    if ":" in normalized_line:
        candidates.append(normalized_line.split(":", 1)[1].strip())
    for candidate in candidates:
        if not candidate:
            continue
        if candidate == normalized_prompt:
            return True
        if normalized_prompt in candidate:
            return True
    return False


def _remove_duplicate_original_prompt_from_current_boundary(
    summary_body: str,
    original_user_prompt: str,
    *,
    origin_request: CompactionOriginRequest | None = None,
) -> str:
    cleaned = str(summary_body or "").strip()
    normalized_original_prompt = normalize_compaction_original_user_prompt_text(original_user_prompt)
    if not cleaned or not normalized_original_prompt:
        return cleaned

    lines = cleaned.splitlines()
    rebuilt: list[str] = []
    idx = 0
    while idx < len(lines):
        raw_line = lines[idx]
        if raw_line.strip() != "## Current boundary":
            rebuilt.append(raw_line)
            idx += 1
            continue

        rebuilt.append(raw_line)
        idx += 1
        section_lines: list[str] = []
        while idx < len(lines) and not lines[idx].strip().startswith("##"):
            section_lines.append(lines[idx])
            idx += 1

        filtered_section_lines = [
            line
            for line in section_lines
            if line.strip() and not _boundary_line_duplicates_original_prompt(line, normalized_original_prompt)
        ]
        if filtered_section_lines:
            rebuilt.extend(filtered_section_lines)
            continue
        if any(line.strip() for line in section_lines):
            rebuilt.append(
                resolve_compaction_continuation_note(
                    summary_text=cleaned,
                    original_user_prompt=normalized_original_prompt,
                    origin_request=origin_request,
                )
            )

    return "\n".join(rebuilt).strip()


def _strip_runtime_internal_original_prompt_blocks(text: str) -> str:
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    previous = ""
    current = cleaned
    while current and current != previous:
        previous = current
        current = _RUNTIME_INTERNAL_ORIGINAL_PROMPT_BLOCK_RE.sub(" ", current).strip()
    return " ".join(current.split()).strip()


def _sanitize_original_user_prompt_text(text: str) -> str:
    """Remove raw binary/data-url payloads from model-visible preserved prompts.

    The original user prompt remains the continuation authority, but raw data
    URLs inside that prompt are attachment bytes, not semantic instructions.
    Keeping them in the compaction wrapper can re-overflow the next model call.
    """
    return sanitize_text_payload(text, preserve_semantic_text=True).strip()


def _extract_user_input_block(text: str) -> str:
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    matches = [match.group("body").strip() for match in _USER_INPUT_BLOCK_RE.finditer(cleaned)]
    for match in matches:
        normalized = _strip_runtime_internal_original_prompt_blocks(match)
        if normalized:
            return normalized
    return ""


def normalize_compaction_original_user_prompt_text(value: Any, *, max_depth: int = 8) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""

    current = cleaned
    for _ in range(max_depth):
        # Literal header mentions (including at the start) are opaque request
        # text. Unwrapping requires the header line AND checkpoint structure.
        lines = current.lstrip().splitlines()
        if not lines or lines[0].strip() != SESSION_COMPACTION_SUMMARY_HEADER or not any(
            line in {"## Epistemic checkpoint", "## Summary"} for line in lines[1:]
        ):
            break
        extracted = _extract_original_user_prompt_once(current)
        if not extracted:
            return ""
        next_value = extracted.strip()
        if not next_value or next_value == current:
            break
        current = next_value

    user_input = _extract_user_input_block(current)
    if user_input:
        return _sanitize_original_user_prompt_text(user_input)
    return _sanitize_original_user_prompt_text(
        _strip_runtime_internal_original_prompt_blocks(current)
    )


def normalize_compaction_summary_text(value: Any, *, max_depth: int = 8) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""

    normalized_body = normalize_compaction_summary_body_text(cleaned, max_depth=max_depth)
    normalized_origin_request = extract_compaction_origin_request_from_summary_text(cleaned)
    if normalized_origin_request:
        normalized_body = _remove_duplicate_original_prompt_from_current_boundary(
            normalized_body,
            normalized_origin_request.content,
            origin_request=normalized_origin_request,
        )

    stripped = _strip_embedded_compaction_state_text(cleaned)
    if SESSION_COMPACTION_SUMMARY_HEADER not in stripped:
        return normalized_body or stripped
    if normalized_body == stripped:
        return stripped
    return build_compaction_summary_text(
        normalized_body,
        origin_request=normalized_origin_request,
    )


def extract_compaction_state_from_content(content: Any) -> dict[str, Any] | None:
    if isinstance(content, list):
        embedded_state: dict[str, Any] | None = None
        for item in content:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "").strip().lower()
            if kind == SESSION_COMPACTION_STATE_KIND:
                explicit_state = _extract_compaction_state_payload(item.get("text"))
                if explicit_state:
                    return explicit_state
            if kind == SESSION_COMPACTION_SUMMARY_KIND and embedded_state is None:
                embedded_state = _extract_compaction_state_payload(item.get("text"))
        return embedded_state
    if isinstance(content, dict):
        kind = str(content.get("kind") or "").strip().lower()
        if kind == SESSION_COMPACTION_STATE_KIND:
            return _extract_compaction_state_payload(content.get("text"))
        if kind == SESSION_COMPACTION_SUMMARY_KIND:
            embedded_state = _extract_compaction_state_payload(content.get("text"))
            if embedded_state:
                return embedded_state
        for key in ("content", "output", "message"):
            extracted = extract_compaction_state_from_content(content.get(key))
            if extracted:
                return extracted
    return None


def normalize_compaction_summary_content_parts(content: Any, *, max_depth: int = 8) -> Any:
    if not isinstance(content, list) or not has_compaction_summary_content(content):
        return clone_json_value(content)

    summary_text = ""
    for item in content:
        if not isinstance(item, dict):
            continue
        if str(item.get("kind") or "").strip().lower() != SESSION_COMPACTION_SUMMARY_KIND:
            continue
        summary_text = str(item.get("text") or "").strip()
        if summary_text:
            break
    if not summary_text:
        return clone_json_value(content)

    normalized_summary_text = normalize_compaction_summary_text(summary_text, max_depth=max_depth)
    normalized_origin_request = extract_compaction_origin_request_from_summary_text(normalized_summary_text)
    normalized_summary_body = normalize_compaction_summary_body_text(
        normalized_summary_text,
        max_depth=max_depth,
    )
    preserved_state = extract_compaction_state_from_content(content)
    return build_compaction_summary_content_parts(
        normalized_summary_body or normalized_summary_text,
        origin_request=normalized_origin_request,
        preserved_state=preserved_state,
    )


def build_compaction_summary_content_parts(
    summary_text: str,
    *,
    original_user_prompt: str | None = None,
    origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
    preserved_state: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    # ``preserved_state`` remains accepted for legacy callers, but raw state is
    # no longer emitted as model-visible text.  Semantic state must be folded
    # into the checkpoint body before this builder is called.
    _ = preserved_state
    content_parts: list[dict[str, str]] = [
        {
            "type": "text",
            "kind": SESSION_COMPACTION_SUMMARY_KIND,
            "text": build_compaction_summary_text(
                summary_text,
                original_user_prompt=original_user_prompt,
                origin_request=origin_request,
            ),
        }
    ]
    return content_parts
