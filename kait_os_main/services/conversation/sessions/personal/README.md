# Personal Session Boundary

`personal/`은 개인 세션 전용 규칙(턴 시작, 응답 저장/갱신)만 담당한다.

## 토폴로지

- `__init__.py`: 퍼블릭 단일 facade
- `core/session_naming.py`: 세션명 결정 정책(SSOT)
- `flows/turn_start.py`: 턴 시작 선저장
- `flows/response.py`: 응답/메타 저장 흐름
- `flows/terminal.py`: terminal processor 저장 흐름

## 금지 규칙

- `kait_os_main.services.conversation.sessions.world` import 금지
- 외부 모듈에서 `personal.core.*`, `personal.flows.*` 직접 import 금지
