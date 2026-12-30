from __future__ import annotations

from dataclasses import dataclass
from typing import Any


def normalize_binding(value: Any) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    return normalized or None


@dataclass(frozen=True)
class HitlBindingValidationResult:
    is_valid: bool
    reason: str | None = None
    detail: str | None = None


def validate_hitl_resolve_binding(
    *,
    pending_info: dict[str, Any],
    request_user_id: Any,
    request_session_id: Any = None,
    request_execution_id: Any = None,
) -> HitlBindingValidationResult:
    """
    HITL resolve 요청의 바인딩 무결성 검증.

    정책:
    - pending.user_id가 있으면 request.user_id와 반드시 일치
    - pending.session_id가 있으면 request.session_id가 반드시 존재하고 일치
    - pending.execution_id가 있으면 request.execution_id가 반드시 존재하고 일치
    """
    pending_user_id = normalize_binding(pending_info.get("user_id"))
    pending_session_id = normalize_binding(pending_info.get("session_id"))
    pending_execution_id = normalize_binding(pending_info.get("execution_id"))

    normalized_request_user_id = normalize_binding(request_user_id)
    normalized_request_session_id = normalize_binding(request_session_id)
    normalized_request_execution_id = normalize_binding(request_execution_id)

    if pending_user_id and normalized_request_user_id != pending_user_id:
        return HitlBindingValidationResult(
            is_valid=False,
            reason="user_mismatch",
            detail="HITL 요청 소유자와 일치하지 않습니다.",
        )

    if pending_session_id:
        if not normalized_request_session_id:
            return HitlBindingValidationResult(
                is_valid=False,
                reason="session_missing",
                detail="session_id가 필요합니다. HITL 요청 컨텍스트와 함께 다시 시도하세요.",
            )
        if normalized_request_session_id != pending_session_id:
            return HitlBindingValidationResult(
                is_valid=False,
                reason="session_mismatch",
                detail="HITL 세션 컨텍스트가 일치하지 않습니다.",
            )

    if pending_execution_id:
        if not normalized_request_execution_id:
            return HitlBindingValidationResult(
                is_valid=False,
                reason="execution_missing",
                detail="execution_id가 필요합니다. HITL 요청 컨텍스트와 함께 다시 시도하세요.",
            )
        if normalized_request_execution_id != pending_execution_id:
            return HitlBindingValidationResult(
                is_valid=False,
                reason="execution_mismatch",
                detail="HITL 실행 컨텍스트가 일치하지 않습니다.",
            )

    return HitlBindingValidationResult(is_valid=True)
