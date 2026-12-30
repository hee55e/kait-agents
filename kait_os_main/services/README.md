> **Overview**: `kait_os_main/services`는 라우터/엔트리 계층 요청을 실행 가능한 도메인 유스케이스로 변환하는 서비스 레이어이며, `core/*`, `db_models/*`, `tools/*`, `platforms/*`를 조합해 실행 흐름을 구성하는 경계.

## Mechanism
### Inventory
- 전체 파일 수: `327`
- 소스/문서/매니페스트 파일 수(`__pycache__`, `.pyc` 제외): `114`
- 확인 완료: `327/327` (실행 소스 `114/114`)

### Domain Map
| 영역 | 파일 수(소스 기준) | 핵심 파일 | 핵심 심볼 |
|---|---:|---|---|
| 루트 패키지 | 2 | `__init__.py`, `WEBSOCKET_ARCHITECTURE.md` | 패키지 도메인 맵, WebSocket 설계 문서 |
| `ai` | 10 | `ai_creator.py`, `ai_materializer.py`, `ai_tester.py`, `graph_generator.py`, `graph_validator.py`, `export_service.py` | `AICreator`, `AIInstanceMaterializer`, `AITester`, `GraphGenerator`, `GraphValidator`, `AIExportService`, `AIImportService`, `IntentParser`, `TemplateRecommender`, `GraphSynthesizer` |
| `bootstrap` | 1 | `system_context_filters.py` | `ensure_system_context_filters`, `seed_filters_programmatically`, `cleanup_obsolete_filters` |
| `connector_handlers` | 22 | `base.py`, `registry.py`, `handler_registry.py`, `mcp_handler.py`, `rest_handler.py`, `native_handler.py`, `oauth1_handler.py`, `messenger_handler.py` | `ConnectorHandler`, `ConnectorRegistry`, `ConnectorHandlerRegistry`, `MCPConnectorHandler`, `RESTConnectorHandler`, `NativeConnectorHandler`, `OAuth1ConnectorHandler`, `MessengerConnectorHandler`, `MessengerAdapterRegistry` |
| `conversation` | 12 | `conversation_service.py`, `ai_interaction.py`, `stream_handler.py`, `websocket_service.py`, `voice/service.py`, `message_persistence.py` | `ConversationService`, `AIInteractionService`, `StreamHandler`, `WebSocketService`, `VoiceService`, `MessagePersistenceService`, `InputProcessor` |
| `data` | 5 | `user_storage.py`, `pattern_mining.py`, `document_intelligence_service.py`, `file_parser_service.py` | `UserStorageService`, `PatternMiner`, `DocumentIntelligenceService`, `FileParserService` |
| `db` | 1 | `connection_pool.py` | `UserDatabasePool`, `DatabaseConnectionManager`, `get_user_session` |
| `events` | 10 | `event_channel.py`, `state_event_channel.py`, `event_bus.py`, `in_memory_event_bus.py`, `trigger_execution_service.py`, `webhook_service.py` | `EventChannel`, `StateEventChannel`, `InMemoryEventBus`, `TriggerExecutionService`, `TriggerLoaderService`, `WebhookService` |
| `execution` | 8 | `execution_runner.py`, `orchestrator_manager.py`, `sandbox_executor.py`, `scheduler_service.py` | `run_execution`, `OrchestratorManager`, `SandboxExecutor`, `SchedulerService` |
| `execution_logs` | 3 | `memory_service.py`, `request_scoped_service.py` | `MemoryExecutionLogService`, `RequestScopedExecutionLog`, `ExecutionLogFactory` |
| `llm` | 4 | `llm_factory.py`, `token_counter.py`, `tts_service.py` | `_get_llm_for_processor`, `get_llm_for_processor`, `TokenCounter`, `get_tts_provider_for_user` |
| `oauth` | 3 | `oauth_token_manager.py`, `provider_oauth_service.py` | `OAuthTokenManager`, `OAuthProviderConfig`, `ProviderOAuthService`, `OAuthTokenResult` |
| `processor_runner` | 2 | `main.py` | `ProcessorRunnerService` |
| `processors` | 1 | `intelligence_taxonomy_service.py` | `IntelligenceTaxonomyService` |
| `quality` | 3 | `modification_tracker.py`, `quality_gate.py` | `ModificationTracker`, `ModificationDelta`, `QualityGate`, `GateDecision`, `PolicyConfig` |
| `system` | 15 | `authn/__init__.py`, `user_env_service.py`, `domain_loader.py`, `config_provider/__init__.py`, `storage_factory.py`, `redis_pool.py`, `rate_limiter.py` | `create_access_token`, `verify_api_key_auth`, `UserEnvService`, `DomainLoader`, `get_filesystem`, `get_storage_router`, `RateLimiter`, `require_websocket_auth` |
| `terminal` | 5 | `runtime_service.py`, `session.py`, `buffer.py`, `ansi_parser.py` | `TerminalRuntimeService`, `TerminalSession`, `OutputBuffer`, `ANSIParser`, `ANSIMode` |
| `tools` | 3 | `tool_executor_service.py`, `tool_permission_service.py` | `ToolExecutorService`(re-export), `ToolPermissionService`, `resolve_tool_policy`, `PermissionLevel` |

### Runtime Contracts
- 프로세서 실행 계약: `processor_runner/main.py`의 `ProcessorRunnerService.stream_processor_and_get_logs()`가 `core.context.provider`를 통해 `ContextBuilder`를 획득하고 `MultimodalHandler`를 결합한 뒤 `core.execution.ProcessorRouter`로 위임.
- 도구 실행 인터페이스 계약: `kait_os_main/services/tools/tool_executor_service.py`는 `kait_os_main/tools/tool_executor.py`의 `ToolExecutorService`와 컨텍스트 API(`get_client_secrets`, `set_client_secrets`, `get_execution_logs`, `set_execution_logs`, `reset_tool_context`)를 서비스 공개 경계로 재수출.
- 도구 권한 계약: `kait_os_main/services/tools/tool_permission_service.py`에서 `ToolPermissionService.check_permission()`(Tool > Category > Default)와 `resolve_tool_policy()`(filesystem/shell action policy) 분리.
- OAuth 토큰 계약: `services/oauth/provider_oauth_service.py`가 provider manifest(`ProviderRegistry`) 기반으로 토큰 필드 해석/저장, `services/llm/llm_factory.py`가 동기 조회 경로(`get_access_token_sync`) 사용.
- 환경변수 계약: `services/system/user_env_service.py`가 `encrypted_secrets`/`env_variables`를 읽고, `services/system/config_provider/*`가 `context -> user env -> process env -> default` 순서 적용.
- 터미널 런타임 계약: `services/terminal/runtime_service.py`가 사용자별 pool(`UserTerminalPool`)과 TTL cleanup을 관리하고, `stream_output()`에서 `terminal_reconnect`, `terminal_output`, `terminal_exit` 이벤트 스트림 제공.

## Evolution Protocol
- 신규 서비스 도메인 추가 시 규칙: `services/<domain>/__init__.py` + 도메인 파일 구성 유지, 외부 import는 재수출보다 명시 경로 import 우선.
- 신규 커넥터 타입 추가 시 규칙: `services/connector_handlers/types/<type>/manifest.json`에 `connector_type`, `entry_point`, `class_name` 등록 후 `ConnectorRegistry` 로딩 경로 검증.
- 설정 파서 확장 규칙: `services/system/config_provider/runtime/*.py`의 `parse_*`와 `load_*`를 동시 수정하고 해석 우선순위(`context -> user env -> env -> default`) 불변 유지.
- 실행 경로 변경 규칙: `execution_runner.py`/`orchestrator_manager.py`/`processor_runner/main.py` 3개 경계의 입력(`pipeline_state`, `context`, `multimodal_content`) 계약 동시 검증.
- 품질/자기수정 경로 변경 규칙: `quality/modification_tracker.py`와 `quality/quality_gate.py`의 상태 전이(`pending`, `approved`, `applied`, `rolled_back`) 및 정책 필드 동기화.
