## Intent
`kait_os_main/user_data`는 사용자 생성 데이터를 코드 저장소와 분리하기 위한 경계 레이어.

## Linkage
- User corpus fallback 경로: `kait_os_main/core/corpus/scopes/user/notebook.py`.
- 버전관리 경계: `kait_os_main/user_data/storage/.gitignore`.

## Constraints
- 사용자 payload를 Git tracked 파일로 승격 금지.
- 문서화 시 자격증명/개인 데이터 값 노출 금지.
- 경로 규약은 핸들러 코드와 동일 문자열 유지.
