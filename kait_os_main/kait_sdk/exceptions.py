"""
KAIT SDK Exception Classes
"""


class KAITSDKException(Exception):
    """Base exception for KAIT SDK"""

    pass


class KAITAPIException(KAITSDKException):
    """API 호출 실패"""

    def __init__(self, status_code: int, detail: str, response_data: dict | None = None):
        self.status_code = status_code
        self.detail = detail
        self.response_data = response_data
        super().__init__(f"API Error {status_code}: {detail}")

    @classmethod
    def from_response(cls, response):
        """httpx.Response로부터 예외 생성"""
        try:
            data = response.json()
            detail = data.get("detail", response.text)
            return cls(response.status_code, detail, data)
        except Exception:
            return cls(response.status_code, response.text, None)


class AuthenticationError(KAITSDKException):
    """인증 실패"""

    pass


class TokenExpiredError(AuthenticationError):
    """토큰 만료"""

    pass


class ValidationError(KAITSDKException):
    """입력 검증 실패"""

    pass


class GraphValidationError(ValidationError):
    """그래프 구조 검증 실패"""

    pass


class NetworkError(KAITSDKException):
    """네트워크 연결 실패"""

    pass


class KAITTimeoutError(KAITSDKException):
    """요청 타임아웃"""

    pass


# Backward compatibility alias
TimeoutError = KAITTimeoutError
