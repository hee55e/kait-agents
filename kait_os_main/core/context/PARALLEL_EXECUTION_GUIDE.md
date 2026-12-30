# Context Filter Parallel Execution Guide

## 🎯 **개요**

컨텍스트 필터 시스템에 **DAG 기반 병렬 실행**이 추가되었습니다.

### **핵심 원칙**
1. ✅ **명확한 순서 보장**: 의존성이 있는 필터는 순차 실행
2. ✅ **병렬 실행 최대화**: 의존성이 없는 필터는 동시 실행
3. ✅ **설정 기반**: manifest의 `dependencies` 필드로 선언

---

## 📋 **Manifest에 Dependencies 추가**

### **예시: chat_history → user_prompt 의존성**

```json
// core/context/filters/user_prompt_parts/base/user_prompt_filter/manifest.json
{
  "name": "User Prompt Filter",
  "filter_type": "user_prompt",
  "output_type": "user_prompt_parts",
  "entry_point": "user_prompt_filter.py",
  "class_name": "UserPromptFilter",
  "dependencies": ["chat_history"]  // ← 히스토리 먼저 실행 후 user_prompt 실행
}
```

### **독립적인 필터 (의존성 없음)**

```json
// core/context/filters/system_prompt_parts/base/corpus_filter/manifest.json
{
  "name": "Corpus Filter",
  "filter_type": "corpus",
  "output_type": "system_prompt_parts",
  "entry_point": "corpus_filter.py",
  "class_name": "CorpusFilter",
  "dependencies": []  // ← 의존성 없음 → 병렬 실행 가능
}
```

---

## 🚀 **실행 모드 비교**

### **순차 실행 (기존)**

```
corpus (500ms)      → time (1ms)       → vision_stream (300ms) → user_prompt (50ms)
┌──────────────────┐  ┌──────────────┐  ┌───────────────────┐    ┌──────────────┐
│ DB 쿼리          │→ │ datetime.now│→ │ API 호출           │→  │ 입력 포맷팅  │
└──────────────────┘  └──────────────┘  └───────────────────┘    └──────────────┘

총 소요 시간: 851ms
```

### **병렬 실행 (신규)**

```
Level 0 (병렬 실행):
┌─────────────────┬──────────────┬───────────────────┐
│ corpus (500ms)  │ time (1ms)   │ vision_stream(300)│
│ DB 쿼리         │ datetime.now │ API 호출          │
└─────────────────┴──────────────┴───────────────────┘

Level 1 (순차 실행):
                    ↓
            user_prompt (50ms)
            입력 포맷팅

총 소요 시간: 550ms (35% 개선!)
```

---

## 🔧 **사용 방법**

### **1. Pipeline State에서 병렬 실행 활성화**

```python
pipeline_state = {
    "enable_parallel_filters": True,  # 기본값: True
    # ... 기타 파라미터
}

context = await context_builder.build_context(
    db_session,
    processor,
    pipeline_state,
    session_id,
    ai_instance_id,
    user_id
)
```

### **2. 순차 실행으로 되돌리기**

```python
pipeline_state = {
    "enable_parallel_filters": False,  # 순차 실행
}
```

---

## 📊 **실행 레벨 예시**

### **예시 1: 단순 독립 필터**

```
perception_pipeline: [corpus, time, vision_stream, user_prompt]

dependencies:
- corpus: []
- time: []
- vision_stream: []
- user_prompt: []

결과:
Level 0: [corpus, time, vision_stream, user_prompt] → 모두 병렬 실행!
```

### **예시 2: 의존성이 있는 경우**

```
perception_pipeline: [system_prompt, chat_history, user_prompt, time]

dependencies:
- system_prompt: []
- chat_history: []
- user_prompt: [chat_history]  ← 히스토리 의존성
- time: []

결과:
Level 0: [system_prompt, chat_history, time] → 병렬 실행
Level 1: [user_prompt] → chat_history 완료 후 실행
```

### **예시 3: 체인 의존성**

```
perception_pipeline: [A, B, C, D]

dependencies:
- A: []
- B: [A]
- C: [B]
- D: []

결과:
Level 0: [A, D] → 병렬 실행
Level 1: [B] → A 완료 후 실행
Level 2: [C] → B 완료 후 실행
```

---

## ⚠️ **주의사항**

### **1. 순환 의존성 방지**

```json
// ❌ 잘못된 예시 (순환 의존성)
{
  "filter_type": "filter_a",
  "dependencies": ["filter_b"]
}
{
  "filter_type": "filter_b",
  "dependencies": ["filter_a"]
}
```

**결과**: 순환 의존성 감지 → 원래 순서대로 순차 실행

### **2. 존재하지 않는 의존성**

```json
{
  "filter_type": "user_prompt",
  "dependencies": ["non_existent_filter"]
}
```

**결과**: 존재하지 않는 의존성 무시 → 병렬 실행

### **3. 캐싱 동작**

병렬 실행 시에도 캐싱은 동일하게 작동:
- `run_cache`는 요청 전체에서 공유
- 병렬 실행되는 필터들은 서로 다른 캐시 키 사용

---

## 📈 **성능 측정**

### **로그 확인**

```
🚀 Executing 4 filters in PARALLEL mode
📊 Level 0: Executing 3 filters in parallel: ['corpus', 'time', 'vision_stream']
⚡ [PERFORMANCE] Filter 'corpus': 0.502s
⚡ [PERFORMANCE] Filter 'time': 0.001s
⚡ [PERFORMANCE] Filter 'vision_stream': 0.310s
📊 Level 1: Executing 1 filters in parallel: ['user_prompt']
✅ Parallel execution complete: 4 context parts
✅ [PERFORMANCE] Context build FAST: 4 parts in 0.551s. Filters executed: 4
```

### **성능 개선 예측**

| 필터 구성 | 순차 실행 | 병렬 실행 | 개선율 |
|---------|----------|----------|--------|
| 독립 필터 3개 (각 300ms) | 900ms | 300ms | **66%** |
| 체인 의존성 3개 (각 300ms) | 900ms | 900ms | 0% |
| 혼합 (독립 2개 + 의존 1개) | 900ms | 600ms | **33%** |

---

## 🧪 **테스트 가이드**

### **단위 테스트 작성**

```python
import pytest
from core.context.parallel_executor import FilterDependencyGraph

def test_dependency_graph():
    manifests = {
        "filter_a": {"dependencies": []},
        "filter_b": {"dependencies": ["filter_a"]},
        "filter_c": {"dependencies": ["filter_a"]},
        "filter_d": {"dependencies": ["filter_b", "filter_c"]}
    }

    graph = FilterDependencyGraph(manifests)
    graph.build_graph(["filter_a", "filter_b", "filter_c", "filter_d"])

    levels = graph.topological_sort_with_levels(
        ["filter_a", "filter_b", "filter_c", "filter_d"]
    )

    assert levels == [
        ["filter_a"],
        ["filter_b", "filter_c"],
        ["filter_d"]
    ]
```

---

## 🔄 **마이그레이션 가이드**

### **기존 시스템에서 업그레이드**

1. ✅ **manifest.json 업데이트** (dependencies 추가)
2. ✅ **ContextBuilder 재시작** (parallel_executor 초기화)
3. ✅ **로그 확인** (병렬 실행 여부 확인)

### **롤백 전략**

```python
# 1. 순차 실행으로 되돌리기
pipeline_state["enable_parallel_filters"] = False

# 2. manifest에서 dependencies 제거 (선택사항)
```

---

## 📚 **참고 자료**

- **DAG (Directed Acyclic Graph)**: 위상 정렬 알고리즘
- **asyncio.gather()**: 병렬 코루틴 실행
- **Context Filter Architecture**: [CLAUDE.md](../../CLAUDE.md)

---

## 🎓 **FAQ**

### **Q: 모든 필터가 병렬 실행되나요?**
A: 아니요. `dependencies`가 있는 필터는 의존성 해결 후 실행됩니다.

### **Q: 순환 의존성이 있으면 어떻게 되나요?**
A: 자동 감지 → 원래 순서대로 순차 실행 + 경고 로그

### **Q: 기존 코드 수정이 필요한가요?**
A: 아니요. `enable_parallel_filters=True` (기본값)이면 자동 활성화됩니다.

### **Q: 성능 개선이 얼마나 되나요?**
A: 의존성이 없는 필터 개수에 비례. 최대 66% 개선 가능.

---

**작성일**: 2025-11-28
**작성자**: KAIT Development Team
