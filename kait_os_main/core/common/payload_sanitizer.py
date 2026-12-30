"""
Payload sanitizer helpers.

목표:
- LLM 히스토리/로그/DB에 raw binary 또는 base64 대용량 페이로드가 그대로 남지 않도록 방어
- 멀티모달 "참조 기반" 아키텍처를 해치지 않도록 raw 값은 요약/마스킹으로 치환
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from kait_os_main.core.common.tool_result_summary import truncate_tool_result_text_for_model_context
from kait_os_main.utils.logger import redact_sensitive_text

_DATA_URL_RE = re.compile(r"data:[a-zA-Z0-9.+/-]+;base64,[A-Za-z0-9+/=\r\n]+")
_BASE64_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{512,}={0,2}(?![A-Za-z0-9+/=])")
_DISALLOWED_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

_RAW_BLOB_KEYS = {
    "content_base64",
    "base64",
    "b64",
    "b64_json",
    "image_base64",
    "audio_base64",
    "video_base64",
    "binary",
    "bytes",
    "blob",
    "raw_bytes",
}

_SENSITIVE_PAYLOAD_KEY_RE = re.compile(
    r"(?i)(authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|client[_-]?secret|password|passwd|secret|credential|cookie|set-cookie)"
)
_REDACTED_SENSITIVE_VALUE = "[REDACTED]"

# A record reference is not a secret. ``credential_id`` names which saved account to
# use and is shown to the Owner in the vault UI; masking it would hand a caller an
# account list it cannot address. The sensitive pattern matches substrings, so
# ``credential`` alone would otherwise swallow every ``*_id`` reference.
_REFERENCE_KEY_SUFFIXES = ("_id", "_ids")


def _is_sensitive_payload_key(key: object) -> bool:
    text = str(key or "")
    if text.lower().endswith(_REFERENCE_KEY_SUFFIXES):
        return False
    return bool(_SENSITIVE_PAYLOAD_KEY_RE.search(text))


def is_sensitive_payload_key(key: object) -> bool:
    """Return True when ``redact_sensitive_payload`` would mask values under this key.

    Public read-only predicate for projection owners that need the key-level
    redaction decision without paying a full-payload sanitization pass.
    """
    return _is_sensitive_payload_key(key)


def _is_probable_base64_blob(value: str, *, min_len: int = 512, max_newline_count: int | None = None) -> bool:
    if not isinstance(value, str):
        return False
    # Hot live-projection paths pass many tiny plain strings (tool names,
    # IDs, short result fields). Check raw length before compacting whitespace;
    # otherwise every safe short string allocates a split/join copy just to fail
    # the minimum-size gate.
    if len(value) < min_len:
        return False
    if max_newline_count is not None and (value.count("\n") + value.count("\r")) > max_newline_count:
        return False
    compact = "".join(value.split())
    if len(compact) < min_len:
        return False
    if not re.fullmatch(r"[A-Za-z0-9+/=]+", compact):
        return False
    # base64는 보통 4의 배수 길이이지만, padding 누락 케이스도 있어 느슨하게 판정
    return True


def _binary_placeholder(label: str, length: int) -> str:
    return f"[{label} omitted ({length} chars)]"


# Minimum length before an *embedded* data URL is replaced inside surrounding
# text. A whole-value data URL stays unconditional (see sanitize_text_payload):
# that is a structural media boundary, not a budget decision.
#
# The ``data:...;base64,`` marker is positive identification, so this floor is
# tighter than the heuristic scans (_is_probable_base64_blob=512 chars,
# _BASE64_TOKEN_RE=1024 chars) -- but it is not zero. Without a floor a 30-char
# data URL became a 29-char placeholder: it saved one character while making the
# surrounding source line impossible to quote back, because a model only ever
# sees the sanitized projection of a tool result.
_EMBEDDED_DATA_URL_MIN_LEN = 256


def _omit_embedded_data_url(match: "re.Match[str]") -> str:
    matched = match.group(0)
    if len(matched) < _EMBEDDED_DATA_URL_MIN_LEN:
        return matched
    return _binary_placeholder("data-url", len(matched))


def sanitize_text_payload(
    value: Any,
    *,
    max_len: int | None = None,
    mask_base64_tokens: bool = True,
    preserve_semantic_text: bool = False,
) -> str:
    """문자열 페이로드에서 raw binary/base64 흔적을 제거합니다.

    ``mask_base64_tokens=False`` is reserved for semantic UCF text parts:
    data URLs are still omitted and max_len is still enforced, but long
    alphanumeric prose/code tokens are not misclassified as raw binary.

    ``preserve_semantic_text=True`` applies the same text-preserving
    behavior while keeping data-url guards active. Use it for shell/stdout,
    document text, and other tool-owned plain-text evidence where a long
    base64-looking token can be the intended output rather than a raw media
    field. Explicit blob fields still use the default masking path.
    """
    if value is None:
        text = ""
    elif isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    else:
        text = str(value)

    # 제어문자 정리 (개행/탭/CR 제외).
    # The previous character-by-character rebuild scanned and reallocated every large
    # plain text payload even when no control characters were present. This fast path
    # preserves the same removal set while avoiding that allocation for normal large
    # JSON/text payloads used by token estimation and history projection.
    if _DISALLOWED_CONTROL_CHARS_RE.search(text):
        text = _DISALLOWED_CONTROL_CHARS_RE.sub("", text)

    # Base64 elision and truncation must not leave JWT headers or signatures
    # visible. Apply the same classifier as the log boundary to intact text.
    if 'eyJ' in text:
        from kait_os_main.core.common.secret_classifier import redact_jwts
        text = redact_jwts(text)

    # The whole value is the media payload (image_url.url, a b64 field, ...).
    # Raw media must never be echoed back into history at any size, so this
    # structural boundary intentionally has no minimum length.
    if text.startswith("data:") and ";base64," in text:
        return _binary_placeholder("data-url", len(text))

    # An embedded data URL is a substring of prose, code, or file content. The
    # only motive here is context budget, so it honors a minimum like every
    # sibling rule below.
    if "data:" in text and ";base64," in text:
        text = _DATA_URL_RE.sub(_omit_embedded_data_url, text)

    if preserve_semantic_text:
        mask_base64_tokens = False

    if mask_base64_tokens:
        if _is_probable_base64_blob(text):
            text = _binary_placeholder("base64", len(text))
        elif len(text) >= 1024:
            text = _BASE64_TOKEN_RE.sub(lambda m: _binary_placeholder("base64", len(m.group(0))), text)

    if max_len and max_len > 0 and len(text) > max_len:
        text = truncate_tool_result_text_for_model_context(text, max_chars=max_len)

    return text


def _text_requires_sanitization(value: str, *, max_len: int | None = None) -> bool:
    """Cheaply determine whether sanitize_text_payload would alter `value`."""
    text_len = len(value)
    if max_len and max_len > 0 and text_len > max_len:
        return True
    # Deliberately conservative: an embedded data URL shorter than
    # _EMBEDDED_DATA_URL_MIN_LEN is now left alone, so this can report True for a
    # payload the sanitizer returns unchanged. Matching exactly would mean
    # re-running _DATA_URL_RE here, which costs more than the pass it would skip.
    if "data:" in value and ";base64," in value:
        return True

    # Most live tool projection fields are short printable identifiers or small
    # JSON-ish strings. Avoid regex/base64 scans for that common case while still
    # preserving the exact sanitizer semantics for control characters that are
    # not allowed (newline/tab/CR remain permitted by the regex fallback).
    if text_len < 512:
        if value.isprintable():
            return False
        return bool(_DISALLOWED_CONTROL_CHARS_RE.search(value))

    if not value.isprintable() and _DISALLOWED_CONTROL_CHARS_RE.search(value):
        return True
    if _is_probable_base64_blob(value, max_newline_count=2):
        return True
    if text_len >= 1024 and _BASE64_TOKEN_RE.search(value):
        return True
    return False


def payload_requires_sanitization(value: Any, *, max_text_len: int | None = None) -> bool:
    """Return True when sanitize_multimodal_payload would change `value`.

    This is a read-only preflight for hot live-projection paths. The sanitizer
    remains the mutation/normalization owner; this helper only allows callers to
    skip allocation when a payload is already small and safe.
    """
    if isinstance(value, str):
        return _text_requires_sanitization(value, max_len=max_text_len)

    if isinstance(value, (bytes, bytearray, memoryview)):
        return True

    if isinstance(value, dict):
        part_type = value.get("type")
        for key, item in value.items():
            if isinstance(key, str):
                # Preserve key-sanitization semantics without paying a generic
                # function call for every normal short key in hot tool-result
                # projection loops.
                if len(key) > 256:
                    return True
                if "data:" in key and ";base64," in key:
                    return True
                if len(key) >= 512 and _is_probable_base64_blob(key):
                    return True
                if not key.isprintable() and _DISALLOWED_CONTROL_CHARS_RE.search(key):
                    return True
                key_lower = key.lower()
            else:
                key_lower = ""

            if item is None or isinstance(item, (int, float, bool)):
                continue

            if key_lower in _RAW_BLOB_KEYS and isinstance(item, (str, bytes, bytearray, memoryview)):
                return True

            if isinstance(item, str):
                if key_lower in {"url", "uri"} and item.startswith("data:"):
                    return True
                if _text_requires_sanitization(item, max_len=max_text_len):
                    return True
                continue

            if isinstance(item, (bytes, bytearray, memoryview)):
                return True

            if payload_requires_sanitization(item, max_text_len=max_text_len):
                return True

        if isinstance(part_type, str) and part_type in {"inline_data", "image", "audio", "video"}:
            data = value.get("data")
            if isinstance(data, str) and (_is_probable_base64_blob(data) or data.startswith("data:")):
                return True
        return False

    if isinstance(value, (list, tuple, set, frozenset)):
        return any(payload_requires_sanitization(item, max_text_len=max_text_len) for item in value)

    return False


def sanitize_multimodal_payload(
    value: Any,
    *,
    max_text_len: int | None = None,
    preserve_semantic_text: bool = False,
    preserve_diff_fields: bool = False,
) -> Any:
    """
    dict/list 구조를 재귀 순회하며 raw multimodal 데이터를 요약 형태로 치환합니다.

    주의: 이 함수는 "저장/히스토리/로그"용 방어 함수입니다.
    """
    if isinstance(value, str):
        return sanitize_text_payload(
            value,
            max_len=max_text_len,
            preserve_semantic_text=preserve_semantic_text,
        )

    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"[binary omitted ({len(value)} bytes)]"

    if isinstance(value, dict):
        sanitized: dict[Any, Any] = {}
        part_type = value.get("type")
        for key, item in value.items():
            out_key = sanitize_text_payload(key, max_len=256) if isinstance(key, str) else key
            key_lower = key.lower() if isinstance(key, str) else ""

            if key_lower in _RAW_BLOB_KEYS and isinstance(item, (str, bytes, bytearray, memoryview)):
                if isinstance(item, str):
                    sanitized[out_key] = _binary_placeholder("base64", len(item))
                else:
                    sanitized[out_key] = f"[binary omitted ({len(item)} bytes)]"
                continue

            if key_lower in {"url", "uri"} and isinstance(item, str) and item.startswith("data:"):
                sanitized[out_key] = _binary_placeholder("data-url", len(item))
                continue

            if (
                preserve_diff_fields
                and key_lower in {"diff", "patch", "unified_diff"}
                and isinstance(item, str)
            ):
                # Unified diffs are semantic source evidence. They are already
                # bounded by the filesystem mutation handler and must not receive
                # a generic middle-omission marker in the live projection.
                sanitized[out_key] = item
                continue

            if (
                isinstance(part_type, str)
                and part_type == "text"
                and key_lower == "text"
                and isinstance(item, str)
            ):
                sanitized[out_key] = sanitize_text_payload(
                    item,
                    max_len=max_text_len,
                    mask_base64_tokens=False,
                )
                continue

            if (
                not preserve_semantic_text
                and isinstance(item, str)
                and _is_probable_base64_blob(item, max_newline_count=2)
            ):
                sanitized[out_key] = _binary_placeholder("base64", len(item))
                continue

            sanitized[out_key] = sanitize_multimodal_payload(
                item,
                max_text_len=max_text_len,
                preserve_semantic_text=preserve_semantic_text,
                preserve_diff_fields=preserve_diff_fields,
            )

        # inline_data/image/audio/video 파트의 raw data는 강제 치환
        if isinstance(part_type, str) and part_type in {"inline_data", "image", "audio", "video"}:
            if "data" in sanitized and isinstance(sanitized["data"], str):
                if _is_probable_base64_blob(sanitized["data"], max_newline_count=2) or sanitized["data"].startswith("data:"):
                    sanitized["data"] = _binary_placeholder("inline-data", len(sanitized["data"]))

        return sanitized

    if isinstance(value, list):
        return [
            sanitize_multimodal_payload(
                item,
                max_text_len=max_text_len,
                preserve_semantic_text=preserve_semantic_text,
                preserve_diff_fields=preserve_diff_fields,
            )
            for item in value
        ]

    if isinstance(value, tuple):
        return tuple(
            sanitize_multimodal_payload(
                item,
                max_text_len=max_text_len,
                preserve_semantic_text=preserve_semantic_text,
                preserve_diff_fields=preserve_diff_fields,
            )
            for item in value
        )

    if isinstance(value, set):
        return {
            sanitize_multimodal_payload(
                item,
                max_text_len=max_text_len,
                preserve_semantic_text=preserve_semantic_text,
                preserve_diff_fields=preserve_diff_fields,
            )
            for item in value
        }

    return value



def redact_sensitive_payload(value: Any) -> Any:
    """Recursively redact credential-like fields from visible payload projections.

    This helper is deliberately value-preserving for ordinary semantic payloads:
    it only masks values below sensitive key names and credential-shaped strings.
    It does not decide authorization or storage ownership; callers use it at
    model/frontend/log-visible projection boundaries.
    """
    if isinstance(value, Mapping):
        redacted: dict[Any, Any] = {}
        for key, item in value.items():
            out_key = sanitize_text_payload(key, max_len=256) if isinstance(key, str) else key
            if _is_sensitive_payload_key(key):
                redacted[out_key] = _REDACTED_SENSITIVE_VALUE
                continue
            redacted[out_key] = redact_sensitive_payload(item)
        return redacted

    if isinstance(value, list):
        return [redact_sensitive_payload(item) for item in value]

    if isinstance(value, tuple):
        return tuple(redact_sensitive_payload(item) for item in value)

    if isinstance(value, set):
        return {redact_sensitive_payload(item) for item in value}

    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"[binary omitted ({len(value)} bytes)]"

    if isinstance(value, str):
        return redact_sensitive_text(value)

    return value


def sanitize_visible_payload(value: Any, *, max_text_len: int | None = None) -> Any:
    """Apply binary/base64 omission and credential redaction for visible surfaces."""
    return redact_sensitive_payload(sanitize_multimodal_payload(value, max_text_len=max_text_len))
