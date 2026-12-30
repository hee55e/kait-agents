## Intent
`kait_os_main/domains`의 목적은 Core 변경 없이 문제영역별 기능을 플러그인형 단위로 확장하는 경계를 제공하는 것.

## Linkage
- 실행 엔진 연계: `kait_os_main/core/orchestration/graph/executor.py` (`sdk/test_kit.py`에서 사용).
- 서비스 연계: `kait_os_main/services/execution_logs/request_scoped_service.py`.
- 도메인 자산 연계: `manifest.json`/`workflows/*.json`/`capabilities/*.json`가 로더와 그래프 실행기에 입력으로 연결.
- 문서 연계: `DOMAIN_DEVELOPMENT_GUIDE.md`, `DOMAIN_DEBUGGING_GUIDE.md`가 구현 규약과 디버깅 프로토콜 제공.

## Constraints
- Core는 Domain을 import하지 않는 방향성 유지.
- Domain 간 직접 의존 금지 원칙 유지.
- 도메인 워크플로우/도구 JSON은 실행기 입력 스키마와 키 이름을 일치시켜야 함.
