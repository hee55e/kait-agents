# Edge System 사용 가이드

> scope: 이 문서는 edge-local 동작 설명용이다.
> 그래프 가족 분류, DAG 여부, SSOT 소유권은 `../GRAPH_SSOT.md`를 따른다.

## 🎯 개요
Edge System은 파이프라인의 실행 흐름을 제어하는 혁신적인 시스템입니다. 각 Edge는 독립적인 파일로 관리되어 명확성과 확장성을 제공합니다.

> canonical 계약: 라우팅은 반드시 그래프 최상위 `edges[]`에 선언합니다. node-local `edge`/`next_node_id`는 런타임에서 거부됩니다.

## 📦 Edge 타입

### 1. LinearEdge (순차 실행)
가장 단순한 엣지. 무조건 다음 노드로 진행.

```json
{
  "source": "node_a",
  "target": "node_b",
  "type": "linear",
  "data": {
    "type": "linear",
    "target": "node_b"
  }
}
```

### 4. `SelectiveEdge`



LLM의 출력이나 특정 값에 따라 여러 경로 중 하나를 선택합니다. 주로 LLM이 다음에 어떤 도구나 프로세서를 사용할지 결정하게 할 때 사용됩니다.



**JSON 예시:**

```json

{

  "type": "selective",

  "data": {

    "selector": "${output.next_action}",

    "targets": {

      "search_and_return": { "node_id": "search_node", "mode": "call" },

      "finish_process": { "node_id": "final_node", "mode": "delegate" }

    },

    "fallback": "default_action_node"

  }

}

```

- **`selector`**: 어떤 값을 기준으로 경로를 선택할지 지정합니다.

- **`targets`**: 선택 가능한 옵션과 해당 타겟 노드를 매핑합니다. 각 타겟은 `node_id`와 `mode`를 포함하는 객체로 정의할 수 있습니다.

  - **`mode: "delegate"` (기본값):** 실행 흐름을 다음 노드로 완전히 위임합니다. 돌아오지 않는 편도 티켓과 같습니다.

  - **`mode: "call"`:** 지정된 노드를 서브루틴처럼 호출하고, 해당 브랜치의 실행이 끝나면 원래 노드로 복귀합니다. 이를 통해 공통 로직을 재사용할 수 있습니다.

- **`fallback`**: `selector`의 값이 `targets`에 없을 때 이동할 노드입니다.

### 3. ConditionalEdge (조건부 라우팅)
IF-THEN을 완전히 대체하는 강력한 조건 평가 시스템.

```json
{
  "edge": {
    "type": "conditional",
    "conditions": [
      {
        "condition": {
          "field": "output.score",
          "operator": ">",
          "value": 0.8
        },
        "target": "success_node"
      },
      {
        "condition": {
          "field": "output.status",
          "operator": "==",
          "value": "error"
        },
        "target": "error_handler"
      }
    ],
    "default": "fallback_node",
    "evaluation_mode": "first_match"  // first_match, all_matches, priority
  }
}
```

**지원 연산자:**
- 비교: `==`, `!=`, `>`, `>=`, `<`, `<=`
- 포함: `contains`, `not_contains`, `in`, `not_in`
- 패턴: `matches` (정규식)
- 상태: `is_empty`, `is_not_empty`

### 4. ParallelEdge (병렬 실행)
여러 노드를 동시에 실행하고 결과를 집계합니다.

```json
{
  "edge": {
    "type": "parallel",
    "targets": ["node1", "node2", "node3"],
    "aggregation_mode": "wait_all",  // wait_all, first_completed, race, majority, merge
    "merge_node": "merge_results_node",
    "timeout": 30,
    "continue_on_error": true,
    "max_concurrent": 5
  }
}
```

**집계 모드:**
- `wait_all`: 모든 노드 완료 대기
- `first_completed`: 첫 번째 완료만
- `race`: 가장 빠른 응답 선택
- `majority`: 과반수 일치 결과
- `merge`: 결과 병합

### 5. CyclicEdge (순환/재시도)
자기 자신이나 이전 노드로 돌아가는 순환 실행.

```json
{
  "edge": {
    "type": "cyclic",
    "target": "self",  // 또는 다른 노드 ID
    "exit": "exit_node",
    "strategy": "adaptive",  // fixed_count, conditional, time_based, exponential_backoff, adaptive, manual
    "max_iterations": 5,
    "timeout": 60
  }
}
```

**순환 전략:**
- `fixed_count`: 고정 횟수 반복
- `conditional`: 조건 충족까지
- `time_based`: 시간 기반
- `exponential_backoff`: 지수 백오프
- `adaptive`: 개선 여부 기반
- `manual`: 프로세서가 직접 제어

## EdgeManager

`EdgeManager`는 한 노드에 연결된 여러 엣지들의 평가와 실행을 총괄합니다.

- **우선순위 기반 평가**: `ConditionalEdge`가 `LinearEdge`보다 먼저 평가되는 등, 정해진 우선순위에 따라 엣지를 평가합니다.
- **호환성 검증**: 동시에 사용할 수 없는 엣지 조합(예: `Conditional`과 `Selective`)을 감지하고 오류를 방지합니다.

이 시스템 덕분에 개발자는 복잡한 라우팅 규칙을 선언적으로 조합하여 강력하고 유연한 AI 파이프라인을 설계할 수 있습니다.

## 다중 엣지 평가: 우선순위와 호환성

하나의 노드에서 여러 엣지를 동시에 사용할 수 있습니다. `EdgeManager`는 다음 우선순위에 따라 엣지를 순차적으로 평가하며, 조건을 만족하는 첫 번째 엣지의 경로를 선택합니다.

1.  **`ConditionalEdge`** (조건부)
2.  **`SelectiveEdge`** (선택적)
3.  **`ParallelEdge`** (병렬)
4.  **`CyclicEdge`** (순환)
5.  **`LinearEdge`** (선형 - 최종 fallback)

또한, 모든 엣지 조합이 허용되는 것은 아닙니다. 예를 들어, 경로를 결정하는 `Conditional`과 `Selective`는 함께 사용할 수 없습니다. 자세한 규칙은 `core/config.py`의 `EDGE_EXCLUSIVE_PAIRS` 설정을 참조하십시오.

## 🔒 Deprecated 정책 (Fail-Closed)

- `next_node_id`, node-local `edge` 필드는 **지원하지 않습니다**.
- 런타임은 deprecated 필드를 자동 변환하지 않고 즉시 거부합니다.
- canonical graph는 `edges[]`만 사용해야 합니다.

```json
{
  "nodes": {
    "node1": {"type": "processor"},
    "node2": {"type": "processor"}
  },
  "edges": [
    {"source": "node1", "target": "node2", "type": "linear"}
  ],
  "entry_node_id": "node1"
}
```

## 🚀 고급 사용 예시

> 아래 예시는 edge 규칙 설명용 개념 예시입니다. 실제 저장/실행 포맷은 반드시 그래프 최상위 `edges[]`로 직렬화해야 합니다.

### 자율 에이전트 파이프라인
```json
{
  "nodes": {
    "main_agent": {
      "type": "processor",
      "processor_id": "gpt4_processor"
    },
    "search_agent": {
      "type": "processor",
      "processor_id": "search_processor"
    },
    "code_agent": {
      "type": "processor",
      "processor_id": "code_processor"
    },
    "response_builder": {
      "type": "processor",
      "processor_id": "response_processor"
    }
  },
  "edges": [
    {
      "source": "main_agent",
      "type": "selective",
      "data": {
        "targets": {
          "need_search": "search_agent",
          "need_code": "code_agent",
          "can_answer": "response_builder"
        },
        "mode": "auto"
      }
    },
    {
      "source": "search_agent",
      "target": "main_agent",
      "type": "linear"
    }
  ],
  "entry_node_id": "main_agent"
}
```

### 자가 개선 파이프라인
```json
{
  "nodes": {
    "generator": {
      "type": "processor",
      "processor_id": "content_generator"
    },
    "validator": {
      "type": "processor",
      "processor_id": "quality_validator"
    },
    "finalizer": {
      "type": "processor",
      "processor_id": "finalizer_processor"
    }
  },
  "edges": [
    {
      "source": "generator",
      "target": "validator",
      "type": "linear"
    },
    {
      "source": "validator",
      "target": "generator",
      "type": "cyclic",
      "data": {
        "exit_node": "finalizer",
        "strategy": "adaptive",
        "max_iterations": 3
      }
    }
  ],
  "entry_node_id": "generator"
}
```

### 병렬 다중 모델 앙상블
```json
{
  "nodes": {
    "router": {
      "type": "processor",
      "processor_id": "request_router"
    },
    "gpt4": {"type": "processor", "processor_id": "gpt4_processor"},
    "claude": {"type": "processor", "processor_id": "claude_processor"},
    "gemini": {"type": "processor", "processor_id": "gemini_processor"},
    "response_selector": {
      "type": "processor",
      "processor_id": "response_selector_processor"
    }
  },
  "edges": [
    {
      "source": "router",
      "type": "parallel",
      "data": {
        "targets": ["gpt4", "claude", "gemini"],
        "aggregation_mode": "majority",
        "merge_node": "response_selector"
      }
    }
  ],
  "entry_node_id": "router"
}
```

## 📝 커스텀 Edge 만들기

1) `core/orchestration/graph/edges/types/custom/` 폴더를 만들고 구현 파일과 manifest를 추가합니다.

```json
{
  "type": "custom",
  "display_name": "Custom Flow",
  "description": "Custom edge implementation",
  "class_name": "CustomEdge",
  "entry_point": "custom_edge.py",
  "priority": 50
}
```

## ⚙️ 설정 및 디버깅

### 로깅 레벨
```python
import logging
logging.getLogger("core.orchestration.graph.edges").setLevel(logging.DEBUG)
```

### 성능 모니터링
각 Edge는 실행 시간과 결정을 로깅합니다:
```
[SelectiveEdge] Route selected by processor: search -> search_node
[ConditionalEdge] Condition 'score_check' matched -> success_node
[ParallelEdge] Starting parallel execution of 3 nodes
[CyclicEdge] Iteration 2/5
```

## 🎯 베스트 프랙티스

1. **단순한 경우 LinearEdge 사용** - 복잡성 불필요
2. **SelectiveEdge는 스마트 프로세서와 함께** - AI 능력 필요
3. **ParallelEdge는 독립적인 작업에만** - 의존성 없을 때
4. **CyclicEdge는 max_iterations 필수** - 무한 루프 방지
5. **ConditionalEdge로 IF-THEN 대체** - 더 강력하고 유연함

## 🔮 향후 계획

- **BranchEdge**: 하나의 입력을 여러 경로로 분기
- **MergeEdge**: 여러 경로를 하나로 병합
- **WeightedEdge**: 가중치 기반 확률적 라우팅
- **DynamicEdge**: 실행 중 동적으로 경로 생성
- **RemoteEdge**: 원격 서버의 노드로 라우팅
