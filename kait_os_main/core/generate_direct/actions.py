from __future__ import annotations

# Actions exposed to the default assistant-facing GENERATE tool surface.
# Binding-set mutation is intentionally excluded from this list; those actions
# remain implemented for connector settings/admin flows.
GENERATE_RUN_ACTIONS: tuple[str, ...] = (
    "run",
    "capabilities",
    "resolve",
)

GENERATE_BINDING_ADMIN_ACTIONS: tuple[str, ...] = (
    "list_binding_sets",
    "get_binding_set",
    "upsert_binding_set",
    "delete_binding_set",
    "activate_binding_set",
)

GENERATE_TASK_ACTIONS: tuple[str, ...] = (
    "get_task",
    "list_tasks",
    "wait_task",
    "cancel_task",
    "retry_task",
)

# Backward-compatible dispatch-only task actions. These remain callable for
# legacy/settings integrations but are intentionally hidden from the default
# assistant-facing action enum; public callers should use get_task/wait_task
# with options.mark_seen=true instead.
GENERATE_LEGACY_TASK_ACTIONS: tuple[str, ...] = (
    "mark_task_seen",
)

GENERATE_PUBLIC_ACTIONS: tuple[str, ...] = GENERATE_RUN_ACTIONS + GENERATE_TASK_ACTIONS
GENERATE_SETTINGS_ACTIONS: tuple[str, ...] = ("capabilities", "list_engine_options") + GENERATE_BINDING_ADMIN_ACTIONS

# Full handler/service dispatch surface. Do not use this tuple as the default
# model-facing action enum; use GENERATE_PUBLIC_ACTIONS for that contract.
GENERATE_DISPATCH_ACTIONS: tuple[str, ...] = (
    GENERATE_RUN_ACTIONS
    + ("list_engine_options",)
    + GENERATE_BINDING_ADMIN_ACTIONS
    + GENERATE_TASK_ACTIONS
    + GENERATE_LEGACY_TASK_ACTIONS
)

# Backward-compatible public alias used by manifest-contract tests and callers
# that need the default assistant-facing action enum.
GENERATE_ACTIONS: tuple[str, ...] = GENERATE_PUBLIC_ACTIONS
