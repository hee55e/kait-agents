# Native Connector Tool Pack Map

이 문서는 Native Connector 영역을 "도구 팩" 관점으로 정리한 지도다.
목표는 외부 계정/환경 연결 이후 AI가 즉시 호출 가능한 실행 구조를 명확히 고정하는 것이다.

---

## 0. Scope

- 대상: Native Connector 성격 도메인
  - Filesystem
  - Interactive Terminal
  - System
  - Profile(Call/Message, MVP)
  - Screen(MVP)
  - Admin
- 제외: Slack/Notion/Todoist 같은 External Account Connector 상세 계약
- 표기 규칙: 본문 `unified`/`atomic` 이름은 권장 canonical 네이밍이며, 현재 코드의 실제 도구명과 차이가 있으면 문서 기준으로 정규화 계획을 세운다.

---

## 1. Shared Connector Contract

1. Connector 등록과 도구 가용성은 분리하지 않는다(등록 직후 도구/환경키 동기화).
2. 인증 완료 이벤트를 표준화한다(성공/실패/취소 상태를 UI에 즉시 반영).
3. 도구 호출 전 preflight에서 필수 키/권한/scope를 검사한다.
4. 연결 단절 상태를 `connected=false`로 명시 표기한다(가짜 연결 금지).
5. Smart Mode가 있으면 환경변수 수동 입력과 충돌 없이 공존해야 한다.

---

## 2. Smart Mode Pattern (권장)

- 목적: 수동 env 입력 없이 커넥터 기반 값 선택으로 인지 부담 감소
- 규칙:
  - 커넥터가 등록되어 있으면 입력 폼에 env key 선택지를 자동 제공
  - 선택된 key가 있으면 raw token 입력 필드는 숨기거나 read-only로 전환
  - AI 선택 시 `channel_name` 같은 필드는 합리적 기본값을 자동 채움(수정 가능)

---

## 3. Native Domain Pack Map

### 3.1 Filesystem

- Unified: `filesystem_unified` (`beta`)
- Atomic:
  - 기존 Filesystem 도구군(약 23개) 유지
  - 읽기/쓰기/검색/트리/메타/배치 계열로 책임 분리

### 3.2 Interactive Terminal

- Unified: `terminal_unified` (`prod`)
- Atomic:
  - 명령 실행
  - 세션형 stdin/stderr 상호작용
  - 종료/상태 조회

### 3.3 System

- Unified: `system_unified` (`prod`)
- Atomic:
  - 시스템 정보/프로세스/리소스 계열(약 5개 기준)

### 3.4 Profile (MVP)

- Unified: `profile_connector_unified` (`mvp`)
- Atomic:
  - `profile_call`
  - `profile_message`

### 3.5 Screen (MVP)

- Unified: `screen_connector_unified` (`mvp`)
- Atomic:
  - `screen_capture`
  - `screen_share`
  - `screen_recording`
  - `screen_dom`
  - `screen_click`
  - `screen_scroll`

### 3.6 Admin

- Unified: `admin_connector_unified` (`beta`)
- Atomic:
  - 런타임/로그/진단/제어 계열

---

## 4. Suggested Category Paths

- `kait_os_main/utcp/categories/native/filesystem/**`
- `kait_os_main/utcp/categories/native/terminal/**`
- `kait_os_main/utcp/categories/native/system/**`
- `kait_os_main/utcp/categories/native/profile/**`
- `kait_os_main/utcp/categories/native/screen/**`
- `kait_os_main/utcp/categories/native/admin/**`

카테고리 경로는 고정 계약이 아니며, 런타임 메타(`category`, `_category`)를 기준으로 해석한다.

---

## 5. Production Readiness Gate

1. 연결 상태/도구 목록/env key 목록이 실시간 동기화되는가
2. 인증 후 완료 이벤트와 실패 이벤트가 UI에서 명확히 구분되는가
3. preflight 에러가 원인형 메시지로 노출되는가
4. 재연결 시 토큰/팀/계정 식별값이 일관되게 갱신되는가
5. 같은 요청 재호출 시 동일 성공/실패 판정이 유지되는가
