## Intent
`kait_os_main/services/events`의 목적은 실행 파이프라인 외부에서 발생하는 상태 변화를 이벤트 스트림으로 정규화하고, 실행 세션 단위(`execution_id`)와 사용자 단위(`user_id`)를 분리해 동기화 경계를 명확히 유지하는 것.
트리거 정의의 해석/등록/실행을 `triggers` 계층과 분리하여 서비스 레이어에서 조합 가능하게 유지.

## Linkage
- 실행 이벤트 연계: `kait_os_main/services/execution/*`가 발행한 실행 이벤트를 `event_channel.py`/`in_memory_event_bus.py`가 SSE 소비 경로로 전달.
- 런타임 프로필 연계: `kait_os_main/core/execution/backend_resolver.py`와 `ExecutionBackend`를 `event_bus.py`가 참조해 Redis 기반/로컬 기반 버스 선택.
- 트리거 정의 연계: `kait_os_main/schemas/cognitive_architecture.py`의 `parse_trigger_definitions()`와 `TriggerDefinition`을 `trigger_loader_service.py`가 소비.
- 트리거 핸들러 연계: `kait_os_main/triggers/base.py`, `kait_os_main/triggers/factory.py`를 `TriggerLoaderService`가 호출.
- 실행 백엔드 연계: `TriggerExecutionService.dispatch_trigger()`는 `ExecutionState`를 생성/검증한 뒤 `kait_os_main/services/execution/execution_backend.py`의 `enqueue_graph_execution()`에 위임한다. 실제 provider/orchestrator stream과 terminal persistence는 Layer 2 execution runner가 소유한다.
- 상태/세션 투영 연계: `TriggerExecutionService`는 admission 및 enqueue 실패 보상, trigger/session state event 발행만 소유하며 completed-history 메시지 저장을 직접 수행하지 않는다.
- 라우터 연계: `kait_os_main/routers/execution/triggers.py`, `kait_os_main/routers/connectors/webhooks.py`가 `TriggerLoaderService`/`WebhookService` 경로를 사용.

## Constraints
- 이원 채널 제약: 실행 이벤트(`execution_id`)와 상태 이벤트(`user_id`) 채널을 혼합하지 않고 각각 `EventChannel|InMemoryEventBus`와 `StateEventChannel`로 분리 유지.
- 종료 신호 제약: 구독 루프 종료 기준은 `is_terminal_event()` 또는 `shutdown/timeout` 신호로 고정.
- 정리 우선 제약: 트리거 재등록 전에 `_prune_for_instance()`로 stale registration을 먼저 제거.
- 시크릿 처리 제약: 웹훅 시크릿은 `RegisteredWebhook.secret` 내부에만 유지하고 외부 조회 응답은 `has_secret`만 노출.
- 폴백 일관성 제약: Redis 실패 시 로컬 큐 폴백(`_publish_local`)이 항상 동작해야 하며, Redis 유무에 따라 API 계약이 바뀌지 않아야 함.
- 수명주기 제약: 전역 싱글톤(`get_event_channel()`, `get_webhook_service()`, `get_trigger_loader_service()`, `get_state_event_channel()`)은 초기화/종료 함수와 쌍으로 관리되어야 함.
