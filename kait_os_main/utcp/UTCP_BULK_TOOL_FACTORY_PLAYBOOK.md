# UTCP Bulk Tool Factory Playbook

## 1. 목적

이 문서는 **외부 API 연동 도구를 대량으로 생산**할 때,
다음 4가지를 코드 기준으로 단일 문서에서 끝내기 위한 운영 표준이다.

- 어떤 `provider_type`를 써야 하는가
- 언제 JSON만 추가하면 되고, 언제 native 핸들러를 만들어야 하는가
- 아이콘을 어떻게 일관되게 등록할 것인가
- 대량 생성/검증 자동화를 어떤 순서로 돌릴 것인가


## 2. 코드 기준 진실 소스 (SSOT)

- 핸들러 등록/매핑: `kait_os_main/tools/handlers/registry.py`
- provider_type 선언: `kait_os_main/tools/handlers/*/manifest.json`
- UTCP 로딩 경로: `kait_os_main/tools/tool_registry_loader.py`
- native 도구 디스패치: `kait_os_main/tools/handlers/native/native_handler.py`
- 툴 브라우저 아이콘 해석: `kait_studio/src/components/tools/browser/ToolGrid.tsx`


## 3. Provider Type 매트릭스 (현재 코드 기준)

| provider_type | alias | handler | 상태 | 최소 핵심 필드 |
|---|---|---|---|---|
| `http` | `https` | `handlers/http/http_handler.py` | 사용 권장 | `url` 또는 `url_template` |
| `http_stream` | - | `handlers/http_stream/http_stream_handler.py` | 사용 가능 | `url` |
| `sse` | - | `handlers/sse/sse_handler.py` | 사용 가능 | `url` |
| `websocket` | `ws`, `wss` | `handlers/websocket/websocket_handler.py` | 사용 가능 | `url` 또는 `url_template` |
| `graphql` | - | `handlers/graphql/graphql_handler.py` | 사용 가능 | `url` + `query`(권장) |
| `grpc` | - | `handlers/grpc/grpc_handler.py` | **Deprecated** | `host`, `port`, `service_name`, `method_name` |
| `tcp` | - | `handlers/tcp/tcp_handler.py` | 사용 가능 | `host`, `port` |
| `udp` | - | `handlers/udp/udp_handler.py` | **Deprecated** | `host`, `port` (+ send 시 `payload`) |
| `webrtc` | - | `handlers/webrtc/webrtc_handler.py` | **Deprecated** | `signaling_url` |
| `mcp` | - | `handlers/mcp/mcp_registry_handler.py` | 사용 가능 | `config.mcpServers` |
| `cli` | - | `handlers/cli/cli_handler.py` | 사용 가능 | `command_name` |
| `native` | - | `handlers/native/native_handler.py` | 내부 로직용 | `handler` 또는 `module`/`function` |

추가 참고:
- `terminal`/`shell`도 핸들러가 있으나, 외부 API 연동 대량 생산의 주력 타입은 아님.
- `grpc`, `udp`, `webrtc`는 manifest에 deprecated 표시가 있으므로 신규 대량 생산 기본값으로는 비권장.


## 4. 외부 API 도구 기본 원칙

### 4.1 우선순위

1. **기존 핸들러 재사용** (`http`, `graphql`, `sse`, `websocket`, `mcp` 등)
2. 새 코드 작성 없이 JSON만 추가
3. 핸들러 신규 제작은 마지막 수단

### 4.2 필수 체크리스트

- `name`: snake_case, 고유
- `category`: `web_search/{vendor}` 같은 명시적 경로
- `tool_provider.provider_type`: 기존 타입 사용
- `env_keys`: 필요한 키를 명시
- 민감정보는 반드시 `${env.KEY}`로 참조
- `inputs`: `type=object`, `properties` 명시, 빈 object 금지
- `outputs`: 최소 응답 구조 문서화
- `examples`: 최소 2개 이상 (기본/고급)
- `icon_url`: 반드시 지정 (아래 아이콘 규칙)


## 5. 언제 native 핸들러를 만드는가

다음 조건 중 하나라도 있으면 `native` 경로를 검토한다.

- 단순 API 호출이 아니라 DB 트랜잭션/세션 상태/내부 서비스 orchestration이 필요함
- 한 번의 호출에 다단계 비즈니스 로직이 필수
- 외부 프로토콜 핸들러로는 표현 불가한 로컬 시스템 연산이 필요함
- 반복적으로 재사용될 내부 도메인 로직임

그 외에는 **native 금지, JSON + 기존 프로토콜 핸들러**가 기본이다.


## 6. 아이콘 표준 (일관성 필수)

### 6.1 원칙

- 모든 도구는 `icon_url` 필수
- 외부 API 도구는 초기 등록 시 공급자 공식 favicon/logo URL 사용 가능
- 운영 안정성까지 고려하면 최종적으로는 로컬 아이콘 경로를 권장
  - 권장 경로: `/tool-icons/{category_root}/{tool_name}.svg`
  - 실제 파일 위치: `kait_studio/public/tool-icons/...`

### 6.2 현재 UI 동작

`ToolGrid`에서 아이콘 해석 순서는 다음과 같다.

1. JSON의 `icon_url`
2. 없으면 `tool_provider.url` 기반 Google favicon fallback
3. 그래도 없으면 카테고리 아이콘 fallback

즉, `icon_url`를 명시하면 가장 안정적이고 일관된 렌더링이 된다.


## 7. 대량 생산 자동화 파이프라인

### 7.1 생성

입력 소스별 자동 생성 경로:

- OpenAPI: `OpenAPIConverter` (`kait_os_main/tools/generators/openapi_to_utcp.py`)
- cURL/자연어: `UniversalConverter` (`kait_os_main/tools/generators/universal_converter.py`)
- API 엔드포인트: `POST /tools/generate` (`kait_os_main/routers/tools/tools.py`)

### 7.2 정규화 (자동 후처리 필수)

생성 결과를 아래 규칙으로 기계적으로 정규화한다.

- 이름 규칙: snake_case
- 카테고리 규칙: `web_search/{vendor}` 또는 도메인별 규칙
- env 키 규칙: `${env.KEY}` + `env_keys` 동기화
- 스키마 규칙: `inputs/outputs` 최소 구조 보장
- 아이콘 규칙: `icon_url` 강제

### 7.3 파일 배치

- 시스템 도구: `kait_os_main/utcp/categories/{category}/{tool}.json`
- 하위 벤더 폴더로 정리 (`web_search/exa`, `web_search/serper` 등)

### 7.4 검증

도구 추가 후 최소 검증:

- 스키마 계약: `kait_os_main/tests/test_utcp_input_object_schema_contract.py`
- 레지스트리 계약: `kait_os_main/tests/test_tool_registry_contract.py`
- 아이콘 계약: `kait_os_main/tests/test_utcp_icon_url_contract.py`

스모크 로드:

- `load_utcp_manuals_from_disk()` 후 `get_utcp_manual(<tool_name>)` 확인


## 8. 빠른 결정 규칙

- 외부 REST/검색 API: `http`
- GraphQL API: `graphql`
- 서버 단방향 스트림: `sse` 또는 `http_stream`
- 양방향 실시간 메시지: `websocket`
- 내부 복합 로직: `native`
- 원격 MCP 서버 브릿지: `mcp`

핵심은 동일하다:
**핸들러를 늘리기 전에 JSON으로 끝내라.**

## 9. 대량 생성 스타터 카탈로그 (2026-02-20)

아래 도구들은 `integrations/*`에 JSON만으로 추가된 실전 샘플 묶음이다.

- GraphQL/GraphQL-over-HTTP
  - `linear_graphql_query`
  - `linear_graphql_introspection`
  - `shopify_admin_graphql_query`
  - `contentful_graphql_query`
- HTTP REST
  - `jira_search_issues`
  - `sendgrid_send_email`
  - `openweather_current`
  - `openweather_5day_forecast`
  - `google_maps_geocode`
  - `google_maps_directions`
  - `openexchangerates_latest`
  - `qdrant_query_points`
  - `qdrant_upsert_points`
  - `pinecone_query_vectors`
  - `pinecone_upsert_vectors`
  - `stripe_create_refund`
  - `twilio_send_sms`
- Realtime
  - `binance_ws_subscribe_ticker`
  - `upbit_ws_subscribe_ticker`
  - `openai_responses_stream`
  - `anthropic_messages_stream`
- CLI
  - `grpcurl_call`
  - `livekit_cli_dispatch`

### 구현 메모

- `stripe`/`twilio` 같은 API는 `application/x-www-form-urlencoded`가 필요하다.
  - 따라서 `http_handler`는 `content_type`이 form-urlencoded일 때 `data=` 전송을 지원해야 한다.
- `websocket` 실시간 API는 list payload/bytes 응답이 흔하다.
  - 따라서 payload 템플릿 렌더러와 websocket 응답 처리에서 list/bytes를 허용해야 한다.

### 9.2 벤더 팩(2차)

`integrations/http`에 아래 벤더 팩을 추가해, 팀/협업/결제/CRM 자동화를 바로 시작할 수 있다.

- Slack: `slack_post_message`, `slack_list_conversations`, `slack_get_conversation_history`
- Discord: `discord_api_send_message`, `discord_api_get_channel_messages`, `discord_api_create_thread`
- PortOne: `portone_issue_access_token`, `portone_get_payment`, `portone_cancel_payment`
- Notion: `notion_search`, `notion_create_page`, `notion_query_database`
- GitLab: `gitlab_list_projects`, `gitlab_create_issue`, `gitlab_list_merge_requests`
- HubSpot: `hubspot_create_contact`, `hubspot_search_contacts`, `hubspot_create_ticket`

운영 팁:
- 벤더별 인증 키 이름을 SSOT로 고정하고(`env_keys`), 이후 자동 생성 스크립트에서 템플릿으로 재사용한다.
- 동일 벤더 내 도구명 접두어를 통일하면(`slack_*`, `gitlab_*`), 검색/정책/권한 제어가 단순해진다.
