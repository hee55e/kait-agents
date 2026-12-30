# KAIT Viewport Architecture Guide

> **Document is Interface, Code is Truth**
> 이 문서는 Viewport 아키텍처의 인터페이스 명세를 제공합니다.
> 구현 상세가 필요한 경우, 명시된 파일 경로의 실제 코드를 참조하세요.
> 상위 아키텍처 문서는 `KAIT DOCS/KAIT_OS_MAIN_ARCHITECTURE.md`를 우선 참조하세요.

---

## 1. Overview

KAIT Viewport는 **Keep-Alive, Instance-Based, Multi-Slot Universal Viewport Framework**입니다.
채팅 인터페이스와 원활하게 통합되며, 다양한 에디터/뷰어 타입에 대한 통합 추상화를 제공합니다.

```
┌─────────────────────────────────────────────────────────────┐
│                    KAIT Viewport System                      │
├─────────────────────────────────────────────────────────────┤
│  ┌─────────┐ ┌──────────────┐ ┌──────────────────┐ ┌─────────┐ ┌────────┐│
│  │  file   │ │   terminal   │ │ chromium_browser │ │ preview │ │artifact││
│  │  slot   │ │    slot      │ │       slot       │ │  slot   │ │  slot  ││
│  └────┬────┘ └────┬────┘ └────┬────┘ └────┬────┘ └───┬────┘│
│       │           │           │           │          │      │
│  ┌────┴───────────┴───────────┴───────────┴──────────┴────┐ │
│  │              BaseViewportSession (Abstract)             │ │
│  └─────────────────────────────────────────────────────────┘ │
│                              ↓                               │
│  ┌─────────────────────────────────────────────────────────┐ │
│  │              ViewportSessionManager                      │ │
│  │  - Session lifecycle (create/stop)                       │ │
│  │  - SSE streaming                                         │ │
│  │  - Action dispatch                                       │ │
│  └─────────────────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────────────┘
```

---

## 2. Core Concepts

### 2.1 Slot (슬롯)

슬롯은 Viewport가 렌더링할 수 있는 **콘텐츠 타입**입니다.

| 슬롯 | 설명 | Backend 필요 |
|------|------|-------------|
| `file` | 파일 편집/보기 (코드, 텍스트, diff) | Required |
| `terminal` | PTY 터미널 세션 | Required |
| `chromium_browser` (`browser` alias) | Chromium 기반 브라우저 제어 | Optional |
| `preview` | 미디어 파일 프리뷰 (이미지, 비디오, PDF) | Required |
| `artifact` | AI 생성 아티팩트 렌더링 (HTML/JS) | Required |
| `corpus` | 코퍼스/지식 그래프 탐색 | Required |

### 2.2 Instance (인스턴스)

하나의 슬롯 타입에서 **여러 인스턴스**가 동시에 존재할 수 있습니다.

```javascript
// 예: 3개의 파일 탭 열기
viewportInstances = [
  { id: "file_001", type: "file", title: "app.js", state: {...} },
  { id: "file_002", type: "file", title: "utils.py", state: {...} },
  { id: "file_003", type: "file", title: "config.json", state: {...} },
]
```

### 2.3 Session (세션)

Backend 슬롯은 **세션**을 통해 상태를 관리합니다.

```
Frontend Instance ←→ Backend Session (1:1)
     ↓ SSE
   실시간 업데이트
```

---

## 3. Directory Structure

### 3.1 Backend (`kait_os_main/core/viewport/`)

```
viewport/
├── VIEWPORT_ARCHITECTURE_GUIDE.md   # 이 문서
├── __init__.py
├── base.py                          # BaseViewportSession (추상 클래스)
├── manager.py                       # ViewportSessionManager
├── registry.py                      # ViewportSlotRegistry (manifest 기반)
│
└── slots/                           # 슬롯 구현체
    ├── __init__.py
    │
    ├── file/                        # 파일 편집 슬롯
    │   ├── manifest.json
    │   ├── session.py
    │   └── __init__.py
    │
    ├── terminal/                    # 터미널 슬롯
    │   ├── manifest.json
    │   ├── session.py
    │   └── __init__.py
    │
    ├── chromium_browser/            # Chromium canonical slot registration
    │   ├── manifest.json
    │   ├── session.py
    │   └── __init__.py
    │
    ├── preview/                     # 미디어 프리뷰 슬롯
    │   ├── manifest.json
    │   ├── session.py
    │   └── __init__.py
    │
    ├── corpus/                      # 코퍼스/지식 그래프 슬롯
    │   ├── manifest.json
    │   ├── session.py
    │   └── __init__.py
    │
    └── artifact/                    # AI 아티팩트 슬롯
        ├── manifest.json
        ├── session.py
        └── __init__.py
```

### 3.2 Frontend (`kait_studio/src/components/viewport/`)

```
viewport/
├── index.js
├── UniversalViewport.jsx            # 메인 컨테이너 (Keep-Alive)
├── ViewportPanel.jsx                # 패널 래퍼
├── ViewportTabBar.jsx               # 탭 바
│
└── slots/                           # 슬롯 렌더러
    ├── FileRenderer.jsx             # 파일 편집기 (Monaco)
    ├── TerminalRenderer.jsx         # 터미널 (xterm.js)
    ├── BrowserRenderer.jsx          # 브라우저 뷰
    ├── PreviewRenderer.jsx          # 미디어 프리뷰
    └── ArtifactRenderer.jsx         # AI 아티팩트
```

---

## 4. Manifest Specification

각 슬롯은 `manifest.json`으로 메타데이터를 정의합니다.

```json
{
  "slot_type": "file",
  "title": "File Editor",
  "icon": "FileCode",
  "description": "Code and text file editor with syntax highlighting",

  "entry_point": "session.py",
  "class_name": "FileViewportSession",
  "version": "1.0.0",

  "capabilities": {
    "singleton": false,
    "closable": true,
    "ai_controllable": true,
      "requires_backend": true,
      "supports_streaming": false
    },

  "config_schema": {
    "type": "object",
    "properties": {
      "file_path": { "type": "string" },
      "readonly": { "type": "boolean", "default": false }
    }
  },

  "stream_events": [
    "file_state",
    "content_changed",
    "save_result"
  ],

  "actions": {
    "open_file": { "params": { "file_path": "string" } },
    "save_file": { "params": { "content": "string" } },
    "find": { "params": { "query": "string" } }
  }
}
```

### Manifest 필드 설명

| 필드 | 타입 | 설명 |
|------|------|------|
| `slot_type` | string | 슬롯 식별자 (unique) |
| `title` | string | UI 표시 이름 |
| `icon` | string | Lucide 아이콘 이름 |
| `entry_point` | string | Python 모듈 파일명 |
| `class_name` | string | Session 클래스 이름 |
| `capabilities.singleton` | bool | 단일 인스턴스만 허용 |
| `capabilities.requires_backend` | bool | Backend 세션 필수 여부 |
| `capabilities.ai_controllable` | bool | AI가 제어 가능 여부 |
| `config_schema` | object | JSON Schema for config |
| `stream_events` | array | SSE 이벤트 타입 목록 |
| `actions` | object | 지원하는 액션과 파라미터 |

---

## 5. Backend Implementation

### 5.1 BaseViewportSession

모든 슬롯 세션의 기본 클래스입니다.

```python
# base.py
from abc import ABC, abstractmethod
from typing import AsyncIterator, Dict, Any

class ViewportSessionStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"
    ERROR = "error"

class BaseViewportSession(ABC):
    """모든 Viewport 슬롯 세션의 추상 기본 클래스"""

    @property
    @abstractmethod
    def slot_type(self) -> str:
        """슬롯 타입 식별자 (예: 'file', 'terminal')"""
        pass

    def __init__(self, session_id: str, config: Dict, user_id: str):
        self.session_id = session_id
        self.config = config
        self.user_id = user_id
        self.status = ViewportSessionStatus.PENDING
        self.state = {}
        self._running = False

    @abstractmethod
    async def start(self) -> None:
        """세션 시작 - 리소스 초기화"""
        pass

    @abstractmethod
    async def stop(self) -> None:
        """세션 종료 - 리소스 정리"""
        pass

    @abstractmethod
    async def stream_updates(self) -> AsyncIterator[Dict[str, Any]]:
        """SSE 이벤트 스트림 생성"""
        pass

    @abstractmethod
    async def handle_action(self, action: str, params: Dict) -> Dict[str, Any]:
        """액션 실행 및 결과 반환"""
        pass

    def update_state(self, **kwargs) -> None:
        """상태 업데이트 (프론트엔드에 전파됨)"""
        self.state.update(kwargs)

    def get_state_snapshot(self) -> Dict[str, Any]:
        """현재 상태 스냅샷 반환"""
        return {
            "session_id": self.session_id,
            "slot_type": self.slot_type,
            "status": self.status.value,
            "state": self.state,
        }
```

### 5.2 Session 구현 예시 (FileViewportSession)

```python
# slots/file/session.py
class FileViewportSession(BaseViewportSession):
    slot_type = "file"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._file_path = None
        self._content = ""
        self._language = "plaintext"
        self._readonly = self.config.get("readonly", False)

    async def start(self) -> None:
        initial_file = self.config.get("file_path")
        if initial_file:
            await self._open_file(initial_file)

        self._running = True
        self.status = ViewportSessionStatus.RUNNING

    async def stop(self) -> None:
        self._running = False
        self.status = ViewportSessionStatus.STOPPED

    async def stream_updates(self) -> AsyncIterator[Dict]:
        # 초기 상태 전송
        yield {
            "type": "file_state",
            "file_path": self._file_path,
            "content": self._content,
            "language": self._language,
            "readonly": self._readonly,
        }

        # Keepalive
        while self._running:
            await asyncio.sleep(30)
            yield {"type": "keepalive"}

    async def handle_action(self, action: str, params: Dict) -> Dict:
        if action == "open_file":
            return await self._action_open_file(params)
        elif action == "save_file":
            return await self._action_save_file(params)
        # ...
```

---

## 6. Frontend Implementation

### 6.1 viewportStore (Zustand)

```javascript
// stores/viewportStore.js
export const VIEW_REGISTRY = {
  graph: { type: 'graph', icon: 'GitBranch', requiresBackend: false },
  file: { type: 'file', icon: 'FileCode', requiresBackend: false },
  terminal: { type: 'terminal', icon: 'Terminal', requiresBackend: true },
  browser: { type: 'browser', icon: 'Globe', requiresBackend: true },
  preview: { type: 'preview', icon: 'Image', requiresBackend: true },
  artifact: { type: 'artifact', icon: 'Sparkles', requiresBackend: true },
}

const useViewportStore = create((set, get) => ({
  viewportInstances: [],
  activeViewportId: null,

  createViewportInstance: (type, initialState = {}, title = null) => {
    const id = `${type}_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`
    const newInstance = {
      id,
      type,
      title: title || VIEW_REGISTRY[type]?.title || type,
      pinned: false,
      state: initialState,
      sessionId: null,  // Backend session ID (if applicable)
    }

    set(state => ({
      viewportInstances: [...state.viewportInstances, newInstance],
      activeViewportId: id,
    }))

    return id
  },

  updateViewportState: (instanceId, newState) => {
    set(state => ({
      viewportInstances: state.viewportInstances.map(inst =>
        inst.id === instanceId
          ? { ...inst, state: { ...inst.state, ...newState } }
          : inst
      )
    }))
  },

  // ... closeViewport, activateViewport, etc.
}))
```

### 6.2 Keep-Alive 렌더링 패턴

```jsx
// UniversalViewport.jsx
export default function UniversalViewport() {
  const { viewportInstances, activeViewportId } = useViewportStore()

  return (
    <div className="viewport-container">
      {viewportInstances.map(instance => (
        <ViewportInstance
          key={instance.id}
          instance={instance}
          isActive={instance.id === activeViewportId}
        />
      ))}
    </div>
  )
}

function ViewportInstance({ instance, isActive }) {
  const SlotComponent = SLOT_COMPONENTS[instance.type]

  // Keep-Alive: 모든 인스턴스 렌더링, CSS로 숨김
  const style = instance.type === 'graph'
    ? { visibility: isActive ? 'visible' : 'hidden' }  // 그래프: 크기 유지
    : { display: isActive ? 'flex' : 'none' }          // 기타: 성능 최적화

  return (
    <div style={style}>
      <Suspense fallback={<Loading />}>
        <SlotComponent
          sessionId={instance.sessionId}
          state={instance.state}
          viewportId={instance.id}
        />
      </Suspense>
    </div>
  )
}
```

---

## 7. Data Flow Patterns

### 7.1 File Explorer → Viewport

```
User clicks file in sidebar
    ↓
handleFileClick({ name, path })
    ↓
createViewportInstance('file', { filePath: path }, name)
    ↓
Zustand store updates
    ↓
FileRenderer mounts → fetches content → displays
```

### 7.2 AI Tool → Chat → Viewport (Diff Flow)

```
LLM executes edit_file tool
    ↓
Tool returns: { path, diff, message }
    ↓
Chat renders DiffStyle block with diff preview
    ↓
User clicks "Open in viewport"
    ↓
createViewportInstance('file', { filePath, diff, toolName }, fileName)
    ↓
FileRenderer loads file content
    ↓
parseDiffForDecorations(diff) extracts line numbers
    ↓
Monaco applies green/red decorations
    ↓
Editor scrolls to first change
```

### 7.3 AI Artifact Streaming

```
LLM streams artifact content (HTML/JS)
    ↓
OutputSegment(type="artifact", stream=true)
    ↓
Chat or automatic: createViewportInstance('artifact', { ... })
    ↓
ArtifactRenderer mounts
    ↓
Backend session receives chunks
    ↓
SSE streams updates to frontend
    ↓
iframe srcdoc updates progressively
    ↓
Final render complete
```

---

## 8. Creating a New Slot

### Step 1: Backend - Create Slot Directory

```bash
mkdir kait_os_main/core/viewport/slots/my_slot
```

### Step 2: Backend - Write manifest.json

```json
{
  "slot_type": "my_slot",
  "title": "My Slot",
  "icon": "Box",
  "description": "Custom slot description",
  "entry_point": "session.py",
  "class_name": "MySlotSession",
  "version": "1.0.0",
  "capabilities": {
    "singleton": false,
    "closable": true,
    "ai_controllable": true,
    "requires_backend": true
  },
  "config_schema": {},
  "stream_events": ["my_slot_state"],
  "actions": {}
}
```

### Step 3: Backend - Implement Session

```python
# slots/my_slot/session.py
from ...base import BaseViewportSession

class MySlotSession(BaseViewportSession):
    slot_type = "my_slot"

    async def start(self):
        self._running = True
        self.status = ViewportSessionStatus.RUNNING

    async def stop(self):
        self._running = False
        self.status = ViewportSessionStatus.STOPPED

    async def stream_updates(self):
        yield {"type": "my_slot_state", "data": "initial"}
        while self._running:
            await asyncio.sleep(30)
            yield {"type": "keepalive"}

    async def handle_action(self, action, params):
        return {"success": True}
```

### Step 4: Frontend - Create Renderer

```jsx
// slots/MySlotRenderer.jsx
export default function MySlotRenderer({ sessionId, state, viewportId }) {
  return (
    <div className="h-full flex items-center justify-center">
      <p>My Slot Content</p>
    </div>
  )
}
```

### Step 5: Frontend - Register in UniversalViewport

```javascript
// UniversalViewport.jsx
const SLOT_COMPONENTS = {
  file: lazy(() => import('./slots/FileRenderer')),
  terminal: lazy(() => import('./slots/TerminalRenderer')),
  // ...
  my_slot: lazy(() => import('./slots/MySlotRenderer')),  // 추가
}
```

### Step 6: Frontend - Add to VIEW_REGISTRY

```javascript
// viewportStore.js
export const VIEW_REGISTRY = {
  // ...
  my_slot: { type: 'my_slot', icon: 'Box', requiresBackend: true },
}
```

---

## 9. Security Considerations

### 9.1 Artifact Slot (Sandboxed iframe)

```jsx
<iframe
  sandbox="allow-scripts"  // 스크립트만 허용
  // 금지: allow-same-origin, allow-forms, allow-popups
  srcdoc={sanitizedHtml}
/>
```

### 9.2 File Access

- 파일 경로는 **절대 경로**로 정규화
- 심볼릭 링크 추적 시 주의
- 파일 크기 제한 (기본 10MB)

### 9.3 Terminal Session

- PTY 세션은 **사용자별 격리**
- 환경 변수 필터링
- 출력 크기 제한

---

## 10. Performance Tips

1. **Lazy Loading**: 모든 슬롯 컴포넌트는 `React.lazy()` 사용
2. **Keep-Alive**: 탭 전환 시 상태 유지 (`display: none` vs unmount)
3. **Memoization**: 슬롯 렌더러에 `React.memo()` 적용
4. **SSE Debounce**: 빈번한 업데이트는 배치 처리
5. **Virtual Scrolling**: 대용량 파일은 가상 스크롤 고려

---

## 11. Related Files

| 역할 | 파일 경로 |
|------|----------|
| Backend Base | `kait_os_main/core/viewport/base.py` |
| Backend Manager | `kait_os_main/core/viewport/manager.py` |
| Backend Registry | `kait_os_main/core/viewport/registry.py` |
| Backend Router | `kait_os_main/routers/execution/viewport.py` |
| Frontend Store | `kait_studio/src/stores/viewportStore.js` |
| Frontend Hook | `kait_studio/src/hooks/useViewport.js` |
| Frontend Container | `kait_studio/src/components/viewport/UniversalViewport.jsx` |
| Chat Integration | `kait_studio/src/components/chat/blocks/tool_call/DiffStyle.jsx` |
