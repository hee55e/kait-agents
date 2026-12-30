# 사용자별 DB 격리 마이그레이션 가이드

## 개요
10,000+ 사용자를 지원하기 위한 사용자별 DB 격리 시스템 구현

## 핵심 변경사항

### 기존 (문제)
```python
# 전역 엔진 - 모든 사용자가 하나의 DB 사용
from db_models.database import get_db

async def endpoint(db: AsyncSession = Depends(get_db)):
    # 모든 사용자가 같은 DB 사용
    ...
```

### 개선 (사용자별 격리)
```python
# 사용자별 DB 세션
from db_models.user_database import get_user_db_manager

async def endpoint(current_user: User = Depends(get_current_user)):
    manager = get_user_db_manager()
    async with manager.get_session(str(current_user.user_id)) as db:
        # 이 사용자만의 DB 사용
        ...
```

## 설정 방법

### 1. 환경변수 설정

#### 옵션 1: 사용자별 독립 DB (권장)
```env
USER_DB_STRATEGY=individual
DB_HOST=localhost
DB_PORT=5432
DB_USER=postgres
DB_PASSWORD=yourpassword
```
- 각 사용자마다 `kait_user_{user_id}` DB 생성
- 완전한 격리, 최고의 보안
- DB 수가 많아질 수 있음

#### 옵션 2: 샤딩
```env
USER_DB_STRATEGY=sharding
DB_SHARD_COUNT=10

# 각 샤드별 설정
DB_SHARD_0_HOST=shard0.example.com
DB_SHARD_0_PORT=5432
DB_SHARD_1_HOST=shard1.example.com
DB_SHARD_1_PORT=5432
# ... 샤드 9까지
```
- 사용자를 N개 샤드에 분산
- 적절한 격리와 관리 편의성

#### 옵션 3: 스키마 격리
```env
USER_DB_STRATEGY=schema
DB_HOST=localhost
DB_PORT=5432
DB_NAME=kait_os_main_db
DB_USER=postgres
DB_PASSWORD=yourpassword
```
- 단일 DB 내 스키마로 분리
- 관리 쉬움, 격리 수준 낮음

## 코드 마이그레이션

### 1. Router 수정
```python
# routers/conversation.py

# 기존
@router.post("/conversation")
async def conversation(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    ...

# 개선
@router.post("/conversation")
async def conversation(
    current_user: User = Depends(get_current_user)
):
    manager = get_user_db_manager()
    async with manager.get_session(str(current_user.user_id)) as db:
        # DB 사용
        ...
```

### 2. Service 수정
```python
# services/conversation_service.py

class ConversationService:
    # 기존
    def __init__(self, db: AsyncSession):
        self.db = db

    # 개선
    def __init__(self, user_id: str):
        self.user_id = user_id
        self.db_manager = get_user_db_manager()

    async def process(self):
        async with self.db_manager.get_session(self.user_id) as db:
            # DB 작업
            ...
```

### 3. Orchestrator 수정
```python
# core/orchestration/pipeline_orchestrator.py

class CognitiveOrchestratorService:
    # 기존
    async def stream_turn(self, db, ...):
        ...

    # 개선
    async def stream_turn(self, user_id: str, ...):
        manager = get_user_db_manager()
        async with manager.get_session(user_id) as db:
            ...
```

## 성능 최적화

### 엔진 풀 관리
```python
# 커스텀 설정
manager = UserDatabaseManager(
    base_config={
        "pool_size": 3,        # 사용자당 연결 수 (작게)
        "max_overflow": 2,     # 최대 추가 연결
        "pool_timeout": 30,    # 연결 대기 시간
        "pool_recycle": 1800   # 연결 재생성 주기
    },
    max_engines=1000,          # 최대 엔진 수
    engine_ttl_seconds=3600    # 1시간 후 자동 정리
)
```

### 모니터링
```python
# 통계 확인
stats = manager.get_stats()
print(f"Active engines: {stats['active_engines']}")
print(f"Engines created: {stats['engines_created']}")
print(f"Engines reused: {stats['engines_reused']}")
print(f"Engines cleaned: {stats['engines_cleaned']}")
```

## 주의사항

### 1. DB 생성 자동화
사용자별 DB는 자동 생성되지 않으므로 사용자 가입 시 DB 생성 필요:

```python
async def create_user_database(user_id: str):
    """사용자 DB 생성 (PostgreSQL 예시)"""
    import asyncpg

    conn = await asyncpg.connect(
        host="localhost",
        port=5432,
        user="postgres",
        password="password",
        database="postgres"  # 기본 DB
    )

    db_name = f"kait_user_{user_id}"

    # DB 생성
    await conn.execute(f"CREATE DATABASE {db_name}")

    # 테이블 생성 (Alembic 또는 수동)
    # ...

    await conn.close()
```

### 2. 연결 수 관리
- 10K 사용자 × 5 연결 = 50K 연결 필요
- PostgreSQL max_connections 설정 확인
- PgBouncer 같은 연결 풀러 고려

### 3. 백업 전략
- 사용자별 DB 개별 백업
- 자동화 스크립트 필요

## 테스트

### 부하 테스트
```python
import asyncio
from db_models.user_database import get_user_db_manager

async def test_concurrent_users():
    manager = get_user_db_manager()

    async def user_operation(user_id: str):
        async with manager.get_session(user_id) as db:
            # DB 작업 시뮬레이션
            result = await db.execute("SELECT 1")
            return result

    # 1000명 동시 접속 테스트
    tasks = [user_operation(f"user_{i}") for i in range(1000)]
    results = await asyncio.gather(*tasks)

    print(f"Completed {len(results)} operations")
    print(f"Stats: {manager.get_stats()}")

# 실행
asyncio.run(test_concurrent_users())
```

## 롤백 계획

기존 방식으로 롤백이 필요한 경우:

```python
# 환경변수 변경
USER_DB_STRATEGY=single  # 추가 구현 필요

# 또는 기존 get_db() 사용
from db_models.database import get_db
```

## 결론

사용자별 DB 격리로:
- ✅ 완전한 데이터 격리
- ✅ 10K+ 사용자 지원
- ✅ 보안 강화
- ✅ 성능 예측 가능

단점:
- ⚠️ 관리 복잡도 증가
- ⚠️ 초기 설정 필요
- ⚠️ 백업/복구 복잡