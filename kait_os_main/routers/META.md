## Intent
`kait_os_main/routers`의 목적은 내부 실행 시스템(Core/Service)의 복잡한 호출 경로를 외부 인터페이스 계약(HTTP+SSE)으로 분리해, 접근 제어와 입력/출력 스키마를 일관되게 관리하는 것.

## Linkage
- 상위 조립: `kait_os_main/app.py`가 모든 라우터를 직접 import 및 등록.
- 하위 실행: `kait_os_main/services/*`로 실제 로직 위임.
- 데이터 경계: `kait_os_main/schemas/*`를 통해 API payload/response 계약 고정.
- 인증/권한 경계: `kait_os_main/services/system/authn/runtime/security.py` + `kait_os_main/routers/dependencies.py`.
- 이벤트 경계: conversation/execution/terminal/viewport 라우터가 SSE/WebSocket 경로를 노출.

## Constraints
- `routers/__init__.py`의 no-import 정책(지연 로딩) 유지.
- 라우터 계층에서 도메인 핵심 로직을 직접 소유하지 않고 서비스 호출을 유지.
- prefix/tags/response_model 변경 시 `app.py` 등록 및 클라이언트 계약을 동시에 갱신.
