# LLMProcessorType Refactoring Plan

Status: legacy/historical plan. Current implementation is already split under `kait_os_main/core/execution/processor_types/llm/`; do not treat removed `llm.py` as current code.

> **Objective**: Deconstruct the monolithic `llm.py` into modular components to support the new Binder Architecture and adhere to the Single Responsibility Principle (SRP).

## 1. Legacy State At Time Of Plan (The Monolith)
- **Removed legacy file**: kait_os_main/core/execution/processor_types/llm/llm.py (~1000 lines; not a current file path)
- **Current owner directory**: `kait_os_main/core/execution/processor_types/llm/`
- **Responsibilities**:
  - Initialization (Handlers, Services)
  - Token Budget Management
  - Context Parsing & History Conversion
  - Tool Binding (Static)
  - Execution Flow (Streaming/Non-streaming)
  - RecursionMixin Integration

## 2. Target Architecture (The Modular Design)

The `llm/` directory will be restructured as follows:

```bash
kait_os_main/core/execution/processor_types/llm/
├── __init__.py           # Exports LLMProcessorType
├── orchestrator.py       # [Main] The Coordinator Class
├── initialization.py     # [Setup] Handler initialization logic
├── budget.py             # [Logic] Token budget enforcement
├── context.py            # [Logic] Context processing & History conversion
├── binding.py            # [Logic] Tool Binding (Static + Dynamic Binders) 👈 New!
├── execution.py          # [Flow] Execution loops (_get_ai_response)
└── manifest.json         # [Config] Processor Manifest
```

## 3. Implementation Steps

### Phase 1: Preparation
1.  Create `REFACTORING_PLAN.md` (This file).
2.  Verify `llm.py` functionality (Ensure tests pass).

### Phase 2: Deconstruction (Splitting `llm.py`)
1.  **`budget.py`**: Move `_enforce_input_token_budget`, `_resolve_input_token_limit`, `_resolve_output_reserve`, `_get_token_cache`.
2.  **`context.py`**: Move `_extract_history_messages_from_context`, `_convert_history_payload_to_messages`.
3.  **`initialization.py`**: Move `_initialize_handlers`, `_ensure_prompt_token_counter`, `_parse_int`.
4.  **`binding.py`**: 
    - Create new module.
    - Implement `bind_tools_with_binders(llm, processor, context)` function.
    - Integrate `BinderRegistry`.
5.  **`execution.py`**: Move `execute`, `stream`, `_get_ai_response`, `_save_execution_log`.

### Phase 3: Orchestration (`orchestrator.py`)
1.  Create `LLMProcessorType` class in `orchestrator.py`.
2.  Inherit from `ProcessorType` and `RecursionMixin`.
3.  Delegate logic to the new modules:
    - `self.budget_manager.enforce(...)`
    - `self.context_manager.extract(...)`
    - `self.tool_binder.bind(...)`

### Phase 4: Integration & Cleanup
1.  Update `__init__.py` to export from `orchestrator.py`.
2.  Delete original `llm.py`.
3.  Run validations.

## 4. Key Improvements
- **Binder Integration**: `binding.py` acts as the dedicated integration point for `EdgeBinder`, `SessionBinder`, etc.
- **Maintainability**: Token logic or Context logic can be modified without touching execution flows.
- **Testability**: Individual components (`budget.py`, `context.py`) can be unit tested easily.
