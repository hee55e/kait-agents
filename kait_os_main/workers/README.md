> **Overview**: `kait_os_main/workers`는 `arq` 기반 비동기 백그라운드 실행기(`graph_worker`, `memory_worker`)와 워커 엔트리 설정을 제공.

## Mechanism
### Inventory
- 전체 파일 수: `10`
- 소스 파일 수(`__pycache__` 제외): `4`
- 확인 완료: `10/10` (소스 `4/4`, 캐시 `6/6`)

### Components
- `__init__.py`: `WorkerSettings`, `execute_graph_task` export.
- `arq_worker_entrypoint.py`: Python 3.13-safe arq launch boundary. It installs an explicit current event loop before arq constructs `Worker`, so external launch surfaces must use `python -m kait_os_main.workers.arq_worker_entrypoint ...` (or `python -m workers.arq_worker_entrypoint ...` in flattened Docker images) instead of direct `python -m arq ...`.
- `graph_worker.py`
- 태스크 심볼: `execute_graph_task()`, `cleanup_stale_executions()`.
- 라이프사이클 심볼: `startup()`, `shutdown()`.
- 설정 심볼: `WorkerSettings` (`queue_name="kait:graph"`, `cron_jobs`, `max_jobs`, `job_timeout`).
- `memory_worker.py`
- 인덱싱 태스크: `index_ai_instance()`, `index_processor_unit()`, `index_execution_run()`, `index_neural_imprint()`, `index_session_turn()`.
- 크론 태스크: `update_quality_scores()`.
- 품질 계산 헬퍼: `_calculate_quality_score()`.
- 설정 심볼: `WorkerSettings` (`queue_name=Config.MEMORY_QUEUE_NAME`, `functions`, `cron_jobs`).

## Evolution Protocol
- 워커별 큐 이름과 담당 책임(`kait:graph` vs memory queue) 분리 유지.
- 상태 전이(`PENDING/RUNNING/TIMEOUT`) 및 인덱싱 결과 payload 키 하위 호환 유지.
- startup/shutdown 훅에서 공유 리소스 초기화/정리 순서 고정.
