## Intent
`kait_os_main/startup`은 앱 기동 시 도구 레지스트리 초기화 시점을 중앙화하여 기동 비용과 가시성을 통제하기 위한 계층.

## Linkage
- 앱 기동 연계: `kait_os_main/app.py`의 lifespan startup 단계.
- 상태 API 연계: `kait_os_main/routers/tools/tool_system.py`.
- 도구 레지스트리 연계: `kait_os_main/tools/tool_registry.py`.

## Constraints
- startup 경로는 네트워크/외부 의존 실패 시 로그와 fallback 경로를 명시.
- Lazy 모드가 비활성일 때 eager fallback 반드시 제공.
- 반환 구조 변경 시 API 라우터 응답 계약 동시 갱신.
