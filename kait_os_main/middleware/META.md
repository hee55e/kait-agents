## Intent
`kait_os_main/middleware`는 라우터 진입 전 요청을 정규화하고 과부하/비정상 요청을 조기에 차단하기 위한 전처리 계층.

## Linkage
- 상위 조립: `kait_os_main/app.py`.
- 로깅 연계: `kait_os_main/utils/logger.py`.
- 프레임워크 기반: `starlette.middleware.base.BaseHTTPMiddleware`, `fastapi.Request`.

## Constraints
- 미들웨어는 비즈니스 로직을 포함하지 않음.
- 차단 응답 payload(`error`, `error_code`, `message`) 구조 유지.
- 클라이언트 식별 로직(`X-Forwarded-For`, `request.state.user_id`) 호환성 유지.
