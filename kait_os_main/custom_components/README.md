> **Overview**: `kait_os_main/custom_components`는 `CUSTOM_FILTERS_PATHS`로 주입되는 커스텀 컨텍스트 필터 플러그인 루트 경로.

## Mechanism
### Inventory
- 전체 파일 수: `0`
- 확인 완료: `0/0`

### Components
- 현재 디렉토리 내 소스 파일 부재.
- 경로 기본값 정의: `kait_os_main/core/config.py`의 `CUSTOM_FILTERS_PATHS` (`custom_components/filters`).
- 경로 사용 지점: `kait_os_main/core/context/builder.py`, `kait_os_main/core/execution/components/filter_checker.py`, `kait_os_main/routers/system/filters.py`, `kait_os_main/core/plugins/runtime_loader.py`.

## Evolution Protocol
- 커스텀 필터 추가 시 manifest 기반 구조(`manifest.json`, filter class entry point) 유지.
- 경로 변경 시 `CUSTOM_FILTERS_PATHS`와 동기화.
- 런타임 캐시/산출물 분리 유지.
