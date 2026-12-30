
# Domain Integration Test & Debugging Guide

This guide explains how to run integration tests for KAIT domains, interpret the trace logs, and map them to the Frontend Debugger.

## 1. Running Integration Tests

Use the `TraceableTestRunner` from the `kait_os_main.domains.sdk` package. It sets up a realistic environment (Mock DB, Real Processors) and captures all events.

```python
# tests/test_integration.py
import asyncio
from kait_os_main.domains.sdk.test_kit import TraceableTestRunner

async def main():
    runner = TraceableTestRunner(domain_name="deep_research")
    
    # Loads .env automatically
    result = await runner.run_workflow(
        workflow_name="loop", 
        initial_input="Your test prompt"
    )

    if result.success:
        print("✅ Success!")
        # Dump trace for debugging
        import json
        with open("trace.json", "w") as f:
            json.dump(result.events, f, indent=2, default=str)
    else:
        print(f"❌ Failed: {result.error}")

if __name__ == "__main__":
    asyncio.run(main())
```

## 2. Analyzing Trace Logs

The generated `trace.json` corresponds directly to the events visualized in KAIT Studio's Debug Panel.

### Key Events

| Event Type | Description | Frontend Representation |
| :--- | :--- | :--- |
| `graph_node_update` | Node status change (running/completed/failed) | Node turns Yellow/Green/Red |
| `processor_start` | Processor execution started | Loading spinner on node block |
| `content_segment` | LLM streaming text generation | Typing effect in output block |
| `node_execution_result` | Final output of a node | Block content update |
| `pipeline_error` | Critical execution failure | Error toast / Red highlight |

### Debugging Common Issues

#### 1. "Node never runs" (No `processor_start`)
*   **Check:** `graph_node_update` (running) -> `pipeline_error`?
*   **Cause:** Connection issue, or strict condition in previous `conditional` edge evaluated to false/default path.
*   **Fix:** Check `dispatcher` logic or edge conditions in `workflow.json`.

#### 2. "Context Missing"
*   **Check:** `_internal_result` data.
*   **Cause:** Node input mapping (`${prev_node.output}`) failed.
*   **Fix:** Verify `input_map` config in `workflow.json` matches the actual output structure of the previous node.

#### 3. "Loop Inifinite"
*   **Check:** `graph_node_update` timestamps.
*   **Cause:** Dispatcher logic isn't reducing the queue.
*   **Fix:** Ensure `pop_next_query` or equivalent logic is correctly updating state in the script node.

## 3. Frontend Traceability Contract

To ensure your domain is fully traceable in KAIT Studio, always follow these rules:

1.  **Use `llm_node` / `tool_node` / `script_node` types:** Do not create custom Python processor classes unless absolutely necessary. The standard types emit standardized start/end events.
2.  **Return JSON-serializable outputs:** From Script Nodes, always return `dict` or `str`. Complex objects break the trace dump.
3.  **Use `input_map` for data flow:** Explicitly declare dependencies in `workflow.json`. Hidden state passing via global variables breaks the "Data Flow" visualization.

## 4. Automated Debug Loop

1. Run `python tests/test_integration.py`
2. Open `deep_research_trace.json` in VS Code.
3. Search for `"level": "ERROR"` or `"status": "failed"`.
4. Fix logic in `processors/*.py` or `workflows/*.json`.
5. Repeat.
