> **Overview**: `kait_os_main/user_data`는 사용자 저장소 루트 경로 관리를 위한 디렉토리이며 현재 `storage/.gitignore`만 포함.

## Mechanism
### Inventory
- 전체 파일 수: `1`
- 확인 완료: `1/1`

### Components
- `storage/.gitignore`
- 규칙: `*` 전체 무시, `!.gitignore`, `!README.md` 예외.
- 경로 참조: `kait_os_main/core/corpus/scopes/user/notebook.py`에서 fallback 문자열 `./user_data/storage` 사용.

## Evolution Protocol
- 사용자 데이터 실파일은 VCS 추적 대상에서 제외.
- 스토리지 경로 계약 변경 시 notebook scope handler와 동기화.
- 민감 데이터는 구조만 문서화하고 값은 비공개 유지.
