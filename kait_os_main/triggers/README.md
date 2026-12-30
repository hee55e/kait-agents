> **Overview**: `kait_os_main/triggers`는 `TriggerDefinition`을 런타임 등록 가능한 핸들러 객체로 변환하는 트리거 어댑터 계층이며, `TriggerHandler` 추상 계약(`base.py`)과 `TriggerFactory` 레지스트리(`factory.py`)를 통해 `api`, `schedule`, `event_bus`/`event`, `webhook` 타입을 공통 디스패치 시그니처로 연결.

## Mechanism
### Inventory
- 전체 파일 수: `23`
- Generated Artifact 수(`__pycache__`, `.pyc`): `14`
- 소스 파일 수(Generated Artifact 제외): `9`
- 실행 소스 파일 수(`*.py`, Generated Artifact 제외): `7`
- 문서 파일 수: `2` (`README.md`, `META.md`)
- 확인 완료: `9/9` (소스 전수 열람)

### Components
| 파일 | 역할 | 핵심 심볼 |
|---|---|---|
| `kait_os_main/triggers/base.py` | 트리거 공통 추상화/컨텍스트 정의 | `TriggerDispatchCallable`, `TriggerContext`, `TriggerServiceContext`, `TriggerHandler.register()`, `TriggerHandler._register_impl()`, `TriggerHandler.fire()` |
| `kait_os_main/triggers/factory.py` | 트리거 타입별 핸들러 생성 | `TriggerFactory.register()`, `TriggerFactory.create()`, `register_default_handlers()` |
| `kait_os_main/triggers/api_trigger.py` | API 트리거 등록 no-op 핸들러 | `ApiTriggerHandler` |
| `kait_os_main/triggers/schedule_trigger.py` | 스케줄 트리거 등록 | `ScheduleTriggerHandler`, `SchedulerService.register_schedule()`, `SchedulerService.start()` |
| `kait_os_main/triggers/event_bus_trigger.py` | 이벤트 버스 구독 등록 | `EventBusTriggerHandler`, `EventBusListenerService.subscribe()` |
| `kait_os_main/triggers/webhook_trigger.py` | 웹훅 등록 및 서명 설정 getter | `WebhookTriggerHandler`, `WebhookService.register_webhook()`, `get_secret()`, `get_signature_header()`, `get_signature_algorithm()` |
| `kait_os_main/triggers/__init__.py` | 공개 심볼 재수출 | `TriggerContext`, `TriggerHandler`, `TriggerServiceContext`, `TriggerFactory` |

### Runtime Contracts
- 디스패치 시그니처 계약: `TriggerDispatchCallable = Callable[[UUID, TriggerDefinition, dict[str, Any]], Awaitable[None]]`.
- 타입 정규화 계약: `TriggerHandler.trigger_type`와 `TriggerFactory.register()` 키는 `(type or "").lower()` 규칙 사용.
- 기본 핸들러 등록 계약: `factory.py` import 시 `register_default_handlers()` 즉시 실행.
- 기본 매핑 계약: `api -> ApiTriggerHandler`, `schedule -> ScheduleTriggerHandler`, `event_bus -> EventBusTriggerHandler`, `event -> EventBusTriggerHandler`, `webhook -> WebhookTriggerHandler`.
- 수동 실행 계약: `TriggerHandler.fire()`는 `definition.config["input_payload"]`와 `payload_override`를 병합 후 `dispatch()` 호출.
- 실패 처리 계약: `TriggerHandler.register()`는 `_register_impl()` 예외를 로깅(`logger.exception`)하고 `False`를 반환한다. 로더는 `True`를 반환한 핸들러만 등록 성공으로 집계한다.
- 서비스 미주입 계약: `ScheduleTriggerHandler`/`EventBusTriggerHandler`/`WebhookTriggerHandler`는 필수 서비스가 없으면 경고 로그 후 `False`를 반환한다.
- 스케줄 이력 계약: `ScheduleTriggerHandler`는 `TriggerContext.schedule_last_triggered_at_by_trigger_id`의 최신 실행 시각을 사용해 interval cadence 재구성 및 cron misfire 복구를 스케줄러에 전달한다.
- 스케줄 owner 계약: `ScheduleTriggerHandler`는 `distributed_ownership=True`로 scheduler 등록을 수행하고, `SchedulerService`가 동일 `job_id`를 한 프로세스만 active 상태로 유지하도록 위임한다.
- 스케줄 운영 정책 계약: deterministic jitter / catch-up policy / missed one-shot policy / durable-only persisted trigger boundary / runtime kill switch는 `SchedulerService` 단일 오너다. `ScheduleTriggerHandler`는 해당 config를 해석하지 않고 `TriggerDefinition`과 dispatch callback만 전달한다.

## Evolution Protocol
- 신규 트리거 타입 추가 규칙: `TriggerHandler` 구현 추가 + `TriggerFactory.register(<type>, <Handler>)` 등록을 동시 수행.
- `TriggerDefinition.config` 키 변경 규칙: `start_node_id`, `input_payload`, `topic`, `cron`, `secret`, `signature_header`, `signature_algorithm` 소비 지점(`base.py`, 각 핸들러) 동시 수정. Schedule runtime policy 키(`catch_up_policy`, `missed_one_shot_policy`, `durable`/`durability`, `jitter_*`)는 `SchedulerService` 계약을 우선 갱신한다.
- 디스패치 시그니처 변경 규칙: `base.py`의 `TriggerDispatchCallable`과 호출자(`services/events/trigger_loader_service.py`, `services/events/trigger_execution_service.py`) 동시 정합 유지.
- 등록 부작용 관리 규칙: import-time 등록(`register_default_handlers()`) 제거/변경 시 초기화 경로를 별도 제공하고 기존 import 경로 의존 코드 영향 검증.
