from __future__ import annotations

import asyncio
from dataclasses import dataclass
from functools import partial
from typing import Any, Awaitable, Callable

from kait_os_main.core.common.tool_result_normalizer import project_tool_result_public_payload

from .common import _error, _project_summary_view, _with_action_metadata
from .plan_contract import PLAN_VISIBLE_ACTIONS, normalize_plan_action
from .scope import _build_scope_key, _extract_bindings, _merge_context
from .dispatcher_actions import (
    PlanCallable,
    _action_add_todo,
    _action_advance,
    _action_batch_update,
    _action_clear,
    _action_complete_step,
    _action_get,
    _action_goal,
    _action_progress,
    _action_set,
    _action_toggle_todo,
    _action_update,
    _action_update_step,
)

ActionHandler = Callable[[], Awaitable[dict[str, Any]]]

_MUTATING_ACTIONS = {
    "set",
    "append",
    "goal",
    "update",
    "progress",
    "update_step",
    "complete_step",
    "advance",
    "batch_update",
    "add_todo",
    "toggle_todo",
    "clear",
}


@dataclass
class _RefCountedLock:
    lock: asyncio.Lock
    ref_count: int = 0


_SCOPE_LOCKS: dict[str, _RefCountedLock] = {}
_SCOPE_LOCKS_GUARD = asyncio.Lock()


async def _acquire_scope_lock(scope_key: str) -> asyncio.Lock:
    async with _SCOPE_LOCKS_GUARD:
        wrapper = _SCOPE_LOCKS.get(scope_key)
        if wrapper is None:
            wrapper = _RefCountedLock(asyncio.Lock())
            _SCOPE_LOCKS[scope_key] = wrapper
        wrapper.ref_count += 1
        lock = wrapper.lock
    try:
        await lock.acquire()
    except BaseException:
        # A cancelled waiter never reaches dispatch's release finally. Drop its
        # reference without releasing the lock still owned by another mutation.
        async with _SCOPE_LOCKS_GUARD:
            wrapper.ref_count -= 1
            if wrapper.ref_count <= 0 and _SCOPE_LOCKS.get(scope_key) is wrapper:
                _SCOPE_LOCKS.pop(scope_key, None)
        raise
    return lock


async def _release_scope_lock(scope_key: str, lock: asyncio.Lock) -> None:
    lock.release()
    async with _SCOPE_LOCKS_GUARD:
        wrapper = _SCOPE_LOCKS.get(scope_key)
        if wrapper is not None:
            wrapper.ref_count -= 1
            if wrapper.ref_count <= 0:
                _SCOPE_LOCKS.pop(scope_key, None)


def _is_mutating_action(action: str) -> bool:
    return action in _MUTATING_ACTIONS


def _resolve_dispatch_scope_key(ctx: "DispatchContext") -> str | None:
    context = _merge_context(ctx._context)
    bindings = _extract_bindings(
        context,
        session_id=ctx.session_id,
        ai_instance_id=ctx.ai_instance_id,
        execution_id=ctx.execution_id,
    )
    return _build_scope_key(ctx.scope, bindings, ctx.selector)


@dataclass(frozen=True)
class DispatchContext:
    action: str
    scope: str
    session_id: str | None
    ai_instance_id: str | None
    execution_id: str | None
    selector: str | None
    title: str | None
    steps: list[Any] | str | None
    plan_text: str | None
    current_step_index: int | None
    target: dict[str, Any] | None
    step_id: str | None
    step_index: int | None
    status: str | None
    text: str | None
    notes: str | None
    refs: list[str] | str | None
    mode: str | None
    step_metadata: dict[str, Any] | None
    step_updates: list[Any] | None
    todo_updates: list[Any] | None
    todos: list[Any] | None
    todo_id: str | None
    todo_index: int | None
    done: bool | None
    priority: str | None
    due_date: str | None
    metadata: dict[str, Any] | None
    metadata_mode: str | None
    goal_action: str | None
    objective: str | None
    goal_id: str | None
    goal_status: str | None
    token_budget: int | None
    tokens_used: int | None
    time_used_seconds: float | int | str | None
    goal_metadata: dict[str, Any] | None
    chained_goal: dict[str, Any] | None
    auto_next: bool
    return_plan: bool | None
    view: str | None
    allow_index: bool
    if_version: int | None
    _context: dict[str, Any] | None
    get_plan_fn: PlanCallable
    set_plan_fn: PlanCallable
    update_plan_step_fn: PlanCallable
    batch_update_plan_fn: PlanCallable
    add_todo_item_fn: PlanCallable
    toggle_todo_item_fn: PlanCallable
    clear_plan_fn: PlanCallable


@dataclass(frozen=True)
class RuntimeContext:
    requested_action: str
    canonical_action: str
    return_plan: bool
    common_kwargs: dict[str, Any]

    @property
    def response_action(self) -> str:
        return self.requested_action or self.canonical_action


def _normalize_action(action: str) -> str:
    _, normalized_action = normalize_plan_action(action or "get")
    return normalized_action or "get"


def _build_common_kwargs(
    *,
    scope: str,
    session_id: str | None,
    ai_instance_id: str | None,
    execution_id: str | None,
    selector: str | None,
    _context: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "scope": scope,
        "session_id": session_id,
        "ai_instance_id": ai_instance_id,
        "execution_id": execution_id,
        "selector": selector,
        "_context": _context,
    }


def _build_runtime(ctx: DispatchContext) -> RuntimeContext:
    requested_action = (ctx.action or "get").strip().lower() or "get"
    canonical_action = _normalize_action(requested_action)
    resolved_return_plan = _resolve_return_plan(canonical_action, ctx.return_plan)
    common_kwargs = _build_common_kwargs(
        scope=ctx.scope,
        session_id=ctx.session_id,
        ai_instance_id=ctx.ai_instance_id,
        execution_id=ctx.execution_id,
        selector=ctx.selector,
        _context=ctx._context,
    )
    return RuntimeContext(
        requested_action=requested_action,
        canonical_action=canonical_action,
        return_plan=resolved_return_plan,
        common_kwargs=common_kwargs,
    )


def _resolve_return_plan(action: str, return_plan: bool | None) -> bool:
    if isinstance(return_plan, bool):
        return return_plan
    return action == "get"


def _build_plan_handlers(ctx: DispatchContext, rt: RuntimeContext) -> dict[str, ActionHandler]:
    set_common = {
        "action": rt.response_action,
        "canonical_action": rt.canonical_action,
        "return_plan": rt.return_plan,
        "set_plan_fn": ctx.set_plan_fn,
        "common_kwargs": rt.common_kwargs,
        "steps": ctx.steps,
        "plan_text": ctx.plan_text,
        "title": ctx.title,
        "current_step_index": ctx.current_step_index,
        "todos": ctx.todos,
        "metadata": ctx.metadata,
        "metadata_mode": ctx.metadata_mode,
        "if_version": ctx.if_version,
        "chained_goal": ctx.chained_goal,
    }
    return {
        "get": partial(
            _action_get,
            action=rt.response_action,
            canonical_action=rt.canonical_action,
            return_plan=rt.return_plan,
            view=ctx.view,
            get_plan_fn=ctx.get_plan_fn,
            common_kwargs=rt.common_kwargs,
        ),
        "set": partial(
            _action_set,
            **set_common,
            replace=True,
            event_name="plan_replaced",
            change_mode="all",
        ),
        "append": partial(
            _action_set,
            **set_common,
            replace=False,
            event_name="plan_appended",
            change_mode="append",
        ),
        "goal": partial(
            _action_goal,
            action=rt.response_action,
            canonical_action=rt.canonical_action,
            return_plan=rt.return_plan,
            common_kwargs=rt.common_kwargs,
            goal_action=ctx.goal_action,
            objective=ctx.objective,
            goal_id=ctx.goal_id,
            goal_status=ctx.goal_status,
            token_budget=ctx.token_budget,
            tokens_used=ctx.tokens_used,
            time_used_seconds=ctx.time_used_seconds,
            notes=ctx.notes,
            goal_metadata=ctx.goal_metadata,
            view=ctx.view,
            if_version=ctx.if_version,
        ),
    }


def _build_step_handlers(ctx: DispatchContext, rt: RuntimeContext) -> dict[str, ActionHandler]:
    return {
        "update_step": partial(
            _action_update_step,
            action=rt.response_action,
            canonical_action=rt.canonical_action,
            return_plan=rt.return_plan,
            update_plan_step_fn=ctx.update_plan_step_fn,
            common_kwargs=rt.common_kwargs,
            target=ctx.target,
            step_id=ctx.step_id,
            step_index=ctx.step_index,
            allow_index=ctx.allow_index,
            text=ctx.text,
            status=ctx.status,
            notes=ctx.notes,
            refs=ctx.refs,
            step_metadata=ctx.step_metadata,
            if_version=ctx.if_version,
        ),
        "update": partial(
            _action_update,
            action=rt.response_action,
            canonical_action=rt.canonical_action,
            return_plan=rt.return_plan,
            update_plan_step_fn=ctx.update_plan_step_fn,
            batch_update_plan_fn=ctx.batch_update_plan_fn,
            toggle_todo_item_fn=ctx.toggle_todo_item_fn,
            common_kwargs=rt.common_kwargs,
            target=ctx.target,
            step_id=ctx.step_id,
            step_index=ctx.step_index,
            todo_id=ctx.todo_id,
            todo_index=ctx.todo_index,
            allow_index=ctx.allow_index,
            text=ctx.text,
            status=ctx.status,
            notes=ctx.notes,
            refs=ctx.refs,
            done=ctx.done,
            priority=ctx.priority,
            due_date=ctx.due_date,
            step_metadata=ctx.step_metadata,
            step_updates=ctx.step_updates,
            todo_updates=ctx.todo_updates,
            current_step_index=ctx.current_step_index,
            if_version=ctx.if_version,
        ),
        "progress": partial(
            _action_progress,
            action=rt.response_action,
            canonical_action=rt.canonical_action,
            return_plan=rt.return_plan,
            get_plan_fn=ctx.get_plan_fn,
            update_plan_step_fn=ctx.update_plan_step_fn,
            batch_update_plan_fn=ctx.batch_update_plan_fn,
            common_kwargs=rt.common_kwargs,
            target=ctx.target,
            step_id=ctx.step_id,
            step_index=ctx.step_index,
            allow_index=ctx.allow_index,
            current_step_index=ctx.current_step_index,
            notes=ctx.notes,
            progress_mode=ctx.mode,
            refs=ctx.refs,
            if_version=ctx.if_version,
        ),
        "complete_step": partial(
            _action_complete_step,
            action=rt.response_action,
            canonical_action=rt.canonical_action,
            return_plan=rt.return_plan,
            get_plan_fn=ctx.get_plan_fn,
            update_plan_step_fn=ctx.update_plan_step_fn,
            batch_update_plan_fn=ctx.batch_update_plan_fn,
            common_kwargs=rt.common_kwargs,
            target=ctx.target,
            step_id=ctx.step_id,
            step_index=ctx.step_index,
            allow_index=ctx.allow_index,
            current_step_index=ctx.current_step_index,
            notes=ctx.notes,
            refs=ctx.refs,
            auto_next=False,
            if_version=ctx.if_version,
        ),
        "advance": partial(
            _action_advance,
            action=rt.response_action,
            canonical_action=rt.canonical_action,
            return_plan=rt.return_plan,
            get_plan_fn=ctx.get_plan_fn,
            update_plan_step_fn=ctx.update_plan_step_fn,
            batch_update_plan_fn=ctx.batch_update_plan_fn,
            common_kwargs=rt.common_kwargs,
            target=ctx.target,
            step_id=ctx.step_id,
            step_index=ctx.step_index,
            allow_index=ctx.allow_index,
            current_step_index=ctx.current_step_index,
            notes=ctx.notes,
            refs=ctx.refs,
            if_version=ctx.if_version,
        ),
    }


def _build_batch_handlers(ctx: DispatchContext, rt: RuntimeContext) -> dict[str, ActionHandler]:
    return {
        "batch_update": partial(
            _action_batch_update,
            action=rt.response_action,
            canonical_action=rt.canonical_action,
            return_plan=rt.return_plan,
            batch_update_plan_fn=ctx.batch_update_plan_fn,
            common_kwargs=rt.common_kwargs,
            step_updates=ctx.step_updates,
            todo_updates=ctx.todo_updates,
            current_step_index=ctx.current_step_index,
            allow_index=ctx.allow_index,
            if_version=ctx.if_version,
        ),
    }


def _build_todo_handlers(ctx: DispatchContext, rt: RuntimeContext) -> dict[str, ActionHandler]:
    return {
        "add_todo": partial(
            _action_add_todo,
            action=rt.response_action,
            canonical_action=rt.canonical_action,
            return_plan=rt.return_plan,
            add_todo_item_fn=ctx.add_todo_item_fn,
            common_kwargs=rt.common_kwargs,
            text=ctx.text,
            todo_id=ctx.todo_id,
            done=ctx.done,
            priority=ctx.priority,
            due_date=ctx.due_date,
            notes=ctx.notes,
            if_version=ctx.if_version,
        ),
        "toggle_todo": partial(
            _action_toggle_todo,
            action=rt.response_action,
            canonical_action=rt.canonical_action,
            return_plan=rt.return_plan,
            toggle_todo_item_fn=ctx.toggle_todo_item_fn,
            common_kwargs=rt.common_kwargs,
            target=ctx.target,
            todo_id=ctx.todo_id,
            todo_index=ctx.todo_index,
            allow_index=ctx.allow_index,
            done=ctx.done,
            if_version=ctx.if_version,
        ),
        "clear": partial(
            _action_clear,
            action=rt.response_action,
            canonical_action=rt.canonical_action,
            return_plan=rt.return_plan,
            clear_plan_fn=ctx.clear_plan_fn,
            common_kwargs=rt.common_kwargs,
            if_version=ctx.if_version,
        ),
    }


def _build_handlers(ctx: DispatchContext, rt: RuntimeContext) -> dict[str, ActionHandler]:
    handlers: dict[str, ActionHandler] = {}
    handlers.update(_build_plan_handlers(ctx, rt))
    handlers.update(_build_step_handlers(ctx, rt))
    handlers.update(_build_batch_handlers(ctx, rt))
    handlers.update(_build_todo_handlers(ctx, rt))
    return handlers


_SUPPORTED_ACTIONS = sorted(PLAN_VISIBLE_ACTIONS)


def _unsupported_action(requested_action: str, canonical_action: str, return_plan: bool) -> dict[str, Any]:
    payload = _error("plan", f"unsupported action: {requested_action}")
    payload["error_code"] = "unsupported_action"
    payload["hint"] = f"Available actions: {', '.join(_SUPPORTED_ACTIONS)}"
    payload["allowed_actions"] = _SUPPORTED_ACTIONS
    result = _with_action_metadata(
        payload,
        action=requested_action,
        canonical_action=canonical_action,
        return_plan=return_plan,
    )
    projected = project_tool_result_public_payload(result)
    return projected if isinstance(projected, dict) else result


async def dispatch_plan_action(
    *,
    action: str,
    scope: str,
    session_id: str | None,
    ai_instance_id: str | None,
    execution_id: str | None,
    selector: str | None,
    title: str | None,
    steps: list[Any] | str | None,
    plan_text: str | None,
    current_step_index: int | None,
    target: dict[str, Any] | None,
    step_id: str | None,
    step_index: int | None,
    status: str | None,
    text: str | None,
    notes: str | None,
    refs: list[str] | str | None,
    mode: str | None,
    step_metadata: dict[str, Any] | None,
    step_updates: list[Any] | None,
    todo_updates: list[Any] | None,
    todos: list[Any] | None,
    todo_id: str | None,
    todo_index: int | None,
    done: bool | None,
    priority: str | None,
    due_date: str | None,
    metadata: dict[str, Any] | None,
    metadata_mode: str | None,
    goal_action: str | None,
    objective: str | None,
    goal_id: str | None,
    goal_status: str | None,
    token_budget: int | None,
    tokens_used: int | None,
    time_used_seconds: float | int | str | None,
    goal_metadata: dict[str, Any] | None,
    chained_goal: dict[str, Any] | None,
    auto_next: bool,
    return_plan: bool | None,
    view: str | None,
    allow_index: bool,
    if_version: int | None,
    _context: dict[str, Any] | None,
    get_plan_fn: PlanCallable,
    set_plan_fn: PlanCallable,
    update_plan_step_fn: PlanCallable,
    batch_update_plan_fn: PlanCallable,
    add_todo_item_fn: PlanCallable,
    toggle_todo_item_fn: PlanCallable,
    clear_plan_fn: PlanCallable,
) -> dict[str, Any]:
    ctx = DispatchContext(
        action=action,
        scope=scope,
        session_id=session_id,
        ai_instance_id=ai_instance_id,
        execution_id=execution_id,
        selector=selector,
        title=title,
        steps=steps,
        plan_text=plan_text,
        current_step_index=current_step_index,
        target=target,
        step_id=step_id,
        step_index=step_index,
        status=status,
        text=text,
        notes=notes,
        refs=refs,
        mode=mode,
        step_metadata=step_metadata,
        step_updates=step_updates,
        todo_updates=todo_updates,
        todos=todos,
        todo_id=todo_id,
        todo_index=todo_index,
        done=done,
        priority=priority,
        due_date=due_date,
        metadata=metadata,
        metadata_mode=metadata_mode,
        goal_action=goal_action,
        objective=objective,
        goal_id=goal_id,
        goal_status=goal_status,
        token_budget=token_budget,
        tokens_used=tokens_used,
        time_used_seconds=time_used_seconds,
        goal_metadata=goal_metadata,
        chained_goal=chained_goal,
        auto_next=auto_next,
        return_plan=return_plan,
        view=view,
        allow_index=allow_index,
        if_version=if_version,
        _context=_context,
        get_plan_fn=get_plan_fn,
        set_plan_fn=set_plan_fn,
        update_plan_step_fn=update_plan_step_fn,
        batch_update_plan_fn=batch_update_plan_fn,
        add_todo_item_fn=add_todo_item_fn,
        toggle_todo_item_fn=toggle_todo_item_fn,
        clear_plan_fn=clear_plan_fn,
    )
    rt = _build_runtime(ctx)

    handlers = _build_handlers(ctx, rt)
    handler = handlers.get(rt.canonical_action)
    if handler is None:
        return _unsupported_action(rt.requested_action, rt.canonical_action, rt.return_plan)

    if not _is_mutating_action(rt.canonical_action):
        result = await handler()
        return _project_summary_view(result, view=ctx.view, return_plan=rt.return_plan)

    scope_key = _resolve_dispatch_scope_key(ctx)
    if not scope_key:
        result = await handler()
        return _project_summary_view(result, view=ctx.view, return_plan=rt.return_plan)

    lock = await _acquire_scope_lock(scope_key)
    try:
        result = await handler()
    finally:
        await _release_scope_lock(scope_key, lock)

    return _project_summary_view(result, view=ctx.view, return_plan=rt.return_plan)
