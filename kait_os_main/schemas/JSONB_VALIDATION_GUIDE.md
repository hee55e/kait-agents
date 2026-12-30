# JSONB Schema Validation System

## 📋 **개요**

KAIT OS의 모든 JSONB 필드에 대한 **타입 안전성**과 **런타임 검증**을 제공하는 Pydantic 기반 스키마 검증 시스템입니다.

### **핵심 원칙**
1. ✅ **명시적 스키마**: 모든 JSONB 필드는 Pydantic BaseModel로 검증
2. ✅ **스키마 버전 관리**: `schema_version` 필드로 마이그레이션 지원
3. ✅ **타입 안전성**: 컴파일 타임 힌트 + 런타임 검증
4. ✅ **하위 호환성**: 기존 데이터 마이그레이션 전략

---

## 🎯 **검증 대상 JSONB 필드**

### **1. ProcessorUnit.config**

프로세서 타입별 설정:

| 타입 | 스키마 클래스 | 필수 필드 |
|------|---------------|-----------|
| **llm** | `LLMProcessorConfig` | `llm_provider` (provider, model) |
| **tool** | `ToolProcessorConfig` | `tool_name` |
| **api** | `APIProcessorConfig` | `url` |
| **base** | `ProcessorConfigBase` | (없음) |

**검증 항목:**
- ✅ `temperature`: 0.0 ~ 2.0 범위
- ✅ `max_tokens`: 양수
- ✅ `retry_count`: 0 ~ 10 범위
- ✅ `url`: http:// 또는 https:// 시작
- ✅ `tool_name`: 비어있지 않은 문자열

**예시:**
```python
# ✅ 올바른 LLM 설정
config = {
    "schema_version": "1.0",
    "llm_provider": {
        "provider": "anthropic",
        "model": "claude-sonnet-4-5-20250929",
        "temperature": 0.7,
        "max_tokens": 4096
    },
    "max_tool_iterations": 200,
    "tool_choice": "auto"
}

# ❌ 잘못된 설정 (temperature > 2.0)
config = {
    "llm_provider": {
        "provider": "openai",
        "model": "gpt-4",
        "temperature": 3.0  # ValueError 발생!
    }
}
```

---

### **2. ProcessorUnit.perception_config**

**스키마**: `PerceptionConfigSchema`

**검증 항목:**
- ✅ `perception_pipeline_enabled`: boolean
- ✅ `filter_configs`: 딕셔너리 (필터별 설정)
- ✅ `timeout_seconds`: 0 ~ 30초 범위 (샌드박스)
- ✅ `max_memory_mb`: 0 ~ 512MB 범위 (샌드박스)

**예시:**
```python
perception_config = {
    "schema_version": "1.0",
    "perception_pipeline_enabled": True,
    "filter_configs": {
        "sandbox": {
            "timeout_seconds": 5.0,
            "allowed_modules": ["math", "json"],
            "max_memory_mb": 128
        }
    }
}
```

---

### **3. AIInstance.cognitive_pipeline**

**스키마**: `CognitivePipelineSchema`

**검증 항목:**
- ✅ `entry_node_id`: nodes에 존재하는 노드 ID
- ✅ `edges.source`: nodes에 존재하는 노드 ID
- ✅ `edges.target`: nodes에 존재하는 노드 ID (선택)
- ✅ **노드 타입별 필수 필드**:
  - `processor` → `processor_id` 필수
  - `llm` → `model` 필수
  - `tool` → `tool_name` 필수
- ✅ **엣지 타입별 필수 필드**:
  - `conditional` → `condition` 필수
  - `selective` → `routes` 필수
  - `parallel` → `targets` 필수
  - `cyclic` → `cycle_strategy` 필수

**예시:**
```python
# ✅ 올바른 파이프라인
pipeline = {
    "schema_version": "1.0",
    "nodes": {
        "node1": {
            "type": "llm",
            "model": "claude-sonnet-4",
            "provider": "anthropic"
        },
        "node2": {
            "type": "tool",
            "tool_name": "bash_executor"
        }
    },
    "edges": [
        {
            "source": "node1",
            "target": "node2",
            "type": "linear"
        }
    ],
    "entry_node_id": "node1"
}

# ❌ 잘못된 파이프라인 (entry_node_id가 nodes에 없음)
pipeline = {
    "nodes": {"node1": {...}},
    "edges": [],
    "entry_node_id": "nonexistent_node"  # ValueError 발생!
}
```

---

### **4. UserTool.definition (UTCP)**

**스키마**: `UTCPToolDefinitionSchema`

**검증 항목:**
- ✅ `name`: 영문자로 시작, 영문자/숫자/언더스코어만 허용
- ✅ `inputs.type`: "object" 고정
- ✅ `tool_provider.provider_type`: 16가지 타입 중 하나
- ✅ `tool_provider.method`: GET/POST/PUT/DELETE/PATCH (HTTP 타입)
- ✅ `tool_provider.timeout_seconds`: 양수

**예시:**
```python
# ✅ 올바른 UTCP 도구
definition = {
    "schema_version": "1.0",
    "name": "weather_api",
    "description": "Get weather information",
    "inputs": {
        "type": "object",
        "properties": {
            "city": {"type": "string"}
        },
        "required": ["city"]
    },
    "tool_provider": {
        "provider_type": "http",
        "url_template": "https://api.weather.com/v1/current",
        "method": "GET"
    }
}

# ❌ 잘못된 도구 이름 (숫자로 시작)
definition = {
    "name": "1invalid_name",  # ValueError 발생!
    ...
}
```

---

## 🔧 **CRUD 통합**

### **자동 검증 지점**

모든 CRUD 함수에서 **자동으로 검증**이 수행됩니다:

| CRUD 함수 | 검증 대상 | 예외 타입 |
|-----------|-----------|-----------|
| `create_processor_unit()` | `config`, `perception_config` | `ValueError` |
| `update_processor_unit()` | `config`, `perception_config` | `ValueError` |
| `create_ai_instance()` | `cognitive_pipeline` | `ValueError` |
| `update_ai_instance()` | `cognitive_pipeline` | `ValueError` |
| `create_user_tool()` | `definition` (UTCP) | `ValueError` |
| `update_user_tool()` | `definition` (UTCP) | `ValueError` |

### **예시: ProcessorUnit 생성**

```python
from crud.crud_cognitive_architecture import create_processor_unit
from schemas.cognitive_architecture import ProcessorUnitCreate

# 1. 잘못된 설정 → 검증 실패
try:
    processor_data = ProcessorUnitCreate(
        name="My LLM Processor",
        processor_type="llm",
        config={
            "llm_provider": {
                "provider": "openai",
                "model": "gpt-4",
                "temperature": 5.0  # ❌ 범위 초과!
            }
        }
    )

    processor = await create_processor_unit(db, user_id, processor_data)
except ValueError as e:
    print(f"Validation error: {e}")
    # Output: "Invalid JSONB configuration: temperature must be between 0 and 2"
```

### **예시: AIInstance 생성**

```python
from crud.crud_cognitive_architecture import create_ai_instance
from schemas.cognitive_architecture import AIInstanceCreate

# 2. 잘못된 파이프라인 → 검증 실패
try:
    ai_data = AIInstanceCreate(
        name="My AI",
        description="Test AI",
        cognitive_pipeline={
            "nodes": {
                "node1": {
                    "type": "processor"
                    # ❌ processor_id 누락!
                }
            },
            "edges": [],
            "entry_node_id": "node1"
        }
    )

    ai_instance = await create_ai_instance(db, user_id, ai_data)
except ValueError as e:
    print(f"Validation error: {e}")
    # Output: "Invalid cognitive pipeline configuration: processor node must have processor_id"
```

---

## 📊 **API 레벨 통합**

### **FastAPI 예외 처리**

CRUD 레이어에서 발생하는 `ValueError`는 API 레이어에서 적절한 HTTP 응답으로 변환됩니다.

**예시: Router**

```python
from fastapi import APIRouter, HTTPException, status
from pydantic import ValidationError

router = APIRouter()

@router.post("/processors")
async def create_processor(
    user_id: UUID,
    processor_data: ProcessorUnitCreate,
    db: AsyncSession = Depends(get_db)
):
    try:
        processor = await create_processor_unit(db, user_id, processor_data)
        await db.commit()
        return processor

    except ValueError as e:
        # JSONB 스키마 검증 실패
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )

    except Exception as e:
        # 기타 예외
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error"
        )
```

**응답 예시:**

```json
// ❌ HTTP 400 Bad Request
{
  "detail": "Invalid JSONB configuration: temperature must be between 0 and 2"
}
```

---

## 🚀 **사용 가이드**

### **1. 새 프로세서 생성 (Frontend)**

**API 요청:**
```json
POST /api/users/{user_id}/processors

{
  "name": "My LLM Processor",
  "processor_type": "llm",
  "config": {
    "schema_version": "1.0",
    "llm_provider": {
      "provider": "anthropic",
      "model": "claude-sonnet-4-5-20250929",
      "temperature": 0.7,
      "max_tokens": 4096
    },
    "max_tool_iterations": 200,
    "streaming_enabled": true
  }
}
```

**검증 성공 → HTTP 200:**
```json
{
  "processor_id": "123e4567-e89b-12d3-a456-426614174000",
  "name": "My LLM Processor",
  "processor_type": "llm",
  "config": { ... }
}
```

**검증 실패 → HTTP 400:**
```json
{
  "detail": "Invalid JSONB configuration: temperature must be between 0 and 2"
}
```

---

### **2. AI 그래프 생성 (Frontend)**

**API 요청:**
```json
POST /api/users/{user_id}/ai-instances

{
  "name": "My AI",
  "description": "Test AI",
  "cognitive_pipeline": {
    "schema_version": "1.0",
    "nodes": {
      "start": {
        "type": "llm",
        "model": "claude-sonnet-4",
        "provider": "anthropic"
      },
      "tool": {
        "type": "tool",
        "tool_name": "bash_executor",
        "tool_config": {"timeout": 30}
      }
    },
    "edges": [
      {
        "source": "start",
        "target": "tool",
        "type": "linear"
      }
    ],
    "entry_node_id": "start"
  }
}
```

---

## 🔄 **스키마 버전 관리**

### **현재 버전**
모든 스키마의 기본 버전: **"1.0"**

### **마이그레이션 전략**

스키마 변경 시 `SchemaVersionMigrator` 사용:

```python
from schemas.jsonb_validation import SchemaVersionMigrator

# 예시: 1.0 → 1.1 마이그레이션
config_dict = {
    "schema_version": "1.0",
    "llm_provider": {...}
}

# 마이그레이션 수행
migrated_config = SchemaVersionMigrator.migrate_processor_config(
    config_dict,
    from_version="1.0",
    to_version="1.1"
)

# 검증
validated = validate_processor_config(migrated_config, "llm")
```

---

## ⚠️ **주의사항**

### **1. Deep Merge 동작**

**ProcessorUnit.config/perception_config 업데이트 시:**
- ✅ 기존 config와 새 config를 `deep_merge` 후 검증
- ✅ 부분 업데이트 지원

**AIInstance.cognitive_pipeline 업데이트 시:**
- ❌ Deep merge 없이 **완전 교체**
- 이유: 노드 삭제 지원 (merge 시 삭제된 노드가 다시 살아나는 문제)

### **2. 검증 순서**

1. **민감 데이터 제거** (`_remove_sensitive_data`)
2. **스키마 검증** (`validate_*`)
3. **데이터베이스 저장**

### **3. 에러 핸들링**

```python
from pydantic import ValidationError

try:
    validated = validate_processor_config(config, "llm")
except ValidationError as e:
    # Pydantic 검증 오류
    print(e.errors())
except ValueError as e:
    # CRUD 레이어에서 발생한 ValueError
    print(str(e))
```

---

## 📈 **성능 고려사항**

### **검증 오버헤드**
- Pydantic 검증은 **빠름** (C 확장 사용)
- 일반적으로 < 1ms (소규모 스키마)

### **캐싱 전략**
- 검증된 스키마는 `.model_dump()`로 딕셔너리 변환 후 저장
- 조회 시 재검증 없음 (데이터베이스 신뢰)

---

## 🧪 **테스트**

### **단위 테스트 실행**

```bash
python workbench/jsonb_validation/test_jsonb_crud_integration.py
```

**결과:**
```
🧪 JSONB Schema Validation CRUD Integration 테스트

======================================================================
✅ Test 1 passed: Valid LLM config
✅ Test 2 passed: Invalid temperature rejected
✅ Test 3 passed: Valid Tool config
✅ Test 4 passed: Missing required field rejected
✅ Test 5 passed: Valid simple pipeline
...
======================================================================
✅ 모든 테스트 통과!
```

---

## 📚 **참고 자료**

- **Pydantic v2 문서**: https://docs.pydantic.dev/2.0/
- **JSONB in PostgreSQL**: https://www.postgresql.org/docs/current/datatype-json.html
- **KAIT Architecture**: `CLAUDE.md`
- **Graph Nodes Guide**: `GRAPH_NODES_GUIDE.md`

---

## 🎓 **FAQ**

### **Q: 기존 데이터는 어떻게 되나요?**
A: 기존 데이터는 스키마 버전이 없으면 **"1.0"**으로 간주됩니다. 마이그레이션 스크립트로 업데이트할 수 있습니다.

### **Q: 검증 없이 저장할 수 있나요?**
A: 아니요. 모든 CRUD 함수는 **필수로** 검증을 수행합니다. 검증을 건너뛸 수 없습니다.

### **Q: 프론트엔드에서 스키마를 어떻게 알 수 있나요?**
A: API 문서 (Swagger/OpenAPI)에서 스키마 정의를 확인할 수 있습니다. 또는 별도의 TypeScript 타입 정의를 제공할 수 있습니다.

### **Q: 스키마 변경 시 하위 호환성은?**
A: `schema_version` 필드로 버전을 추적하고, `SchemaVersionMigrator`로 자동 마이그레이션을 지원합니다.

---

**작성일**: 2025-11-28
**작성자**: KAIT Development Team
