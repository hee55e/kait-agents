# Graph SSOT

> Document is interface, code is truth.
> 이 문서는 "그래프 가족 분류"와 "소유권 경계"를 고정한다.
> 구현이 바뀌면 이 문서를 코드에 맞춰 갱신한다.

## 1. 결정 요약

- KAIT에는 "하나의 그래프"만 있는 것이 아니라, 성격이 다른 여러 그래프 가족이 있다.
- 그중 **public execution contract**는 `AIInstance.cognitive_pipeline` 하나뿐이다.
- `Recursion`은 두 번째 public pipeline이 아니라, LLM 실행 내부의 상태 그래프다.
- `Binder`는 실행 그래프의 selective routing을 툴로 투영한 projection이며 독립 그래프가 아니다.
- `Corpus`는 실행 그래프와 분리된 ontology/memory graph다.
- **Processors as Assets**: 프로세서는 영구적이고 재사용 가능한 지능 자산(Asset)이며, AI Instance는 이 프로세서들을 파이프라인으로 조립하는 오케스트레이션 쉘(Shell)이다.
- **Node Dualism**: 노드는 영구 자산인 `Processor` 기반 노드와, 파이프라인 내에만 존재하는 `Graph-only(Inline)` 노드로 이분화된다.

## 2. 우리 그래프는 DAG인가?

결론: **아니다.**

- 일부 개별 파이프라인 인스턴스는 DAG일 수 있다.
- 하지만 KAIT 실행 그래프 계약 자체는 DAG-only가 아니다.
- canonical edge schema는 `linear`, `conditional`, `selective`, `parallel`, `cyclic`, `await`, `error`, `interrupt`, `routing`을 허용한다.
- structural validator는 "모든 cycle"을 금지하지 않고, **의도되지 않은 cycle만 금지**한다. 명시적 `cyclic` edge는 허용된다.
- runtime도 cyclic edge에 대해 재방문을 허용하도록 `executed_nodes`와 캐시를 리셋한다.

즉, KAIT의 execution graph는 **명시적 순환과 병렬을 지원하는 directed graph**이며, DAG는 그 특수한 부분집합이다.

## 3. 용어

- `Declaration`: 외부/저장/public contract가 선언되는 위치
- `Implementation`: 런타임이 실제로 해석/실행하는 위치
- `Validation`: 구조/의미/계약 위반을 검사하는 위치
- `Projection`: 원본 그래프를 다른 표면으로 노출하거나 변환하는 위치
- `Graph Family`: SSOT와 생명주기가 독립적인 그래프 계열

## 4. 그래프 가족 분류표

| 가족 | Canonical Entity | 성격 | Public Contract | DAG 제약 | 비고 |
|---|---|---|---|---|---|
| Execution Graph | `AIInstance.cognitive_pipeline` | 실행 그래프 | Yes | No | KAIT의 유일한 public execution graph. 다양한 AI가 프로세서 자산을 조립하여 만들어지는 조립식 아키텍처의 본체. |
| Recursion Graph | LLM tool recursion phase/transition | 내부 상태 그래프 | No | 사실상 선형 loop + 분기 | execution graph 내부 서브-runtime. 현재 `llm` 타입 노드에서 가장 고도화됨. |
| Binder Graph View | selective edge -> `goto_*` tools | projection | No | 원본 따름 | 독립 그래프 아님 |
| Runtime State View | `ExecutionContext` / `PipelineState` caches | projection/state | No | N/A | 그래프가 아니라 실행 중 파생 상태 |
| Corpus Graph | `NeuralImprint` / `CorpusEdge` | ontology/memory graph | Yes | No | 실행 그래프와 목적이 다름 |
| Editor/Layout View | graph editor payload, layouted graph | projection | No | 원본 따름 | 실행 그래프의 편집/시각화 표면 |

## 5. 소유권 매트릭스

### 5.1 Execution Graph

| 역할 | 소유 파일 |
|---|---|
| Declaration | `kait_os_main/schemas/jsonb_validation_models_pipeline.py` |
| Runtime contract fail-closed | `kait_os_main/core/orchestration/graph/contracts.py` |
| Load / normalize | `kait_os_main/core/orchestration/graph/loader.py`, `kait_os_main/core/orchestration/graph/graph_normalizer.py` |
| Execution | `kait_os_main/core/orchestration/graph/executor.py`, `kait_os_main/core/orchestration/graph/execution/**`, `kait_os_main/core/orchestration/graph/edges/**`, `kait_os_main/core/orchestration/graph/nodes/**` |
| Validation | `kait_os_main/core/orchestration/graph/pipeline_validator.py`, `kait_os_main/services/ai/graph_validator.py`, `kait_os_main/services/ai/graph_validator_parts/**` |
| Projection | `kait_os_main/kait_sdk/builders_graph.py`, `kait_os_main/kait_sdk/resources/graph.py`, `kait_os_main/routers/ai/graph_generation.py`, `kait_os_main/tools/handlers/ai_builder/graph_editor/**`, `kait_os_main/core/orchestration/graph/layout_engine.py`, `kait_os_main/utils/sse_helper_parts/core/graph_events.py` |

Execution Graph 규칙:

- public execution graph contract는 `cognitive_pipeline` 하나만 사용한다.
- node-local routing (`next_node_id`, `edge`, `paths`)는 public contract가 아니다.
- projection은 field alias를 새로 만들 수 없고 canonical contract를 따라야 한다.

### 5.2 Recursion Graph

| 역할 | 소유 파일 |
|---|---|
| Declaration | 현재 explicit schema 없음. 사실상 `run_recursion_loop()` 계약과 checkpoint/event phase가 선언 역할을 수행 |
| Implementation | `kait_os_main/core/execution/processor_types/mixins/recursion/loop.py`, `loop_runner.py`, `loop_iteration_executor.py`, `tool_execution.py`, `loop_hitl_impl.py`, `state.py` |
| Validation | `kait_os_main/tests/test_recursion_loop_contract.py`, `kait_os_main/tests/test_recursion_checkpoint_writer_contract.py`, 관련 execution contract tests |
| Projection | `kait_os_main/core/execution/processor_types/llm/strategies/recursion_strategy.py`, `kait_os_main/services/execution/recursion_checkpoint_writer.py` |

Recursion Graph 규칙:

- 이것은 두 번째 pipeline schema가 아니다.
- public graph editor / sdk graph builder가 recursion phase를 pipeline node/edge처럼 저장하면 안 된다.
- future convergence는 "현재 분기 상태기계를 explicit transition table로 승격"하는 방향이어야지, execution graph와 별도 public graph를 추가하는 방향이면 안 된다.

### 5.3 Binder Graph View

| 역할 | 소유 파일 |
|---|---|
| Declaration | Execution Graph의 `selective` edge metadata가 원본 선언 |
| Implementation | `kait_os_main/core/execution/processor_types/mixins/binders/edge/binder.py` |
| Validation | selective edge validation은 execution graph validator가 담당 |
| Projection | `kait_os_main/core/orchestration/graph/edges/types/selective/selective_edge.py`, binder가 생성하는 `goto_*` navigation tools |

Binder Graph View 규칙:

- binder는 selective routing semantics를 재정의하지 않는다.
- binder는 execution graph의 projection일 뿐, 새로운 edge type을 선언하지 않는다.

### 5.4 Runtime State View

| 역할 | 소유 파일 |
|---|---|
| Declaration | `kait_os_main/schemas/context.py::PipelineStateBase` (`PipelineState` alias) |
| Implementation | `kait_os_main/core/orchestration/graph/execution_context.py`, `kait_os_main/core/orchestration/graph/execution_context_parts/**`, `kait_os_main/core/orchestration/graph/execution/context_keys.py` |
| Validation | typed dict / runtime usage discipline |
| Projection | processor execution, filters, node execution, binder context |

Runtime State View 규칙:

- `pipeline_state`, `_edge_info`, `_selective_options`, `_run_cache`는 execution graph 자체가 아니다.
- runtime caches는 public graph schema에 역류하면 안 된다.
- `kait_os_main/schemas/pipeline_state.py`는 현재 active import consumer가 없는 legacy/inactive compatibility type facade다. Runtime State View의 SSOT로 인용하거나 새 runtime consumer를 연결하지 않는다.

### 5.5 Corpus Graph

| 역할 | 소유 파일 |
|---|---|
| Declaration | `kait_os_main/db_models/corpus.py` |
| Implementation | `kait_os_main/crud/corpus/**`, `kait_os_main/workers/memory_worker.py` |
| Validation | DB constraints + CRUD invariants + API schema contracts |
| Projection | `kait_os_main/routers/data/corpus.py`, `kait_os_main/routers/conversation/memory.py`, `kait_os_main/kait_sdk/resources/corpus.py`, `kait_os_main/kait_sdk/resources/memory.py` |

Corpus Graph 규칙:

- Corpus graph는 ontology/memory graph다.
- execution edge semantics와 corpus relation semantics를 섞지 않는다.
- 같은 "graph"라는 이름을 쓰더라도 execution graph와 SSOT는 분리한다.

### 5.6 Editor / Layout View

| 역할 | 소유 파일 |
|---|---|
| Declaration | Execution Graph contract를 따른다. 독립 declaration 없음 |
| Implementation | `kait_os_main/tools/handlers/ai_builder/graph_editor/**`, `kait_os_main/core/orchestration/graph/layout_engine.py` |
| Validation | `kait_os_main/services/ai/graph_validator.py`, `kait_os_main/core/orchestration/graph/pipeline_validator.py` |
| Projection | graph editor endpoints, graph generation endpoints, canvas layout results |

Editor / Layout View 규칙:

- 편집기 표현은 canonical execution graph의 projection이어야 한다.
- editor convenience field가 canonical storage format으로 승격되면 안 된다.

## 6. SSOT 수렴 규칙

1. Execution Graph public contract는 `cognitive_pipeline` 하나로 고정한다.
2. Execution Graph의 선언은 schema와 runtime fail-closed contract가 함께 소유한다.
3. Recursion은 public execution graph와 분리된 내부 상태 그래프로 유지한다.
4. Binder, layout, editor, sdk builder는 projection 계층이며 canonical schema를 재정의할 수 없다.
5. Corpus Graph는 execution graph와 이름만 유사할 뿐 다른 family로 유지한다.
6. `pipeline_state`와 run cache는 graph가 아니라 projection/state로 분류한다.

## 7. 현재 상태 (2026-04-19 업데이트)

- **Legacy Deprecation**:
  - 과거 `script`, `tool`, `api` 타입의 프로세서 의존적 마이그레이션 로직은 더 이상 신규 데이터에 적용되지 않는다.
  - 모든 스크립트 로직은 `script_node` 규격으로, 도구 호출은 `utcp` 규격으로 단일화되었다.
- **Processor-centric Assembly**:
  - `AIInstance`는 독립된 존재가 아니라, `llm` 등 핵심 프로세서 자산을 엔트리 노드로 삼아 조립되는 구조다.
  - `kait_os_main/kait_sdk/builders_graph.py`
    - processor node와 generic node 모두 canonical node contract를 강제한다.
    - `processor_id`가 없으면 호출자가 explicit `type`을 제공해야 하며(Inline node), type-less node는 fail-closed 된다.
- **LLM Node Supremacy**:
  - `llm` 타입 노드는 현재 엔진에서 가장 복잡한 `Recursion Graph`를 내포하며, 엔진 그 자체(AI 본체)의 실행 단위가 된다.

즉, graph SSOT 관점에서 우선 제거가 필요했던 builder/doc drift는 정리되었다.

## 8. 다음 수렴 순서

1. 이 문서를 graph family ownership SSOT로 고정
2. projection 문서와 SDK가 canonical execution graph contract만 참조하도록 유지
3. `edges/README.md`를 edge-local behavior 문서로 유지
4. recursion의 phase/transition을 explicit internal contract로 추출
5. top-level / legacy 문서를 route-only 문서로 줄이거나 삭제
