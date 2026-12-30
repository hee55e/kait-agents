# Handler Manifest Architecture

## Overview

KAIT의 다른 레이어(Context Filter, Processor Type, Session)와의 일관성을 위해 Handler도 manifest.json 기반 자동 발견(Auto-Discovery) 방식을 채택합니다.

## Design Principles

1. **일관성**: 다른 KAIT 레이어와 동일한 패턴
2. **분리**: 도구(UTCP)는 카테고리 기준, 핸들러는 기술 기준으로 분리
3. **선언적**: Python 코드 로드 전 핸들러 메타데이터 파악 가능

## Directory Structure

### Current (Manifest-Based)
```
handlers/
├── __init__.py
├── base.py
├── registry.py                  # Manifest-based auto-discovery
├── http/
│   ├── manifest.json
│   └── http_handler.py
├── websocket/
│   ├── manifest.json
│   └── websocket_handler.py
├── mcp/
│   ├── manifest.json           # provider_types: ["mcp"]
│   ├── mcp_handler.py
│   └── user_mcp_handler.py     # Helper, not a handler
├── computer_use/
│   ├── manifest.json           # provider_types: ["gemini_computer_use"]
│   └── gemini_computer_use_handler.py
├── native/
│   ├── manifest.json
│   └── native_handler.py
├── terminal/
│   ├── manifest.json
│   └── terminal_handler.py
└── ...
```

## Manifest Schema

### Required Fields
| Field | Type | Description |
|-------|------|-------------|
| `handler_name` | string | 고유 핸들러 식별자 (registry key) |
| `provider_types` | string[] | 처리할 provider_type 목록 |
| `entry_point` | string | 핸들러 클래스가 있는 파일명 |
| `class_name` | string | 핸들러 클래스 이름 |

### Handler Metadata Fields
| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `category` | string | "simple" | "simple" \| "context" \| "complex" |
| `required_extras` | string[] | [] | 필요한 extras 키 목록 |

### Optional Metadata Fields
| Field | Type | Description |
|-------|------|-------------|
| `display_name` | string | UI 표시용 이름 |
| `description` | string | 핸들러 설명 |
| `version` | string | 버전 (semver) |
| `author` | string | 작성자 |
| `icon` | string | 아이콘 식별자 |
| `tags` | string[] | 분류 태그 |

### Capabilities Fields
| Field | Type | Description |
|-------|------|-------------|
| `capabilities.streaming` | boolean | 스트리밍 지원 여부 |
| `capabilities.async_operations` | boolean | 비동기 작업(LRO) 지원 |
| `capabilities.post_processor` | boolean | Post-processor 지원 |
| `capabilities.multimodal` | boolean | 멀티모달 입출력 지원 |

### Dependencies Fields
| Field | Type | Description |
|-------|------|-------------|
| `dependencies.packages` | string[] | 필수 패키지 목록 |
| `dependencies.optional` | string[] | 선택적 패키지 목록 |

## Example Manifests

### HTTP Handler
```json
{
  "handler_name": "http",
  "provider_types": ["http", "https"],
  "entry_point": "http_handler.py",
  "class_name": "HTTPHandler",
  "category": "context",
  "required_extras": [],
  "display_name": "HTTP/HTTPS Handler",
  "description": "REST API 호출, LRO 패턴, Post-processor 지원",
  "version": "1.0.0",
  "capabilities": {
    "streaming": false,
    "async_operations": true,
    "post_processor": true
  },
  "dependencies": {
    "packages": ["httpx"]
  }
}
```

### MCP Handler
```json
{
  "handler_name": "mcp",
  "provider_types": ["mcp"],
  "entry_point": "mcp_registry_handler.py",
  "class_name": "MCPHandler",
  "category": "complex",
  "required_extras": ["db"],
  "display_name": "MCP Handler",
  "description": "Model Context Protocol 서버 연동",
  "version": "1.0.0",
  "capabilities": {
    "streaming": true,
    "async_operations": true
  },
  "dependencies": {
    "packages": ["mcp"]
  }
}
```

### Computer Use Handler (Single Active Class, 현재 상태)
```json
{
  "handler_name": "gemini_computer_use",
  "provider_types": ["gemini_computer_use"],
  "entry_point": "gemini_computer_use_handler.py",
  "class_name": "GeminiComputerUseHandler",
  "category": "simple",
  "required_extras": [],
  "display_name": "Gemini Computer Use Handler",
  "description": "브라우저/데스크톱 자동화 (Gemini)",
  "version": "1.0.0",
  "capabilities": {
    "streaming": false,
    "async_operations": false
  },
  "dependencies": {
    "packages": ["google-genai"]
  }
}
```

> 현재 코드 기준으로 `computer_use` provider_type 자체는 등록되어 있지 않고, `gemini_computer_use`만 등록됩니다. `additional_handlers`와 `computer_use_handler.py` 예시는 과거 상태이며 현재 구조와 불일치합니다.

### Native Handler
```json
{
  "handler_name": "native",
  "provider_types": ["native"],
  "entry_point": "native_handler.py",
  "class_name": "NativeToolsHandler",
  "category": "context",
  "required_extras": [],
  "display_name": "Native Tools Handler",
  "description": "Python 함수 직접 실행 (Composite Pattern)",
  "version": "1.0.0",
  "capabilities": {
    "streaming": false,
    "async_operations": false
  },
  "note": "내부적으로 filesystem, visual_block 등 여러 핸들러 조합"
}
```

## Registry Implementation

### New HandlerRegistry API

```python
class HandlerRegistry:
    """Manifest-based handler registry (Singleton)"""

    _instance = None
    _instance_lock = threading.Lock()

    def __new__(cls):
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self):
        if self._initialized:
            return

        self._types_lock = threading.RLock()
        self._handlers: Dict[str, Type[BaseHandler]] = {}
        self._manifests: Dict[str, Dict] = {}
        self._instances: Dict[str, BaseHandler] = {}

        self._load_builtin_handlers()
        self._initialized = True

    def _load_builtin_handlers(self):
        """Manifest 기반 자동 발견"""
        handlers_dir = Path(__file__).parent

        for manifest_path in sorted(handlers_dir.glob("*/manifest.json")):
            self._register_from_manifest(manifest_path)

    def _register_from_manifest(self, manifest_path: Path):
        """Manifest에서 핸들러 로드 및 등록"""
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        # Validate required fields
        required = {"handler_name", "provider_types", "entry_point", "class_name"}
        if not required.issubset(manifest.keys()):
            logger.warning(f"Invalid manifest: {manifest_path}")
            return

        # Dynamic import
        module_dir = manifest_path.parent.name
        entry_point = manifest["entry_point"].replace(".py", "")
        module_name = f"tools.handlers.{module_dir}.{entry_point}"

        module = importlib.import_module(module_name)
        handler_class = getattr(module, manifest["class_name"])

        # Validate inheritance
        if not issubclass(handler_class, BaseHandler):
            raise TypeError(f"{handler_class} must inherit from BaseHandler")

        # Register for each provider_type
        for provider_type in manifest["provider_types"]:
            self._handlers[provider_type] = handler_class

        # Store manifest
        self._manifests[manifest["handler_name"]] = {
            **manifest,
            "manifest_path": str(manifest_path)
        }

        # Handle additional_handlers
        for additional in manifest.get("additional_handlers", []):
            entry_point = additional["entry_point"].replace(".py", "")
            module_name = f"tools.handlers.{module_dir}.{entry_point}"
            module = importlib.import_module(module_name)
            handler_class = getattr(module, additional["class_name"])

            for provider_type in additional["provider_types"]:
                self._handlers[provider_type] = handler_class
```

### Public API

| Method | Description |
|--------|-------------|
| `get_handler(provider_type, context)` | 핸들러 인스턴스 반환 |
| `has_handler(provider_type)` | 등록 여부 확인 |
| `get_registered_types()` | 등록된 provider_type 목록 |
| `get_manifest(handler_name)` | 핸들러 manifest 조회 |
| `describe_all()` | 전체 핸들러 메타데이터 |
| `list_handlers_with_metadata()` | UI용 핸들러 목록 |

## Migration Strategy

### Phase 1: Schema & Registry
1. HandlerRegistry manifest 기반 통일
2. 데코레이터 제거 (manifest 단일 경로)
3. 테스트 작성

### Phase 3: tool_executor.py Cleanup
1. 수동 import 제거
2. Registry 초기화만 호출
3. 구식 코드 정리

## Benefits

1. **일관성**: Context Filter, Processor Type, Session과 동일한 패턴
2. **선언적 메타데이터**: 코드 로드 없이 핸들러 정보 파악
3. **UI 통합**: Studio에서 핸들러 목록/capabilities 표시 가능
4. **의존성 관리**: 패키지 누락 시 사전 경고
5. **확장성**: 커스텀 핸들러 폴더 추가 가능

## Related Documents

- `kait_os_main/core/sessions/registry.py` - Session manifest pattern
- `kait_os_main/core/execution/processor_types/registry.py` - ProcessorType manifest pattern
- `kait_os_main/core/context/builder.py` - Context Filter manifest pattern
- `kait_os_main/utcp/UTCP_DEVELOPER_GUIDE.md` - UTCP tool definition
