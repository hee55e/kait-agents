> **Overview**: `kait_os_main/platforms`는 실행 환경별 wiring 계층으로 `client`/`cloud` 엔트리포인트, 파일시스템/샌드박스 구현체, 패키징 빌드 프로필을 정의.

## Mechanism
### Inventory
- 전체 파일 수: `46`
- 소스 파일 수(`__pycache__`, `.pyc` 제외): `17`
- 확인 완료: `46/46` (소스 `17/17`, 캐시 `29/29`)

### Components
- 루트
- `__init__.py`: 플랫폼 레이어 설명.
- `client`
- `main.py`: `wire_client_local()`, 엔진 상태 파일(`engine_state.json`) 관리, 단일 인스턴스 제어, `startup.server_launch.run_uvicorn_server()` 실행.
- `implementations/local_filesystem.py`: `LocalFileSystem` (allowed path 검증, read/write/move/copy/rmtree).
- `implementations/local_sandbox.py`: `LocalSandbox` (`PythonSandbox` 래핑, fail-closed).
- `implementations/unrestricted_sandbox.py`: `UnrestrictedSandbox` (로컬 신뢰 환경 전용 unrestricted exec).
- `build_profile.py`: `BuildProfileResult`, `BuildFilter`, `build_profile()`, `write_resolved_profile()`.
- `build_nuitka.py`: `build_nuitka_command()`으로 profile 기반 Nuitka 커맨드 생성.
- `bundled_imports.py`: frozen 환경에서 `client_profile.resolved.json` 기반 동적 모듈 import.
- `kait_engine.spec`: PyInstaller 스펙, `build_profile()` 결과로 `datas`/`hiddenimports` 구성.
- `client_profile.json`: 빌드 제외/포함 규칙 설정.
- `cloud`
- `main.py`: `wire_cloud(profile_name=...)`, capability profile(`server`/`cloud_strict`) 설정.
- `implementations/docker_sandbox.py`: `DockerSandbox` 스텁(fail-closed).
- `implementations/restricted_filesystem.py`: `RestrictedFileSystem` 모든 연산 deny.

### Interface Contracts
- Client wiring 계약: `set_active_capability_profile("client_local")`, `set_sandbox_provider_override()`, `set_filesystem_provider_override()`.
- Cloud wiring 계약: `cloud_strict` 프로필에서 `DockerSandbox`/`RestrictedFileSystem` 강제.
- 빌드 프로필 계약: `client_profile.json` + `BuildProfileResult.to_payload()`.

## Evolution Protocol
- 플랫폼별 책임 분리 유지(`client`는 로컬 실행, `cloud`는 서버 실행).
- 샌드박스/파일시스템 구현체 변경 시 `main.py` wiring 함수와 동시 정합성 검증.
- 빌드 체인 변경 시 `build_profile.py`, `build_nuitka.py`, `kait_engine.spec`, `client_profile.json` 동시 갱신.
