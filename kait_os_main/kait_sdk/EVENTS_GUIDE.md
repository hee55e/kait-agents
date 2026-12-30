# KAIT SDK Events Guide

KAIT SDK는 Server-Sent Events (SSE)를 통해 실시간 스트리밍을 제공합니다. 이 가이드는 각 이벤트 타입과 데이터 구조를 설명합니다.

## 📋 목차

- [기본 사용법](#기본-사용법)
- [이벤트 타입](#이벤트-타입)
  - [Tool Events](#tool-events)
  - [Thinking Events](#thinking-events)
  - [Pipeline Events](#pipeline-events)
  - [Processor Events](#processor-events)
  - [Streaming Events](#streaming-events)
- [예제 코드](#예제-코드)

## 기본 사용법

### 이벤트 스트림 처리

```python
from kait_sdk import KAITClient
from kait_sdk.models import SSEEvent, ToolCallEventData, ThinkingEventData

client = KAITClient(token="your_jwt_token")

async for event in client.conversation.stream(
    ai_instance_id="ai_id",
    session_id="session_id",
    message="Hello"
):
    # 이벤트 타입 확인
    if event.event == "tool_call":
        # 타입 안전한 데이터 접근
        tool_name = event.data.get("tool_name")
        arguments = event.data.get("arguments", {})
        print(f"🔧 {tool_name}: {arguments}")

    elif event.event == "thinking":
        content = event.data.get("content", "")
        print(f"💭 {content}")

    elif event.event == "intermediate_token":
        content = event.data.get("content", "")
        print(content, end="", flush=True)
```

### 타입 힌트 사용

```python
from kait_sdk.models import (
    SSEEvent,
    ToolCallEventData,
    ToolResultEventData,
    ThinkingEventData
)
from typing import cast

async for event in stream:
    if event.event == "tool_call":
        # 타입 캐스팅으로 IDE 자동완성 지원
        data = cast(ToolCallEventData, event.data)
        print(f"Tool: {data['tool_name']}")
        print(f"Arguments: {data['arguments']}")
```

## 이벤트 타입

### Tool Events

#### `tool_call`

도구가 호출될 때 발생하는 이벤트입니다.

**데이터 구조:**
```python
{
    "step": int,                      # 프로세서 스텝 번호
    "processor_name": str,            # 프로세서 이름
    "tool_name": str,                 # 도구 이름
    "arguments": Dict[str, Any],      # 도구 입력 파라미터 (표준)
    "tool_args": Dict[str, Any],      # 도구 입력 파라미터 (하위 호환성)
    "tool_call_id": str,              # 도구 호출 ID
    "recursion_id": str | None        # 재귀 세션 ID (선택)
}
```

**예제:**
```python
if event.event == "tool_call":
    tool_name = event.data["tool_name"]
    arguments = event.data["arguments"]

    print(f"🔧 {tool_name}")
    print(f"Arguments: {arguments}")
```

**표시 권장사항:**
- **터미널/Discord (접기 불가능)**: 도구 이름만 표시
- **Web UI (접기 가능)**: arguments를 `<details>` 태그로 접어서 표시

#### `tool_result`

도구 실행이 완료되었을 때 발생하는 이벤트입니다.

**데이터 구조:**
```python
{
    "step": int,
    "processor_name": str,
    "tool_name": str,
    "result": str,                    # 도구 실행 결과 (전체)
    "result_summary": str,            # 결과 요약
    "output_summary": str,            # 출력 요약
    "arguments": Dict[str, Any],      # 참조용 입력 파라미터
    "tool_call_id": str,
    "contains_image": bool | None,    # 이미지 포함 여부
    "recursion_id": str | None
}
```

**예제:**
```python
if event.event == "tool_result":
    result = event.data["result"]

    # 웹 UI: 접기 가능한 경우만 표시
    if supports_collapsible:
        print(f"📤 Result: {result}")
    # 터미널/Discord: 표시하지 않음 (너무 길어질 수 있음)
```

### Thinking Events

#### `thinking`

o1 모델 등에서 추론 과정을 스트리밍할 때 발생하는 이벤트입니다.

**데이터 구조:**
```python
{
    "content": str,                   # 추론 내용
    "step": int | None                # 프로세서 스텝 번호 (선택)
}
```

**예제:**
```python
if event.event == "thinking":
    content = event.data.get("content", "")

    # 짧게 표시 (200자 제한 권장)
    if len(content) > 200:
        content = content[:200] + "..."

    print(f"💭 {content}")
```

**표시 권장사항:**
- 전체 내용을 표시하면 너무 길어질 수 있으므로, 200자 정도로 제한
- 또는 상태 표시만 하고 내용은 생략 가능 (예: "💭 Thinking...")

#### `reasoning_start` / `reasoning_end`

추론 모드의 시작과 종료를 나타냅니다.

**데이터 구조:**
```python
{
    "step": int
}
```

### Pipeline Events

#### `pipeline_start`

파이프라인 실행이 시작될 때 발생합니다.

**데이터 구조:**
```python
{
    "pipeline_id": str,
    "total_steps": int,
    "ai_instance_name": str | None
}
```

#### `pipeline_complete`

파이프라인 실행이 완료될 때 발생합니다.

**데이터 구조:**
```python
{
    "session_id": str | None,
    "final_response": Any | None
}
```

**예제:**
```python
if event.event == "pipeline_complete":
    session_id = event.data.get("session_id")

    # 세션 ID 저장 (다음 메시지에 사용)
    if session_id:
        self.session_id = session_id
```

### Processor Events

#### `processor_start`

프로세서 실행이 시작될 때 발생합니다.

**데이터 구조:**
```python
{
    "step": int,
    "processor_name": str,
    "processor_type": str,            # "llm", "tool", etc.
    "total_steps": int | None,
    "show_reasoning": bool | None,    # 추론 과정 표시 여부
    "reasoning_effort": str | None    # "low", "medium", "high"
}
```

#### `processor_output`

프로세서가 출력을 생성할 때 발생합니다.

**데이터 구조:**
```python
{
    "step": int,
    "output": Any,                    # 프로세서 출력 (delta 포함 가능)
    "processor_name": str | None,
    "node_id": str | None
}
```

**Delta 구조 (output.delta):**
```python
{
    "type": str,                      # "text", "image", "audio", "video"
    "text": str | None,               # 텍스트 델타
    "image": Dict | None,             # 이미지 델타 (url, alt_text)
    "audio": Dict | None,             # 오디오 델타 (url, duration)
    "video": Dict | None              # 비디오 델타 (url, duration)
}
```

**예제:**
```python
if event.event == "processor_output":
    output = event.data.get("output", {})

    # Delta 처리
    if isinstance(output, dict) and "delta" in output:
        delta = output["delta"]
        delta_type = delta.get("type")

        if delta_type == "text":
            text = delta.get("text", "")
            print(text, end="", flush=True)

        elif delta_type == "image":
            image_data = delta.get("image", {})
            image_url = image_data.get("url")
            print(f"\n🖼️ Image: {image_url}")
```

#### `processor_complete`

프로세서 실행이 완료될 때 발생합니다. 메타데이터를 포함합니다.

**데이터 구조:**
```python
{
    "step": int,
    "processor_name": str,
    "execution_time_ms": float,       # 실행 시간 (밀리초)
    "execution_time_s": float,        # 실행 시간 (초)
    "input_tokens": int | None,       # 입력 토큰 수
    "output_tokens": int | None,      # 출력 토큰 수
    "total_tokens": int | None,       # 총 토큰 수
    "tokens_per_second": float | None,# 초당 토큰 수
    "thinking_time_ms": float | None, # 추론 시간 (밀리초)
    "node_id": str | None
}
```

**예제:**
```python
if event.event == "processor_complete":
    exec_time = event.data.get("execution_time_s", 0)
    total_tokens = event.data.get("total_tokens", 0)
    tps = event.data.get("tokens_per_second", 0)

    print(f"\n⏱️ {exec_time:.2f}s | {total_tokens} tokens | {tps:.1f} tok/s")
```

### Streaming Events

#### `intermediate_token`

LLM이 토큰을 스트리밍할 때 발생합니다.

**데이터 구조:**
```python
{
    "content": str,                   # 토큰 내용
    "step": int | None,
    "index": int | None
}
```

**예제:**
```python
if event.event == "intermediate_token":
    content = event.data.get("content", "")
    print(content, end="", flush=True)
```

#### `final_chunk`

스트리밍의 마지막 청크입니다.

**데이터 구조:**
```python
{
    "content": str,
    "step": int | None,
    "finish_reason": str | None       # "stop", "length", etc.
}
```

## 예제 코드

### 기본 메시지 스트리밍

```python
from kait_sdk import KAITClient

client = KAITClient(token="your_jwt_token")

async for event in client.conversation.stream(
    ai_instance_id="ai_id",
    session_id="session_id",
    message="Hello"
):
    # 텍스트 스트리밍
    if event.event == "intermediate_token":
        print(event.data["content"], end="", flush=True)

    # 도구 사용
    elif event.event == "tool_call":
        tool_name = event.data["tool_name"]
        print(f"\n\n🔧 {tool_name}\n")

    # 완료
    elif event.event == "pipeline_complete":
        print("\n✅ Complete")
```

### Discord 봇

```python
async def handle_message(message):
    accumulated_text = ""

    async for event in client.conversation.stream(...):
        # Thinking 표시
        if event.event == "thinking":
            content = event.data.get("content", "")[:200]
            accumulated_text += f"\n\n💭 *{content}*\n\n"

        # 도구 사용 (이름만)
        elif event.event == "tool_call":
            tool_name = event.data["tool_name"]
            accumulated_text += f"\n\n🔧 `{tool_name}`\n\n"

        # 텍스트 스트리밍
        elif event.event == "processor_output":
            output = event.data.get("output", {})
            if isinstance(output, dict) and "delta" in output:
                delta = output["delta"]
                if delta.get("type") == "text":
                    accumulated_text += delta.get("text", "")

        # Discord 메시지 업데이트
        await message.edit(content=accumulated_text)
```

### Web UI (접기 가능)

```javascript
eventSource.addEventListener('message', (e) => {
    const { event, data } = JSON.parse(e.data);

    switch (event) {
        case 'tool_call':
            const args = JSON.stringify(data.arguments);
            addMessage(`
                🔧 ${data.tool_name}
                <details>
                    <summary>📥 Arguments</summary>
                    <pre>${args}</pre>
                </details>
            `);
            break;

        case 'tool_result':
            const result = JSON.stringify(data.result);
            addMessage(`
                <details>
                    <summary>📤 Result</summary>
                    <pre>${result}</pre>
                </details>
            `);
            break;
    }
});
```

## 플랫폼별 표시 권장사항

| 플랫폼 | Thinking | Tool Name | Arguments | Result |
|--------|----------|-----------|-----------|--------|
| **터미널/CLI** | ✅ (200자 제한) | ✅ | ❌ | ❌ |
| **Discord** | ✅ (200자 제한) | ✅ | ❌ | ❌ |
| **Web UI** | ✅ | ✅ | ✅ (접기) | ✅ (접기) |

**이유:**
- 터미널과 Discord는 접기 기능이 없어서 긴 내용을 표시하면 가독성이 떨어집니다
- Web UI는 `<details>` 태그로 접을 수 있으므로 상세 정보를 포함해도 괜찮습니다

## TypeScript 타입 정의

TypeScript를 사용하는 경우, 다음과 같이 타입을 정의할 수 있습니다:

```typescript
interface ToolCallEvent {
    event: 'tool_call';
    data: {
        step: number;
        processor_name: string;
        tool_name: string;
        arguments: Record<string, any>;
        tool_call_id: string;
        recursion_id?: string;
    };
}

interface ThinkingEvent {
    event: 'thinking';
    data: {
        content: string;
        step?: number;
    };
}

type SSEEvent = ToolCallEvent | ThinkingEvent | ...;
```

## 추가 정보

- 모든 이벤트 스키마: `kait_sdk/models/event_schemas.py`
- 이벤트 타입 열거형: `kait_sdk/models/enums.py`
- 예제 코드: `kait_sdk/examples/`
