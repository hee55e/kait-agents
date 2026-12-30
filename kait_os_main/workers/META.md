## Intent
`kait_os_main/workers`는 요청-응답 경로에서 분리해야 하는 장기 실행 작업을 큐 기반 비동기로 분산하기 위한 실행 계층.

## Linkage
- 실행 큐 인프라: `arq`, `RedisSettings.from_dsn(Config.REDIS_URL)`.
- 그래프 실행 연계: `kait_os_main/services/execution/execution_runner.py`, `kait_os_main/services/events/event_channel.py`.
- 메모리 인덱싱 연계: `kait_os_main/core/memory/*`, `kait_os_main/db_models/*`.
- 앱과 분리된 프로세스 기동: `python -m kait_os_main.workers.arq_worker_entrypoint kait_os_main.workers.graph_worker.WorkerSettings`, `python -m kait_os_main.workers.arq_worker_entrypoint kait_os_main.workers.memory_worker.WorkerSettings`.

## Constraints
- 워커 코드에서 HTTP 요청 컨텍스트 의존 금지.
- 재시도/타임아웃 정책은 멱등성 가정과 일치해야 함.
- 메모리 워커는 `Config.MEMORY_ENABLED` 게이트를 우회하지 않음.
