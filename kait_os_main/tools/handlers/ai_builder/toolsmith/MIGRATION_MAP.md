# Toolsmith Migration Map

## 상태
- `ai_builder/toolsmith`는 canonical 경로로 단일화되었습니다.
- deprecated alias는 모두 제거되었습니다.

## 현재 canonical 도구
- 통합 마스터: `tool_manager`, `toolsmith`
- 조회: `list_tool_categories`, `list_tools`, `get_tool_info`
- 환경: `list_user_env_keys`, `check_env_available`
- 생성/수정/삭제: `delete_user_tool` *(생성/수정은 `toolsmith_apply_tool`로 통합)*
- 바인딩: `bind_tool_to_processor`, `get_processor_tools`
- 워크플로우: `toolsmith_plan_tool`, `toolsmith_apply_tool`

## 프로파일 정책
- `agent_minimal`: `tool_manager` + `toolsmith` (2-tool architecture)
- `full`: 모든 canonical 도구 (legacy granular + unified)
- `unbind`는 standalone 도구가 아니라 `tool_manager(action="unbind")`로 실행

## 제거된 구식 도구
- `list_category_tools`
- `search_tools`
- `check_tool_exists`
- `list_user_tools`
- `create_user_tool`
- `update_user_tool`
- `unbind_tool_from_processor`
- `meta_create_user_tool`
- `meta_bind_tool_to_processor`
- `meta_list_user_tools`
- `meta_delete_user_tool`
