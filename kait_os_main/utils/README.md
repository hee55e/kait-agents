> **Overview**: `kait_os_main/utils`는 로깅/JSON/시간/DB 트랜잭션/SSE-WebSocket-WebRTC 이벤트 헬퍼/토큰 암호화 등 횡단 유틸리티를 제공하는 공통 도구 모듈.

## Mechanism
### Inventory
- 전체 파일 수: `40`
- 소스 파일 수(`__pycache__`, `.pyc` 제외): `13`
- 확인 완료: `41/41` (소스 `14/14`, 캐시 `27/27`)

### Components
- 패키지 집계
- `__init__.py`: 핵심 유틸 export (`get_logger`, `safe_json_dumps`, `SSEHelper`, `with_db_session`, `get_token_encryption`).
- 인증/시간/딕셔너리
- `auth.py`: `generate_pkce()`.
- `datetime_utils.py`: `get_utc_now()`, `format_utc_timestamp()`, `parse_utc_timestamp()`.
- `dict_helpers.py`: `deep_merge()`, `safe_deep_merge()`.
- DB 유틸
- `db_utils.py`: `get_db_session()`, `transactional_session()`, `with_db_session()`, `with_transaction()`, `DatabaseTransaction`.
- `logger.py`: `JsonFormatter`, `get_logger()`, `get_context_logger()`.
- `json_utils.py`: `ProtobufJSONEncoder`, `safe_json_dumps()`, `safe_json_loads()`.
- 스트리밍/통신 헬퍼
- `sse_helper.py`: `SSEEventType`, `SSEHelper` 이벤트 빌더 집합.
- `websocket_helper.py`: `WebSocketEventType`, `WebSocketHelper` 연결/송수신 루프.
- `webrtc_helper.py`: `WebRTCEventType`, `WebRTCHelper` peer connection/track 처리.
- `tts_helper.py`: `TTSChunkHelper` (`create_chunk()`, `parse_chunk_with_metadata()`).
- 보안
- `token_encryption.py`: `TokenEncryption`, `get_token_encryption()` 싱글톤.
- 기타
- `helper/README.md`: 현재 빈 파일.

### Interface Contracts
- SSE 계약: `SSEHelper.create_event(event_type, data, event_id=None)` JSON payload 생성.
- DB 계약: 컨텍스트 매니저/데코레이터가 commit/rollback 경계를 일관 관리.
- 암호화 계약: `TokenEncryption.encrypt()/decrypt()` Fernet 키 기반.

## Evolution Protocol
- 공통 유틸 추가 시 `utils/__init__.py` export 정책과 동기화.
- 이벤트 타입 확장 시 enum(`SSEEventType`, `WebSocketEventType`, `WebRTCEventType`) 중심으로 일관 관리.
- 보안 관련 유틸 변경 시 키 관리 fallback(`TOKEN_ENCRYPTION_KEY`, `KAIT_MASTER_KEY`) 동작 유지.
