> **Overview**: `kait_os_main/services/events`는 실행 이벤트 전파(`EventChannel`/`InMemoryEventBus`), 사용자 상태 동기화(`StateEventChannel`), 트리거 로드/실행(`TriggerLoaderService`/`TriggerExecutionService`), 웹훅 등록/검증(`WebhookService`)을 제공하는 이벤트 도메인 서비스 경계.

## Mechanism
### Components
| 파일 | 역할 | 핵심 심볼 |
|---|---|---|
| `kait_os_main/services/events/__init__.py` | 패키지 경계(순환 import 회피) | 모듈 직접 import 규칙 주석 |
| `kait_os_main/services/events/event_types.py` | 이벤트 envelope 및 종료 판정 | `EventEnvelope`, `TERMINAL_EVENT_TYPES`, `is_canonical_idle_terminal_event()`, `is_terminal_event()` |
| `kait_os_main/services/events/event_channel.py` | Redis Pub/Sub 실행 이벤트 채널 | `EventChannel.connect()`, `publish()`, `subscribe()`, `publish_batch()`, `get_event_channel()`, `close_event_channel()` |
| `kait_os_main/services/events/in_memory_event_bus.py` | 로컬 프로세스 이벤트 버스 | `InMemoryEventBus.publish()`, `subscribe()`, `get_in_memory_event_bus()` |
| `kait_os_main/services/events/event_bus.py` | 런타임 백엔드별 버스 선택 | `get_event_bus()`, `set_event_bus_override()`, `clear_event_bus_override()`, `resolve_execution_backend()` |
| `kait_os_main/services/events/state_event_channel.py` | 사용자 단위 상태 이벤트 브로드캐스트 | `StateEventChannel.publish()`, `_publish_local()`, `subscribe()`, `_redis_listener()`, `init_state_event_channel()`, `shutdown_state_event_channel()` |
| `kait_os_main/services/events/event_bus_listener_service.py` | 트리거용 in-memory topic subscription | `EventBusListenerService.subscribe()`, `unsubscribe()`, `emit()`, `prune_subscriptions_for_instance()` |
| `kait_os_main/services/events/webhook_service.py` | 웹훅 레지스트리/서명검증/디스패치 | `RegisteredWebhook`, `WebhookService.register_webhook()`, `verify_signature()`, `dispatch_webhook()`, `get_webhook_service()` |
| `kait_os_main/services/events/trigger_loader_service.py` | AI Instance 트리거 해석/등록/종료 | `TriggerLoaderService.load_triggers_for_instance()`, `_prune_for_instance()`, `get_trigger_loader_service()`, `close_trigger_loader_service()` |
| `kait_os_main/services/events/trigger_execution_service.py` | 트리거 persisted-truth 검증, admission, 기존 실행 wake, ExecutionState enqueue | `TriggerExecutionService.dispatch_trigger()`, `_consume_trigger_invocation_if_needed()`, `_build_trigger_execution_input_data()`, `_extract_payload_components()` |

### Runtime Contracts
- 백엔드 선택 계약: `event_bus.get_event_bus()`는 `resolve_execution_backend()` 결과가 `ExecutionBackend.LOCAL`이면 `InMemoryEventBus`, 그 외는 `EventChannel` 반환.
- 실행 이벤트 종료 계약: `event_channel.subscribe()`와 `in_memory_event_bus.subscribe()`는 `is_terminal_event()`가 참이면 구독 루프 종료.
- 상태 이벤트 구독 계약: `subscribe()`는 `open_subscription()`의 closeable subscription을 순회하고 finally에서 닫는다. `StateEventSubscription.__anext__()`는 queue를 기다리며 자체 heartbeat를 만들거나 event 이름으로 종료하지 않는다. 명시 timeout/close가 iterator 수명을 제한하고 persistent subscription은 idle cleanup에서 보존된다.
- 상태 이벤트 다중 프로세스 계약: `StateEventChannel.publish()`는 Redis 연결 시 `state:user:{user_id}` 채널 publish, 실패 시 `_publish_local()` 폴백.
- 트리거 로드 계약: `TriggerLoaderService.load_triggers_for_instance()`는 `parse_trigger_definitions()` 결과를 `TriggerFactory.create()`로 변환하고 핸들러 `register()`를 호출한다. 반환 리스트는 실제 runtime registration이 성공한 트리거만 포함한다.
- 트리거 정리 계약: `TriggerLoaderService._prune_for_instance()`는 `schedule`/`event_bus|event`/`webhook` 타입별로 `prune_jobs_for_instance()`, `prune_subscriptions_for_instance()`, `prune_webhooks_for_ai()` 호출.
- 트리거 admission 계약: `TriggerExecutionService.dispatch_trigger()`는 current persisted trigger truth, invocation limit, session binding/single-flight, existing-execution wake를 검증한 뒤 새 실행은 `ExecutionState`를 생성/검증하고 공통 `enqueue_graph_execution()`에 넘긴다. provider/orchestrator stream과 terminal persistence는 Layer 2 execution runner가 소유하며, enqueue 실패는 해당 state를 terminal failure로 보상한다.
- 스케줄 정책 상세: `KAIT DOCS/KAIT_TRIGGER_ARCHITECTURE.md` §10을 따른다. History preload, ownership, jitter, catch-up/one-shot, durability 및 kill-switch 정책을 이 package overview에 중복 정의하지 않는다.
- 트리거 종료 계약: `close_trigger_loader_service()`는 singleton을 먼저 비우고 이전 loader의 `shutdown()`을 await한다. shutdown은 runtime-reload listener를 cancel/await한 뒤 scheduler를 stop한다.
- 웹훅 보안 계약: `WebhookService.verify_signature()`는 `secret` 미설정 시 검증을 생략하고, 설정 시 `signature_algorithm` 기반 HMAC 비교(`hmac.compare_digest`) 수행.
- 시크릿 노출 제약: `WebhookService.list_webhooks()`는 `secret` 값 대신 `has_secret`만 반환.

## Evolution Protocol
- 신규 이벤트 채널 추가 규칙: `event_bus.get_event_bus()` 분기와 공통 메서드 계약(`publish()`, `subscribe()`) 동시 유지.
- 이벤트 타입 변경 규칙: `event_types.py` 상수 변경 시 `is_terminal_event()`와 소비 지점(`event_channel.py`, `in_memory_event_bus.py`) 동기화.
- 트리거 실행 경로 변경 규칙: `trigger_loader_service.py`의 `TriggerDispatchCallable` 서명과 `trigger_execution_service.py`의 `dispatch_trigger()` 인자 계약 동시 유지.
- 웹훅 검증 확장 규칙: `WebhookService.verify_signature()` 알고리즘 확장 시 `register_webhook()` 기본값(`signature_header`, `signature_algorithm`)과 라우터 소비 경로를 함께 검증.
- 상태 이벤트 스케일링 규칙: `StateEventChannel`의 Redis listener/task 정리 계약(`_redis_tasks`, `_cleanup_loop`, `stop()`)을 깨지 않도록 구독/정리 수명주기 일관성 유지.
