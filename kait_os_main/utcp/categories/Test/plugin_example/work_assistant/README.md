# Work Assistant Toolset

실무형 일정/할 일/메일/문서/커뮤니케이션/자동화 도구 세트.
모든 도구는 `http` provider를 사용하고, 응답은 기본 envelope(`success`, `data`, `error`)를 따른다.
리스트/검색 핵심 도구(`tasks_list`, `docs_search`)는 관측성 강화를 위해 `ok`, `meta`를 추가한 v2 envelope를 사용한다.
이 카테고리는 실존 외부 API 직접 호출 세트다.

## Required Environment Keys

- `GOOGLE_CALENDAR_ACCESS_TOKEN`
- `TODOIST_API_KEY`
- `MICROSOFT_GRAPH_ACCESS_TOKEN`
- `NOTION_API_KEY`
- `SLACK_BOT_TOKEN`
- `SLACK_USER_TOKEN`
- `ZOOM_ACCESS_TOKEN`
- `GITHUB_TOKEN`

## Scope

- MVP 8:
  - `calendar_list_events`, `calendar_create_event`
  - `tasks_list`, `tasks_upsert`
  - `mail_search_threads`, `mail_draft_create`
  - `contacts_lookup`, `docs_search`
- 확장 5:
  - `docs_get_content`, `chat_send_message`, `meeting_transcript_fetch`
  - `reminder_schedule`, `workflow_trigger`

## Preflight Checklist

1. 각 API 토큰이 샌드박스/테스트 테넌트 권한으로 발급됐는지 확인
2. 각 API scope가 도구별 최소 권한으로 제한됐는지 확인
3. mutating 도구는 테스트 계정으로 먼저 실행
4. 실계정 전환 전 `serial_execution`이 필요한 변경 도구의 호출 순서를 확인

## Runtime Safety

- mutating 도구는 `metadata.serial_execution=true` + `mutating/distributed`로 직렬 보호된다.
- 승인/정책(allow/deny)은 런타임 정책에서 별도로 강제되어야 한다.
- Slack mutating 도구는 scope preflight를 사용한다.
  - `chat_send_message`: `chat:write`
  - `reminder_schedule`: `reminders:write` + user token(`SLACK_USER_TOKEN`)

## API Compatibility Notes

- Todoist 도구는 2026년 기준 `/api/v1` 경로를 사용한다.
  - `tasks_list`: `GET /api/v1/tasks/filter`
  - `tasks_upsert`: `POST /api/v1/sync`
- `tasks_list`는 응답 컨텍스트 효율을 위해 최소 필드만 반환한다.
  - `post_processor.type=structured_envelope`(범용 포맷터 + JSON 설정) 사용
  - 공통 envelope: `ok`, `data`, `meta`, `error` (`success`는 호환용 alias)
  - `data[]`: `id`, `content`, `due_date`, `priority`, `status`
  - `meta`: `count`, `next_cursor`, `truncated`
  - `filter`는 공백-only 입력을 허용하지 않는다(전체 조회는 `all` 명시).
- `docs_search`는 응답 노이즈를 제거한 최소 메타데이터를 반환한다.
  - `post_processor.type=structured_envelope`(범용 포맷터 + JSON 설정) 사용
  - 공통 envelope: `ok`, `data`, `meta`, `error` (`success`는 호환용 alias)
  - `data[]`: `id`, `title`, `url`
  - `meta`: `count`, `has_more`, `next_cursor`, `truncated`
- `tasks_upsert`는 flat `action` 스키마를 사용하고, action별 required/허용 필드는 action contract 또는 handler validation으로 강제한다.
  - `item_add`: `options.content` 필수 (`temp_id`, `uuid` optional)
  - `item_update`: `task_id`, `options` 필수 (`uuid` optional)
  - `item_close`: `task_id` 필수 (`uuid` optional)
  - `uuid`, `temp_id` 미입력 시 런타임 기본값(`metadata.runtime_defaults`)으로 자동 생성된다.
  - `options.title`은 하위 호환 alias이며, 런타임에서 `options.content`와 상호 동기화된다.
- `docs_get_content`의 `block_id`는 `docs_search` 결과 `id` 또는 Notion URL에서 획득한다.
  - `start_cursor`는 optional(`null` 기본값)이며 `next_cursor`가 있을 때만 전달한다.
  - Notion 통합(Integration)에 페이지가 공유되지 않으면 `object_not_found`(404)가 반환될 수 있다.
- 컨텍스트 절약을 위해 핵심 도구(`tasks_list`, `tasks_upsert`, `docs_search`, `docs_get_content`)는 compact timing key(`_t`)를 비활성화한다.
- Slack 도구(`chat_send_message`, `reminder_schedule`)는 `ok=false`(HTTP 200) API 응답을 실행 에러로 승격해 `missing_scope`를 원인형으로 노출한다.

## Local Contract Test

```bash
python -m pytest -q \
  kait_os_main/tests/test_work_assistant_toolset_contract.py \
  kait_os_main/tests/test_utcp_input_object_schema_contract.py \
  kait_os_main/tests/test_utcp_icon_url_contract.py \
  kait_os_main/tests/test_utcp_contract_governance_gates.py
```
