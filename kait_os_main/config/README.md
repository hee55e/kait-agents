> **Overview**: `kait_os_main/config`는 `.env` bootstrap, 정적 설정 클래스, 런타임 실행 제한, 도구 provider 메타데이터를 제공하는 설정 모듈 집합.

추가 문서:
- [`CONFIG_SETTINGS_CATALOG.md`](/D:/workspace/kait/kait_os_main/config/CONFIG_SETTINGS_CATALOG.md): 현재 코드 기준 설정 key, owner, 기본값 카탈로그

## Mechanism
### Inventory
- 전체 파일 수: `22`
- 소스 파일 수(`__pycache__`, `.pyc` 제외): `8`
- 확인 완료: `22/22` (소스 `8/8`, 캐시 `14/14`)

### Components
- `__init__.py`: 패키지 구조 설명 모듈.
- `bootstrap.py`: `resolve_env_path()`, `load_env()`로 `.env` 단일 로드 보장.
- `tool_metadata.py`: `PROVIDER_CATEGORIES`, `PROVIDER_METADATA`, `OUTPUT_TYPES`, `TOOL_CATEGORIES`, `get_tool_metadata()` 정의.
- `core/database.py`: `DatabaseConfig` (`get_database_url()`, `get_pool_config()`, `to_dict()`).
- `core/mcp.py`: `MCPConfig`와 `MCP_DEFAULT_TIMEOUT` 호환성 래퍼.
- `core/system.py`: `SystemConfig` (서버/경로/로깅/성능 설정).
- `loaders/env_integration.py`: `EnvIntegration` (`get()`, `get_many()`, `override()`, `resolve_env_in_string()`), `env_resolver` 별칭.
- `runtime/executor.py`: `ExecutorConfig` (`MAX_ITERATIONS`, `TOOL_TIMEOUT`, `WAL_*`, `get_limits()`).

### Data Contracts
- 환경 변수 bootstrap 계약: `load_env()` 선호출 기반 idempotent 로딩.
- 설정 노출 계약: 각 설정 클래스의 `to_dict()` 또는 getter 메서드 제공.
- Provider 메타데이터 계약: `PROVIDER_METADATA`가 UI/Validation/문서 공통 원천.

## Evolution Protocol
- 신규 설정 모듈 추가 시 `bootstrap.load_env()` 호출 시점과 중복 로드 정책 유지.
- Provider 타입 추가 시 `PROVIDER_METADATA`와 UI 노출 정책(`hidden`, `category`) 동시 정의.
- 실행 제한 변경 시 `ExecutorConfig`와 소비자 모듈의 키 이름 동기화.
