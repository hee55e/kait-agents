# Core Execution Architecture

> Code is truth.
> 이 문서는 `core/execution`의 현재 소유권 경계만 설명한다.
> public graph contract는 여기서 정의하지 않으며, [../orchestration/graph/GRAPH_SSOT.md](../orchestration/graph/GRAPH_SSOT.md)를 따른다.

## Scope

- `core/execution`은 processor 실행 경계를 소유한다.
- public execution graph 선언은 `AIInstance.cognitive_pipeline`이며, 이 디렉토리는 그 선언을 소비한다.
- recursion은 두 번째 public graph가 아니라 LLM 내부 실행 상태 그래프다.

## Current Runtime Path

1. `processor_router.py`
   - processor type 정규화, config merge, registry 기반 인스턴스 생성
2. `processor_types/registry.py`
   - manifest 기반 processor type discovery와 요청 단위 인스턴스 생성
3. `processor_types/<type>/`
   - 각 processor type의 실제 실행 책임
4. `processor_types/mixins/recursion/`
   - LLM tool recursion 상태기계
5. `components/`, `response_modes/`, `processor_types/llm/binding.py`
   - 공통 실행 보조 컴포넌트

## Ownership Map

| Responsibility | Owner |
|---|---|
| Processor routing and runtime config merge | `processor_router.py` |
| Processor type discovery and instantiation | `processor_types/registry.py` |
| Processor type contract | `processor_types/base.py` |
| LLM execution | `processor_types/llm/` |
| UTCP tool execution processor | `processor_types/utcp/` |
| Other processor types | `processor_types/chain/`, `processor_types/corpus/`, plugin manifests |
| Recursion internal runtime | `processor_types/mixins/recursion/` |
| Binder projection runtime | `processor_types/mixins/binders/` |
| Error handling mixins | `processor_types/mixins/error_handling.py`, `processor_types/mixins/error_handling_parts/` |

## Invariants

- `core/execution` must not redefine `cognitive_pipeline` schema.
- Historical `tool.py` / `api.py` mental model is obsolete; current processor types are directory-owned and manifest-driven.
- `RecursionMixin` is an internal execution mechanism, not a public pipeline layer.
- Tool execution contract lives in UTCP manuals and runtime handlers, not in ad-hoc processor-local aliases.

## Related SSOT

- Execution graph family and ownership: [../orchestration/graph/GRAPH_SSOT.md](../orchestration/graph/GRAPH_SSOT.md)
- Execution graph schema: [../../schemas/jsonb_validation_models_pipeline.py](../../schemas/jsonb_validation_models_pipeline.py)
- Runtime graph contract: [../orchestration/graph/contracts.py](../orchestration/graph/contracts.py)
