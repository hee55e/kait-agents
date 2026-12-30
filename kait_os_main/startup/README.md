> **Overview**: `kait_os_main/startup`은 도구 시스템 초기화와 상태 조회를 담당하는 부트스트랩 유틸리티 레이어.

## Mechanism
### Inventory
- 전체 파일 수: `20`
- 소스/문서 파일 수(`__pycache__` 제외): `20`
- 확인 완료: boot/profile/policy/lifecycle/server-launch/basic-endpoint 경계는 contract test로 보호

### Components
- `__init__.py`: 패키지 설명 모듈.
- `policy.py`: 공통 startup gate(allow flags) 계약
- `tool_initialization.py`
- 핵심 심볼: `initialize_tool_system()`, `get_tool_system_info()`, `on_startup()`.
- Lazy 모드 분기: `is_lazy_loading_enabled()`, `get_preload_tools()`, `lazy_registry.load_metadata_from_disk()`.
- Eager 모드 분기: `utcp_manuals` 길이 기반 도구 수 산출.
- API 연계 지점: `kait_os_main/routers/tools/tool_system.py`의 `get_tool_system_status()`.
- `server_launch.py`: 플랫폼 엔트리포인트에서 공유하는 uvicorn 실행 헬퍼.
- `boot_profile.py`: process/app/lifespan/first-visible/first-stream checkpoint diagnostics SSOT. readiness policy가 아니라 관측 전용.
- `prefetch.py`: app module-eval 시점 pure discovery prefetch owner. `KAIT_DISABLE_STARTUP_PREFETCH`로 import/preflight 경로를 보호.
- `runtime_contracts.py`: `APP_VERSION`, `APP_VERSION_LABEL`, 프론트엔드 정적 배포 경로 해석 규약 SSOT.

## Evolution Protocol
- startup 함수는 앱 프로세스에서 부수효과가 결정론적으로 유지되도록 설계.
- Lazy/Eager 분기 기준은 `core/config_modules/lazy_loading.py` 계약과 동기화.
- 초기화 통계 포맷(`mode`, `tools_available`, `memory_usage`) 하위 호환 유지.

## Startup mode / boot profiling contract
- `policy.py` owns `KAIT_STARTUP_MODE=full|minimal` and the skip matrix. Unknown values fail safe to `full`.
- `minimal` disables first-ready messenger polling and runtime plugin watch only; it must not skip `context_builder`, `database_schema_bootstrap`, `tool_system`, or startup policy enforcement.
- `/health` may expose `startup.boot_profile` only when startup checks are visible; this payload is diagnostics-only and must not become storage/readiness authority.
