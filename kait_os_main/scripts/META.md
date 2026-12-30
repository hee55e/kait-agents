## Intent
`kait_os_main/scripts`는 정규 API 흐름 외부에서 임시 검증 스크립트를 두는 개발자 보조 레이어.

## Linkage
- 도구 실행 서비스: `kait_os_main/tools/tool_executor.py`.
- 요청 단위 매뉴얼 주입: `kait_os_main/tools/tool_registry.py`의 `set_request_utcp_manuals()`.

## Constraints
- 프로덕션 기능 계약을 이 디렉토리 스크립트에 의존시키지 않음.
- 실패 허용 실험 코드는 런타임 코드와 분리.
- 임시 스크립트가 추가되면 참조하는 UTCP manual 심볼과 항상 동기화.
