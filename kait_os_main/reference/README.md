> **Overview**: `kait_os_main/reference`는 현재 런타임 경로에서 분리된 참고 구현을 보관하며, `packaging.py`는 AI 인스턴스 패키징 라우터 프로토타입을 포함.

## Mechanism
### Inventory
- 전체 파일 수: `2`
- 확인 완료: `2/2`

### Components
- `README.md`
- `packaging.py`
- 라우터 심볼: `router = APIRouter()`.
- 핵심 함수: `_strip_secrets()`, `_build_manifest()`, `_build_corpus_sqlite()`, `_build_memory_sqlite()`, `package_ai_instance()`.
- 출력 포맷: `.kaitai` ZIP 스트림(`manifest.json`, `db/corpus.sqlite`, `db/memory.sqlite`, `files/attachments/*`).

## Evolution Protocol
- 참고 구현은 활성 라우터로 오인되지 않도록 분리 상태 유지.
- 재사용 시 보안 필드 제거 로직(`_strip_secrets`)과 소유권 검증 경로를 우선 검토.
- 패키지 스키마 변경 시 버전(`schema_version`)과 파일 레이아웃 동시 관리.
