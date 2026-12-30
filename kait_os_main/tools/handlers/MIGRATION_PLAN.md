# Handler Manifest Migration Plan

## Overview

19개 핸들러를 manifest.json 기반 자동 발견 시스템으로 마이그레이션합니다.
현재 코드는 **manifest-only**로 동작하며 데코레이터 경로는 제거되었습니다.

## Current State

| Handler | Provider Types | Category | Required Extras |
|---------|---------------|----------|-----------------|
| HTTPHandler | http, https | context | - |
| GraphQLHandler | graphql | simple | - |
| CLIHandler | cli | simple | - |
| LLMHandler | llm | simple | - |
| MCPHandler | mcp | context | - |
| GRPCHandler | grpc | simple | - |
| SubagentHandler | subagent | complex | tool_executor |
| HTTPStreamHandler | http_stream | simple | - |
| SSEHandler | sse | simple | - |
| WebSocketHandler | websocket, ws, wss | simple | - |
| TCPHandler | tcp | simple | - |
| UDPHandler | udp | simple | - |
| WebRTCHandler | webrtc | simple | - |
| TerminalHandler | terminal | simple | - |
| NativeToolsHandler | native | context | - |
| ComputerUseHandler | computer_use | complex | websocket_manager, execution_log_service |
| GeminiComputerUseHandler | gemini_computer_use | complex | websocket_manager |
| WorkspaceManagerHandler | workspace_manager | context | - |

## Migration Phases

### Phase 1: Registry Enhancement (Non-Breaking)

**목표**: manifest 기반 발견 단일화 (데코레이터 제거)

**작업 내용**:
1. `registry.py`를 Singleton 패턴으로 리팩토링
2. `_load_from_manifests()` 메서드 추가
3. 기존 `@register` 데코레이터 제거
4. 테스트 작성

**변경 파일**:
- `kait_os_main/tools/handlers/registry.py` (수정)

**예상 시간**: 1단계

---

### Phase 2: Folder Structure Migration

**목표**: 핸들러 파일을 폴더로 이동하고 manifest 생성

**작업 순서** (의존성 없는 것부터):

#### 2.1 Simple Handlers (11개)
```
graphql/
├── manifest.json
└── graphql_handler.py

cli/
├── manifest.json
└── cli_handler.py

llm/
├── manifest.json
└── llm_handler.py

grpc/
├── manifest.json
└── grpc_handler.py

http_stream/
├── manifest.json
└── http_stream_handler.py

sse/
├── manifest.json
└── sse_handler.py

websocket/
├── manifest.json
└── websocket_handler.py

tcp/
├── manifest.json
└── tcp_handler.py

udp/
├── manifest.json
└── udp_handler.py

webrtc/
├── manifest.json
└── webrtc_handler.py

terminal/
├── manifest.json
└── terminal_handler.py
```

#### 2.2 Context Handlers (4개)
```
http/
├── manifest.json
└── http_handler.py

mcp/
├── manifest.json
├── mcp_registry_handler.py
├── mcp_handler.py
├── mcp_sse_handler.py
└── user_mcp_handler.py

native/
├── manifest.json
├── native_handler.py
└── sub_handlers/
    ├── filesystem_handler.py
    └── ...

workspace_manager/  (ai_builder 내)
**목표**: 수동 import 제거, Registry 자동 발견 사용

**Before**:
```python
from .handlers.http_handler import HTTPHandler
from .handlers.websocket_handler import WebSocketHandler
# ... 19개 import
```

**After**:
```python
from .handlers.registry import get_handler_registry

# Registry가 manifest 기반으로 자동 로드
registry = get_handler_registry()
```

---

## Directory Structure (Final)

```
kait_os_main/tools/handlers/
├── __init__.py
├── base.py                    # BaseHandler interface
├── registry.py                # Manifest-based singleton registry
├── HANDLER_MANIFEST_ARCHITECTURE.md
├── MIGRATION_PLAN.md
│
├── http/
│   ├── manifest.json
│   └── http_handler.py
│
├── websocket/
│   ├── manifest.json
│   └── websocket_handler.py
│
├── graphql/
│   ├── manifest.json
│   └── graphql_handler.py
│
├── grpc/
│   ├── manifest.json
│   └── grpc_handler.py
│
├── sse/
│   ├── manifest.json
│   └── sse_handler.py
│
├── http_stream/
│   ├── manifest.json
│   └── http_stream_handler.py
│
├── cli/
│   ├── manifest.json
│   └── cli_handler.py
│
├── tcp/
│   ├── manifest.json
│   └── tcp_handler.py
│
├── udp/
│   ├── manifest.json
│   └── udp_handler.py
│
├── webrtc/
│   ├── manifest.json
│   └── webrtc_handler.py
│
├── llm/
│   ├── manifest.json
│   └── llm_handler.py
│
├── mcp/
│   ├── manifest.json
│   ├── mcp_registry_handler.py
│   ├── mcp_handler.py
│   ├── mcp_sse_handler.py
│   └── user_mcp_handler.py
│
├── native/
│   ├── manifest.json
│   ├── native_handler.py
│   ├── filesystem/
│   │   ├── __init__.py
│   │   ├── reading.py
│   │   ├── writing.py
│   │   ├── management.py
│   │   └── search.py
│   ├── world_session_handler.py
│   ├── self_modify_handler.py
│   └── code_handler.py
│
├── subagent/
│   ├── manifest.json
│   └── subagent_handler.py
│
├── terminal/
│   ├── manifest.json
│   └── terminal_handler.py
│
├── computer_use/
│   ├── manifest.json
│   ├── computer_use_handler.py
│   ├── gemini_computer_use_handler.py
│   └── playwright_browser_controller.py
│
└── ai_builder/
    ├── workspace_manager/
    │   ├── manifest.json
    │   └── handler.py
    ├── graph_editor/
    │   └── ...
    └── toolsmith/
        └── ...
```

---

## Import Path Changes

각 핸들러의 import 경로가 변경됩니다:

| Before | After |
|--------|-------|
| `tools.handlers.http_handler` | `tools.handlers.http.http_handler` |
| `tools.handlers.websocket_handler` | `tools.handlers.websocket.websocket_handler` |
| `tools.handlers.mcp.mcp_registry_handler` | (동일) |
| `tools.handlers.computer_use.computer_use_handler` | (동일) |

Registry가 내부적으로 경로를 관리하므로 **외부에서는 직접 import할 필요 없음**.

---

## Testing Strategy

### Unit Tests
- [ ] Manifest schema validation
- [ ] Registry singleton behavior
- [ ] Provider type registration
- [ ] Handler instantiation by category

### Integration Tests
- [ ] tool_executor.py에서 모든 핸들러 로드
- [ ] Context handler의 db/user_id 전달
- [ ] Complex handler의 extras 주입

### Regression Tests
- [ ] 기존 도구 호출 동작 검증
- [ ] 에러 핸들링 동작 검증

---

## Rollback Plan

문제 발생 시:
1. Registry에서 manifest 로딩 비활성화 (`_load_from_manifests` 스킵)
2. 기존 데코레이터 방식으로 폴백
3. `tool_executor.py`의 수동 import 복원

---

## Success Criteria

- [ ] 모든 19개 핸들러가 manifest.json으로 등록됨
- [ ] `tool_executor.py`에서 수동 import 제거됨
- [ ] 기존 도구 호출 테스트 100% 통과
- [ ] Registry가 핸들러 메타데이터 API 제공
- [ ] Studio에서 핸들러 목록/capabilities 조회 가능
