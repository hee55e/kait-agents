## Intent
`kait_os_main/config`의 역할은 설정 해석 로직을 실행 레이어와 분리하고, 정적 상수와 동적 환경 해석을 단일 경계에서 관리하는 것.

## Linkage
- 부트스트랩 연계: `kait_os_main/app.py`, 워커 모듈에서 `kait_os_main/config/bootstrap.py` 사용.
- 코어 설정 연계: `kait_os_main/core/config.py`와 별도로 `DatabaseConfig`, `SystemConfig`, `ExecutorConfig`가 특정 서브시스템 설정 제공.
- 도구 생태계 연계: `kait_os_main/tools/*`, 프론트엔드 메타 API에서 `tool_metadata.py` 사용.
- 사용자 환경변수 연계: `loaders/env_integration.py`가 `UserEnvService`와 시스템 env를 우선순위로 병합.

## Constraints
- `.env` 로딩은 `load_env()` 단일 진입점 유지.
- Provider metadata는 코드 상수(`PROVIDER_METADATA`)를 단일 진실 소스로 유지.
- 설정 클래스 public key 변경 시 소비자 코드와 문서를 동시 갱신.
