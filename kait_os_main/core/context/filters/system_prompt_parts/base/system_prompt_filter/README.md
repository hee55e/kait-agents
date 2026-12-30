# System Prompt Filter

프로세서 유닛에 정의된 사용자 커스텀 시스템 프롬프트를 컨텍스트에 추가하는 필터입니다.

## 사용법

### 1. ProcessorUnit 생성 시 system_prompt 추가

```python
from kait_sdk import KAITClient
from kait_sdk.models import ProcessorUnitCreate

client = KAITClient()
await client.login(email="your@email.com", password="your_password")

processor = await client.processors.create(
    ProcessorUnitCreate(
        name="My_Custom_AI",
        processor_type="llm",
        config={
            "provider": "google",
            "model": "gemini-2.0-flash-exp",
            "system_prompt": "You are a helpful assistant specialized in Python programming.",
            "temperature": 0.7
        }
    )
)
```

### 2. 자동 적용

System Prompt Filter는 프로세서 유닛 생성 시 **기본 perception_pipeline**에 자동으로 포함됩니다.

기본 필터 순서:
1. **System Prompt Filter** ← 새로 추가됨
2. Pipeline History Filter
3. Corpus Filter
4. Chat History Filter
5. User Prompt Filter

### 3. 동작 방식

- ProcessorUnit의 `config.system_prompt` 필드를 읽어서 컨텍스트 맨 위에 추가
- `system_prompt`가 없거나 빈 문자열이면 아무것도 추가하지 않음
- LLM 타입 프로세서에서 가장 유용함

## 예제

### 간단한 예제

```python
# 프로세서 생성
processor = await client.processors.create(
    ProcessorUnitCreate(
        name="Pirate_AI",
        processor_type="llm",
        config={
            "provider": "google",
            "model": "gemini-2.0-flash-exp",
            "system_prompt": "You are a pirate. Always speak like a pirate, using pirate slang and ending with 'Arrr!'",
            "temperature": 0.9
        }
    )
)

# AI 인스턴스에서 사용
ai = await client.ai_instances.create(
    AIInstanceCreate(
        name="Pirate_Bot",
        description="A bot that talks like a pirate",
        cognitive_pipeline={
            "nodes": {
                "talk": {
                    "type": "llm",
                    "processor_id": str(processor.processor_id)
                }
            },
            "edges": [],
            "entry_node_id": "talk"
        }
    )
)

# 대화
session = await client.world_sessions.create(name="test_session")
async for event in client.conversation.stream(
    ai_instance_id=ai.ai_instance_id,
    message="Hello, what's your name?",
    session_id=session.session_id
):
    if event.event == "text_chunk":
        print(event.data.get('text', ''), end='', flush=True)
```

출력 예시:
```
Ahoy there, matey! They call me Captain Gemini, the swiftest AI on the seven seas! Arrr!
```

## 필터 동작 확인

백엔드 로그에서 다음과 같은 메시지를 확인할 수 있습니다:

```
[SystemPromptFilter] Adding system prompt for processor 'Pirate_AI' (123 chars)
```

## 주의사항

1. **system_prompt는 config 객체 안에 있어야 함**
   ```python
   # ✅ 올바름
   config={
       "provider": "google",
       "system_prompt": "..."
   }

   # ❌ 잘못됨 (config 밖에 있음)
   system_prompt="..."
   ```

2. **기본 perception_pipeline 유지**
   - `perception_pipeline`을 직접 지정하면 기본 필터가 적용되지 않음
   - System Prompt Filter를 사용하려면 `perception_pipeline`을 비워두거나 명시적으로 포함시켜야 함

3. **LLM 타입에만 유효**
   - Tool, Script 등의 non-LLM 프로세서에는 시스템 프롬프트가 의미 없음

## 테스트

테스트 스크립트를 실행하여 동작을 확인할 수 있습니다:

```bash
python automation/test_system_prompt.py
```

## 아키텍처

- **위치**: `kait_os_main/core/context/filters/system_prompt_parts/base/system_prompt_filter/`
- **타입**: `system_prompt` (filter_type)
- **출력 타입**: `system_prompt_parts`
- **우선순위**: 기본 perception_pipeline에서 첫 번째 위치 (가장 높은 우선순위)

## 관련 문서

- [Context Builder Architecture](../../../builder.py)
- [LLM Processor Type](../../../../../execution/processor_types/llm/)
- [ProcessorUnit Schema](../../../../../../schemas/cognitive_architecture.py)
