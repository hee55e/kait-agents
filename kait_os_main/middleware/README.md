> **Overview**: `kait_os_main/middleware`는 FastAPI 요청 경로에서 `RateLimiter`, `SecurityMiddleware`, `RequestValidationMiddleware`를 제공하는 HTTP 보호 레이어.

## Mechanism
### Inventory
- 전체 파일 수: `6`
- 소스 파일 수(`__pycache__` 제외): `2`
- 확인 완료: `6/6` (소스 `2/2`, 캐시 `4/4`)

### Components
- `__init__.py`: `SecurityMiddleware`, `RequestValidationMiddleware`, `RateLimiter`, `create_security_middleware` export.
- `security.py`
- 핵심 심볼: `RateLimiter._get_client_id()`, `_cleanup_old_requests()`, `is_allowed()`.
- 핵심 심볼: `SecurityMiddleware.dispatch()`, `RequestValidationMiddleware.dispatch()`.
- 팩토리: `create_security_middleware(app, rate_limit_requests_per_minute=60)`.
- 앱 연결 지점: `kait_os_main/app.py`에서 미들웨어 import 및 등록.

## Evolution Protocol
- HTTP 상태 코드 계약(`429`, `413`, `415`) 유지.
- 보안 헤더 주입 로직과 CORS 조건 로직 분리 유지.
- 요청 제한 정책 변경 시 `RateLimiter`와 운영 설정(`ALLOWED_ORIGINS`, `MAX_CONTENT_LENGTH`) 동시 검증.
