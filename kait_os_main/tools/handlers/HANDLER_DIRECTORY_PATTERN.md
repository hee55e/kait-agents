# Handler Directory Pattern Guide

> **목적**: 1,480줄 filesystem_handler.py를 일관된 디렉토리 패턴으로 분리하는 아키텍처 설계

## 1. 현재 핸들러 아키텍처 분석

### 1.1 기존 패턴 분류

| 패턴 | 규모 기준 | 예시 | 특징 |
|------|----------|------|------|
| **Flat File** | <500줄 | `http_handler.py`, `cli_handler.py` | 단일 책임, 독립적 |
| **Simple Directory** | 500-1000줄 | `computer_use/`, `mcp/` | 관련 핸들러 그룹화 |
| **Nested Directory** | 1000줄+ | `ai_builder/` | 도메인별 하위 모듈 |

### 1.2 각 패턴 상세 분석

#### Pattern A: Flat File (단일 파일)
```
handlers/
├── http_handler.py       # 200줄
├── websocket_handler.py  # 150줄
├── cli_handler.py        # 100줄
└── native_handler.py     # 300줄
```
**적합한 경우**: 단일 책임, 확장 가능성 낮음

#### Pattern B: Simple Directory (단순 디렉토리)
```
handlers/mcp/
├── __init__.py           # 공개 API 노출
├── mcp_handler.py        # stdio 기반 MCP
├── user_mcp_handler.py   # 사용자별 프로세스 관리
└── mcp_sse_handler.py    # SSE 기반 MCP
```
**적합한 경우**: 동일 도메인의 여러 구현체

#### Pattern C: Nested Directory (중첩 디렉토리)
```
handlers/ai_builder/
├── __init__.py
├── toolsmith/            # 도구 관리 도메인
│   ├── __init__.py
│   ├── discovery.py      # 탐색
│   ├── creation.py       # 생성
│   └── binding.py        # 바인딩
└── graph_editor/         # 그래프 편집 도메인
    ├── __init__.py
    ├── handler.py
    └── validation.py
```
**적합한 경우**: 1000줄+, 여러 기능 도메인으로 분리 가능

### 1.3 filesystem_handler.py 현황

```
총 줄 수: 1,480줄
함수 개수: 17개 public + 3개 private

기능 그룹:
├── 읽기 (8 functions) ─────────── ~600줄
│   ├── list_directory
│   ├── list_directory_with_sizes
│   ├── list_allowed_directories
│   ├── read_file
│   ├── read_multiple_files
│   ├── read_media_file
│   ├── directory_tree
│   └── get_file_info
│
├── 쓰기 (3 functions) ─────────── ~200줄
│   ├── write_file
│   ├── edit_file
│   └── create_directory
│
├── 관리 (3 functions) ─────────── ~250줄
│   ├── move_file
│   ├── copy_file
│   └── delete_file
│
├── 검색 (3 functions) ─────────── ~300줄
│   ├── search_files
│   ├── grep
│   └── glob_files
│
└── 공통 유틸 (3 functions) ───── ~130줄
    ├── _get_user_allowed_directories
    ├── _check_path_permission
    └── _guess_mime_type
```

**결론**: Pattern C (Nested Directory) 적용 - ai_builder와 유사한 규모

---

## 2. 제안 구조: `filesystem/`

### 2.1 디렉토리 이름 결정

| 후보 | 장점 | 단점 |
|------|------|------|
| `filesystem` | UTCP 카테고리와 일치, 명확함 | 다소 김 |
| `fs` | 짧음, Unix 스타일 | 약어라 모호할 수 있음 |
| `storage` | 넓은 의미 | 파일 외 저장소와 혼동 |
| `file_ops` | 작업 중심 | 비표준 |

**선택: `filesystem`**
- UTCP 카테고리명(`utcp/categories/filesystem/`)과 일관성
- 의미가 명확하고 self-documenting
- 기존 코드베이스 패턴 준수

### 2.2 최종 디렉토리 구조

```
tools/handlers/filesystem/
├── __init__.py           # 공개 API (모든 함수 re-export)
├── base.py               # 공통 유틸리티
│   ├── _get_user_allowed_directories()
│   ├── _check_path_permission()
│   ├── _guess_mime_type()
│   └── PathPermissionResult (TypedDict)
│
├── reading.py            # 파일/디렉토리 읽기 (8 functions)
│   ├── list_directory()
│   ├── list_directory_with_sizes()
│   ├── list_allowed_directories()
│   ├── read_file()
│   ├── read_multiple_files()
│   ├── read_media_file()
│   ├── directory_tree()
│   └── get_file_info()
│
├── writing.py            # 파일 쓰기/수정 (3 functions)
│   ├── write_file()
│   ├── edit_file()
│   └── create_directory()
│
├── management.py         # 파일 관리 (3 functions)
│   ├── move_file()
│   ├── copy_file()
│   └── delete_file()
│
└── search.py             # 검색/패턴매칭 (3 functions)
    ├── search_files()
    ├── grep()
    └── glob_files()
```

### 2.3 예상 파일 크기

| 파일 | 함수 수 | 예상 줄 수 | 설명 |
|------|---------|----------|------|
| `base.py` | 3 | ~150줄 | 권한 검증, 경로 처리 |
| `reading.py` | 8 | ~500줄 | 읽기 전용 작업 |
| `writing.py` | 3 | ~200줄 | 쓰기/수정 작업 |
| `management.py` | 3 | ~250줄 | 복사/이동/삭제 |
| `search.py` | 3 | ~300줄 | 검색/패턴매칭 |
| `__init__.py` | - | ~80줄 | API 노출 |
| **합계** | 17 | ~1,480줄 | 원본과 동일 |

---

## 3. 파일별 상세 설계

### 3.1 `__init__.py`

```python
"""
Filesystem Handlers - 파일시스템 작업 핸들러

UTCP native 핸들러로 동작하며, 사용자별 권한 기반 접근 제어를 지원합니다.

모듈 구조:
- base: 공통 유틸리티 (권한 검증, 경로 처리)
- reading: 파일/디렉토리 읽기
- writing: 파일 쓰기/수정
- management: 파일 복사/이동/삭제
- search: 파일 검색, grep, glob
"""

from .base import (
    _get_user_allowed_directories,
    _check_path_permission,
    _guess_mime_type,
)

from .reading import (
    list_directory,
    list_directory_with_sizes,
    list_allowed_directories,
    read_file,
    read_multiple_files,
    read_media_file,
    directory_tree,
    get_file_info,
)

from .writing import (
    write_file,
    edit_file,
    create_directory,
)

from .management import (
    move_file,
    copy_file,
    delete_file,
)

from .search import (
    search_files,
    grep,
    glob_files,
)

__all__ = [
    # Reading
    'list_directory',
    'list_directory_with_sizes',
    'list_allowed_directories',
    'read_file',
    'read_multiple_files',
    'read_media_file',
    'directory_tree',
    'get_file_info',
    # Writing
    'write_file',
    'edit_file',
    'create_directory',
    # Management
    'move_file',
    'copy_file',
    'delete_file',
    # Search
    'search_files',
    'grep',
    'glob_files',
]
```

### 3.2 `base.py`

```python
"""
Filesystem Base - 공통 유틸리티

모든 filesystem 핸들러가 공유하는:
- 사용자별 허용 디렉토리 조회
- 경로 권한 검증
- MIME 타입 추측
"""

import logging
from pathlib import Path
from typing import Dict, Any, List, TypedDict, Optional

logger = logging.getLogger(__name__)


class PathPermissionResult(TypedDict):
    allowed: bool
    error: Optional[str]
    matched_directory: Optional[str]


async def _get_user_allowed_directories(db, user_id) -> List[str]:
    """사용자별 허용된 디렉토리 목록 조회"""
    # ... 기존 구현


async def _check_path_permission(
    path: Path,
    allowed_dirs: List[str],
    operation: str = "read"
) -> PathPermissionResult:
    """경로에 대한 작업 권한 검증"""
    # ... 기존 구현


def _guess_mime_type(path: Path) -> str:
    """파일 확장자 기반 MIME 타입 추측"""
    # ... 기존 구현
```

### 3.3 `reading.py`

```python
"""
Filesystem Reading - 파일/디렉토리 읽기 작업

읽기 전용 작업으로 파일시스템을 변경하지 않습니다.
모든 함수는 사용자별 권한 검증을 수행합니다.
"""

from typing import Dict, Any
from pathlib import Path
import logging

from .base import (
    _get_user_allowed_directories,
    _check_path_permission,
    _guess_mime_type,
)

logger = logging.getLogger(__name__)


async def list_directory(params: Dict[str, Any], context: Dict[str, Any] = None) -> Dict[str, Any]:
    """디렉토리 내용 나열 (페이지네이션 지원)"""
    # ... 기존 구현


async def read_file(params: Dict[str, Any], context: Dict[str, Any] = None) -> Dict[str, Any]:
    """파일 읽기 (preview/pagination 모드 지원)"""
    # ... 기존 구현

# ... 나머지 함수들
```

### 3.4 Import 경로 변경

**Before (기존):**
```python
from tools.handlers.filesystem_handler import read_file, write_file
```

**After (새 구조):**
```python
from tools.handlers.filesystem import read_file, write_file
# 또는
from tools.handlers.filesystem.reading import read_file
from tools.handlers.filesystem.writing import write_file
```

---

## 4. UTCP 매뉴얼 업데이트

모든 `utcp/categories/filesystem/*.json` 파일의 `tool_provider` 수정:

**Before:**
```json
{
  "tool_provider": {
    "provider_type": "native",
    "module": "tools.handlers.filesystem_handler",
    "function": "read_file"
  }
}
```

**After:**
```json
{
  "tool_provider": {
    "provider_type": "native",
    "module": "tools.handlers.filesystem",
    "function": "read_file"
  }
}
```

**영향 받는 파일 (14개):**
- copy_file.json
- delete_file.json
- directory_tree.json
- edit_file.json
- glob.json
- grep.json
- list_allowed_directories.json
- list_directory.json
- list_directory_with_sizes.json
- move_file.json
- read_file.json
- read_media_file.json
- read_multiple_files.json
- write_file.json

---

## 5. 마이그레이션 계획

### Phase 1: 구조 생성 (Breaking Change 없음)
1. `tools/handlers/filesystem/` 디렉토리 생성
2. 각 모듈 파일 생성 (`base.py`, `reading.py`, etc.)
3. 기존 `filesystem_handler.py`에서 코드 복사
4. `__init__.py`에서 모든 함수 re-export

### Phase 2: UTCP 매뉴얼 업데이트
1. 14개 JSON 파일의 `module` 경로 업데이트
2. `/utcp/reload` API로 핫 리로드

### Phase 3: 기존 파일 처리
1. `filesystem_handler.py`를 새 모듈의 wrapper로 변경 (하위 호환성)
2. Deprecation 경고 추가
3. 향후 버전에서 제거

### Phase 4: 검증
1. 모든 14개 도구 테스트
2. Import 경로 테스트
3. tool_executor.py에서 동적 로딩 테스트

---

## 6. 설계 원칙

### 6.1 Single Responsibility
- 각 모듈은 하나의 기능 도메인만 담당
- `reading.py`: 읽기만, `writing.py`: 쓰기만

### 6.2 Explicit Re-export
- `__init__.py`에서 공개 API 명시
- 내부 함수는 `_` prefix로 구분

### 6.3 Consistent Naming
- UTCP 카테고리명과 디렉토리명 일치 (`filesystem`)
- 함수명은 동사 + 명사 패턴 (`read_file`, `delete_file`)

### 6.4 Backward Compatibility
- `filesystem_handler.py`를 wrapper로 유지
- Import 경로 점진적 마이그레이션

---

## 7. 다른 핸들러 참조 패턴

### ai_builder/ (가장 유사한 참조 모델)
```python
# ai_builder/__init__.py
from .toolsmith import (
    list_tool_categories,
    create_user_tool,
    bind_tool_to_processor,
)
from .graph_editor import (
    GraphEditorHandler,
    graph_add_node,
)
```

### mcp/ (단순 디렉토리 참조)
```python
# mcp/__init__.py
from .mcp_handler import MCPHandler, MCPSession, get_mcp_handler
from .user_mcp_handler import UserMCPHandler, UserMCPManager
```

---

## 8. 체크리스트

### 구조 검증
- [ ] 모든 함수가 적절한 모듈에 배치됨
- [ ] Import 순환 의존성 없음
- [ ] `__all__` 정의 완전함

### 기능 검증
- [ ] 권한 검증 로직 정상 동작
- [ ] 모든 14개 UTCP 도구 실행 성공
- [ ] tool_executor.py 동적 로딩 성공

### 하위 호환성
- [ ] 기존 import 경로 작동 (deprecation warning)
- [ ] UTCP 매뉴얼 업데이트 완료
- [ ] 테스트 코드 업데이트

---

## 9. 예상 이점

1. **가독성**: 1,480줄 → 5개 파일 (각 300줄 이내)
2. **유지보수성**: 기능별 분리로 변경 영향 범위 최소화
3. **테스트 용이성**: 모듈별 독립 테스트 가능
4. **확장성**: 새 기능 추가 시 적절한 모듈에 배치
5. **일관성**: ai_builder 패턴과 동일한 구조
