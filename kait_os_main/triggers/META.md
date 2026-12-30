## Intent
`kait_os_main/triggers`의 존재 목적은 파이프라인 내부의 `TriggerDefinition`을 실행 인프라 의존성과 분리된 공통 핸들러 계약으로 정규화하는 것.
트리거 정의 해석은 스키마 계층이 담당하고(`parse_trigger_definitions`), 런타임 등록은 트리거 계층이 담당하며(`TriggerHandler`/`TriggerFactory`), 실제 실행은 디스패치 함수에 위임하는 분리 구조.

## Linkage
- 스키마 계층 연계: `kait_os_main/schemas/cognitive_architecture.py`의 `TriggerDefinition`, `parse_trigger_definitions`.
- 로더 서비스 연계: `kait_os_main/services/events/trigger_loader_service.py`가 `TriggerFactory.create()`로 핸들러를 생성하고 `TriggerServiceContext`를 주입.
- 실행 서비스 연계: `kait_os_main/services/execution/scheduler_service.py`, `kait_os_main/services/events/event_bus_listener_service.py`, `kait_os_main/services/events/webhook_service.py`.
- 디스패치 실행 연계: `kait_os_main/services/events/trigger_execution_service.py`의 트리거 실행 경로와 `TriggerDispatchCallable` 시그니처 결합.
- 엔트리포인트 연계: `kait_os_main/routers/execution/triggers.py`, `kait_os_main/routers/connectors/webhooks.py`에서 트리거 로드/웹훅 디스패치 경로 사용.

## Constraints
- 타입 키 일관성 제약: 모든 트리거 타입 키는 소문자 정규화 기준(`lower()`)으로 등록/조회.
- 핸들러 계약 제약: 모든 구현체는 `TriggerHandler._register_impl()`를 구현하고, 실행 시 `TriggerHandler.fire()` 경로를 준수.
- 실패 격리 제약: 등록 단계 오류는 `TriggerHandler.register()` 내부에서 로깅 후 격리되어 전체 로더 흐름을 중단하지 않음.
- 서비스 선택 주입 제약: `TriggerServiceContext`의 서비스 필드는 optional로 유지되어야 하며, 각 핸들러는 미주입 상황에서 경고 로그 후 안전 종료.
- 기본 등록 제약: `factory.py`의 `register_default_handlers()` import-time 등록 계약을 깨면 트리거 타입 해석 경로가 비결정적으로 변할 수 있으므로 초기화 전략을 명시적으로 대체해야 함.
