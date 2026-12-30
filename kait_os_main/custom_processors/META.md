## Intent
`kait_os_main/custom_processors`는 코어 ProcessorType 집합을 수정하지 않고 런타임 확장을 허용하기 위한 외부 플러그인 루트.

## Linkage
- 설정 입력: `kait_os_main/core/config.py`의 `PROCESSOR_PLUGIN_DIRS`.
- 등록 수행: `kait_os_main/core/execution/processor_types/registry.py`의 `_load_plugins_from_config()`.
- 플러그인 탐색 루트 병합: `kait_os_main/core/plugins/runtime_loader.py`.

## Constraints
- 디렉토리 정체성은 "ProcessorType 플러그인 경로"로 제한.
- 코어 프로세서 타입 파일과의 책임 분리 유지.
- 실행 산출물/캐시 파일의 API 계약화 금지.
