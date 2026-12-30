> **Scope**: `kait_os_main/services/runtime`는 런타임 공통 wiring 책임을 가진다.

## Responsibilities
- `service_ports_registry.py`
  - RuntimePortRegistry 초기화 SSOT.
- `asyncio_executor_shutdown_guard.py`
  - `asyncio` 기본 executor 종료 hang 방지를 위한 bounded shutdown patch/unpatch 책임.
- `distributed_lock.py`
  - DB dialect별 advisory/named/lease-table 분산 락 acquisition SSOT.
  - tool execution, scheduler ownership 같은 런타임 공통 분산 owner 확보 경로를 단일화.
- `shutdown_policy.py`
  - 종료 관련 환경변수 계약 해석 SSOT.
  - 서버 graceful timeout, lifecycle step timeout, in-process cancel timeout 해석.
  - bounded executor shutdown guard 설치 정책.
- `artifact_cleanup.py`
  - `.kait-runtime` artifact 보존/삭제 정책 SSOT.
  - engine trace, shell large-output sidecar, browser screenshots/cache, WSL logs, staged validate residue를 경로별로 정리한다.
  - `fs_snapshots`는 복구용 snapshot owner가 따로 있으므로 report-only로 보호한다.
  - shell/browser output artifact는 persisted chat/tool payload에서 참조될 수 있으므로 자동 launcher cleanup 기본 family에서 제외한다. 명시 family로 dry-run/review 후 정리한다.

## Contract
- 엔트리포인트(`platforms/cloud/main.py`, `platforms/client/main.py`, `main.py`)는
  - `install_bounded_asyncio_executor_shutdown_guard()`
  - `resolve_server_graceful_shutdown_timeout()`
  만 사용한다.
- `startup/lifecycle.py`는
  - `resolve_lifespan_shutdown_step_timeout()`
  - `resolve_inprocess_task_cancel_timeout()`
  만 사용한다.
- 런타임 분산 owner가 필요한 서비스는
  - `acquire_distributed_lock()`
  단일 진입점만 사용한다.
- `.kait-runtime` 정리는
  - `cleanup_runtime_artifacts()`
  - `python -m kait_os_main.scripts.cleanup_runtime_artifacts`
  단일 진입점만 사용한다.

즉, 종료 타임아웃/가드 설치 정책은 이 디렉토리 외부에서 재정의하지 않는다.
또한 `.kait-runtime` 전체 삭제를 런타임 cleanup으로 간주하지 않는다. 하위 path family별 소유권과 retention guard를 통과한 artifact만 삭제한다.
