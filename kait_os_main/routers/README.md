> **Overview**: `kait_os_main/routers`는 FastAPI HTTP 인터페이스 레이어로, 도메인별 `APIRouter` 모듈과 공통 의존성(`dependencies.py`)을 통해 서비스/코어 기능을 API 계약으로 노출.

## Mechanism
### Domain Groups
- `ai/`: AI 인스턴스/프로세서/그래프 생성/분류/자기수정 엔드포인트.
- `conversation/`: 대화 스트리밍, ephemeral, world session, voice, memory.
- `execution/`: 비동기 실행, 파이프라인 제어, 트리거, 터미널, 상태 이벤트.
- `tools/`: UTCP/MCP/사용자 도구/도구 시스템 상태.
- `data/`: corpus, file_browser, upload, gallery, image_editing, user_storage.
- `connectors/`: connector lifecycle, OAuth, credentials/token, webhook, messenger bridge.
- `system/`: auth, admin, api_keys, filters, plugins, provider_schemas, runtime_flags, user_env, user_executor_config.
- `viewport/`: viewport session 관리, electron browser 제어.
- `providers/`: provider OAuth API.
- 루트 유틸: `dependencies.py`, `vfs.py`, `messenger.py`, `__init__.py`.

### Routing Contracts
- 라우터 생성 패턴: 파일별 `router = APIRouter(...)`.
- 엔드포인트 선언 패턴: `@router.get/post/put/patch/delete`.
- 등록 SSOT: `kait_os_main/startup/router_specs.py`.
- 조립 경로: `kait_os_main/app.py` → `kait_os_main/startup/router_setup.py` → `app.include_router(...)`.
- 공용 `/api`, `/api/v1` 루트와 일부 exact public path는 `kait_os_main/contracts/api_routes.py`가 소유한다.
- 많은 leaf router는 그 루트 아래의 상대 prefix를 직접 가진다. 절대 `/api...` path만 leaf router에서 금지한다.
- 지연 로딩 원칙: `routers/__init__.py`는 서브모듈 자동 import를 하지 않음.

### Cross-Layer Dependencies
- 인증/권한: `services.system.authn` 의존성이 다수 라우터에서 주입됨.
- DB 세션: `db_models.database.get_db` 의존성 주입.
- 서비스 호출: `services/*`(conversation, execution, terminal, connector, oauth, events 등)로 위임.
- 스키마 계약: `schemas/*` 응답 모델 기반 API 타입 고정.
- 공통 접근 유틸: `dependencies.py`의 `get_or_404()`, `verify_ownership()`, `verify_system_or_user_access()`.

## Evolution Protocol
- 신규 API 추가 시 `APIRouter` 파일 단위 책임 분리 유지.
- 신규 공개 라우트는 leaf router 모듈을 만든 뒤 `kait_os_main/startup/router_specs.py`에 등록.
- prefix/tags 변경 시 `kait_os_main/contracts/api_routes.py`, `kait_os_main/startup/router_specs.py`, `kait_os_main/kait_sdk/devtools/endpoint_audit.py` 검증 결과를 함께 확인.
- 공통 권한/소유권 검증은 `dependencies.py` 또는 `services.system.authn` 경로 재사용.
- 라우터에서 비즈니스 로직 직접 구현보다 서비스 레이어 위임 원칙 유지.
