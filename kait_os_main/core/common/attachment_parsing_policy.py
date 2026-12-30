from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from kait_os_main.utils.text_truncation import (
    format_omitted_chars_marker,
    truncate_text_head_preview,
)

# Single source of truth for attachment parser targets.
#
# - Canonical owner: PARSER_SETTINGS_CATALOG below
# - Stored under UserExecutorConfig.custom_settings["parser_settings"]
# - Derived views (defaults / UI metadata / ordering / schema payload) must be built from the catalog
# - Used by multiple attachment parsing entrypoints (context filters, multimodal handler, attachment handler)

PARSER_SETTINGS_SCHEMA_VERSION = 3
PARSER_SETTINGS_SCHEMA_GROUP = "attachments"
PARSER_SETTINGS_DEFAULT_FIELD_GROUP = "file_attachment"

PARSER_SETTINGS_CATALOG: tuple[dict[str, Any], ...] = (
    {"key": "pdf", "default": True, "label": "PDF", "description": "PDF 문서에서 텍스트를 추출합니다.", "group": "file_attachment"},
    {"key": "hwp", "default": True, "label": "HWP", "description": "한글 바이너리 문서(.hwp)에서 텍스트를 추출합니다.", "group": "file_attachment"},
    {"key": "hwpx", "default": True, "label": "HWPX", "description": "한글 XML 문서(.hwpx)에서 텍스트를 추출합니다.", "group": "file_attachment"},
    {"key": "docx", "default": True, "label": "DOCX", "description": "Word 문서(DOCX)에서 텍스트를 추출합니다.", "group": "file_attachment"},
    {"key": "pptx", "default": True, "label": "PPTX", "description": "PowerPoint(PPTX)에서 텍스트를 추출합니다.", "group": "file_attachment"},
    {"key": "xlsx", "default": True, "label": "XLSX", "description": "Excel(XLSX)에서 텍스트를 추출합니다.", "group": "file_attachment"},
    {"key": "txt", "default": True, "label": "Text", "description": "일반 텍스트 파일(및 텍스트 계열)을 파싱합니다.", "group": "file_attachment"},
    {"key": "md", "default": True, "label": "Markdown", "description": "Markdown(.md) 파일을 파싱합니다.", "group": "file_attachment"},
    {"key": "json", "default": True, "label": "JSON", "description": "JSON(.json) 파일을 파싱합니다.", "group": "file_attachment"},
    {"key": "html", "default": True, "label": "HTML", "description": "HTML(.html/.htm) 문서에서 표시 텍스트를 추출합니다.", "group": "file_attachment"},
    {"key": "youtube", "default": True, "label": "YouTube Link", "description": "YouTube 링크를 파싱합니다.", "group": "link_input"},
    {"key": "url", "default": False, "label": "Inline URL", "description": "메시지 본문에 직접 적힌 일반 웹 링크를 파싱합니다.", "group": "link_input"},
    {"key": "web_article", "default": False, "label": "Link File / Web Shortcut", "description": "웹 바로가기(.url/.webloc) 같은 링크 파일을 파싱합니다.", "group": "link_input"},
    {"key": "image_ocr", "default": False, "label": "Image OCR", "description": "이미지에서 OCR로 텍스트를 추출합니다.", "group": "file_attachment"},
    {"key": "epub", "default": False, "label": "EPUB", "description": "전자책(.epub)에서 텍스트를 추출합니다.", "group": "file_attachment"},
    {"key": "archive", "default": False, "label": "Archive", "description": "압축 파일 목록(.zip/.tar/.gz/.tgz)을 추출합니다.", "group": "file_attachment"},
)


def _build_default_parser_settings() -> dict[str, bool]:
    return {str(entry["key"]): bool(entry.get("default", False)) for entry in PARSER_SETTINGS_CATALOG}


def _build_parser_settings_ui() -> dict[str, dict[str, str]]:
    return {
        str(entry["key"]): {
            "label": str(entry.get("label") or entry["key"]),
            "description": str(entry.get("description") or ""),
            "group": str(entry.get("group") or PARSER_SETTINGS_DEFAULT_FIELD_GROUP),
        }
        for entry in PARSER_SETTINGS_CATALOG
    }


DEFAULT_PARSER_SETTINGS: dict[str, bool] = _build_default_parser_settings()
PARSER_SETTINGS_UI: dict[str, dict[str, str]] = _build_parser_settings_ui()
PARSER_SETTINGS_ORDER = [str(entry["key"]) for entry in PARSER_SETTINGS_CATALOG]


def build_default_parser_settings_payload() -> dict[str, Any]:
    return {"parser_settings": dict(DEFAULT_PARSER_SETTINGS)}


ATTACHMENT_PARSING_SETTINGS_KEY = "attachment_parsing"
ATTACHMENT_MAX_CHARS_KEY = "max_chars"

ATTACHMENT_MAX_OUTPUT_CHARS_KEY = "max_output_chars"

# A parsed attachment/URL body limit below this threshold destroys the parser
# output into a marker-heavy preview (for example max_chars=1), which is not a
# useful model-visible parse result. Leave the setting absent for unlimited.
MIN_ATTACHMENT_TEXT_LIMIT_CHARS = 1000

def build_attachment_parser_schema() -> dict[str, Any]:
    fields: list[dict[str, Any]] = []
    for entry in PARSER_SETTINGS_CATALOG:
        key = str(entry["key"])
        fields.append(
            {
                "key": key,
                "type": "boolean",
                "default": bool(entry.get("default", False)),
                "label": str(entry.get("label") or key),
                "description": str(entry.get("description") or ""),
                "path": f"custom_settings.parser_settings.{key}",
                "field_group": str(entry.get("group") or PARSER_SETTINGS_DEFAULT_FIELD_GROUP),
            }
        )

    return {
        "version": PARSER_SETTINGS_SCHEMA_VERSION,
        "group": PARSER_SETTINGS_SCHEMA_GROUP,
        "text_limit": {
            "min": MIN_ATTACHMENT_TEXT_LIMIT_CHARS,
            "unlimited_value": None,
            "default": None,
            "path": f"custom_settings.{ATTACHMENT_PARSING_SETTINGS_KEY}.{ATTACHMENT_MAX_CHARS_KEY}",
            "description": "Parsed attachment/URL text limits below this value are treated as unlimited.",
        },
        "fields": fields,
    }


PARSER_SETTINGS_SCHEMA = build_attachment_parser_schema()


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"}
_SVG_EXTS = {".svg"}
_ARCHIVE_EXTS = {".zip", ".tar", ".gz", ".tgz"}
_YOUTUBE_EXTS = {".yturl", ".youtube"}
_WEB_ARTICLE_EXTS = {".url"}
_HTML_EXTS = {".html", ".htm", ".xhtml"}
_TXT_LIKE_EXTS = {".txt", ".csv", ".tsv", ".xml", ".yaml", ".yml", ".ini", ".toml", *_HTML_EXTS}
_URL_HINT_EXTS = {".url", ".webloc", ".yturl", ".youtube"}
_URL_HINT_MIME_PREFIXES = ("text/uri-list", "application/internet-shortcut", "application/x-mswinurl")
_URL_LINE_PATTERN = re.compile(r"(?im)^\s*url\s*=\s*(https?://\S+)\s*$")
_WEBLOC_PATTERN = re.compile(r"(?is)<string>\s*(https?://[^<\s]+)\s*</string>")
_GENERIC_URL_PATTERN = re.compile(r"(https?://[^\s<>'\"\]\)]+)")
_YOUTUBE_HOSTS = {"youtu.be", "www.youtu.be"}


def get_effective_parser_settings(custom_settings: dict[str, Any] | None) -> dict[str, bool]:
    """Return defaults overlaid with user overrides (never None)."""
    base: dict[str, bool] = dict(DEFAULT_PARSER_SETTINGS)
    if not custom_settings or not isinstance(custom_settings, dict):
        return base

    parser_settings = custom_settings.get("parser_settings")
    if not isinstance(parser_settings, dict):
        return base

    for key, value in parser_settings.items():
        # Keep unknown keys but normalize to bool where possible.
        if key in base:
            base[key] = bool(value)
    return base


def ensure_parser_settings_defaults(custom_settings: dict[str, Any] | None) -> dict[str, Any]:
    """Ensure custom_settings has a parser_settings dict containing all default keys."""
    merged: dict[str, Any] = dict(custom_settings or {}) if isinstance(custom_settings, dict) else {}
    parser_settings_raw = merged.get("parser_settings")
    parser_settings: dict[str, Any] = dict(parser_settings_raw) if isinstance(parser_settings_raw, dict) else {}

    # Add missing defaults without clobbering existing values.
    for key, default in DEFAULT_PARSER_SETTINGS.items():
        if key not in parser_settings:
            parser_settings[key] = default

    _normalize_attachment_parsing_settings_in_place(merged)
    merged["parser_settings"] = parser_settings
    return merged


def _normalize_positive_int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            as_int = int(stripped)
        except Exception:
            return None
        return as_int if as_int > 0 else None
    return None


def _normalize_attachment_text_limit(value: Any) -> int | None:
    limit = _normalize_positive_int(value)
    if limit is None or limit < MIN_ATTACHMENT_TEXT_LIMIT_CHARS:
        return None
    return limit


def _normalize_attachment_parsing_settings_in_place(settings: dict[str, Any]) -> None:
    raw_attachment_settings = settings.get(ATTACHMENT_PARSING_SETTINGS_KEY)
    if not isinstance(raw_attachment_settings, dict):
        if raw_attachment_settings is not None:
            settings.pop(ATTACHMENT_PARSING_SETTINGS_KEY, None)
        return

    attachment_settings = dict(raw_attachment_settings)
    if ATTACHMENT_MAX_CHARS_KEY in attachment_settings:
        normalized_limit = _normalize_attachment_text_limit(attachment_settings.get(ATTACHMENT_MAX_CHARS_KEY))
        if normalized_limit is None:
            attachment_settings.pop(ATTACHMENT_MAX_CHARS_KEY, None)
        else:
            attachment_settings[ATTACHMENT_MAX_CHARS_KEY] = normalized_limit

    if attachment_settings:
        settings[ATTACHMENT_PARSING_SETTINGS_KEY] = attachment_settings
    else:
        settings.pop(ATTACHMENT_PARSING_SETTINGS_KEY, None)


def get_attachment_text_limit(custom_settings: dict[str, Any] | None) -> int | None:
    """Return per-user max chars for parsed attachment text. None means unlimited."""
    if not isinstance(custom_settings, dict):
        return None

    nested = custom_settings.get(ATTACHMENT_PARSING_SETTINGS_KEY)
    if isinstance(nested, dict):
        nested_limit = _normalize_attachment_text_limit(nested.get(ATTACHMENT_MAX_CHARS_KEY))
        if nested_limit is not None:
            return nested_limit

    # Backward-compatible fallback key support.
    return _normalize_attachment_text_limit(custom_settings.get("attachment_max_chars"))


def _get_attachment_output_text_limit(custom_settings: dict[str, Any] | None) -> int | None:
    if not isinstance(custom_settings, dict):
        return None
    nested = custom_settings.get(ATTACHMENT_PARSING_SETTINGS_KEY)
    if not isinstance(nested, dict):
        return None
    return _normalize_positive_int(nested.get(ATTACHMENT_MAX_OUTPUT_CHARS_KEY))


def _truncate_text_to_exact_output_limit(
    text: str,
    *,
    max_chars: int,
    max_visible_chars: int | None = None,
) -> str:
    if max_chars <= 0 or len(text) <= max_chars:
        return text

    low = 0
    high = min(max_chars, max_visible_chars) if max_visible_chars is not None else max_chars
    best = ""
    while low <= high:
        kept = (low + high) // 2
        prefix = text[:kept].rstrip()
        omitted = max(0, len(text) - len(prefix))
        marker = format_omitted_chars_marker(omitted)
        candidate = f"{prefix}\n{marker}" if prefix else marker
        if len(candidate) <= max_chars:
            best = candidate
            low = kept + 1
        else:
            high = kept - 1
    return best or format_omitted_chars_marker(len(text))[:max_chars]


def apply_attachment_text_limit(
    text: str,
    *,
    custom_settings: dict[str, Any] | None,
) -> tuple[str, bool]:
    """Apply configured attachment text limit and return (text, truncated)."""
    if not isinstance(text, str):
        return "", False

    limit = get_attachment_text_limit(custom_settings)
    output_limit = _get_attachment_output_text_limit(custom_settings)

    if output_limit is not None and len(text) > output_limit:
        return (
            _truncate_text_to_exact_output_limit(
                text,
                max_chars=output_limit,
                max_visible_chars=limit,
            ),
            True,
        )
    if limit is not None and len(text) > limit:
        return truncate_text_head_preview(text, visible_chars=limit), True
    return text, False


def _sanitize_url_candidate(candidate: str | None) -> str | None:
    if not candidate:
        return None
    cleaned = candidate.strip().strip("\"'<>")
    cleaned = cleaned.rstrip(".,;:!?)]")
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    return None


def extract_url_hint_from_text(text: str | None) -> str | None:
    """Extract a usable http(s) URL from plain URL text, .url, or .webloc content."""
    if not text or not isinstance(text, str):
        return None

    stripped = text.strip()
    direct = _sanitize_url_candidate(stripped)
    if direct:
        return direct

    shortcut_match = _URL_LINE_PATTERN.search(stripped)
    if shortcut_match:
        shortcut_url = _sanitize_url_candidate(shortcut_match.group(1))
        if shortcut_url:
            return shortcut_url

    webloc_match = _WEBLOC_PATTERN.search(stripped)
    if webloc_match:
        webloc_url = _sanitize_url_candidate(webloc_match.group(1))
        if webloc_url:
            return webloc_url

    generic_match = _GENERIC_URL_PATTERN.search(stripped)
    if generic_match:
        return _sanitize_url_candidate(generic_match.group(1))
    return None


def extract_url_hints_from_text(text: str | None, max_urls: int = 5) -> list[str]:
    """Extract up to max_urls unique URL hints from arbitrary text."""
    if not text or not isinstance(text, str) or max_urls <= 0:
        return []

    hints: list[str] = []
    seen: set[str] = set()

    for pattern in (_URL_LINE_PATTERN, _WEBLOC_PATTERN, _GENERIC_URL_PATTERN):
        for match in pattern.finditer(text):
            candidate = _sanitize_url_candidate(match.group(1))
            if not candidate or candidate in seen:
                continue
            seen.add(candidate)
            hints.append(candidate)
            if len(hints) >= max_urls:
                return hints
    return hints


def extract_url_hint_from_base64(content_base64: str | None) -> str | None:
    """Decode base64 payload and extract URL hint when the attachment contains shortcut text."""
    if not content_base64 or not isinstance(content_base64, str):
        return None
    payload = content_base64.strip()
    if not payload:
        return None

    if payload.startswith("data:"):
        _, sep, data = payload.partition(",")
        if not sep:
            return None
        payload = data

    try:
        decoded = base64.b64decode(payload, validate=True)
        text = decoded.decode("utf-8", errors="strict")
    except (ValueError, UnicodeDecodeError):
        return None

    return extract_url_hint_from_text(text)


def is_url_hint_candidate(filename: str | None, mime: str | None) -> bool:
    """Return True if attachment metadata suggests URL-shortcut style payload."""
    ext = Path(filename).suffix.lower() if filename else ""
    if ext in _URL_HINT_EXTS:
        return True
    if not isinstance(mime, str):
        return False
    mime_l = mime.lower()
    if mime_l.startswith(_URL_HINT_MIME_PREFIXES):
        return True
    if mime_l == "text/plain" and ext in _TXT_LIKE_EXTS:
        return True
    return False


def _resolve_key_from_url_hint(url_hint: str | None) -> str | None:
    normalized = _sanitize_url_candidate(url_hint)
    if not normalized:
        return None

    parsed = urlparse(normalized)
    host = (parsed.netloc or "").lower()
    if not host:
        return None

    if host in _YOUTUBE_HOSTS or host.endswith("youtube.com"):
        return "youtube"
    return "url"


def resolve_text_url_parser_key(url_hint: str | None) -> str | None:
    """Resolve parser_settings key for URL literals written directly in message text."""
    normalized = _sanitize_url_candidate(url_hint)
    if not normalized:
        return None

    parsed = urlparse(normalized)
    host = (parsed.netloc or "").lower()
    if not host:
        return None

    if host in _YOUTUBE_HOSTS or host.endswith("youtube.com"):
        return "youtube"
    return "url"


def should_parse_text_url(
    *,
    persist_attachments: bool,
    custom_settings: dict[str, Any] | None,
    url_hint: str | None,
) -> bool:
    """Decide whether a raw http(s) URL embedded in user text should be parsed."""
    if not persist_attachments:
        return False
    key = resolve_text_url_parser_key(url_hint)
    if not key:
        return False
    effective = get_effective_parser_settings(custom_settings)
    if key == "web_article" and url_hint:
        # Link-file/web-shortcut attachments historically used the dedicated
        # ``web_article`` toggle. Newer text-URL policy uses ``url`` for generic
        # non-YouTube links. Accept either for shortcut files so existing
        # web_article configs keep working while URL-shortcut attachments follow
        # the same generic-link enablement as inline URL text. YouTube shortcuts
        # still resolve to the dedicated ``youtube`` key above.
        url_key = resolve_text_url_parser_key(url_hint)
        if url_key == "url":
            return bool(effective.get("url", False) or effective.get("web_article", False))
    return bool(effective.get(key, False))


def resolve_parser_key(filename: str | None, mime: str | None, url_hint: str | None = None) -> str | None:
    """Map an attachment to a parser_settings key based on filename/mime."""
    ext = ""
    if filename:
        ext = Path(filename).suffix.lower()

    if mime:
        mime_l = mime.partition(";")[0].strip().lower()
        if mime_l == "image/svg+xml" or ext in _SVG_EXTS:
            return "txt"
        if mime_l.startswith("image/") or ext in _IMAGE_EXTS:
            return "image_ocr"
        if mime_l in ("text/html", "application/xhtml+xml") or ext in _HTML_EXTS:
            return "html"
        if mime_l == "application/pdf":
            return "pdf"
        if mime_l in (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/msword",
            "application/haansoftdocx",
        ):
            return "docx"
        if mime_l in (
            "application/haansofthwp",
            "application/vnd.hancom.hwp",
            "application/x-hwp",
        ):
            return "hwp"
        if mime_l in (
            "application/haansofthwpx",
            "application/vnd.hancom.hwpx",
            "application/x-hwpx",
            "application/hwp+zip",
        ):
            return "hwpx"
        if mime_l in (
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "application/vnd.ms-powerpoint",
        ):
            return "pptx"
        if mime_l in (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/vnd.ms-excel",
        ):
            return "xlsx"
        if mime_l in ("application/json", "text/json"):
            return "json"
        if mime_l.startswith("text/"):
            if ext in _URL_HINT_EXTS:
                url_key = _resolve_key_from_url_hint(url_hint)
                if url_key:
                    return url_key
                if ext in _YOUTUBE_EXTS:
                    return "youtube"
                return "web_article"
            if ext in _HTML_EXTS:
                return "html"
            return "md" if ext == ".md" else "txt"

    if ext == ".pdf":
        return "pdf"
    if ext == ".docx":
        return "docx"
    if ext == ".hwp":
        return "hwp"
    if ext == ".hwpx":
        return "hwpx"
    if ext == ".pptx":
        return "pptx"
    if ext == ".xlsx":
        return "xlsx"
    if ext == ".md":
        return "md"
    if ext == ".json":
        return "json"
    if ext in _HTML_EXTS:
        return "html"
    if ext == ".epub":
        return "epub"
    if ext in _ARCHIVE_EXTS:
        return "archive"
    if ext in _YOUTUBE_EXTS:
        url_key = _resolve_key_from_url_hint(url_hint)
        return url_key or "youtube"
    if ext in _WEB_ARTICLE_EXTS:
        url_key = _resolve_key_from_url_hint(url_hint)
        return url_key or "web_article"
    if ext in _IMAGE_EXTS:
        return "image_ocr"
    if ext in _SVG_EXTS:
        return "txt"
    if ext in _TXT_LIKE_EXTS:
        return "txt"

    url_key = _resolve_key_from_url_hint(url_hint)
    if url_key:
        return url_key

    return None


def should_parse_attachment(
    *,
    filename: str | None,
    mime: str | None,
    persist_attachments: bool,
    custom_settings: dict[str, Any] | None,
    url_hint: str | None = None,
) -> bool:
    """Decide whether to parse an attachment given executor config settings."""
    if not persist_attachments:
        return False
    key = resolve_parser_key(filename, mime, url_hint=url_hint)
    if not key:
        return False
    effective = get_effective_parser_settings(custom_settings)
    if key == "url" and url_hint and is_url_hint_candidate(filename, mime):
        # Link-file/web-shortcut attachments historically used the dedicated
        # ``web_article`` toggle. Newer text-URL policy uses ``url`` for generic
        # non-YouTube links. Accept either for shortcut files so existing
        # web_article configs keep working while URL-shortcut attachments follow
        # the same generic-link enablement as inline URL text. YouTube shortcuts
        # still resolve to the dedicated ``youtube`` key above.
        return bool(effective.get("url", False) or effective.get("web_article", False))
    if key == "web_article" and url_hint:
        url_key = resolve_text_url_parser_key(url_hint)
        if url_key == "url":
            return bool(effective.get("url", False) or effective.get("web_article", False))
    return bool(effective.get(key, False))


def skip_reason_for_attachment(filename: str | None, mime: str | None, url_hint: str | None = None) -> str:
    """Human-readable diagnostic reason string for skipped parsing (not parsed content)."""
    key = resolve_parser_key(filename, mime, url_hint=url_hint)
    if not key:
        return "parsing skipped (unsupported file type)"
    label = PARSER_SETTINGS_UI.get(key, {}).get("label") or key
    return f"parsing skipped by settings ({label})"
