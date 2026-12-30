"""Filesystem handler error contracts (SSOT)."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from kait_os_main.utils.text_truncation import truncate_text_middle

FS_INVALID_PATH = "FS_INVALID_PATH"
FS_NOT_FOUND = "FS_NOT_FOUND"
FS_NOT_FILE = "FS_NOT_FILE"
FS_NOT_DIR = "FS_NOT_DIR"
FS_PERMISSION_DENIED = "FS_PERMISSION_DENIED"
FS_TOO_LARGE = "FS_TOO_LARGE"
FS_BINARY_DECODE_FAILED = "FS_BINARY_DECODE_FAILED"
FS_MATCH_NOT_FOUND = "FS_MATCH_NOT_FOUND"
FS_MATCH_AMBIGUOUS = "FS_MATCH_AMBIGUOUS"
FS_FILE_CHANGED = "FS_FILE_CHANGED"
FS_INVALID_REGEX = "invalid_regex"
FS_VALIDATION_FAILED = "FS_VALIDATION_FAILED"
FS_INTERNAL_ERROR = "FS_INTERNAL_ERROR"
FS_LIMIT_EXCEEDED = "FS_LIMIT_EXCEEDED"
FS_SCOPE_TOO_BROAD = "FS_SCOPE_TOO_BROAD"

_MAX_PUBLIC_ERROR_VALUE_CHARS = 120
_MAX_PUBLIC_ERROR_MESSAGE_CHARS = 240


@dataclass(slots=True)
class FilesystemErrorInfo:
    """Normalized filesystem error payload."""

    error_code: str
    error_message: str
    data: dict[str, Any] | None = None


class FilesystemToolError(Exception):
    """Structured exception used by filesystem handlers."""

    def __init__(self, error_code: str, error_message: str, *, data: dict[str, Any] | None = None):
        super().__init__(error_message)
        self.error_code = error_code
        self.error_message = error_message
        self.data = data


_ERROR_RETRIABLE: dict[str, bool] = {
    FS_INVALID_PATH: False,
    FS_NOT_FOUND: False,
    FS_NOT_FILE: False,
    FS_NOT_DIR: False,
    FS_PERMISSION_DENIED: False,
    FS_TOO_LARGE: True,
    FS_BINARY_DECODE_FAILED: False,
    FS_MATCH_NOT_FOUND: False,
    FS_MATCH_AMBIGUOUS: False,
    FS_FILE_CHANGED: False,
    FS_INVALID_REGEX: False,
    FS_VALIDATION_FAILED: False,
    FS_SCOPE_TOO_BROAD: False,
    FS_INTERNAL_ERROR: True,
    FS_LIMIT_EXCEEDED: True,
}
# A correctable failure is still non-retryable as-is: resending the identical
# request cannot succeed. It differs from a permanent environment failure in that
# the caller can fix it by changing arguments, so the recursion circuit gives it
# more correction room instead of ending the whole turn on the second identical
# call. Every code here names something the caller owns: the request shape, the
# oldText match, the regex, or a stale read.
_ERROR_CORRECTABLE: dict[str, bool] = {
    FS_VALIDATION_FAILED: True,
    FS_MATCH_NOT_FOUND: True,
    FS_MATCH_AMBIGUOUS: True,
    FS_INVALID_REGEX: True,
    FS_FILE_CHANGED: True,
}
_PATH_SCOPED_ERROR_CODES = frozenset(
    {
        FS_INVALID_PATH,
        FS_NOT_FOUND,
        FS_NOT_FILE,
        FS_NOT_DIR,
        FS_PERMISSION_DENIED,
        FS_SCOPE_TOO_BROAD,
    }
)


def should_include_allowed_roots_summary(error_code: str | None) -> bool:
    return str(error_code or "") in _PATH_SCOPED_ERROR_CODES
ERROR_DETAIL_PROMOTION_KEYS = (
    "field",
    "path",
    "reason",
    "hint",
    "next_action",
    "remediation",
    "unexpected_fields",
    "allowed_fields",
)
_FIELD_MESSAGE_PATTERNS = (
    re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_.\[\]]*)\s+is required\b", re.IGNORECASE),
    re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_.\[\]]*)\s+must\b", re.IGNORECASE),
)

_ERROR_REMEDIATION: dict[str, str] = {
    FS_INVALID_PATH: "유효한 절대 경로를 지정하고 list_allowed_directories 결과와 대조하세요.",
    FS_NOT_FOUND: "경로/파일명을 확인한 뒤 list_directory 또는 glob로 실제 경로를 먼저 찾으세요.",
    FS_NOT_FILE: "파일 경로를 지정하세요. 디렉토리라면 list_directory를 사용하세요.",
    FS_NOT_DIR: "디렉토리 경로를 지정하세요. 파일이라면 read_file을 사용하세요.",
    FS_PERMISSION_DENIED: "허용 경로 범위 내 경로를 사용하고 필요 시 list_allowed_directories를 먼저 호출하세요.",
    FS_TOO_LARGE: "검색 범위/파일 크기 제한을 줄이거나 모드를 quick에서 deep로 조정해 재시도하세요.",
    FS_BINARY_DECODE_FAILED: "텍스트 인코딩을 변경하거나 read_media_file/read_bytes 계열 접근을 사용하세요.",
    FS_MATCH_NOT_FOUND: "oldText를 파일 내용과 정확히 맞추거나 허용 가능한 경우 allow_fuzzy_match=true로 재시도하세요.",
    FS_MATCH_AMBIGUOUS: "oldText에 더 많은 주변 문맥을 포함해 단일 매치로 만들거나 replace_all=true가 의도에 맞는지 확인하세요.",
    FS_FILE_CHANGED: "읽은 뒤 다른 쪽이 파일을 바꿨습니다. 파일을 다시 읽고 현재 내용 기준으로 변경을 다시 만드세요.",
    FS_INVALID_REGEX: "정규식을 올바르게 이스케이프하거나 유효한 패턴으로 수정하세요.",
    FS_VALIDATION_FAILED: "입력 파라미터 스키마를 확인하고 필수값/타입을 수정하세요.",
    FS_SCOPE_TOO_BROAD: "검색 path를 프로젝트/하위 디렉토리로 좁혀 호출하세요.",
    FS_INTERNAL_ERROR: "잠시 후 재시도하고 trace_id로 서버 로그를 확인하세요.",
    FS_LIMIT_EXCEEDED: "max_nodes/max_results/time_budget_ms를 조정하거나 path/pattern 범위를 줄여 재시도하세요.",
}


def infer_error_code_from_message(message: str | None, default_code: str = FS_INTERNAL_ERROR) -> str:
    text = (message or "").lower()
    if not text:
        return default_code

    if "unknown encoding" in text or ("encoding" in text and "unknown" in text):
        return FS_VALIDATION_FAILED
    if "permission" in text or "access denied" in text or "read-only" in text:
        return FS_PERMISSION_DENIED
    if "not found" in text or "does not exist" in text:
        return FS_NOT_FOUND
    if "not a file" in text:
        return FS_NOT_FILE
    if "not a directory" in text or "directory not found" in text:
        return FS_NOT_DIR
    if "too large" in text or "exceeds" in text:
        return FS_TOO_LARGE
    if "decode" in text or "binary" in text:
        return FS_BINARY_DECODE_FAILED
    if (
        "invalid regex" in text
        or "regex parse error" in text
        or "unterminated subpattern" in text
        or "unrecognized escape sequence" in text
    ):
        return FS_INVALID_REGEX
    if "multiple matches" in text or "ambiguous" in text:
        return FS_MATCH_AMBIGUOUS
    if "not found in file" in text or "text not found" in text:
        return FS_MATCH_NOT_FOUND
    if "invalid" in text or "required" in text or "schema" in text:
        return FS_VALIDATION_FAILED
    if "time budget" in text or "limit" in text or "truncated" in text:
        return FS_LIMIT_EXCEEDED
    if "root search is blocked" in text or "scope too broad" in text:
        return FS_SCOPE_TOO_BROAD
    return default_code


def map_exception_to_error_code(error: Exception, default_code: str = FS_INTERNAL_ERROR) -> str:
    if isinstance(error, FilesystemToolError):
        return error.error_code
    if isinstance(error, PermissionError):
        return FS_PERMISSION_DENIED
    if isinstance(error, FileNotFoundError):
        return FS_NOT_FOUND
    if isinstance(error, IsADirectoryError):
        return FS_NOT_FILE
    if isinstance(error, NotADirectoryError):
        return FS_NOT_DIR
    if isinstance(error, UnicodeDecodeError):
        return FS_BINARY_DECODE_FAILED
    if isinstance(error, TimeoutError):
        return FS_LIMIT_EXCEEDED
    if isinstance(error, ValueError):
        return infer_error_code_from_message(str(error), FS_VALIDATION_FAILED)
    return infer_error_code_from_message(str(error), default_code)


def _compact_public_error_value(value: Any, *, max_chars: int = _MAX_PUBLIC_ERROR_VALUE_CHARS) -> str:
    text = str(value or "").strip()
    if len(text) <= max_chars:
        return text
    return " ".join(truncate_text_middle(text, max_chars=max_chars).split())


def _compact_public_error_message(message: str) -> str:
    text = str(message or "Filesystem error")
    if len(text) <= _MAX_PUBLIC_ERROR_MESSAGE_CHARS:
        return text
    return " ".join(truncate_text_middle(text, max_chars=_MAX_PUBLIC_ERROR_MESSAGE_CHARS).split())


def coerce_filesystem_error(error: Any, *, default_code: str = FS_INTERNAL_ERROR) -> FilesystemErrorInfo:
    """Convert arbitrary error into a normalized filesystem error."""
    if isinstance(error, FilesystemToolError):
        return FilesystemErrorInfo(
            error_code=error.error_code,
            error_message=_compact_public_error_message(error.error_message),
            data=error.data,
        )

    if isinstance(error, Exception):
        message = _compact_public_error_message(str(error) or error.__class__.__name__)
        return FilesystemErrorInfo(
            error_code=map_exception_to_error_code(error, default_code=default_code),
            error_message=message,
            data=None,
        )

    message = _compact_public_error_message(str(error) if error is not None else "Unknown filesystem error")
    return FilesystemErrorInfo(
        error_code=infer_error_code_from_message(message, default_code),
        error_message=message,
        data=None,
    )


def raise_fs_error(error_code: str, error_message: str, *, data: dict[str, Any] | None = None) -> None:
    raise FilesystemToolError(error_code=error_code, error_message=error_message, data=data)


def is_retriable_error(error_code: str | None) -> bool:
    if not error_code:
        return False
    return bool(_ERROR_RETRIABLE.get(str(error_code), False))


def is_correctable_error(error_code: str | None) -> bool:
    """True when the caller can resolve the failure by changing the request."""
    if not error_code:
        return False
    return bool(_ERROR_CORRECTABLE.get(str(error_code), False))


def remediation_for_error(error_code: str | None) -> str:
    if not error_code:
        return "입력과 경로를 확인한 뒤 재시도하세요."
    return _ERROR_REMEDIATION.get(str(error_code), "입력과 경로를 확인한 뒤 재시도하세요.")


def build_allowed_roots_summary(
    *,
    allowed_paths: list[str] | None,
    unrestricted: bool,
) -> dict[str, Any]:
    roots = [str(path) for path in (allowed_paths or []) if str(path).strip()]
    return {
        "unrestricted": bool(unrestricted),
        "count": len(roots),
        "roots": roots[:5],
        "truncated": len(roots) > 5,
    }


def _normalize_field_name(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return "input"
    return text[:1].lower() + text[1:]


def infer_error_field(
    *,
    error_code: str | None,
    message: str | None,
    detail: dict[str, Any] | None = None,
) -> str:
    detail = detail or {}
    if detail.get("field"):
        return _normalize_field_name(str(detail["field"]))
    if detail.get("path") is not None:
        return "path"

    normalized_code = str(error_code or "")
    if normalized_code in _PATH_SCOPED_ERROR_CODES:
        return "path"

    text = str(message or "").strip()
    for pattern in _FIELD_MESSAGE_PATTERNS:
        match = pattern.match(text)
        if match is not None:
            return _normalize_field_name(str(match.group(1)))

    lowered = text.lower()
    if "encoding" in lowered:
        return "encoding"
    if "item_name" in lowered and "path" not in lowered:
        return "item_name"
    if "path" in lowered or "file" in lowered or "directory" in lowered:
        return "path"
    return "input"


def normalize_error_detail_map(
    detail: Any | None,
    *,
    error_code: str | None,
    message: str | None,
    allowed_roots_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if isinstance(detail, dict):
        normalized = dict(detail)
    elif detail is None:
        normalized = {}
    else:
        normalized = {"message": str(detail)}

    normalized.setdefault("message", str(message or "Filesystem error"))
    normalized.setdefault(
        "field",
        infer_error_field(
            error_code=error_code,
            message=message,
            detail=normalized,
        ),
    )
    if (
        allowed_roots_summary is not None
        and should_include_allowed_roots_summary(error_code)
        and "allowed_roots_summary" not in normalized
    ):
        normalized["allowed_roots_summary"] = dict(allowed_roots_summary)
    return normalized


def promote_error_detail_fields(error_obj: dict[str, Any], detail: dict[str, Any]) -> None:
    """Expose shortcut fields derived from canonical error.detail."""

    for key in ERROR_DETAIL_PROMOTION_KEYS:
        value = detail.get(key)
        if value is not None and error_obj.get(key) is None:
            error_obj[key] = value


def build_standard_error_contract(
    *,
    error_code: str,
    message: str,
    detail: Any | None = None,
    next_action: str | None = None,
) -> dict[str, Any]:
    resolved_message = str(message or "Filesystem error")
    resolved_detail = normalize_error_detail_map(
        detail,
        error_code=error_code,
        message=resolved_message,
    )

    path: Any | None = None
    if isinstance(resolved_detail, dict):
        if resolved_detail.get("path") is not None:
            path = resolved_detail.get("path")
        else:
            nested_detail = resolved_detail.get("detail")
            if isinstance(nested_detail, dict) and nested_detail.get("path") is not None:
                path = nested_detail.get("path")

    remediation = remediation_for_error(error_code)
    contract = {
        "code": str(error_code),
        "message": resolved_message,
        "detail": resolved_detail,
        "retriable": is_retriable_error(error_code),
        "correctable": is_correctable_error(error_code),
        "remediation": remediation,
    }
    if next_action is not None:
        contract["next_action"] = str(next_action)
    promote_error_detail_fields(contract, resolved_detail)
    if path is not None:
        contract["path"] = path
    return contract


__all__ = [
    "FS_INVALID_PATH",
    "FS_NOT_FOUND",
    "FS_NOT_FILE",
    "FS_NOT_DIR",
    "FS_PERMISSION_DENIED",
    "FS_TOO_LARGE",
    "FS_BINARY_DECODE_FAILED",
    "FS_MATCH_NOT_FOUND",
    "FS_MATCH_AMBIGUOUS",
    "FS_FILE_CHANGED",
    "FS_INVALID_REGEX",
    "FS_VALIDATION_FAILED",
    "FS_INTERNAL_ERROR",
    "FS_LIMIT_EXCEEDED",
    "FS_SCOPE_TOO_BROAD",
    "ERROR_DETAIL_PROMOTION_KEYS",
    "FilesystemErrorInfo",
    "FilesystemToolError",
    "build_allowed_roots_summary",
    "build_standard_error_contract",
    "infer_error_code_from_message",
    "infer_error_field",
    "is_retriable_error",
    "map_exception_to_error_code",
    "normalize_error_detail_map",
    "promote_error_detail_fields",
    "remediation_for_error",
    "should_include_allowed_roots_summary",
    "coerce_filesystem_error",
    "raise_fs_error",
]
