# Config Settings Catalog

`kait_os_main`의 설정값 owner와 실제 환경변수 키를 한곳에 모은 문서다.

이 문서의 목적은 두 가지다.

1. 어떤 설정이 어디에서 읽히는지 바로 찾게 한다.
2. `config/*` SSOT와 [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py)의 legacy compatibility layer를 섞어 읽지 않게 한다.

## Resolution Order

환경변수 bootstrap과 해석 순서는 아래가 기준이다.

1. [`bootstrap.py`](/D:/workspace/kait/kait_os_main/config/bootstrap.py)
   package와 repo root `.env`를 한 번만 계층 로드한다.
   우선순위: process environment -> repo root `.env` -> `kait_os_main/.env`. repo root 파일은 존재 자체로 package 파일 전체를 가리지 않고 선언한 key만 override한다.
2. [`loaders/env_integration.py`](/D:/workspace/kait/kait_os_main/config/loaders/env_integration.py)
   런타임 조회 우선순위: hardcoded value -> user env -> system env -> default
3. [`config/core/*.py`](/D:/workspace/kait/kait_os_main/config)
   새 설정 owner
4. [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py)
   레거시 호환 계층

## Owner Map

| Owner | Role |
| --- | --- |
| [`bootstrap.py`](/D:/workspace/kait/kait_os_main/config/bootstrap.py) | `.env` 계층 로드와 process override 보존 |
| [`core/system.py`](/D:/workspace/kait/kait_os_main/config/core/system.py) | 서버, 경로, 로깅, 워커 기본 설정 |
| [`core/database.py`](/D:/workspace/kait/kait_os_main/config/core/database.py) | DB 연결 및 pool 설정 |
| [`core/mcp.py`](/D:/workspace/kait/kait_os_main/config/core/mcp.py) | MCP 상수 wrapper |
| [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | 실행기 제한, timeout, compaction, retry |
| [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) | 기존 전역 `Config` 호환 계층. 아직 많은 env key의 실제 owner |

## Bootstrap And Derived Paths

### `.env` bootstrap

| Key | Default | Owner | Notes |
| --- | --- | --- | --- |
| repo root `.env` | n/a | [`bootstrap.py`](/D:/workspace/kait/kait_os_main/config/bootstrap.py) | package baseline보다 높은 key별 override |
| `kait_os_main/.env` | n/a | [`bootstrap.py`](/D:/workspace/kait/kait_os_main/config/bootstrap.py) | root 파일 존재 여부와 무관한 package baseline |

### Runtime path resolution


`core/config.py::_resolve_data_path` applies these rules without copying or moving data:

- Absolute per-directory overrides win. Custom relative overrides stay under the PathProvider runtime data root.
- An unset directory env value, or a relative value equal to its declared default under `Path` comparison (including `./`), retains the concrete existing package-relative path in source runs only.
- Explicit `KAIT_DATA_DIR` and frozen runtimes disable that legacy fallback. Missing legacy paths use the external runtime root.
- This is root selection, not migration or a union of stores. If uploads already exist in both roots, do not restart into a different root until reference-aware, no-overwrite convergence and collision review are verified; alternatively explicitly select the current root and recover its missing references. Keep `FILES_DIR` and `ATTACHMENTS_DIR` aligned for `/files` URLs. Never merge `metadata.json` by blind overwrite or add startup bulk copying.

Regression owner: `tests/test_runtime_file_root_alignment_contract.py`.

| Key | Default | Owner | Notes |
| --- | --- | --- | --- |
| `KAIT_DATA_DIR` | unset | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) | 설정되면 app-data-root 기준으로 런타임 경로 재해석 |
| `ASSETS_DIR` | `assets/images` | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) | 상대 경로면 runtime data root 기준 |
| `VIDEO_ASSETS_DIR` | `assets/videos` | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) |  |
| `AUDIO_ASSETS_DIR` | `assets/audios` | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) |  |
| `AI_CONTENT_DIR` | `assets/ai_generated` | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) |  |
| `FILES_DIR` | `files` | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) |  |
| `ATTACHMENTS_DIR` | `files/attachments` | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) |  |
| `TEMP_DIR` | system temp root | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) | 상대 경로면 runtime data root 기준 |
| `CUSTOM_FILTERS_PATHS` | `custom_components/filters` | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) | comma-separated가 아니라 단일 path string |

## System Config

### Canonical system owner

| Key | Default | Owner |
| --- | --- | --- |
| `HOST` | `0.0.0.0` | [`core/system.py`](/D:/workspace/kait/kait_os_main/config/core/system.py) |
| `PORT` | `8000` | [`core/system.py`](/D:/workspace/kait/kait_os_main/config/core/system.py) |
| `RELOAD` | `false` | [`core/system.py`](/D:/workspace/kait/kait_os_main/config/core/system.py) |
| `ENVIRONMENT` | `development` | [`core/system.py`](/D:/workspace/kait/kait_os_main/config/core/system.py) |
| `DEBUG` | `false` | [`core/system.py`](/D:/workspace/kait/kait_os_main/config/core/system.py) |
| `LOG_LEVEL` | `DEBUG` | [`core/system.py`](/D:/workspace/kait/kait_os_main/config/core/system.py) |
| `LOG_FORMAT` | `%(asctime)s - %(name)s - %(levelname)s - %(message)s` | [`core/system.py`](/D:/workspace/kait/kait_os_main/config/core/system.py) |
| `LOG_FILE` | unset | [`core/system.py`](/D:/workspace/kait/kait_os_main/config/core/system.py) |
| `WORKER_COUNT` | `4` | [`core/system.py`](/D:/workspace/kait/kait_os_main/config/core/system.py) |
| `THREAD_POOL_SIZE` | `10` | [`core/system.py`](/D:/workspace/kait/kait_os_main/config/core/system.py) |
| `ASYNC_POOL_SIZE` | `100` | [`core/system.py`](/D:/workspace/kait/kait_os_main/config/core/system.py) |

### Derived system paths

| Field | Source |
| --- | --- |
| `BASE_DIR` | package root |
| `UPLOAD_DIR` | app data root / `uploads` |
| `TEMP_DIR` | temp root |
| `STATIC_DIR` | package root / `static` |

## Database Config

| Key | Default | Owner |
| --- | --- | --- |
| `DB_HOST` | `localhost` | [`core/database.py`](/D:/workspace/kait/kait_os_main/config/core/database.py) |
| `DB_PORT` | `5432` | [`core/database.py`](/D:/workspace/kait/kait_os_main/config/core/database.py) |
| `DB_NAME` | `kait_os_main_db` | [`core/database.py`](/D:/workspace/kait/kait_os_main/config/core/database.py) |
| `DB_USER` | `postgres` | [`core/database.py`](/D:/workspace/kait/kait_os_main/config/core/database.py) |
| `DB_PASSWORD` | empty string | [`core/database.py`](/D:/workspace/kait/kait_os_main/config/core/database.py) |
| `DOCKER_DB_PASSWORD` | `postgres` | [`docker-compose.yml`](/D:/workspace/kait/kait_os_main/docker-compose.yml) |
| `DB_POOL_SIZE` | `50` | [`core/database.py`](/D:/workspace/kait/kait_os_main/config/core/database.py) |
| `DB_MAX_OVERFLOW` | `50` | [`core/database.py`](/D:/workspace/kait/kait_os_main/config/core/database.py) |
| `DB_POOL_TIMEOUT` | `60` | [`core/database.py`](/D:/workspace/kait/kait_os_main/config/core/database.py) |
| `DB_POOL_RECYCLE` | `1800` | [`core/database.py`](/D:/workspace/kait/kait_os_main/config/core/database.py) |
| `DB_ECHO` | `false` | [`core/database.py`](/D:/workspace/kait/kait_os_main/config/core/database.py) |
| `DB_ECHO_POOL` | `false` | [`core/database.py`](/D:/workspace/kait/kait_os_main/config/core/database.py) |
| `DATABASE_URL` | unset | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) | legacy override. 설정되면 `DB_*` 조합보다 우선 |

## Executor Runtime Config

| Key | Default | Owner | Notes |
| --- | --- | --- | --- |
| `EXECUTOR_MAX_ITERATIONS` | `0` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | `0 = unlimited` |
| `EXECUTOR_MAX_RECURSIVE_ITERATIONS` | `0` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | `0 = unlimited` |
| `PIPELINE_MAX_STEPS` | `50` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | canonical default; legacy `core.config.Config` delegates to this owner |
| `EXECUTOR_TOOL_TIMEOUT` | `0` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | seconds, `0` = unlimited; positive value applies a global hard cap |
| `EXECUTOR_LLM_TIMEOUT` | `600` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | seconds, `0` = unlimited |
| `EXECUTOR_LLM_STREAM_FIRST_CHUNK_TIMEOUT` | unset | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | 양수일 때만 적용 |
| `PIPELINE_TIMEOUT_SECONDS` | `300` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | seconds |
| `EXECUTOR_MAX_INPUT_TOKENS` | `128000` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) |  |
| `EXECUTOR_MAX_OUTPUT_TOKENS` | `0` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | `0` delegates output capacity to provider/model policy |
| `EXECUTOR_MAX_TOTAL_TOKENS` | `0` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | `0` disables an additional global total-token cap |
| `EXECUTOR_MAX_LOG_SUMMARY` | `50000` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | chars |
| `EXECUTOR_MAX_TOOL_RESULT` | `1000000` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | chars |
| `EXECUTOR_MAX_PARALLEL_TOOL_BATCH_SIZE` | `10` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | safe batch fan-out cap |
| `EXECUTOR_ENABLE_AUTO_COMPACTION` | `false` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) |  |
| `EXECUTOR_COMPACTION_RECOVERY_TARGET_RATIO` | `0.9` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) |  |
| `EXECUTOR_COMPACTION_SUMMARY_OUTPUT_RESERVE_TOKENS` | `16384` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | Isolated summary-provider output reserve; separate from persisted-summary ceilings. The selected reserve and `compaction_summary_output_reserve_explicit` provenance always come from the same precedence scope. A positive reserve in a nested processor scope with no marker is promoted to explicit `true` only in that nested scope; nested explicit `false` is preserved, no root/runtime marker is borrowed to explain a nested value, and a directly configured positive root value retains its established explicit meaning. |
| `EXECUTOR_COMPACTION_SUMMARY_MAX_CHARS` | `0` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | persisted-summary char ceiling; `0` disables local truncation |
| `EXECUTOR_COMPACTION_TRANSCRIPT_MAX_CHARS` | `120000` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) |  |
| `EXECUTOR_ENABLE_STREAMING` | `true` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) |  |
| `EXECUTOR_ENABLE_TOOL_RECURSION` | `true` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) |  |
| `EXECUTOR_ENABLE_PARALLEL_TOOLS` | `true` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) |  |
| `EXECUTOR_ENABLE_CACHING` | `true` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) |  |
| `EXECUTOR_DEBUG_MESSAGES` | `false` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) |  |
| `EXECUTOR_DEBUG_TOOL_CALLS` | `false` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) |  |
| `EXECUTOR_STREAMING_CHUNK_SIZE` | `100` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) |  |
| `EXECUTOR_RETRY_COUNT` | `3` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) |  |
| `EXECUTOR_RETRY_DELAY` | `1` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) | seconds |
| `EXECUTOR_FAIL_FAST` | `false` | [`runtime/executor.py`](/D:/workspace/kait/kait_os_main/config/runtime/executor.py) |  |

## MCP Config

[`core/mcp.py`](/D:/workspace/kait/kait_os_main/config/core/mcp.py)는 env owner가 아니라 [`kait_os_main/core/mcp`](/D:/workspace/kait/kait_os_main/core/mcp) 상수를 재노출하는 wrapper다.

대표 노출 필드:

- `PROTOCOL_VERSION`
- `SUPPORTED_VERSIONS`
- `CLIENT_NAME`
- `CLIENT_VERSION`
- `DEFAULT_TIMEOUT`
- `INIT_TIMEOUT`
- `HTTP_TIMEOUT`
- `MAX_PROCESSES_PER_USER`
- `PROCESS_TTL_SECONDS`
- `POOL_TTL_SECONDS`
- `MAX_POOLS`
- `SSE_CLIENT_TTL_SECONDS`
- `SSE_PING_INTERVAL`
- `MAX_RECONNECT_ATTEMPTS`

`core/config.py`에는 별도의 MCP env key도 남아 있다.

| Key | Default | Owner |
| --- | --- | --- |
| `MCP_TRANSPORT` | `http` | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) |
| `MCP_HOST` | `127.0.0.1` | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) |
| `MCP_PORT` | `8003` | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) |
| `MCP_PATH` | `/mcp` | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) |
| `MCP_BASE_URL` | `http://localhost:8001` | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) |
| `MCP_USER_ID` | required, no default | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) |
| `UTCP_BRIDGE_CALLER_AI_ID` | empty (external delegation stays fail-closed) | [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) |

## Legacy Global Config Keys

아래 키들은 아직 [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py)에서 직접 owner 역할을 한다. 문서상으로는 그룹만 나눴지만, 실제 코드는 모두 같은 파일에 있다.

### Security And CORS

| Key | Default |
| --- | --- |
| `ALGORITHM` | `HS256` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `10080` |
| `ALLOWED_ORIGINS` | unset |

`ALLOWED_ORIGINS`가 비어 있고 `ENVIRONMENT=development`이면 localhost/127.0.0.1 개발 오리진 목록을 자동 허용한다.

### Redis, Checkpoints, Logging

| Key | Default |
| --- | --- |
| `REDIS_URL` | `redis://localhost:6379/0` |
| `EPHEMERAL_LOG_SERVICE` | `auto` |
| `EPHEMERAL_LOG_TTL_HOURS` | `1` |
| `EPHEMERAL_LOG_MAX_PER_SESSION` | `1000` |
| `CHECKPOINT_STORE` | `auto` |
| `CHECKPOINT_TTL_HOURS` | `24` |
| `LOG_FILE_ENABLED` | `true` |
| `RUNTIME_ARTIFACT_CLEANUP_ENABLED` | `true` |
| `RUNTIME_ARTIFACT_ENGINE_TRACE_RETENTION_DAYS` | `14` |
| `RUNTIME_ARTIFACT_ENGINE_TRACE_MAX_MB` | `2048` |
| `RUNTIME_ARTIFACT_SHELL_TOOL_RESULTS_RETENTION_DAYS` | `14` |
| `RUNTIME_ARTIFACT_SHELL_TOOL_RESULTS_MAX_MB` | `1024` |
| `RUNTIME_ARTIFACT_BROWSER_RETENTION_DAYS` | `14` |
| `RUNTIME_ARTIFACT_BROWSER_MAX_MB` | `512` |
| `RUNTIME_ARTIFACT_STAGED_VALIDATE_RETENTION_DAYS` | `7` |
| `RUNTIME_ARTIFACT_BROWSER_USE_RETENTION_DAYS` | `30` |
| `RUNTIME_ARTIFACT_WSL_LOG_RETENTION_DAYS` | `14` |
| `RUNTIME_ARTIFACT_WSL_LOG_MAX_MB` | `512` |

`.kait-runtime` is a runtime artifact root, not one durable owner. Cleanup is path-family based: engine traces, browser-use cache, WSL logs, and staged validation residue are launcher-safe cleanup families. Shell tool sidecars and browser artifacts can be selected explicitly for dry-run/review, but they are not in the automatic launcher family because persisted chat/tool payloads may still reference their paths. `fs_snapshots` remains report-only and should be removed through the `workspace_snapshot delete` owner.

### API Keys And External API URLs

| Key | Default |
| --- | --- |
| `OPENAI_API_KEY` | unset |
| `GOOGLE_API_KEY` | unset |
| `ANTHROPIC_API_KEY` | unset |
| `VOYAGE_API_KEY` | unset |
| `DOUBLEZERO_API_KEY` | unset |
| `DOUBLEZERO_BASE_URL` | `https://billing-ai.doublezero.kr` |
| `UNSPLASH_ACCESS_KEY` | unset |
| `PIXABAY_API_KEY` | unset |
| `PEXELS_API_KEY` | unset |
| `WEATHER_API_URL_TEMPLATE` | `https://wttr.in/{location}?format=j1` |
| `PIXABAY_API_URL` | `https://pixabay.com/api/` |

### File, Payload, Sandbox, API Node Limits

| Key | Default |
| --- | --- |
| `MAX_FILE_SIZE` | `10485760` |
| `MAX_RESULT_LENGTH` | `8000` |
| `RATE_LIMIT_PER_MINUTE` | `60` |
| `RATE_LIMIT_PER_HOUR` | `1000` |
| `RATE_LIMIT_BURST_SIZE` | `10` |
| `MAX_CONTENT_LENGTH` | `104857600` |
| `ATTACHMENT_PARSING_TIMEOUT` | `30.0` |
| `MAX_PARSED_TEXT_LENGTH` | `100000` |
| `SANDBOX_TIMEOUT_SECONDS` | `30` |
| `SANDBOX_NODE_CHECK_TIMEOUT` | `5` |
| `API_NODE_DEFAULT_TIMEOUT` | `30` |
| `API_NODE_DEFAULT_METHOD` | `GET` |

### Pipeline, History, And Context

| Key | Default | Notes |
| --- | --- | --- |
| `PIPELINE_MAX_STEPS` | `50` | `runtime/executor.py` canonical default; `core.config.Config` compatibility projection uses the same value |
| `PIPELINE_CYCLE_DETECTION_LIMIT` | `2000` |  |
| `CHAT_HISTORY_MESSAGE_LIMIT` | `none` | `none`이면 제한 없음 |
| `USE_TOKEN_BASED_HISTORY` | `true` |  |
| `MAX_CONTEXT_TOKENS` | `1000000` |  |
| `HISTORY_COMPRESSION_STRATEGY` | `none` | `none`, `summary`, `truncate` |
| `DEFAULT_FILTER_ORDER` | `ai_profile,user_profile,processor_unit,role,user_prompt,pipeline_history,corpus,chat_history` | comma-separated |
| `PIPELINE_LOG_PREVIEW_LENGTH` | `200` |  |
| `PIPELINE_OUTPUT_PREVIEW_LENGTH` | `2000` |  |
| `PIPELINE_DEBUG_PREVIEW_LENGTH` | `50` |  |
| `PIPELINE_MAX_OUTPUT_STORAGE` | `100000` |  |
| `PIPELINE_MAX_INPUT_STORAGE` | `100000` |  |
| `PIPELINE_RECENT_LOGS_COUNT` | `3` |  |
| `PIPELINE_MAX_ITERATIONS` | `100` |  |
| `PIPELINE_TIMEOUT_SECONDS` | `300` |  |

### Middleware, HTTPS, Network

| Key | Default |
| --- | --- |
| `ENABLE_SECURITY_MIDDLEWARE` | `false` |
| `ENABLE_VALIDATION_MIDDLEWARE` | `false` |
| `CHECK_DATABASE_ON_STARTUP` | `false` |
| `SSL_CERT_FILE` | unset |
| `SSL_KEY_FILE` | unset |
| `ENABLE_HTTPS` | `false` |
| `ENABLE_NETWORK_ACCESS` | `true` |
| `WORKERS` | `1` |
| `WEB_CONCURRENCY` | `1` |

`WORKERS` is the ASGI/Uvicorn server process count, not graph execution concurrency. Windows native KAIT launches intentionally force server workers to `1`; scale execution throughput through ARQ worker processes and `GRAPH_WORKER_MAX_JOBS` / `MEMORY_WORKER_MAX_JOBS` instead.

### Retry And External Fetch Behavior

| Key | Default |
| --- | --- |
| `YOUTUBE_RETRY_ATTEMPTS` | `3` |
| `YOUTUBE_RETRY_DELAY` | `1.0` |
| `YOUTUBE_RETRY_BACKOFF` | `1.5` |
| `YOUTUBE_TRANSCRIPT_LANGS` | `ko,en` |
| `YOUTUBE_PRESERVE_FORMATTING` | `false` |
| `YOUTUBE_ENABLE_TRANSLATION_FALLBACK` | `false` |
| `YOUTUBE_EMPTY_CACHE_TTL_SECONDS` | `300` |
| `YOUTUBE_OEMBED_EMPTY_CACHE_TTL_SECONDS` | `300` |
| `LINK_PREVIEW_ALLOW_URLS` | empty string |
| `CLEANUP_ERROR_RETRY_DELAY` | `60` |
| `WEB_CRAWLER_RETRY_DELAY` | `2` |
| `DEFAULT_LLM_TEMPERATURE` | `0.7` |

### Memory And Embedding

| Key | Default |
| --- | --- |
| `MEMORY_ENABLED` | `false` |
| `CHROMA_HOST` | `localhost` |
| `CHROMA_PORT` | `8000` |
| `CHROMA_PERSIST_DIR` | `chroma_data` under runtime data root |
| `CHROMA_MODE` | `persistent` |
| `EMBEDDING_MODEL` | `text-embedding-3-small` |
| `EMBEDDING_PROVIDER` | `openai` |
| `EMBEDDING_BATCH_SIZE` | `100` |
| DoubleZero operational profile | `EMBEDDING_PROVIDER=doublezero`, `EMBEDDING_MODEL=gemini-embedding`, recommended client batch `32`; inputs over conservative `2048 UTF-8 bytes` fail before network and must be chunked |
| `KAIT_EXECUTION_BACKEND` | unset; profile fallback |
| `GRAPH_WORKER_MAX_JOBS` | `24` |
| `MEMORY_QUEUE_NAME` | `kait:memory` |
| `MEMORY_WORKER_MAX_JOBS` | `4` |
| `MEMORY_INDEXING_DELAY` | `5` |
| `MEMORY_INDEXING_ENQUEUE_TIMEOUT_SECONDS` | `2.0` |
| `SESSION_TURN_SEARCH_PROJECTION_REFRESH_TIMEOUT_SECONDS` | `2.0`; exact-trace source-read deadline in the isolated after-commit refresh |
| `SESSION_TURN_SEARCH_PROJECTION_WRITE_TIMEOUT_SECONDS` | `10.0`; projection build/indexed flush + commit deadline, separate from source reads; single attempt, no durable retry queue |
| `MEMORY_QUALITY_THRESHOLD` | `0.7` |

### Runtime Bottleneck Observability

| Key | Default |
| --- | --- |
| `KAIT_ARQ_QUEUE_WAIT_WARNING_MS` | `1000` |
| `KAIT_ARQ_QUEUE_WAIT_NOTICE_MS` | `250` |
| `KAIT_PROVIDER_CONCURRENCY_WAIT_WARNING_MS` | `1000` |
| `KAIT_PROVIDER_CONCURRENCY_WAIT_NOTICE_MS` | `100` |
| `KAIT_TOOL_APPROVAL_POLICY_WARNING_MS` | `250` |
| `KAIT_TOOL_APPROVAL_POLICY_NOTICE_MS` | `50` |
| `KAIT_TOOL_SCHEMA_ENV_PREP_WARNING_MS` | `500` |
| `KAIT_TOOL_SCHEMA_ENV_PREP_NOTICE_MS` | `100` |
| `KAIT_TOOL_HANDLER_DISPATCH_WARNING_MS` | `2000` |
| `KAIT_TOOL_HANDLER_DISPATCH_NOTICE_MS` | `500` |
| `KAIT_CONTEXT_BUILD_WARNING_MS` | `2000` |
| `KAIT_CONTEXT_BUILD_NOTICE_MS` | `1000` |
| `KAIT_CONTEXT_FILTER_WARNING_MS` | `500` |
| `KAIT_CONTEXT_FILTER_NOTICE_MS` | `100` |

### Debugging, Recursion, Recovery

| Key | Default |
| --- | --- |
| `MAX_RECURSION_DEPTH` | `50` |
| `CIRCULAR_REF_WARNING_THRESHOLD` | `10` |
| `CIRCULAR_REF_DETECTION_ENABLED` | `true` |
| `ERROR_TRACKING_ENABLED` | `true` |
| `ERROR_TRACKING_MAX_HISTORY` | `100` |
| `ERROR_TRACKING_VERBOSE` | `false` |
| `RECOVERY_MAX_ATTEMPTS` | `3` |
| `RECOVERY_RETRY_BASE_DELAY` | `1.0` |
| `RECOVERY_RETRY_MAX_DELAY` | `60.0` |
| `RECOVERY_RETRY_EXPONENTIAL_BASE` | `2.0` |
| `RECOVERY_RATE_LIMIT_INITIAL_WAIT` | `5.0` |
| `RECOVERY_RATE_LIMIT_MAX_WAIT` | `120.0` |
| `RECOVERY_KNOWLEDGE_MAX_EXPERIENCES` | `1000` |
| `DEBUG_TRACE_ENABLED` | `false` |
| `DEBUG_TRACE_MAX_ARGS_LENGTH` | `200` |

### Plugins, Edge Routing, Graph Traversal

| Key | Default |
| --- | --- |
| `PROCESSOR_PLUGIN_DIRS` | `custom_processors` |
| `EDGE_PRIORITY_ERROR` | `0` |
| `EDGE_PRIORITY_INTERRUPT` | `1` |
| `EDGE_PRIORITY_CYCLIC` | `2` |
| `EDGE_PRIORITY_CONDITIONAL` | `3` |
| `EDGE_PRIORITY_ROUTING` | `4` |
| `EDGE_PRIORITY_SELECTIVE` | `4` |
| `EDGE_PRIORITY_PARALLEL` | `5` |
| `EDGE_PRIORITY_LINEAR` | `5` |
| `EDGE_EXCLUSIVE_PAIRS` | empty string |
| `EDGE_COMPLEMENTARY_PAIRS` | `linear:*,parallel:conditional,parallel:selective,conditional:selective` |
| `EDGE_EXCLUSIVE_EXECUTION` | empty string |
| `EDGE_PARALLEL_DEFAULT_TIMEOUT` | `600` |
| `EDGE_PARALLEL_MAX_CONCURRENT` | `50` |
| `EDGE_CYCLIC_MAX_ITERATIONS` | `2000` |
| `EDGE_CYCLIC_BACKOFF_BASE` | `2.0` |
| `GRAPH_TRAVERSAL_MAX_NODES` | `2000` |

## Runtime Env Resolver

[`loaders/env_integration.py`](/D:/workspace/kait/kait_os_main/config/loaders/env_integration.py)는 새 env key owner는 아니다. 대신 아래 계약을 가진 조회 layer다.

- hardcoded value 우선
- user env (`UserEnvService`) 다음
- system env (`os.environ`) 다음
- 마지막에 default

추가 유틸:

- `get_env(key, default, user_id, db)`
- `get_api_key(provider, user_id, db)`
- `get_tool_config(tool_name, user_id, db)`
- `resolve_env_in_string("${VAR}")`

## Known Split-Brain Points

현재 설정 구조에는 이미 겹치는 owner가 있다.

1. `HOST`, `PORT`, `RELOAD`, `ENVIRONMENT`, `DEBUG`, `LOG_LEVEL`, DB 계열은
   [`config/core/*.py`](/D:/workspace/kait/kait_os_main/config/core/system.py)와 [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py)에 동시에 있다.
2. MCP는
   [`config/core/mcp.py`](/D:/workspace/kait/kait_os_main/config/core/mcp.py) wrapper와 [`core/config.py`](/D:/workspace/kait/kait_os_main/core/config.py) env 설정이 분리돼 있다.

이 문서는 현재 상태를 기록한다. 구조를 더 밀어붙일 때는 중복 owner 삭제가 우선이다.
