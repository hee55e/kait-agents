> **Overview**: `kait_os_main/tools`는 UTCP 매뉴얼(`utcp/categories/**`)을 런타임 도구 실행으로 변환하는 실행 경계이며, `ToolExecutorService`(`tool_executor.py`), `HandlerRegistry`(`handlers/registry.py`), `LazyToolRegistry`(`lazy_tool_registry.py`)를 중심으로 정책 검사/인자 해석/핸들러 디스패치를 수행하는 모듈 집합.

## Mechanism
### Inventory
- 전체 파일 수: `298`
- 소스 파일 수(`__pycache__`, `.pyc` 제외): `115`
- Python 소스 파일 수: `89`
- 확인 완료: `298/298`

### Components
| 영역 | 파일 수(소스 기준) | 핵심 파일 | 핵심 심볼 |
|---|---:|---|---|
| 루트 실행 계층 | 7 | `tool_executor.py`, `tool_registry.py`, `lazy_tool_registry.py`, `user_tool_registry.py`, `tool_policy.py`, `tool_context.py` | `ToolExecutorService`, `get_utcp_manual`, `merge_user_utcp_manuals`, `LazyToolRegistry`, `UserToolRegistryManager`, `decide_tool_allowed`, `set_tool_execution_context` |
| 핸들러 계층 | 92 | `handlers/base.py`, `handlers/registry.py`, `handlers/**/manifest.json`, `handlers/native/native_handler.py`, `handlers/mcp/user_mcp_handler.py`, `handlers/http/http_handler.py`, `handlers/filesystem/writing/code_validator.py` | `BaseHandler`, `HandlerContext`, `HandlerRegistry`, `NativeToolsHandler`, `UserMCPManager`, `HTTPHandler`, `CodeValidator` |
| 인자/결과 처리 | 7 | `processing/argument_processor.py`, `processing/result_processor.py`, `processing/schema_utils.py`, `processing/search_formatter.py`, `processing/web_content_extractor.py`, `processing/structured_envelope.py` | `ArgumentProcessor`, `ResultProcessor`, `apply_schema_defaults`, `get_input_schema`, `SearchFormatter`, `WebContentExtractor`, `StructuredEnvelopeFormatter` |
| 생성기(구식/이관 대상) | 6 | `generators/base.py`, `generators/openapi_to_utcp.py`, `generators/universal_converter.py` | `BaseConverter`, `OpenAPIConverter`, `UniversalConverter`, `ConversionResult` |

### Handler Contract
- Manifest 등록 기준: `handlers/*/manifest.json`의 `provider_types`, `entry_point`, `class_name`.
- 등록된 manifest 수: `18` (`workspace_manager`, `cli`, `gemini_computer_use`, `direct`, `graphql`, `grpc`, `http`, `http_stream`, `llm`, `mcp`, `native`, `sse`, `subagent`, `tcp`, `terminal`, `udp`, `webrtc`, `websocket`).
- 추가 핸들러 계약: `handlers/terminal/manifest.json`의 `additional_handlers`로 `shell`을 `CommandRunnerHandler`에 매핑.
- Native composite 계약: `NativeToolsHandler.execute()`가 `bash_executor`, `search_session_history`, `self_modify`, `input_to_self`, `filesystem/*`, `provider.module/function` 동적 로딩 경로를 단일 `provider_type="native"`로 통합.

### Runtime Contracts
- 매뉴얼 조회 경로: `tool_registry.get_utcp_manual()` → `ContextVar` request manuals → runtime `tool_execution_context["utcp_manual_snapshot"]` → `lazy_registry.load_implementation()` → 정규화 후보(`raw`, `canonical`, `workspace_*`) 순 폴백.
- 요청 단위 매뉴얼 병합: `merge_user_utcp_manuals()`가 DB 사용자 도구 + 파일 사용자 도구를 합치고 request-scoped 레지스트리로 교체.
- 커스텀 도구 네임스페이스: `set_request_custom_tools()`가 `custom_` 접두 네임으로 충돌 방지 등록.
- 실행 파이프라인: `ToolExecutorService.execute()`에서 `_normalize_inputs()` → `_enforce_policy()` → `_handle_dispatcher()` → `_prepare_execution_arguments()` → `_delegate_execution()` → `ResultProcessor.process_result()`.
- provider 실행 경로: `_delegate_execution()`이 `implementation.type=="python"`이면 샌드박스, 아니면 `HandlerRegistry.get_handler()` 기반 실행, 미등록 provider는 `_execute_custom_provider()` 오류 경로.
- 정책 경계: `tool_policy.decide_tool_allowed()`(런타임 프로필 기반) + `kait_os_main/services/tools/tool_permission_service.py`의 `resolve_tool_policy()`(filesystem/shell 승인 정책) 분리 적용.
- 컨텍스트 경계: `tool_context.py`의 `ContextVar`(`client_secrets`, `execution_logs`, `tool_execution_context`, `current_processor`)를 요청 단위로 유지하고 `reset_tool_context()`로 초기화한다. filesystem 도구는 숨겨진 cross-turn mutation authority를 유지하지 않는다.
- 사용자 환경변수 해석: `_load_user_env_variables()`가 `UserExecutorConfig.env_variables`/`encrypted_secrets` + `client_secrets`를 병합하고 request cache(`_user_env_cache`)에 저장.

### Services Linkage
- `kait_os_main/services/tools/tool_executor_service.py`는 `ToolExecutorService`와 `reset_tool_context`를 재수출하는 서비스 공개 인터페이스.
- `kait_os_main/services/tools/tool_permission_service.py`는 `is_unsafe_provider`, `resolve_tool_policy`, `ToolPermissionService`를 제공하며 `tools` 실행 계층에서 정책 결정을 소비.

## Evolution Protocol
- provider 타입 신규 추가 시 `handlers/<provider>/manifest.json` + `BaseHandler` 구현을 동시 추가하고 `HandlerRegistry` 자동 발견 경로(`**/manifest.json`)를 유지.
- UTCP 도구 신규 추가 시 `utcp/categories/<category>/*.json` 또는 `utcp/custom/**`에 정의하고, `load_utcp_manuals_from_disk()`와 `LazyToolRegistry.reload_all()` 기준 키(`name`)를 단일 진실로 유지.
- 실행 파이프라인 변경 시 `ToolExecutorService.execute()` 단계 순서(정책 검사 → 인자 준비 → 실행 위임 → 결과 처리)를 유지하고, `ToolExecutionError`/`HITLInterrupt`/`ToolPermissionError` 전파 계약을 깨지 않음.
- request-scoped 컨텍스트 변경 시 `tool_context.py` API(`set_*`, `get_*`, `clear_*`, `reset_tool_context`) 호환성을 유지하고 mutable default 재도입 금지.
- 구식 생성기 정리 시 `generators/DEPRECATED.md`의 이관 순서에 맞춰 호출 지점(생성기 소비 코드)을 먼저 active boundary로 이동한 뒤 파일 제거.
