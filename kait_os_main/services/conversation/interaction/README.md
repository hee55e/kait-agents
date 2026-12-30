# Conversation Interaction Layer

`interaction/`은 `ConversationService`가 의존하는 단일 퍼블릭 facade(`interaction/__init__.py`)다.
실제 구현은 역할별 내부 도메인 디렉토리로 분리한다.

## 포함 책임

- `core/context.py`: 사용자/세션 식별, AI 접근 검증, 요청 추적 초기화, 도구 로딩
- `core/interrupted.py`: interrupted persist 판단과 fallback terminal 합성
- `execution/stream.py`: stream 시작/취소/오류 복구, failsafe 저장
- `flows/orchestration.py`: 요청 전처리와 오케스트레이션 진입 facade
- `flows/orchestration_stream.py`: 오케스트레이터 이벤트 라우팅
- `runtime/persistence.py`: pipeline 종료 후 world/personal 저장 분기와 AI-call 트리거
- `terminal/orchestration.py`: terminal/interrupted 이벤트 합성 및 예외 정규화

## 디렉토리 설계 원칙

- 루트는 단일 facade만 유지하고(`interaction/__init__.py`), 구현 파일은 루트에 두지 않는다.
- `interaction/` 구현은 상태를 가진 조율 코드만 둔다.
- 순수 변환/정규화 유틸리티는 `flow/`에 둔다.
- 세션별 저장 정책은 `sessions/*`에 둔다.
- 외부 진입점(API/Router/WebSocket)은 반드시 `conversation_service.py`를 통해 접근한다.

## 경계 규칙

- `interaction/**` 구현은 `conversation_service.py`를 import하지 않는다.
- `interaction/**` 구현은 `routers/*`를 import하지 않는다.
- `flow/*`는 `interaction` facade만 참조 가능하고 내부 도메인 경로 직접 import는 금지한다.
