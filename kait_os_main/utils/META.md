## Intent
`kait_os_main/utils`는 여러 레이어에서 반복되는 기술 세부를 공통 함수/헬퍼로 캡슐화하여, 도메인 로직이 인프라 세부 구현에서 분산되지 않게 하는 목적.

## Linkage
- 실행/오케스트레이션 연계: `sse_helper.py`, `db_utils.py`.
- API/로깅 연계: `logger.py`, `json_utils.py`.
- 실시간 통신 연계: `websocket_helper.py`, `webrtc_helper.py`, `tts_helper.py`.
- 커넥터 보안 연계: `token_encryption.py` (OAuth credential 암복호화 경로).

## Constraints
- 유틸 계층은 비즈니스 정책보다 재사용 가능한 기술 기능만 포함.
- 직렬화/이벤트 포맷 함수는 하위 호환을 우선 유지.
- 보안/암호화 유틸은 키가 없을 때의 fallback 동작을 명시적으로 유지해야 함.
