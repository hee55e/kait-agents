> **Overview**: `kait_os_main/mcp_state`는 커넥터별 MCP 실행 상태 파일을 저장하는 로컬 상태 디렉토리이며 현재 `google_drive` 자격증명 파일 4개를 포함.

## Mechanism
### Inventory
- 전체 파일 수: `4`
- 확인 완료: `4/4`

### Components
- `google_drive/.gdrive-server-credentials.json`
- `google_drive/gcp-oauth.keys.json`
- `google_drive/0f5e7bcf-681b-438b-8aaf-c4e17d903d8a/.gdrive-server-credentials.json`
- `google_drive/0f5e7bcf-681b-438b-8aaf-c4e17d903d8a/gcp-oauth.keys.json`
- 생성 로직: `kait_os_main/connectors/google_drive/env_setup.py`의 `get_env_defaults()`.
- 환경 변수 출력: `GDRIVE_OAUTH_PATH`, `GDRIVE_CREDENTIALS_PATH`.
- 키 구조 확인: `access_token`, `refresh_token`, `expiry_date`, `installed.client_id`, `installed.client_secret` 등(값 비공개).

## Evolution Protocol
- 상태 파일 문서화는 "키 구조"와 "생성 경로"만 기록.
- 커넥터별 하위 디렉토리 분리 규칙 유지.
- 자격증명 값은 로그/문서/테스트 픽스처에 포함 금지.
