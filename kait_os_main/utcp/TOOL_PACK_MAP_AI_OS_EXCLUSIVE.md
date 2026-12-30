# AI OS Exclusive Tool Pack Map

이 문서는 "모든 것을 도구로 수렴"하는 AI OS Exclusive 도메인 지도다.
목표는 기능 설명이 아니라, AI가 즉시 호출 가능한 도구 구조를 빠르게 파악하게 만드는 것이다.

---

## 0. Scope

- 대상: AI OS 전용 도메인 도구 팩
- 제외: Native Connector 상세 계약(별도 문서 `TOOL_PACK_MAP_NATIVE_CONNECTORS.md`)
- 우선 계약: `UTCP_DEVELOPER_GUIDE.md`
- 표기 규칙: 본문 `unified`/`atomic` 이름은 권장 canonical 네이밍이며, 현재 코드의 실제 도구명과 차이가 있으면 문서 기준으로 정규화 계획을 세운다.

---

## 1. Operating Paradigm

1. 도메인마다 `unified` 1개 + `atomic` N개를 기본 구조로 둔다.
2. 도메인 경계는 "기능"이 아니라 "실행 책임"으로 나눈다.
3. `wip/mvp`는 실제 `prod`로 오인되지 않게 상태를 분리한다.
4. 동일 의미 중복 도구를 만들지 않는다.
5. 신규 handler는 최후 수단이며, 가능하면 기존 provider(`http`, `mcp`, `native`)를 사용한다.

---

## 2. Status Legend

- `prod`: 실무 투입 가능
- `beta`: 제한된 실사용 가능 (운영 경고 필요)
- `mvp`: 최소 기능 검증 단계
- `wip`: 실용 미완/설계 진행 중
- `draft`: 명세만 존재

---

## 3. Domain Pack Map

### 3.1 Network

- Unified: `network_hub` (`beta`)
- Atomic:
  - `delegate_task`
  - `fetch_delegation_result`
  - `scan_intelligence_network`

### 3.2 Trigger

- Unified: `self_trigger` (`prod`, action-based canonical)
- Atomic: none. Trigger management is intentionally single-owner through `self_trigger` to avoid split SSOT/action drift.

### 3.3 Profile

- Unified: `profile_unified` (`beta`)
- Atomic:
  - `ai_profile` (`prod`)
  - `user_profile` (`wip`, 미제작)

### 3.4 Corpus

- Unified: `corpus_unified` (`prod`, 통합 팩)
- Atomic:
  - `corpus_bulk`
  - `corpus_delete`
  - `corpus_edit`
  - `corpus_list`
  - `corpus_read`
  - `corpus_context_projection`
  - `corpus_write`

### 3.5 Graph Editor

- Unified: `graph_editor_unified` (`wip`, 실용 미완)
- Atomic (Graph primitives):
  - `add_graph_node`
  - `remove_graph_node`
  - `update_graph_node`
  - `get_node_schema`
  - `search_graph`
  - `get_current_graph`
  - `set_entry_node`
  - `add_graph_edge`
  - `remove_graph_edge`
  - `check_edge_compatibility`
- Atomic (AI structure ops):
  - `add_node_to_me`
  - `remove_node_from_me`
  - `modify_my_edge`
  - `update_my_config`
  - `get_my_structure`

### 3.6 Sensory

- Unified: `sensory_unified` (`beta`)
- Atomic:
  - `perceive_multimodal`

### 3.7 Toolsmith

- Unified:
  - `tool_manager` (`prod`, 올인원)
  - `toolsmith` (`beta`, 올인원)
- Atomic:
  - `toolsmith_plan_tool`
  - `toolsmith_apply_tool`
  - `toolsmith_goal_loop`
  - `bind_tool_to_processor`
  - `get_processor_tools`
  - `get_tool_info`
  - `list_tools`
  - `list_tool_categories`
  - `delete_user_tool`
  - `list_user_environment_keys`
  - `check_environment_available`

### 3.8 Plan

- Unified: `plan_unified` (`beta`)
- Atomic:
  - `plan`

### 3.9 Admin

- Unified: `admin` (`prod`)
- Atomic compatibility manuals: none
- Actions: `runtime_refresh`, `process_restart`, `restart_status`, `emergency_stop_all`, `resume_messenger_ingress`

### 3.10 Debug / Trace

- Unified: `trace_unified` (`mvp`)
- Atomic:
  - `trace_turn_flow` (요청 턴 기준 스텝 추적, 현재 턴은 맨 끝 스텝)

### 3.11 Viewport

- Unified: `viewport_unified` (`beta`)
- Atomic:
  - `get_app_version`
  - `list_app_versions`
  - `restore_app_version`
  - `manage_ui_app`
  - `list_artifacts`

### 3.12 Voice / Call / TTS

- Unified: `voice_unified` (`wip`)
- Atomic:
  - `call` (별도 번호 발신 통화)
  - `tts_message` (AI에 등록된 TTS 모델 기준 음성 메시지)

### 3.13 Screen

- Unified: `screen_unified` (`draft`)
- Atomic:
  - `screen_capture`
  - `screen_share`
  - `screen_recording` (seconds + frame_count)
  - `screen_dom` (Accessibility Tree/OCR 기반 텍스트 뷰)
  - `screen_click` (좌표 클릭 + 입력 연계)
  - `screen_scroll`

### 3.14 Memory

- Unified: `memory_unified` (`wip`)
- Atomic:
  - `search_knowledge`

### 3.15 Context Filter

- Unified: `context_filter_unified` (`prod`)
- Atomic (올인원 내부 동작 기준):
  - 등록
  - 위치 변경
  - 삭제
  - 조회(part=`all`/`system`/`history`/`user_prompt`)

### 3.16 Gallery

- Unified: `gallery_unified` (`draft`, 필요성 재검증)

---

## 4. Execution Contract (Practical Compression)

1. 도구 존재 여부와 도구 상태(`prod/wip`)를 분리 노출한다.
2. `unified`는 오케스트레이션 편의용이고, 실제 실행 책임은 `atomic`에 둔다.
3. 응답 envelope는 공통 계약(`ok/data/meta/error`)으로 수렴한다.
4. `mvp/wip` 도메인은 도구 목록 노출 시 경고 배지(unstable)를 강제한다.
5. "같은 요청 재입력"에도 동일 완료 판정을 만들 수 있어야 `prod`로 승격한다.
