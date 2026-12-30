## Intent
`kait_os_main/platforms`의 목적은 동일한 Core를 환경별 실행 제약(로컬/클라우드)에 맞춰 wiring 단계에서 분기시키는 것.

## Linkage
- 권한 프로파일 연계: `kait_os_main/core/permissions/capability_profile.py`.
- 런타임 provider 연계: `kait_os_main/services/execution/sandbox_factory.py`, `kait_os_main/services/system/filesystem_factory.py`.
- 이벤트 채널 연계: `kait_os_main/services/events/event_bus.py`, `kait_os_main/services/events/in_memory_event_bus.py`.
- 패키징 연계: `build_profile.py` -> `build_nuitka.py` / `kait_engine.spec` / `bundled_imports.py`.

## Constraints
- `cloud_strict` 경로는 in-process 실행을 허용하지 않는 fail-closed 정책 유지.
- `client`의 unrestricted 실행은 로컬 신뢰 환경에서만 활성화.
- 플랫폼 wiring 변경 시 capability profile, sandbox, filesystem 세 축 동시 일관성 유지.
