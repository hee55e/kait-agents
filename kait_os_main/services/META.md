## Intent
`kait_os_main/services`의 존재 목적은 엔트리 레이어(`routers/*`)의 요청 단위를 실행 가능한 도메인 유스케이스로 정규화하고, 오케스트레이션/인증/권한/상태 추적을 한 계층에서 조립하는 것.

## Linkage
- 상위 입력 경계: `kait_os_main/routers/*`와 `kait_os_main/services/conversation/*` 연계, 스트리밍/웹소켓 요청의 서비스 진입점 역할.
- 실행 코어 연계: `kait_os_main/core/orchestration/graph/*`, `kait_os_main/core/execution/*`, `kait_os_main/core/context/*`를 `services/execution/*`, `services/processor_runner/main.py`에서 조립.
- 데이터 모델 연계: `kait_os_main/db_models/*`와 `kait_os_main/crud/*`를 `services/ai/*`, `services/conversation/*`, `services/quality/*`, `services/system/user_env_service.py`에서 사용.
- 도구/권한 연계: `kait_os_main/tools/*`(실행)와 `kait_os_main/services/tools/tool_executor_service.py`(공개 실행 인터페이스), `kait_os_main/services/tools/tool_permission_service.py`(정책), `kait_os_main/services/connector_handlers/*`(provider별 호출) 결합.
- 플랫폼/인프라 연계: `services/system/filesystem_factory.py`가 `platforms/cloud`/`platforms/client` 구현을 선택, `services/system/redis_pool.py`가 worker 큐 인프라를 브리지.
- 실시간 세션 연계: `services/events/*`와 `services/terminal/*`, `services/conversation/websocket_service.py`가 상태 이벤트 및 실시간 출력 전파를 담당.

## Constraints
- 서비스 레이어 책임 경계: 도메인 조합/흐름 제어 담당, provider-specific 저수준 구현은 `core/*`, `tools/*`, `platforms/*`에 유지.
- 설정 해석 우선순위 고정: `filesystem/shell/terminal` 설정은 `context -> user env -> process env -> default` 순서 유지.
- 토큰/비밀정보 저장 경계: 사용자 비밀값 저장 경로는 `UserEnvService`(`encrypted_secrets`) 단일 경로 유지.
- 프로세서 실행 경계: `ProcessorRunnerService`는 컨텍스트 생성과 실행 위임에 집중, 실제 실행 엔진 교체는 `ProcessorRouter`/`GraphExecutor` 계층에서 처리.
- 터미널 다중 사용자 격리: `TerminalRuntimeService`의 사용자별 pool(`UserTerminalPool`)과 TTL cleanup 정책 유지.
- 커넥터 확장 계약: 신규 connector type은 manifest 등록 + handler class 등록을 동시에 충족해야 로딩 가능.
