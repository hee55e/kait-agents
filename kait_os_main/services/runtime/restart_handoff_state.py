"""Shared restart handoff state helpers.

This module is intentionally dependency-light so both admin tool handlers and
recursion runtime can reuse the same restart handoff contract.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_RESTART_STATE_ENV = "KAIT_ADMIN_RESTART_STATE_PATH"
_DEFAULT_RESTART_STATE_RELATIVE_PATH = Path("terminal") / "restart_operations.json"
_MAX_RESTART_OPERATION_ITEMS = 200
_RESTART_STATE_SCHEMA_VERSION = "admin_restart_operations.v2"


def _now_utc_iso() -> str:
    return datetime.now(tz=UTC).isoformat()


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def restart_state_path() -> Path:
    configured = str(os.getenv(_RESTART_STATE_ENV) or "").strip()
    if configured:
        path = Path(configured)
    else:
        path = _repo_root() / _DEFAULT_RESTART_STATE_RELATIVE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def load_restart_state() -> dict[str, Any]:
    path = restart_state_path()
    if not path.exists():
        return {"schema_version": _RESTART_STATE_SCHEMA_VERSION, "operations": []}

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError(f"restart state is unreadable: {path}") from exc

    if not isinstance(payload, dict):
        raise RuntimeError("restart state root must be an object")
    if not isinstance(payload.get("operations"), list):
        raise RuntimeError("restart state operations must be an array")
    payload.setdefault("schema_version", _RESTART_STATE_SCHEMA_VERSION)
    return payload


def save_restart_state(state: dict[str, Any]) -> None:
    state["schema_version"] = _RESTART_STATE_SCHEMA_VERSION
    state.setdefault("operations", [])
    operations = state.get("operations")
    if isinstance(operations, list) and len(operations) > _MAX_RESTART_OPERATION_ITEMS:
        state["operations"] = operations[-_MAX_RESTART_OPERATION_ITEMS:]

    path = restart_state_path()
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(path)


def _normalize_optional_binding(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def build_restart_handoff_payload(context: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(context, dict):
        return None

    user_id = _normalize_optional_binding(context.get("user_id"))
    session_id = _normalize_optional_binding(context.get("session_id"))
    ai_instance_id = _normalize_optional_binding(context.get("ai_instance_id") or context.get("current_ai_id"))
    execution_id = _normalize_optional_binding(context.get("execution_id"))
    trace_id = _normalize_optional_binding(
        context.get("trace_id") or context.get("request_id") or context.get("execution_id")
    )

    if not any((user_id, session_id, ai_instance_id, execution_id, trace_id)):
        return None

    return {
        "state": "pending",
        "created_at": _now_utc_iso(),
        "ready_at": None,
        "delivered_at": None,
        "delivery_source": None,
        "delivery_attempts": 0,
        "user_id": user_id,
        "session_id": session_id,
        "ai_instance_id": ai_instance_id,
        "execution_id": execution_id,
        "trace_id": trace_id,
    }


def mark_restart_handoff_ready(operation: dict[str, Any], *, current_pid: int) -> bool:
    handoff = operation.get("handoff")
    if not isinstance(handoff, dict):
        return False

    if _normalize_optional_binding(handoff.get("delivered_at")):
        return False

    state = str(handoff.get("state") or "").strip().lower()
    if state in {"delivered", "consumed"}:
        return False

    handoff["state"] = "boot_observed"
    handoff["ready_at"] = _now_utc_iso()
    handoff["ready_pid"] = int(max(0, int(current_pid)))
    handoff["delivery_attempts"] = int(handoff.get("delivery_attempts") or 0)
    return True


__all__ = [
    "build_restart_handoff_payload",
    "load_restart_state",
    "mark_restart_handoff_ready",
    "restart_state_path",
    "save_restart_state",
]
