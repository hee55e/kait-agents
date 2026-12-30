# Merge/Wait State Machine Contract

## 목적
- 병렬 브랜치 병합(`Merge`)과 입력 동기화(`Await`)의 런타임 판정을 단일 규칙으로 고정한다.
- 구현이 분산되어도 ready/deadlock 판단 결과가 달라지지 않게 한다.

## 상태 저장소(단일 진실)
- `AWAIT_DEPENDENCIES`: `{waiting_node: [required_source_nodes...]}`
- `AWAIT_RECEIVED`: `{waiting_node: {source_node: output}}`
- `AWAIT_READY_QUEUE`: 실행 가능한 await 노드 큐
- `EXECUTED_NODES`: 이미 완료된 노드 집합
- `suspended_await_nodes`: 루프에서 일시중단으로 분류된 노드 집합

## 규칙
1. Ready 판정
- 노드가 `AWAIT_DEPENDENCIES`에 존재해야 한다.
- 노드가 `EXECUTED_NODES`에 없어야 한다.
- 노드가 `AWAIT_READY_QUEUE`에 없어야 한다.
- `get_unmet_dependencies(node) == []` 이어야 한다.

2. Deadlock 판정
- 노드가 아직 실행되지 않았고 큐에도 없어야 한다.
- 노드가 수동 중단(`suspended_await_nodes`) 상태이거나 `AWAIT_RECEIVED` 진척이 있어야 한다.
- 그리고 `get_unmet_dependencies(node)`가 비어있지 않아야 한다.
- 미충족이 비어 있으면 deadlock이 아니라 `resolved suspended`로 분류한다.

3. 병렬 병합 후 재평가
- 브랜치별 `AWAIT_RECEIVED`가 부모에 합쳐진 직후,
- 합쳐진 상태 기준으로 Ready를 즉시 재평가하여 `AWAIT_READY_QUEUE`에 반영한다.

## 코드 매핑
- 계약 구현: `kait_os_main/core/orchestration/graph/execution/merge_wait_contract.py`
- 병렬 병합 적용: `kait_os_main/core/orchestration/graph/execution/state_merger.py`
- deadlock 판정 적용: `kait_os_main/core/orchestration/graph/executor.py`

## 테스트 고정
- `workbench/tests/test_merge_wait_state_machine_contracts.py`
  - Ready/Deadlock 순수 계약 테스트
  - 핵심 실행 경로가 계약 함수를 호출하는 AST 경계 테스트

