# RecursionMixin 리팩토링 계획 (전체 완료?)

> **문서 버전**: v1.0.0
> **생성일**: 2026-01-20
> **상태**: legacy/historical plan. 현행 구현은 `kait_os_main/core/execution/processor_types/mixins/recursion/` 디렉토리 아래 분할 파일이 SSOT다.
> **담당**: Explorer Architect

---

## 📋 개요

### 대상 파일
- **legacy 경로**: kait_os_main/core/execution/processor_types/mixins/recursion.py (removed; not a current file path)
- **현행 owner 디렉토리**: `kait_os_main/core/execution/processor_types/mixins/recursion/`
- **현재 크기**: 96KB (1,910줄)
- **핵심 메서드**: `run_recursion_loop()` - **1,209줄** (KAIT 최대 단일 함수)

### 문제 정의

**Superficial Problem**: "recursion.py가 너무 크다"

**Deep Insight**: 
`run_recursion_loop()` 함수가 **9가지 책임**을 동시에 담당하여 Single Responsibility Principle(SRP)을 심각하게 위반:
1. LLM 호출 (AI 응답 요청)
2. 도구 호출 파싱 (tool_calls 추출)
3. 도구 실행 (tool_handler.execute_tool_calls)
4. HITL 처리 (Human-in-the-Loop 승인 대기)
5. 메시지 히스토리 관리 (messages 리스트 업데이트)
6. 재귀 상태 추적 (RecursionState 관리)
7. 스트리밍 이벤트 생성 (yield safe_json_dumps)
8. 에러 복구 (try-except)
9. 구조화된 출력 처리 (Structured Output mode)

---

## 🎯 목표

### 성공 기준
1. **기능 무결성**: 모든 기존 Workbench 테스트 통과 유지
2. **테스트 커버리지**: recursion 전용 테스트 추가 (최소 10개 케이스)
3. **코드 품질**: `run_recursion_loop()` 300줄 이하로 분리
4. **디버깅 용이성**: 각 헬퍼가 독립적으로 테스트 가능

### 비목표 (Scope Out)
- API 변경 (외부 인터페이스 유지)
- 새 기능 추가 (순수 리팩토링)
- 다른 모듈 수정 (recursion.py 내부만)

---

## 📁 디렉토리 구조 계획

### 현재 구조
```
kait_os_main/core/execution/processor_types/mixins/
├── __init__.py
├── error_handling.py  (21KB)
└── recursion.py       (96KB) ← 문제
```

### 목표 구조
```
kait_os_main/core/execution/processor_types/mixins/
├── __init__.py
├── error_handling.py
└── recursion/                    # ✅ 패키지로 분리
    ├── __init__.py               # RecursionMixin 공개 인터페이스
    ├── mixin.py                  # RecursionMixin 클래스 (메인 진입점)
    ├── state.py                  # RecursionState, RecursionStatus
    ├── exceptions.py             # RecursionCancelledException, RecursionHITLInterrupt
    ├── hitl.py                   # HITL 처리 로직
    ├── tool_execution.py         # 도구 실행 및 결과 처리
    ├── message_history.py        # 메시지 히스토리 관리
    └── streaming.py              # 스트리밍 이벤트 생성
```

### 하위 호환성 전략
```python
# kait_os_main/core/execution/processor_types/mixins/__init__.py
# Before (현재)
from .recursion import RecursionMixin, RecursionState

# After (리팩토링 후) - 동일한 import 경로 유지
from .recursion import RecursionMixin, RecursionState
```

---

## 🧪 Phase 0: 테스트 환경 구축 (최우선)

### 목표
> "깨지면 바로 확인할 수 있는 형태 구축"

### 0-1. 전용 Validation 파일 생성

**경로**: `workbench/validation/core/validation_recursion.py`

**테스트 케이스 목록**:

| # | 테스트 이름 | 설명 | 우선순위 |
|---|------------|------|---------|
| 1 | `test_single_tool_call` | 단일 도구 호출 후 종료 | P0 |
| 2 | `test_multiple_tool_calls` | 3회 연속 도구 호출 | P0 |
| 3 | `test_max_iterations_limit` | max_iterations 도달 시 종료 | P0 |
| 4 | `test_no_tool_call_immediate_return` | 도구 호출 없이 텍스트만 반환 | P0 |
| 5 | `test_tool_error_recovery` | 도구 실행 에러 시 메시지 처리 | P1 |
| 6 | `test_hitl_approval_flow` | HITL 승인 후 계속 | P1 |
| 7 | `test_hitl_rejection_flow` | HITL 거절 시 종료 | P1 |
| 8 | `test_hitl_timeout_flow` | HITL 타임아웃 처리 | P1 |
| 9 | `test_structured_output_mode` | 구조화된 출력 모드 | P2 |
| 10 | `test_delegate_to_routing` | delegate_to 명령 파싱 | P2 |
| 11 | `test_duplicate_tool_call_detection` | 중복 도구 호출 감지 (경고만) | P2 |
| 12 | `test_client_side_tool_execution` | 클라이언트 사이드 도구 | P2 |

### 0-2. Mock 인프라

```python
# workbench/validation/mocks/mock_recursion.py

class MockLLM:
    """도구 호출 응답을 시뮬레이션하는 Mock LLM"""
    def __init__(self, responses: list[dict]):
        self.responses = responses
        self.call_count = 0
    
    async def astream(self, messages, **kwargs):
        response = self.responses[min(self.call_count, len(self.responses)-1)]
        self.call_count += 1
        # ... yield response

class MockToolHandler:
    """도구 실행 결과를 시뮬레이션"""
    def __init__(self, results: dict[str, Any]):
        self.results = results
    
    async def execute_tool_calls(self, tool_calls, **kwargs):
        # ... return tool events

class MockHITLRegistry:
    """HITL 승인 흐름 시뮬레이션"""
    def __init__(self, decisions: dict[str, bool]):
        self.decisions = decisions
```

### 0-3. 테스트 실행 통합

**manifest.json 업데이트** (`workbench/validation/manifest.json`):
```json
{
  "modules": {
    "recursion": {
      "path": "core/validation_recursion.py",
      "description": "RecursionMixin 도구 재귀 루프 테스트",
      "priority": 1
    }
  }
}
```

---

## 📐 Phase 1: 상태/타입 분리

### 1-1. state.py 분리

**추출 대상** (Lines 96-341):
- `RecursionStatus` (Enum)
- `RecursionState` (Dataclass)

**검증**: 
```bash
python workbench/run_all_tests.py
# Expected: 120/120 PASSED
```

### 1-2. exceptions.py 분리

**추출 대상** (Lines 344-404):
- `RecursionCancelledException`
- `RecursionHITLInterrupt`
- `HITLResumeInfo`

---

## 📐 Phase 2: 헬퍼 함수 분리

### 2-1. hitl.py 분리

**추출 대상**:
- HITL 재개 처리 (Lines 552-618)
- HITL 이벤트 대기 (Lines 966-1089)

**새 함수**:
```python
async def handle_hitl_resume(
    hitl_resume_info: HITLResumeInfo,
    streaming_enabled: bool,
    ...
) -> tuple[dict | None, str | None]:
    """HITL 재개 정보 처리 및 대기 도구 준비"""

async def wait_for_hitl_decision(
    interrupt_info: dict,
    timeout: float,
    streaming_enabled: bool,
    ...
) -> HITLDecision | None:
    """HITL 승인/거절 대기"""
```

### 2-2. tool_execution.py 분리

**추출 대상**:
- 도구 결과 처리 (Lines 1091-1450)
- 클라이언트 도구 처리 (Lines 1180-1293)

**새 함수**:
```python
async def process_tool_results(
    tool_events: list[dict],
    messages: list[Message],
    segment_recorder,
    ...
) -> list[dict]:
    """도구 실행 결과를 메시지 히스토리에 추가"""

async def handle_client_side_tool(
    event_data: dict,
    timeout_seconds: float,
    ...
) -> str:
    """클라이언트 사이드 도구 실행 및 결과 대기"""
```

### 2-3. streaming.py 분리

**추출 대상**:
- preview 정보 구성 (Lines 863-946)
- 스트리밍 이벤트 생성 패턴

**새 함수**:
```python
def build_tool_preview_info(
    tool_args: dict,
    preview_hints: dict,
    output_type: str,
) -> dict | None:
    """미디어 도구 preview 정보 구성"""

def emit_tool_call_event(
    tool_call: dict,
    recursion_id: str,
    step: int,
    ...
) -> str:
    """tool_call SSE 이벤트 생성"""
```

---

## 📐 Phase 3: 메인 루프 단순화

### 목표
`run_recursion_loop()` 300줄 이하로 축소

### 최종 구조
```python
async def run_recursion_loop(self, ...):
    """도구 호출-응답 재귀 루프 실행"""
    
    # 1. 초기화
    state = RecursionState(...)
    
    # 2. HITL 재개 처리
    if hitl_resume_info:
        pending_tool = await handle_hitl_resume(hitl_resume_info, ...)
    
    # 3. 메인 루프
    for iteration in range(effective_max_iterations):
        # 3a. LLM 호출 또는 HITL 도구 실행
        ai_message, tool_calls = await self._get_ai_or_pending_response(...)
        
        # 3b. 도구 호출 없으면 종료
        if not tool_calls:
            break
        
        # 3c. 도구 실행
        tool_events = await self.tool_handler.execute_tool_calls(...)
        
        # 3d. HITL 처리
        if has_hitl_events(tool_events):
            decision = await wait_for_hitl_decision(...)
            if not decision or not decision.approved:
                break
        
        # 3e. 결과 처리
        await process_tool_results(tool_events, messages, ...)
    
    # 4. 완료
    return (final_output, tool_logs, state.to_dict())
```

---

## ✅ 체크리스트

### Phase 0 (테스트 환경) ✅ 완료
- [x] `validation_recursion.py` 생성
- [x] Mock 클래스 구현 (MockLLM, MockToolHandler)
- [x] 최소 6개 테스트 케이스 작성
- [x] Workbench manifest.json 업데이트
- [x] 전체 테스트 통과 확인

### Phase 1 (상태/타입 분리) ✅ 완료 (2026-01-20)
- [x] `recursion/` 패키지 디렉토리 생성
- [x] `state.py` 분리 (RecursionStatus, RecursionState - 265줄)
- [x] `exceptions.py` 분리 (예외 클래스 - 80줄)
- [x] `__init__.py` 하위 호환성 유지
- [x] 이전 recursion 모듈에서 중복 코드 완전 제거 (-304줄)
- [x] Workbench 테스트 통과 (122개 중 120 통과, 98.4%)

### Phase 2 (헬퍼 분리) - 완료 (2026-01-20)
- [x] `hitl.py` 분리 (120줄)
  - [x] `prepare_hitl_resume()` 헬퍼 분리
  - [x] 이전 recursion 모듈에서 40줄 단순화
- [x] `tool_execution.py` 분리 (~450줄)
  - [x] `process_tool_execution_events()` 헬퍼 생성
  - [x] `add_tool_result_to_messages` 등 함수 이동
  - [x] 이전 recursion 모듈에서 루프 로직 제거 및 헬퍼 적용
- [x] `streaming.py` 분리 (148줄)
  - [x] `build_tool_preview_info()` 순수 함수 분리
  - [x] `build_pre_execution_tool_event()` 분리
  - [x] 이전 recursion 모듈에서 59줄 제거
- [x] Workbench 검증 통과 (122개 중 120 통과)

### Phase 3 (Structured Output 분리) - 완료 (2026-01-20)
- [x] `structured_output.py` 분리 (~300줄)
  - [x] `validate_and_setup_structured_output` 헬퍼 생성
  - [x] `run_structured_output_mode` 이동
  - [x] `parse_structured_response` 이동
- [x] 이전 recursion 모듈에서 관련 로직 제거 및 헬퍼 적용
- [x] Workbench 검증 통과 (회귀 없음)

### Phase 4 (Final Cleanup & Rename) - 완료 (2026-01-20)
- [x] 이전 recursion 모듈 → `recursion/loop.py` 이동 및 리네임
- [x] `recursion/__init__.py` Import 경로 수정
- [x] Docstring 업데이트 ("Orchestrator")

---

## 🚨 위험 요소 및 완화 전략

| 위험 | 영향 | 완화 전략 |
|------|------|----------|
| Import 순환 참조 | 모듈 로드 실패 | TYPE_CHECKING 블록 활용 |
| 상태 공유 버그 | 도구 결과 누락 | 각 헬퍼에 명시적 파라미터 전달 |
| HITL 흐름 중단 | 사용자 입력 유실 | HITL 전용 테스트 강화 |
| Provider 호환성 | Anthropic/OpenAI 차이 | 기존 Provider 테스트 유지 |

---

## 📊 성공 지표

| 지표 | 현재 | 목표 |
|------|------|------|
| `run_recursion_loop()` 줄 수 | 1,209 | ≤ 300 |
| 테스트 케이스 수 (recursion 전용) | 0 | ≥ 10 |
| Workbench 통과율 | 98.4% | 98.4%+ |
| 파일당 최대 줄 수 | 1,910 | ≤ 500 |

---

## 🔗 관련 문서

- [GEMINI.md](../../GEMINI.md) - KAIT 아키텍처 개요
- [directory_structure.md](../../directory_structure.md) - 프로젝트 구조
- [KAIT 아키텍처 고도화.md](../../지시사항%20모음/KAIT%20아키텍처%20고도화.md) - Evolution Protocol

---

## 📝 변경 이력

| 날짜 | 버전 | 변경 내용 |
|------|------|----------|
| 2026-01-20 | v1.0.0 | 초안 작성 |

## 📐 Phase 5: Sanitization Separation (2026-02-03)
- [x] sanitization.py 분리 (~70줄)
  - [x] Helper sanitize_message_history created.
  - [x] loop.py simplified.
  - [x] Verified with alidation_recursion.py (11/11 passed).
