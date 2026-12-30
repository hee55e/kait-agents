> **Overview**: `kait_os_main/custom_processors`는 `PROCESSOR_PLUGIN_DIRS`를 통해 `ProcessorTypeRegistry`에 로드되는 커스텀 ProcessorType 플러그인 경로.

## Mechanism
### Inventory
- 전체 파일 수: `0`
- 확인 완료: `0/0`

### Components
- 현재 디렉토리 내 소스 파일 부재.
- 경로 기본값 정의: `kait_os_main/core/config.py`의 `PROCESSOR_PLUGIN_DIRS` 기본값(`custom_processors`).
- 로딩 경로 사용 지점: `kait_os_main/core/execution/processor_types/registry.py`, `kait_os_main/core/plugins/runtime_loader.py`.

## Evolution Protocol
- 커스텀 프로세서 추가 시 `ProcessorTypeRegistry` manifest 계약 준수.
- 경로 변경 시 `PROCESSOR_PLUGIN_DIRS`와 동기화.
- 빈 디렉토리 상태에서도 경로 계약 유지.
