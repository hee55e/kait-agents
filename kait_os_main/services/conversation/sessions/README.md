# Conversation Session Boundary

`sessions/`는 세션 타입별 정책/저장 흐름을 분리한 디렉토리다.

## 책임 축

- `personal/`: 개인 세션 응답/턴 시작 규칙
- `world/`: 월드 세션 응답 및 AI-to-AI 트리거 규칙

## 금지 규칙

- `personal` ↔ `world` 상호 import 금지
- 공통 로직이 필요하면 `flow/` 또는 별도 contracts/helper로 승격
