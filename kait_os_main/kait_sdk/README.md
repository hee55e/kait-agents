# KAIT SDK

Python SDK for interacting with the KAIT AI Operating System.

## What's New (v0.3.2)

- Backend-only resources added: Execution, Viewport, Memory, Binding, Graph Generation
- Endpoint contract audit script (`devtools/endpoint_audit.py`)
- Pipeline control aligned with `/api/pipeline/control/*`
- Obsolete vision endpoints and deprecated user_tools module removed
- Examples slimmed to core workflows

## Installation

```bash
pip install httpx pydantic
```

For development:
```bash
# monorepo 루트(현재 저장소)에서 실행할 때
export PYTHONPATH="$PWD:$PYTHONPATH"
```

## Authentication Notes

- Core API (`/api/v1/*`): `email/password` login 또는 `token` 사용
- OpenAI-compatible API (`/v1/*`): `api_key` (`kait_dev_*` / `kait_live_*`) 사용

## Quick Start (Async)

```python
import asyncio
from kait_sdk import KAITClient, ProcessorBuilder
from kait_sdk.models import AIInstanceCreate

async def main():
    async with KAITClient(
        base_url="http://localhost:8000",
        email="user@example.com",
        password="password"
    ) as client:
        processor = await client.processors.create(
            ProcessorBuilder("llm")
            .set_name("GPT-4 Assistant")
            .set_model("gpt-4")
            .set_temperature(0.7)
            .build()
        )

        from kait_sdk.builders import create_simple_graph
        ai_instance = await client.ai_instances.create(
            AIInstanceCreate(
                name="My AI",
                cognitive_pipeline=create_simple_graph(processor.processor_id)
            )
        )

        response = await client.conversation.chat(
            ai_instance_id=ai_instance.ai_instance_id,
            message="Hello!"
        )
        print(response.ai_message)

asyncio.run(main())
```

## Backward Compatibility

The old API still works via compatibility layer:

```python
# Old way (still works)
processor = await client.create_processor(...)
response = await client.chat(...)

# New way (recommended)
processor = await client.processors.create(...)
response = await client.conversation.chat(...)
```

## Sync Usage

```python
from kait_sdk import SyncKAITClient, ProcessorBuilder, create_simple_graph

client = SyncKAITClient(base_url="http://localhost:8000")
client.login("user@example.com", "password")

processor = client.create_processor(...)
ai_instance = client.create_ai_instance(...)
response = client.chat(...)

client.close()
```

## Streaming Chat

```python
async for event in client.chat_stream(
    ai_instance_id=ai_instance_id,
    message="Tell me a story"
):
    if event.event == "llm_token":
        print(event.data["token"], end="", flush=True)
```

## Pipeline Control (Manual/Auto)

```python
# Switch to manual control
await client.pipeline.set_control_mode(
    session_id=session_id,
    mode="manual",
    control_levels={"tool_calls": True}
)

# Approve checkpoint decision
await client.pipeline.send_decision(
    session_id=session_id,
    action="continue"
)
```

## Backend Resources (Execution/Viewport/Memory/Binding/Graph-Gen)

```python
from kait_sdk.models import (
    BindingFillRequest,
    ExecutionStartRequest,
    GenerateGraphRequest,
    GraphSearchRequest,
    SessionCreateRequest,
)

# Execution (async graph run)
start = await client.execution.start(
    ExecutionStartRequest(
        ai_instance_id=ai_instance_id,
        user_message="Run the graph"
    )
)
status = await client.execution.get_status(start.execution_id)

# Memory search
results = await client.memory.search_graphs(GraphSearchRequest(query="summarize logs"))

# Binding AI fill
fill = await client.binding.fill(
    BindingFillRequest(
        intent="Click the login button",
        viewport_id="viewport-123",
        viewport_type="browser"
    )
)

# Graph generation
graph = await client.graph_generation.generate(
    GenerateGraphRequest(description="Summarize uploaded PDFs")
)

# Viewport sessions
slots = await client.viewport.list_slots()
session = await client.viewport.create_session(SessionCreateRequest(slot_type="terminal"))
```

## Examples

See `kait_sdk/examples/README.md` for runnable examples.

## Dev / Contract Check

```bash
python3 kait_os_main/kait_sdk/devtools/endpoint_audit.py
```

The audit is expected to fail if the SDK surface references nonexistent backend routes or if backend endpoints inside the existing SDK-owned surface are not exposed by the SDK.
