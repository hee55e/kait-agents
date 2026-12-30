> **Overview**: `kait_os_main/domains`는 Core 외부 확장 단위(Domain)의 규약 문서, 샘플 도메인(`deep_research`, `sandbox`), 통합 테스트 키트(`sdk/test_kit.py`)를 포함하는 도메인 패키지 루트.

## Mechanism
### Inventory
- 전체 파일 수: `25`
- 소스 파일 수(`__pycache__`, `.pyc` 제외): `15`
- 확인 완료: `25/25` (소스 `15/15`, 캐시 `10/10`)

### Components
- 루트 문서/규칙
- `DOMAIN_DEVELOPMENT_GUIDE.md`: 도메인 구조/manifest/workflow/tool 설계 가이드.
- `DOMAIN_DEBUGGING_GUIDE.md`: `TraceableTestRunner` 기반 통합 디버깅 절차.
- `__init__.py`: 의존성 규칙 선언(`Domain -> Core` 허용, 역방향 금지).
- `deep_research` 도메인
- `manifest.json`: 도메인 메타데이터(`name`, `version`, `capabilities`, `config_schema`).
- `capabilities/tavily_search.json`: UTCP 도구 매뉴얼(`provider_type: http`).
- `workflows/loop.json`: `workflow_id="deep_research.loop"` 그래프 정의.
- `processors/state_manager.py`: `ResearchSession`, `initialize_research()`, `pop_next_query()`, `add_finding()`, `get_research_context()`.
- `tests/test_integration.py`: `TraceableTestRunner` 실행 스크립트.
- `sandbox` 도메인
- `manifest.json`, `workflows/echo_workflow.json` 기반 최소 예제 그래프.
- `sdk/test_kit.py`
- `TestResult` dataclass, `TraceableTestRunner` 구현.
- `run_workflow()`에서 `GraphExecutor.execute_graph()` 호출 및 `debug_report.md` 생성.

### Interface Contracts
- 도메인 메타 계약: `manifest.json` 키(`name`, `version`, `description`) 중심.
- 워크플로우 계약: `workflow_id`, `graph.nodes`, `graph.edges`, `entry_node_id`.
- 테스트 계약: `TraceableTestRunner.run_workflow(workflow_name, initial_input) -> TestResult`.

## Evolution Protocol
- 신규 도메인 추가 시 `manifest.json` + `workflows/*` 최소 조합 유지.
- Domain 간 직접 import 금지 원칙 유지(`domains/__init__.py` 계약).
- SDK 테스트 키트 변경 시 `DOMAIN_DEBUGGING_GUIDE.md`의 실행 절차 동시 갱신.
