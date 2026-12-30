# 파일명: core/orchestration/graph/recovery/patterns.py
"""
에러 패턴 인식 및 분류 시스템

에러를 패턴 기반으로 분류하여 적절한 복구 전략을 선택할 수 있게 합니다.
"""

import logging
import re
from dataclasses import dataclass, field
from enum import Enum, auto
from re import Pattern
from typing import Any

from kait_os_main.core.common.error_taxonomy import exception_chain

logger = logging.getLogger(__name__)


class ErrorCategory(Enum):
    """에러 카테고리"""

    # 일시적 에러 (재시도 가능)
    TRANSIENT = auto()  # 일시적 오류 (네트워크, 타임아웃 등)
    RATE_LIMITED = auto()  # 속도 제한
    RESOURCE_BUSY = auto()  # 리소스 사용 중

    # 설정 에러
    CONFIG_ERROR = auto()  # 설정 오류
    VALIDATION_ERROR = auto()  # 검증 실패
    AUTH_ERROR = auto()  # 인증/권한 오류

    # 런타임 에러
    RUNTIME_ERROR = auto()  # 런타임 오류
    DATA_ERROR = auto()  # 데이터 오류
    DEPENDENCY_ERROR = auto()  # 의존성 오류

    # 외부 서비스 에러
    API_ERROR = auto()  # 외부 API 오류
    LLM_ERROR = auto()  # LLM 프로바이더 오류
    TOOL_ERROR = auto()  # 도구 실행 오류

    # 치명적 에러
    FATAL = auto()  # 복구 불가능

    # 알 수 없음
    UNKNOWN = auto()


@dataclass
class ErrorPattern:
    """에러 패턴 정의"""

    name: str
    category: ErrorCategory
    patterns: list[str]  # 정규식 패턴들
    error_types: list[str] = field(default_factory=list)  # 예외 타입들
    http_codes: list[int] = field(default_factory=list)  # HTTP 상태 코드
    priority: int = 0  # 높을수록 우선 매칭
    recoverable: bool = True
    suggested_actions: list[str] = field(default_factory=list)

    def __post_init__(self):
        # 정규식 패턴 컴파일
        self._compiled_patterns: list[Pattern] = []
        for pattern in self.patterns:
            try:
                self._compiled_patterns.append(re.compile(pattern, re.IGNORECASE | re.DOTALL))
            except re.error as e:
                logger.warning(f"Invalid regex pattern '{pattern}': {e}")


@dataclass
class MatchResult:
    """패턴 매칭 결과"""

    matched: bool
    pattern: ErrorPattern | None = None
    category: ErrorCategory = ErrorCategory.UNKNOWN
    confidence: float = 0.0
    matched_text: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class PatternMatcher:
    """에러 패턴 매처"""

    # 기본 에러 패턴들
    DEFAULT_PATTERNS: list[ErrorPattern] = [
        # Rate Limiting (Smart Parsing)
        ErrorPattern(
            name="gemini_invalid_function_history",
            category=ErrorCategory.VALIDATION_ERROR,
            patterns=[
                r"gemini function-call history is invalid",
                r"orphan function_call turn",
                r"orphan function_response turn",
                r"unresolved function_call block",
            ],
            error_types=["ValueError"],
            priority=110,
            recoverable=False,
            suggested_actions=["inspect_history_sequence", "fix_context_builder"],
        ),
        ErrorPattern(
            name="rate_limit",
            category=ErrorCategory.RATE_LIMITED,
            patterns=[
                r"rate.?limit.*?try again in (?P<wait_seconds>\d+).?s",  # "Try again in 20s"
                r"retry.?after\D+(?P<wait_seconds>\d+)",  # "Retry-After: 30", "Retry-After 15"
                r"wait (?P<wait_seconds>\d+) seconds",  # "Wait 15 seconds"
                r"rate.?limit",  # Fallback generic
                r"too.?many.?requests",
                r"quota.?exceeded",
                r"throttl",
            ],
            http_codes=[429],
            priority=100,
            recoverable=True,
            suggested_actions=["wait_and_retry", "reduce_rate"],
        ),
        ErrorPattern(
            name="model_cooldown",
            category=ErrorCategory.RATE_LIMITED,
            patterns=[
                r"model_cooldown",
                r"all credentials for model .* cooling down",
                r"credentials.*cooling down",
            ],
            error_types=["RateLimitError"],
            http_codes=[429],
            priority=105,
            recoverable=False,
            suggested_actions=["wait_for_cooldown_end", "switch_model_or_credentials"],
        ),
        # Provider capacity — the provider itself is full, no quota of ours was
        # exceeded.  Distinct from `rate_limit` (our own quota) and invisible to
        # `server_error`, whose `server.?error` never matches "servers are
        # currently overloaded".  Without this entry the error fell through to
        # UNKNOWN, where `analyze_error` reads `recoverable` off absent metadata
        # and defaults it to True — a category no strategy accepts, reported as
        # "all strategies failed" after trying none.
        #
        # recoverable=False is deliberate: by the time the graph sees this, the
        # provider stream layer already spent its own overload budget (see
        # `provider_stream_retry_policy`), so re-running the node would re-send
        # the whole prompt into the same saturated pool.  Same shape as
        # `model_cooldown`: a capacity wall is not auto-recoverable here, and the
        # suggested actions carry what actually helps.
        ErrorPattern(
            name="provider_overload",
            category=ErrorCategory.RESOURCE_BUSY,
            patterns=[
                r"server_is_overloaded",
                r"overloaded_error",
                r"server[s]?.{0,20}(?:is|are).{0,20}overloaded",
                r"(?:model|server|provider)[s]?.{0,20}(?:is|are).{0,20}at.?capacity",
                r"currently.?overloaded",
            ],
            priority=95,
            recoverable=False,
            suggested_actions=["wait_for_provider_capacity", "switch_model_or_credentials"],
        ),
        # Timeout
        ErrorPattern(
            name="timeout",
            category=ErrorCategory.TRANSIENT,
            patterns=[
                r"timeout",
                r"timed?.?out",
                r"deadline.?exceeded",
                r"connection.?timed",
            ],
            error_types=["TimeoutError", "asyncio.TimeoutError"],
            priority=90,
            recoverable=True,
            suggested_actions=["retry", "increase_timeout"],
        ),
        # Network Errors
        ErrorPattern(
            name="network",
            category=ErrorCategory.TRANSIENT,
            patterns=[
                r"connection.?(refused|reset|aborted)",
                r"connection.?closed",
                r"network.?(error|unreachable)",
                r"dns.?(error|resolution)",
                r"socket.?error",
                r"remote.?protocol.?error",
                r"peer.?closed.?connection",
                r"incomplete.?chunked.?read",
                r"econnrefused",
                r"enotfound",
            ],
            error_types=[
                "ConnectionError",
                "ConnectionRefusedError",
                "OSError",
                "RemoteProtocolError",
                "TransportError",
                "NetworkError",
                "ProtocolError",
                "ConnectError",
                "ReadError",
                "WriteError",
            ],
            priority=85,
            recoverable=True,
            suggested_actions=["retry", "check_network"],
        ),
        # Authentication
        ErrorPattern(
            name="auth",
            category=ErrorCategory.AUTH_ERROR,
            patterns=[
                r"unauthorized",
                r"authentication.?(failed|error|required)",
                r"invalid.?(token|api.?key|credential)",
                r"access.?denied",
                r"permission.?denied",
                r"insufficient.?permissions?",
                r"missing.?scopes?",
                r"missing_scope",
                r"forbidden",
            ],
            error_types=["AuthenticationError", "PermissionDeniedError"],
            http_codes=[401, 403],
            priority=80,
            recoverable=False,
            suggested_actions=["check_credentials", "refresh_token"],
        ),
        # LLM Specific
        ErrorPattern(
            name="llm_overloaded",
            category=ErrorCategory.LLM_ERROR,
            patterns=[
                r"model.?overloaded",
                r"server.?overloaded",
                r"capacity.?exceeded",
                r"service.?unavailable",
            ],
            http_codes=[503, 529],
            priority=75,
            recoverable=True,
            suggested_actions=["wait_and_retry", "fallback_model"],
        ),
        ErrorPattern(
            name="provider_processing_error",
            category=ErrorCategory.API_ERROR,
            patterns=[
                r"an error occurred while processing your request.*please include the request id",
                r"an error occurred while processing your request.*help\.openai\.com",
                r"an error occurred while processing your request",
            ],
            priority=74,
            recoverable=True,
            suggested_actions=["retry", "check_service_status"],
        ),
        ErrorPattern(
            name="llm_context_length",
            category=ErrorCategory.LLM_ERROR,
            patterns=[
                r"maximum context length is (?P<max_tokens>\d+) tokens.+resulted in (?P<actual_tokens>\d+) tokens",  # OpenAI style
                r"context.?length",
                r"token.?limit",
                r"max.?tokens",
                r"input.?too.?long",
            ],
            error_types=["ValueError"],
            priority=95,
            recoverable=True,
            suggested_actions=["truncate_input", "use_larger_model"],
        ),

        # The provider stream ended without a final assistant output token.
        # Without this entry the error fell through to UNKNOWN: no strategy
        # accepted it, and the only strategy that claimed it was `transform`
        # through its bare "token" length keyword (2026-12-18 03:20Z
        # NoFinalResponseTokenError -> Tried: ['transform'] -> interrupted).
        ErrorPattern(
            name="llm_no_final_output",
            category=ErrorCategory.LLM_ERROR,
            patterns=[
                r"ended without a final assistant output token",
            ],
            error_types=["NoFinalResponseTokenError"],
            priority=76,
            recoverable=True,
            suggested_actions=["retry", "fallback_model"],
        ),
        ErrorPattern(
            name="llm_content_filter",
            category=ErrorCategory.LLM_ERROR,
            patterns=[
                r"content.?filter",
                r"safety.?system",
                r"blocked",
                r"harmful.?content",
            ],
            priority=65,
            recoverable=False,
            suggested_actions=["modify_input", "review_content"],
        ),
        # Validation
        ErrorPattern(
            name="validation",
            category=ErrorCategory.VALIDATION_ERROR,
            patterns=[
                r"validation.?(error|failed)",
                r"invalid.?(input|argument|parameter|value)",
                r"missing.?(required|field|parameter)",
                r"type.?error",
            ],
            error_types=["ValidationError", "ValueError", "TypeError"],
            priority=60,
            recoverable=False,
            suggested_actions=["fix_input", "check_schema"],
        ),
        # Tool Errors
        ErrorPattern(
            name="tool_not_found",
            category=ErrorCategory.TOOL_ERROR,
            patterns=[
                r"tool.?(not.?found|missing|unknown)",
                r"unknown.?tool",
                r"no.?such.?tool",
            ],
            priority=55,
            recoverable=False,
            suggested_actions=["check_tool_name", "register_tool"],
        ),
        ErrorPattern(
            name="tool_execution",
            category=ErrorCategory.TOOL_ERROR,
            patterns=[
                r"tool.?execution.?(failed|error)",
                r"failed.?to.?execute.?tool",
            ],
            priority=50,
            recoverable=True,
            suggested_actions=["retry", "check_tool_config"],
        ),
        # Resource
        ErrorPattern(
            name="resource_not_found",
            category=ErrorCategory.DATA_ERROR,
            patterns=[
                r"(resource|file|object|item).?not.?found",
                r"404",
                r"does.?not.?exist",
            ],
            http_codes=[404],
            priority=45,
            recoverable=False,
            suggested_actions=["check_resource_id"],
        ),
        # Server Errors
        ErrorPattern(
            name="server_error",
            category=ErrorCategory.API_ERROR,
            patterns=[
                r"internal.?server.?error",
                r"server.?error",
                r"500",
                r"502",
                r"504",
            ],
            http_codes=[500, 502, 504],
            priority=40,
            recoverable=True,
            suggested_actions=["retry", "check_service_status"],
        ),
        # JSON/Parsing
        ErrorPattern(
            name="json_error",
            category=ErrorCategory.DATA_ERROR,
            patterns=[
                r"json.?(decode|parse|error)",
                r"invalid.?json",
                r"unexpected.?token",
                r"syntax.?error",
            ],
            error_types=["JSONDecodeError", "json.decoder.JSONDecodeError"],
            priority=35,
            recoverable=True,
            suggested_actions=["fix_json", "request_structured_output"],
        ),
        # Memory/Resource
        ErrorPattern(
            name="memory",
            category=ErrorCategory.RESOURCE_BUSY,
            patterns=[
                r"out.?of.?memory",
                r"memory.?error",
                r"oom",
                r"resource.?exhausted",
            ],
            error_types=["MemoryError"],
            priority=30,
            recoverable=False,
            suggested_actions=["reduce_batch_size", "clear_cache"],
        ),
    ]

    def __init__(self, custom_patterns: list[ErrorPattern] | None = None):
        """
        Args:
            custom_patterns: 추가 커스텀 패턴들
        """
        self._patterns = list(self.DEFAULT_PATTERNS)
        if custom_patterns:
            self._patterns.extend(custom_patterns)
        # 우선순위로 정렬
        self._patterns.sort(key=lambda p: -p.priority)

    def add_pattern(self, pattern: ErrorPattern):
        """패턴 추가"""
        self._patterns.append(pattern)
        self._patterns.sort(key=lambda p: -p.priority)

    def match(
        self,
        error: Exception,
        error_text: str | None = None,
        http_code: int | None = None,
        context: dict[str, Any] | None = None,
    ) -> MatchResult:
        """
        에러를 패턴과 매칭

        Args:
            error: 예외 객체
            error_text: 에러 메시지 (없으면 str(error) 사용)
            http_code: HTTP 상태 코드 (있는 경우)
            context: 추가 컨텍스트

        Returns:
            MatchResult: 매칭 결과
        """
        error_type = type(error).__name__
        text = error_text or str(error)
        context = context or {}

        # openai SDK는 스트림 중단을 APIConnectionError("Connection error.")로 감싸고
        # 실제 원인(h11/httpcore2/httpx2 RemoteProtocolError, "incomplete chunked read")은
        # __cause__ 체인에만 남긴다. 최상위 타입명/문자열만 보면 이 실패가 UNKNOWN으로
        # 떨어져 복구 전략이 하나도 받지 않는다 (2026-12-21 12:31Z 실행 3건 FAILED).
        # HTTP 코드는 이미 체인에서 읽고 있었으므로 타입명과 문구도 같은 범위로 맞춘다.
        chain = exception_chain(error)
        nested = chain[1:]
        root_type = type(nested[-1]).__name__ if nested else None
        nested_types = {type(item).__name__ for item in nested}
        nested_text = " | ".join(
            f"{type(item).__name__}: {item}" for item in nested
        )
        search_text = f"{text} | {nested_text}" if nested_text else text

        # 호출부가 http_code를 넘기지 않아도 예외 자체가 들고 있는 상태 코드를 읽는다.
        # NodeExecution은 http_code 없이 try_recover를 부르므로, 503 본문 문구가 어떤
        # 정규식에도 걸리지 않으면 UNKNOWN으로 떨어져 전략이 하나도 받지 않는다
        # (2026-12-17 10:29 endpoint_unavailable 503 → 복구 0회 → 실행 FAILED).
        if http_code is None:
            http_code = self._extract_http_code(error, text)

        best_match: ErrorPattern | None = None
        best_confidence = 0.0
        matched_text = None
        best_extracted_info: dict[str, Any] = {}

        for pattern in self._patterns:
            confidence = 0.0
            current_matched_text = None
            current_extracted_info: dict[str, Any] = {}

            # 1. 에러 타입 매칭 (높은 신뢰도)
            if error_type in pattern.error_types:
                confidence = max(confidence, 0.9)

            # 1b. 예외 체인 타입 매칭 — 근본 원인이 가장 구체적이므로 중간 래퍼보다 높다.
            if root_type and root_type in pattern.error_types:
                confidence = max(confidence, 0.88)
            elif nested_types & set(pattern.error_types):
                confidence = max(confidence, 0.8)

            # 2. HTTP 코드 매칭 (높은 신뢰도)
            if http_code and http_code in pattern.http_codes:
                confidence = max(confidence, 0.85)

            # 3. 정규식 패턴 매칭
            for regex in pattern._compiled_patterns:
                match = regex.search(search_text)
                if match:
                    # 매칭 길이에 따른 신뢰도 조정
                    match_ratio = len(match.group()) / max(len(search_text), 1)
                    pattern_confidence = 0.7 + (match_ratio * 0.2)

                    if pattern_confidence > confidence:
                        confidence = pattern_confidence
                        current_matched_text = match.group()

                    # Extract Named Groups (Semantic Parsing) - Always try to extract if matched!
                    # HTTP 코드로 이미 높은 점수를 얻었더라도, 정규식에서 세부 정보를 뽑아야 함
                    extracted = match.groupdict()
                    if extracted:
                        # 숫자형 데이터 자동 변환
                        for k, v in extracted.items():
                            if v and v.isdigit():
                                current_extracted_info[k] = int(v)
                            else:
                                current_extracted_info[k] = v

                    # 매칭되었으면 더 이상 다른 정규식 볼 필요 없음 (가장 구체적인 패턴이 먼저 오도록 리스트 정렬 전제)
                    break

            if confidence > best_confidence:
                best_confidence = confidence
                best_match = pattern
                matched_text = current_matched_text
                best_extracted_info = current_extracted_info

        merged_metadata = {"error_type": error_type}
        if root_type:
            merged_metadata["root_cause_type"] = root_type
        if best_extracted_info:
            merged_metadata.update(best_extracted_info)

        if best_match and best_confidence > 0.5:
            # 결과 생성 시 추출된 정보 포함
            final_metadata = {
                "error_type": error_type,
                "http_code": http_code,
                "recoverable": best_match.recoverable,
                "suggested_actions": best_match.suggested_actions,
            }
            final_metadata.update(merged_metadata)

            return MatchResult(
                matched=True,
                pattern=best_match,
                category=best_match.category,
                confidence=best_confidence,
                matched_text=matched_text,
                metadata=final_metadata,
            )

        return MatchResult(
            matched=False,
            category=ErrorCategory.UNKNOWN,
            confidence=0.0,
            metadata=merged_metadata,
        )

    @staticmethod
    def _extract_http_code(error: Exception, text: str) -> int | None:
        """예외 체인에서 HTTP 상태 코드를 읽는다 (호출부가 넘기지 않은 경우).

        openai SDK는 status_code를 예외에 직접 싣고, 감싸진 예외는 메시지에만
        남을 수 있어 둘 다 본다. 4xx/5xx만 상태 코드로 인정한다.
        """
        current: Exception | None = error
        seen: set[int] = set()
        for _ in range(8):
            if current is None or id(current) in seen:
                break
            seen.add(id(current))
            for candidate in (
                getattr(current, "status_code", None),
                getattr(getattr(current, "response", None), "status_code", None),
                getattr(current, "status", None),
            ):
                if isinstance(candidate, int) and 400 <= candidate < 600:
                    return candidate
            cause = getattr(current, "__cause__", None)
            context = getattr(current, "__context__", None)
            current = cause if isinstance(cause, Exception) else (
                context if isinstance(context, Exception) else None
            )

        match = re.search(r"error code:\s*([45]\d{2})\b", text, re.IGNORECASE)
        if match:
            return int(match.group(1))
        return None

    def get_recovery_actions(self, error: Exception) -> list[str]:
        """에러에 대한 권장 복구 액션 목록"""
        result = self.match(error)
        if result.matched and result.pattern:
            return result.pattern.suggested_actions
        return ["retry", "skip", "fail"]

    def is_recoverable(self, error: Exception) -> bool:
        """에러가 복구 가능한지 판단"""
        result = self.match(error)
        if result.matched and result.pattern:
            return result.pattern.recoverable
        return False
