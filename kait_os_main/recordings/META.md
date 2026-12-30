## Intent
`kait_os_main/recordings`는 향후 저장성 데이터를 독립 책임으로 분리하기 위한 빈 슬롯.

## Linkage
- 현재 코드 참조 지점 부재.
- 상위 패키지 경계: `kait_os_main/`.

## Constraints
- 실사용 코드 투입 전 저장 계약(파일명 규칙, 접근 API, 보존 정책) 명문화 필수.
- 비어 있는 디렉토리를 기능 완료 상태로 해석 금지.
