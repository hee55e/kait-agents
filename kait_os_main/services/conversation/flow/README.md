# Conversation Flow Boundary

`flow/`는 세션 타입과 무관한 공통 흐름 유틸리티만 담당한다.

## Directory Topology

- `flow/preflight/`: 요청 전처리 축 (attachments, input injection, request tracking, tool loading)
- `flow/execution/`: 실행 중/종료 처리 축 (stream recovery, pipeline end-state, interrupted persistence)
- `services/conversation/orchestrator_event_loop.py`: 오케스트레이터 이벤트 분류 SSOT
- `flow/terminal/`: terminal processor/output 축
- `flow/ai_call/`: AI-to-AI 호출 수명주기
- `flow/__init__.py`: 단일 퍼블릭 facade (import/re-export only)

## 경계 규칙

- `flow/`는 `sessions/personal`, `sessions/world`를 import하지 않는다.
- `flow/`는 `interaction/`를 import하지 않는다.
- 내부 구현은 `flow/{preflight,execution,terminal,ai_call}/`에 배치하고, 루트에는 `__init__.py` facade만 둔다.
