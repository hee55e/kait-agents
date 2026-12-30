# Session Registry 리팩토링 계획

## 개요

KAIT OS의 세션 시스템을 다른 Registry 패턴(ProcessorTypeRegistry, InputParserRegistry)과 일관되게 통일하는 리팩토링 계획입니다.

### 핵심 원칙
1. **일관성**: ProcessorTypeRegistry와 동일한 패턴 적용
2. **확장성**: 새 세션 타입 추가 시 1개 파일만 수정
3. **타입 안전성**: BaseSession 인터페이스로 서비스 레이어 통일
4. **하위 호환성**: 기존 API 동작 유지

---

## 현재 문제점

### 1. 하드코딩된 타입 분기

```python
# services/conversation_service.py:254-269
if not request.world_session_id:
    # PersonalSession 경로
    return None
else:
    # WorldSession 경로
    session = WorldSession(...)
```

### 2. Union 타입 하드코딩

```python
# services/session_service.py:33
self._session_cache: Dict[UUID, Union[PersonalSession, WorldSession]] = {}
```

### 3. 패턴 불일치

| 컴포넌트 | 패턴 | 확장 방식 |
|----------|------|-----------|
| ProcessorType | Registry + manifest | `register()` 호출 |
| InputParser | Registry + 자동발견 | 폴더에 파일 추가 |
| NodeType | Registry | `register()` 호출 |
| **Session** | **if/else 하드코딩** | **8-10개 파일 수정** |

---

## 목표 아키텍처

### SessionRegistry 구조

```
core/sessions/
├── registry.py              # 신규: SessionRegistry
├── base/
│   └── base_session.py      # 유지: BaseSession 인터페이스
├── personal/
│   ├── manifest.json        # 신규: 세션 메타데이터
│   └── personal_session.py  # 유지: PersonalSession 구현
└── world/
    ├── manifest.json        # 신규: 세션 메타데이터
    ├── world_session.py     # 유지: WorldSession 팩토리
    └── ...
```

### Registry 패턴

```python
class SessionRegistry:
    """Session Type Registry - ProcessorTypeRegistry와 동일 패턴"""

    _instance: Optional["SessionRegistry"] = None
    _instance_lock = threading.Lock()
    _types: Dict[str, Type[BaseSession]] = {}
    _types_lock = threading.RLock()
    _manifests: Dict[str, Dict[str, Any]] = {}

    def __new__(cls) -> "SessionRegistry":
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialize()
        return cls._instance

    def _initialize(self) -> None:
        self._load_builtin_types()

    def _load_builtin_types(self) -> None:
        """manifest.json 기반 자동 발견"""
        sessions_dir = Path(__file__).parent
        manifest_paths = sorted(sessions_dir.glob("*/manifest.json"))

        for manifest_path in manifest_paths:
            self._register_from_manifest(manifest_path)

    def register(
        self,
        name: str,
        session_class: Type[BaseSession],
        *,
        manifest: Optional[Dict] = None
    ) -> None:
        """세션 타입 등록"""
        if not issubclass(session_class, BaseSession):
            raise ValueError(f"{session_class} must inherit from BaseSession")

        with self._types_lock:
            self._types[name] = session_class
            if manifest:
                self._manifests[name] = manifest

    def create(
        self,
        session_type: str,
        session_id: UUID,
        db: AsyncSession,
        owner_id: UUID,
        **kwargs
    ) -> BaseSession:
        """세션 인스턴스 생성"""
        with self._types_lock:
            session_class = self._types.get(session_type)

        if not session_class:
            raise ValueError(f"Unknown session type: {session_type}")

        return session_class(session_id, db, owner_id, **kwargs)

    def can_handle(self, session_type: str) -> bool:
        with self._types_lock:
            return session_type in self._types

    def list_types(self) -> List[str]:
        with self._types_lock:
            return list(self._types.keys())

    def get_manifest(self, session_type: str) -> Optional[Dict]:
        with self._types_lock:
            return self._manifests.get(session_type)

# 전역 인스턴스
session_registry = SessionRegistry()
```

---

## 리팩토링 단계

### Phase 1: Registry 생성 (비파괴적)

**목표**: 기존 코드 변경 없이 Registry 추가

| 작업 | 파일 | 설명 |
|------|------|------|
| 1.1 | `core/sessions/registry.py` | SessionRegistry 클래스 생성 |
| 1.2 | `core/sessions/personal/manifest.json` | PersonalSession 메타데이터 |
| 1.3 | `core/sessions/world/manifest.json` | WorldSession 메타데이터 |
| 1.4 | `core/sessions/__init__.py` | registry export 추가 |

**manifest.json 예시**:
```json
{
  "type_name": "personal",
  "entry_point": "personal_session.py",
  "class_name": "PersonalSession",
  "description": "1:1 대화 세션",
  "storage": {
    "table": "chat_sessions",
    "history_table": "chat_messages"
  }
}
```

### Phase 2: Factory 위임

**목표**: SessionFactory를 Registry로 위임

| 작업 | 파일 | 설명 |
|------|------|------|
| 2.1 | `core/common/factories/session_factory.py` | Registry.create() 호출로 변경 |

**Before**:
```python
def create_session(cls, session_type: str, ...):
    if session_type == "personal":
        from core.sessions.personal import PersonalSession
        session_class = PersonalSession
    elif session_type == "world":
        from core.sessions.world import WorldSession
        session_class = WorldSession
    else:
        raise ValueError(...)
```

**After**:
```python
def create_session(cls, session_type: str, ...):
    from core.sessions.registry import session_registry
    return session_registry.create(session_type, ...)
```

### Phase 3: 서비스 레이어 통일

**목표**: Union 타입을 BaseSession으로 교체

| 작업 | 파일 | 변경 내용 |
|------|------|-----------|
| 3.1 | `services/session_service.py` | `Union[Personal, World]` → `BaseSession` |
| 3.2 | `services/conversation_service.py` | Registry 사용, 타입 힌트 수정 |
| 3.3 | `services/conversation/message_persistence.py` | BaseSession 인터페이스 사용 |

**Before**:
```python
# session_service.py
self._session_cache: Dict[UUID, Union[PersonalSession, WorldSession]] = {}

def get_session(...) -> Union[PersonalSession, WorldSession]:
    ...
```

**After**:
```python
# session_service.py
self._session_cache: Dict[UUID, BaseSession] = {}

def get_session(...) -> BaseSession:
    ...
```

### Phase 4: 분산된 타입 체크 통합

**목표**: `if world_session_id:` 체크를 한 곳으로

| 작업 | 파일 | 변경 내용 |
|------|------|-----------|
| 4.1 | `services/conversation_service.py` | 세션 타입 결정 로직 통합 |
| 4.2 | `services/session_service.py` | 세션 타입 결정 유틸 추가 |

**세션 타입 결정 유틸**:
```python
def resolve_session_type(
    session_id: Optional[UUID],
    world_session_id: Optional[UUID]
) -> Tuple[str, UUID]:
    """API 요청에서 세션 타입 결정"""
    if world_session_id:
        return ("world", world_session_id)
    else:
        return ("personal", session_id or uuid4())
```

---

## 영향 범위 분석

### 수정 필요한 파일

| 파일 | Phase | 변경 규모 | 위험도 |
|------|-------|-----------|--------|
| `core/sessions/registry.py` | 1 | 신규 생성 | 낮음 |
| `core/sessions/personal/manifest.json` | 1 | 신규 생성 | 낮음 |
| `core/sessions/world/manifest.json` | 1 | 신규 생성 | 낮음 |
| `core/common/factories/session_factory.py` | 2 | 소규모 | 낮음 |
| `services/session_service.py` | 3 | 중규모 | 중간 |
| `services/conversation_service.py` | 3,4 | 중규모 | 중간 |
| `services/conversation/message_persistence.py` | 3 | 소규모 | 낮음 |

### 수정하지 않는 파일

| 파일 | 이유 |
|------|------|
| `core/sessions/base/base_session.py` | 인터페이스 변경 없음 |
| `core/sessions/personal/personal_session.py` | 구현체 변경 없음 |
| `core/sessions/world/*.py` | 구현체 변경 없음 |
| `routers/*.py` | 서비스 레이어만 수정 |
| `db_models/*.py` | 스키마 변경 없음 |

---

## 테스트 계획

### Phase 1 테스트
```python
def test_session_registry_initialization():
    """Registry가 기본 타입을 자동 발견하는지"""
    from core.sessions.registry import session_registry

    types = session_registry.list_types()
    assert "personal" in types
    assert "world" in types

def test_session_registry_create():
    """Registry로 세션 인스턴스 생성"""
    session = session_registry.create(
        "personal",
        session_id=uuid4(),
        db=mock_db,
        owner_id=uuid4()
    )
    assert isinstance(session, BaseSession)
    assert isinstance(session, PersonalSession)
```

### Phase 2 테스트
```python
def test_session_factory_delegates_to_registry():
    """Factory가 Registry로 위임하는지"""
    session = SessionFactory.create_session(
        "personal", session_id, db, owner_id
    )
    assert isinstance(session, PersonalSession)
```

### Phase 3 테스트
```python
def test_session_service_returns_base_session():
    """SessionService가 BaseSession 반환"""
    session = await session_service.get_session(session_id, user_id)
    assert isinstance(session, BaseSession)
    # 타입 체크 없이 인터페이스로 동작
    history = await session.get_history()
```

### 통합 테스트
```bash
# 기존 API 동작 확인
curl -X POST /api/v1/conversation/turn \
  -d '{"ai_instance_id": "...", "user_message": "hello"}'

# 월드 세션 동작 확인
curl -X POST /api/v1/conversation/turn \
  -d '{"ai_instance_id": "...", "world_session_id": "...", "user_message": "hello"}'
```

---

## 롤백 계획

각 Phase는 독립적으로 롤백 가능:

| Phase | 롤백 방법 |
|-------|-----------|
| Phase 1 | registry.py 삭제, manifest.json 삭제 |
| Phase 2 | session_factory.py 원복 |
| Phase 3 | 타입 힌트 원복 |
| Phase 4 | 분산된 체크 로직 원복 |

---

## 일정 추정

| Phase | 예상 시간 | 의존성 |
|-------|-----------|--------|
| Phase 1 | 30분 | 없음 |
| Phase 2 | 15분 | Phase 1 |
| Phase 3 | 45분 | Phase 2 |
| Phase 4 | 30분 | Phase 3 |
| 테스트 | 30분 | Phase 4 |
| **총계** | **~2.5시간** | |

---

## 체크리스트

### 시작 전
- [x] 현재 테스트 통과 확인
- [x] git 상태 clean 확인

### Phase 1 완료 조건 ✅ COMPLETED
- [x] SessionRegistry 클래스 생성
- [x] manifest.json 파일 생성 (personal, world)
- [x] `session_registry.list_types()` = ["personal", "world"]
- [x] 기존 코드 영향 없음

### Phase 2 완료 조건 ✅ COMPLETED
- [x] SessionFactory가 Registry로 위임
- [x] 기존 API 동작 유지

### Phase 3 완료 조건 ✅ COMPLETED
- [x] 서비스 레이어 타입 힌트 = BaseSession
- [x] Union 타입 제거
- [x] 기존 API 동작 유지

### Phase 4 완료 조건 ✅ COMPLETED
- [x] 서비스 레이어 타입 힌트 통일 (message_persistence, conversation_service)
- [x] WorldSession 파라미터 충돌 해결 (직접 import 사용)
- [x] 기존 API 동작 유지

### 최종 확인 ✅ COMPLETED
- [x] 모든 import 테스트 통과
- [x] session_registry.list_types() 동작 확인
- [x] SessionFactory.is_valid_session_type() 동작 확인
- [x] PersonalSession/WorldSession 인스턴스 BaseSession 상속 확인

---

## 참고: 기존 Registry 패턴

### ProcessorTypeRegistry
- 위치: `core/execution/processor_types/registry.py`
- 패턴: 싱글톤 + manifest.json 자동 발견
- 참고 메서드: `register()`, `get()`, `list_types()`, `get_manifest()`

### InputParserRegistry
- 위치: `core/input/registry.py`
- 패턴: 싱글톤 + 폴더 스캔 자동 발견
- 참고 메서드: `register()`, `get()`, `can_handle()`, `list_types()`

---

## 구현 노트

### WorldSession 파라미터 충돌
`session_registry.create("world", ...)` 호출 시 `session_type` 파라미터가 충돌합니다:
- Registry의 `session_type`: "world" (레지스트리 타입)
- WorldSession의 `session_type`: `SessionType.PRIVATE` (서브타입)

**해결책**: WorldSession 인스턴스가 필요한 곳에서는 직접 import 사용:
```python
from core.sessions import WorldSession
world_session = WorldSession(session_id, db, owner_id, session_type=SessionType.PRIVATE)
```

### WorldSession 팩토리 패턴
WorldSession은 `__new__`를 사용하는 팩토리로, PrivateWorldSession을 반환합니다:
- `WorldSession.__bases__` = (object,) - 팩토리라서 BaseSession 상속 안함
- 반환되는 `PrivateWorldSession`은 BaseSession 상속
- `isinstance(WorldSession(...), BaseSession)` = True (반환값 기준)

---

## 결론

이 리팩토링은 **기능 추가가 아닌 설계 일관성 확보**를 위한 것입니다.

**Before**:
- 새 세션 타입 추가 시 8-10개 파일 수정
- 서비스 레이어에 타입 하드코딩
- 다른 Registry와 패턴 불일치

**After**:
- 새 세션 타입 추가 시 1개 파일 (manifest.json + 구현체)
- 서비스 레이어는 BaseSession 인터페이스만 알면 됨
- ProcessorTypeRegistry와 동일 패턴
