# 파일명: middleware/security.py
# KAIT AI OS 보안 미들웨어

import os
import time
from collections import defaultdict

from fastapi import Request, status
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from kait_os_main.core.config import config
from kait_os_main.utils.logger import get_logger

logger = get_logger("security_middleware")


class RateLimiter:
    """Rate Limiting 구현"""

    def __init__(self, requests_per_minute: int = 60, requests_per_hour: int = 1000):
        self.requests_per_minute = requests_per_minute
        self.requests_per_hour = requests_per_hour
        self.minute_requests: dict[str, list[float]] = defaultdict(list)
        self.hour_requests: dict[str, list[float]] = defaultdict(list)

    def _get_client_id(self, request: Request) -> str:
        """클라이언트 식별자 생성"""
        # X-Forwarded-For 헤더 확인 (프록시 환경)
        forwarded_for = request.headers.get("X-Forwarded-For")
        if forwarded_for:
            client_ip = forwarded_for.split(",")[0].strip()
        else:
            client_ip = request.client.host if request.client else "unknown"

        # 사용자 ID가 있으면 함께 사용
        user_id = getattr(request.state, "user_id", None)
        if user_id:
            return f"{client_ip}:{user_id}"
        return client_ip

    def _cleanup_old_requests(self, client_id: str):
        """오래된 요청 기록 정리"""
        current_time = time.time()

        # 1분 이전 요청 제거
        self.minute_requests[client_id] = [
            req_time for req_time in self.minute_requests[client_id] if current_time - req_time < 60
        ]

        # 1시간 이전 요청 제거
        self.hour_requests[client_id] = [
            req_time for req_time in self.hour_requests[client_id] if current_time - req_time < 3600
        ]

    def is_allowed(self, request: Request) -> bool:
        """요청이 허용되는지 확인"""
        client_id = self._get_client_id(request)
        current_time = time.time()

        self._cleanup_old_requests(client_id)

        # 분당 제한 확인
        if len(self.minute_requests[client_id]) >= self.requests_per_minute:
            return False

        # 시간당 제한 확인
        if len(self.hour_requests[client_id]) >= self.requests_per_hour:
            return False

        # 요청 기록 추가
        self.minute_requests[client_id].append(current_time)
        self.hour_requests[client_id].append(current_time)

        return True


class SecurityMiddleware(BaseHTTPMiddleware):
    """보안 미들웨어"""

    def __init__(self, app, rate_limiter: RateLimiter | None = None):
        super().__init__(app)
        self.rate_limiter = rate_limiter or RateLimiter()

        # 허용된 CORS 오리진
        self.allowed_origins = os.getenv("ALLOWED_ORIGINS", "*").split(",")

        # 보안 헤더 설정
        self.security_headers = {
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "X-XSS-Protection": "1; mode=block",
            "Referrer-Policy": "strict-origin-when-cross-origin",
            "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline';",
        }

    async def dispatch(self, request: Request, call_next):
        """요청 처리"""
        start_time = time.time()

        try:
            # Rate Limiting 확인
            if not self.rate_limiter.is_allowed(request):
                logger.warning(
                    "Rate limit exceeded",
                    extra={
                        "client_ip": request.client.host if request.client else "unknown",
                        "path": request.url.path,
                        "method": request.method,
                    },
                )
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    content={
                        "error": "Rate limit exceeded",
                        "error_code": "RATE_LIMIT_ERROR",
                        "message": "Too many requests. Please try again later.",
                    },
                )

            # CORS 헤더 추가
            origin = request.headers.get("Origin")
            if origin and (self.allowed_origins == ["*"] or origin in self.allowed_origins):
                request.state.cors_origin = origin

            # 요청 처리
            response = await call_next(request)

            # 보안 헤더 추가
            for header, value in self.security_headers.items():
                if header == "Content-Security-Policy" and response.headers.get(header):
                    # Multiple enforced CSP policies intersect; never overwrite a
                    # route's stricter SVG sandbox with the application default.
                    response.headers.append(header, value)
                else:
                    response.headers[header] = value

            # CORS 헤더 추가
            if hasattr(request.state, "cors_origin"):
                response.headers["Access-Control-Allow-Origin"] = request.state.cors_origin
                response.headers["Access-Control-Allow-Credentials"] = "true"
                response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
                response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"

            # 요청 로깅
            duration = (time.time() - start_time) * 1000
            logger.info(
                f"Request processed: {request.method} {request.url.path}",
                extra={
                    "client_ip": request.client.host if request.client else "unknown",
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": int(duration),
                    "user_agent": request.headers.get("User-Agent", ""),
                },
            )

            return response

        except Exception as e:
            # 오류 로깅
            duration = (time.time() - start_time) * 1000
            logger.error(
                f"Request failed: {request.method} {request.url.path}",
                extra={
                    "client_ip": request.client.host if request.client else "unknown",
                    "method": request.method,
                    "path": request.url.path,
                    "duration_ms": int(duration),
                    "error": str(e),
                },
            )
            raise


class RequestValidationMiddleware(BaseHTTPMiddleware):
    """요청 검증 미들웨어"""

    def __init__(self, app):
        super().__init__(app)
        self.max_content_length = config.MAX_CONTENT_LENGTH
        self.allowed_content_types = [
            "application/json",
            "application/x-www-form-urlencoded",
            "multipart/form-data",
            "text/plain",
        ]

    async def dispatch(self, request: Request, call_next):
        """요청 검증"""
        # Content-Length 확인
        content_length = request.headers.get("Content-Length")
        if content_length and int(content_length) > self.max_content_length:
            return JSONResponse(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                content={
                    "error": "Request too large",
                    "error_code": "REQUEST_TOO_LARGE",
                    "message": f"Request size exceeds maximum allowed size of {self.max_content_length} bytes",
                },
            )

        # Content-Type 확인 (POST/PUT 요청에만)
        if request.method in ["POST", "PUT", "PATCH"]:
            content_type = request.headers.get("Content-Type", "")
            if not any(allowed_type in content_type for allowed_type in self.allowed_content_types):
                return JSONResponse(
                    status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    content={
                        "error": "Unsupported media type",
                        "error_code": "UNSUPPORTED_MEDIA_TYPE",
                        "message": f"Content-Type {content_type} is not supported",
                    },
                )

        return await call_next(request)


# 미들웨어 팩토리 함수
def create_security_middleware(app, rate_limit_requests_per_minute: int = 60):
    """보안 미들웨어 생성"""
    rate_limiter = RateLimiter(requests_per_minute=rate_limit_requests_per_minute)
    return SecurityMiddleware(app, rate_limiter)
