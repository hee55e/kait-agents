## Intent
`kait_os_main/custom_components`는 기본 필터 트리(`core/context/filters`) 외부에서 사용자 정의 필터를 주입하기 위한 확장 슬롯.

## Linkage
- 설정 입력: `kait_os_main/core/config.py`의 `CUSTOM_FILTERS_PATHS`.
- 런타임 로딩: `kait_os_main/core/context/builder.py`와 `kait_os_main/core/execution/components/filter_checker.py`.
- API 노출 연계: `kait_os_main/routers/system/filters.py`.
- 플러그인 루트 병합: `kait_os_main/core/plugins/runtime_loader.py`.

## Constraints
- 디렉토리 정체성은 "필터 플러그인 경로"로 한정.
- 코드 심볼 기준 문서화 원칙 유지.
- 자격증명/빌드 산출물의 기능 문서화 금지.
