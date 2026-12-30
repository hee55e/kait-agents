## Intent
`kait_os_main/tools`의 목적은 UTCP 매뉴얼(`utcp/categories/**`, `utcp/custom/**`)을 런타임 실행 단위로 변환하는 단일 실행 경계를 제공하는 것.
`ToolExecutorService`는 정책 검사(`_enforce_policy`), 인자 준비(`_prepare_execution_arguments`), 실행 위임(`_delegate_execution`), 결과 후처리(`ResultProcessor.process_result`)를 고정 순서로 수행하고, provider 구현 차이는 `HandlerRegistry`와 개별 `BaseHandler` 구현으로 격리.

## Linkage
- 매뉴얼/스키마 연계: `kait_os_main/tools/tool_registry.py`가 디스크/DB 기반 UTCP 매뉴얼을 로드하고 `kait_os_main/tools/processing/schema_utils.py`가 입력 스키마를 해석.
- 실행 정책 연계: `kait_os_main/tools/tool_executor.py`가 `kait_os_main/services/tools/tool_permission_service.py`의 `resolve_tool_policy`를 호출해 filesystem/shell 정책을 결합.
- 승인 인터럽트 연계: `kait_os_main/tools/tool_executor.py`가 `kait_os_main/core/permissions/approval_policy.py`의 `ApprovalPolicyService`, `HITLInterrupt`와 연결.
- 요청 스코프 상태 연계: `kait_os_main/tools/tool_context.py`의 `ContextVar`를 통해 `client_secrets`, `execution_logs`, `tool_execution_context`, `current_processor`를 공유한다. filesystem mutation은 숨겨진 cross-turn read authority를 사용하지 않는다.
- 서비스 공개 인터페이스 연계: `kait_os_main/services/tools/tool_executor_service.py`가 `ToolExecutorService` 및 `reset_tool_context`를 재수출.
- 핸들러 확장 연계: `kait_os_main/tools/handlers/**/manifest.json`을 `kait_os_main/tools/handlers/registry.py`가 자동 발견해 provider별 실행 클래스를 등록.

## Constraints
- 실행 단계 불변성: `ToolExecutorService.execute()`의 단계 순서(정규화 → 정책 검사 → dispatcher 처리 → 인자 준비 → 실행 위임 → 결과 처리) 유지.
- 정책 선행성: 실제 provider 호출 전 `ApprovalPolicyService` 평가를 통과하지 못하면 `ToolPermissionError` 또는 `HITLInterrupt`로 중단.
- 매뉴얼 해석 우선순위 유지: request-scoped manuals → lazy registry → `workspace_` prefix 폴백 순서 유지.
- provider 확장 계약 유지: 신규 provider는 `handlers/<provider>/manifest.json`과 `BaseHandler` 구현을 동시에 충족해야 `HandlerRegistry` 경로에서 실행 가능.
- 요청 격리 유지: `tool_context.py`의 request-scoped 컨텍스트는 요청 종료 시 `reset_tool_context()`로 초기화되어야 하며, 교차 요청 공유 금지.
