## Intent
`kait_os_main/mcp_state`는 MCP 커넥터 실행에 필요한 파일 기반 상태를 애플리케이션 데이터 루트에 분리 저장하기 위한 경계.

## Linkage
- 상태 파일 생성기: `kait_os_main/connectors/google_drive/env_setup.py`.
- 루트 계산: `kait_os_main/services/system/app_paths.py` 기반 `get_app_data_root()`.
- 소비자 계약: 커넥터 런타임에서 `GDRIVE_OAUTH_PATH`, `GDRIVE_CREDENTIALS_PATH` 환경 변수 사용.

## Constraints
- 자격증명 원문 값 노출 금지.
- 커넥터 ID 단위 하위 경로 분리 유지.
- 파일 형식(JSON key 계약) 변경 시 커넥터 코드와 문서 동시 갱신.
