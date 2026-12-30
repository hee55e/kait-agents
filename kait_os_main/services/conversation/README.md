# Conversation Service Boundary

`conversation_service.py`는 외부 진입 Facade이며, 내부 구현은 `interaction/`, `flow/`, `sessions/`, 개별 서비스 모듈로 위임한다.

## 책임 축

- `conversation_service.py`: 요청/스트림 오케스트레이션과 위임
- `interaction/`: 턴 단위 조율 로직(mixin)과 실행 수명주기 관리
- `flow/`: 세션 중립 순수 흐름 유틸리티(요청 변환, 스트림 복구, 이벤트 라우팅 보조)
: `preflight/`, `execution/`, `terminal/`, `ai_call/` 하위 도메인으로 구현을 분리하고 루트는 thin facade만 유지
- `sessions/personal`, `sessions/world`: 세션별 정책/저장 규칙

## 경계 규칙

- 외부 모듈은 `interaction/`, `flow/`, `sessions/` 내부 모듈을 직접 import하지 않는다.
- `flow/`는 `sessions/*`를 import하지 않는다.
- `flow/`는 `interaction/*`를 import하지 않는다.
- `sessions/personal`과 `sessions/world`는 서로 import하지 않는다.
- `interaction/`는 퍼사드(`conversation_service.py`)에 역참조 import를 두지 않는다.
