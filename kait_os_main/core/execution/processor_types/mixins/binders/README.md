# KAIT Binders Architecture (Foundation Layer)

> ⚠️ **UNDER CONSTRUCTION (2026-01-20)**
>
> This directory acts as the architectural **socket** for the "Everything is a Tool" philosophy.
> Currently, it contains only the **Base Interface** (`base.py`) and serves as a placeholder for future implementations.
>
> **Do NOT assume full functionality here yet.**

## Concept: Intelligence + World = Tool
Mixins are defined as "Entities that use tools." Binders are the **interpreters** that translate the World (Graph, Session, System) into Tools that the Intelligence can understand.

## Structure (Planned)
- **`base.py`** (✅ Implemented): The abstract contract that all binders must follow.
- **`edge_binder.py`** (🚧 Planned): Translates Graph Topology (`SelectiveEdge`, `CyclicEdge`) into Navigation Tools.
- **`session_binder.py`** (🚧 Planned): Translates World Session Participants into Communication Tools.
- **`function_binder.py`** (🚧 Planned): Wraps standard local functions (deprecated `processor.tools`).

## Usage Strategy
The `RecursionMixin` (Engine) will eventually iterate through registered Binders to:
1.  **Collect**: `get_tools()` from all binders.
2.  **Execute**: Delegate execution to the specific binder when a tool is called.

This decoupling allows the Engine to remain pure while the World capabilities expand infinitely.
