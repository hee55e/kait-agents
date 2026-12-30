from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from sqlalchemy import select, text

_RESTART_DISPATCH_LOCK_ENV = "KAIT_ADMIN_RESTART_DISPATCH_LOCK_PATH"
_DEFAULT_RESTART_DISPATCH_LOCK_RELATIVE_PATH = Path("terminal") / "restart_dispatch.lock"
_RESTART_DISPATCH_LOCK_TTL_SECONDS = 180
_RESTART_DISPATCH_LOCK_TTL_ENV = "KAIT_ADMIN_RESTART_DISPATCH_LOCK_TTL_SECONDS"
_SUPERVISOR_RESTART_COMMAND_SOURCE = "env_supervisor"
_ACTIVE_RESTART_STATUSES = {
    "",
    "admission_fenced",
    "dispatching",
    "dispatched",
    "awaiting_post_restart",
}

_RESTART_STATE_ADMISSION_LOCK_KEY = "kait.execution_state.admission.v1"
_MANAGED_RESTART_ACTIVE_SLOT = 1

# Fence reasons that clear themselves: the durable managed-restart fence ends
# when the operation completes, and both the file dispatch lock and the DB
# advisory lock are released by the process that holds them. A recovery pass
# that meets one of these is simply early, so it must defer quietly and retry
# on the next pass instead of reporting a failure. Reasons that do NOT clear on
# their own (corrupt lock state, unsupported dialect, unverifiable durable
# operation) stay hard errors: retrying them forever would hide a real defect.
TRANSIENT_ADMISSION_FENCE_REASONS = frozenset(
    {
        "managed_restart_operation_fenced",
        "restart_admission_fenced",
        "restart_admission_db_fenced",
    }
)

logger = logging.getLogger(__name__)


class RestartAdmissionBlockedError(RuntimeError):
    """Raised when a global restart fence blocks new execution admission."""

    def __init__(self, detail: dict[str, Any]):
        self.detail = dict(detail)
        reason = str(self.detail.get("reason") or "restart_admission_blocked")
        super().__init__(reason)


class RestartStateAdmissionLock:
    """Dedicated transaction retaining the exclusive admission gate through dispatch."""

    def __init__(self, db: Any):
        self.db = db
        self._released = False

    async def release(self) -> bool:
        if self._released:
            return False
        self._released = True
        released_cleanly = True
        try:
            await self.db.rollback()
        except Exception as exc:  # pragma: no cover - close remains the lock-release fallback
            released_cleanly = False
            logger.warning("[RestartAdmission] exclusive gate rollback failed: %s", exc)
        try:
            await self.db.close()
        except Exception as exc:  # pragma: no cover - process teardown remains fail-closed
            released_cleanly = False
            logger.warning("[RestartAdmission] exclusive gate session close failed: %s", exc)
        return released_cleanly


def _dialect_name(resource: Any) -> str:
    bind = getattr(resource, "bind", None)
    if bind is None:
        get_bind = getattr(resource, "get_bind", None)
        if callable(get_bind):
            bind = get_bind()
    if bind is None:
        bind = resource
    return str(getattr(getattr(bind, "dialect", None), "name", "") or "").strip().lower()


async def _active_managed_restart_operations(db: Any) -> list[Any]:
    from kait_os_main.db_models.managed_restart_operation import (
        ManagedRestartOperation,
    )

    result = await db.execute(
        select(ManagedRestartOperation)
        .where(ManagedRestartOperation.active_slot == _MANAGED_RESTART_ACTIVE_SLOT)
        .limit(2)
    )
    return list(result.scalars().all())


def _managed_restart_operation_detail(operation: Any) -> dict[str, Any]:
    return {
        "blocked": True,
        "reason": "managed_restart_operation_fenced",
        "operation_id": str(getattr(operation, "operation_id", "") or "") or None,
        "request_id": str(getattr(operation, "request_id", "") or "") or None,
        "admission_generation": getattr(operation, "admission_generation", None),
        "status": str(getattr(operation, "status", "") or "") or None,
        "lock": restart_admission_fence_snapshot().get("lock"),
    }


async def assert_managed_restart_operation_admission_open(db: Any) -> None:
    """Reject admission when a committed durable managed-restart fence is active."""

    try:
        active_operations = await _active_managed_restart_operations(db)
    except Exception as exc:
        raise RestartAdmissionBlockedError(
            {
                "blocked": True,
                "reason": "managed_restart_operation_verification_required",
                "error": str(exc) or exc.__class__.__name__,
                "lock": restart_admission_fence_snapshot().get("lock"),
            }
        ) from exc
    if len(active_operations) > 1:
        raise RestartAdmissionBlockedError(
            {
                "blocked": True,
                "reason": "managed_restart_operation_verification_required",
                "error": "multiple_active_managed_restart_operations",
                "active_operation_count": len(active_operations),
                "lock": restart_admission_fence_snapshot().get("lock"),
            }
        )
    if active_operations:
        active_operation = active_operations[0]
        try:
            from kait_os_main.services.execution.managed_restart_operation_service import (
                ManagedRestartOperationSnapshot,
                validate_managed_restart_operation_snapshot,
            )

            validate_managed_restart_operation_snapshot(
                ManagedRestartOperationSnapshot.from_model(active_operation)
            )
        except Exception as exc:
            raise RestartAdmissionBlockedError(
                {
                    "blocked": True,
                    "reason": "managed_restart_operation_verification_required",
                    "operation_id": str(getattr(active_operation, "operation_id", "") or "") or None,
                    "error": str(exc) or exc.__class__.__name__,
                    "lock": restart_admission_fence_snapshot().get("lock"),
                }
            ) from exc
        raise RestartAdmissionBlockedError(
            _managed_restart_operation_detail(active_operation)
        )


async def acquire_execution_state_create_admission(db: Any) -> None:
    """Acquire the producer gate, then re-check the host restart fence before insert."""

    dialect = _dialect_name(db)
    if dialect in {"postgresql", "postgres"}:
        result = await db.execute(
            text(
                "SELECT pg_try_advisory_xact_lock_shared("
                "hashtextextended(:lock_key, 0))"
            ),
            {"lock_key": _RESTART_STATE_ADMISSION_LOCK_KEY},
        )
        if not bool(result.scalar()):
            detail = restart_admission_fence_snapshot()
            detail["blocked"] = True
            detail["reason"] = "restart_admission_db_fenced"
            raise RestartAdmissionBlockedError(detail)
    elif dialect == "sqlite":
        await db.execute(text("UPDATE execution_states SET updated_at = updated_at WHERE 0"))
    else:
        raise RestartAdmissionBlockedError(
            {
                "blocked": True,
                "reason": "restart_admission_db_serialization_unsupported",
                "dialect": dialect or None,
                "lock": restart_admission_fence_snapshot().get("lock"),
            }
        )
    await assert_managed_restart_operation_admission_open(db)
    assert_execution_admission_open()


async def acquire_restart_state_admission_lock(
    *,
    session_factory: Any = None,
    engine: Any = None,
    timeout_seconds: float = 10.0,
) -> RestartStateAdmissionLock:
    """Drain earlier producers and retain the exclusive transaction through dispatch."""

    if session_factory is None:
        from kait_os_main.db_models import database

        if engine is None:
            session_factory = database.AsyncSessionLocal
        else:
            from sqlalchemy.ext.asyncio import AsyncSession

            session_factory = lambda: AsyncSession(bind=engine, expire_on_commit=False)
    db = session_factory()
    dialect = _dialect_name(db)
    try:
        if dialect in {"postgresql", "postgres"}:
            timeout_ms = max(1, int(max(0.001, float(timeout_seconds)) * 1000))
            await db.execute(text(f"SET LOCAL lock_timeout = '{timeout_ms}ms'"))
            await db.execute(
                text(
                    "SELECT pg_advisory_xact_lock("
                    "hashtextextended(:lock_key, 0))"
                ),
                {"lock_key": _RESTART_STATE_ADMISSION_LOCK_KEY},
            )
        elif dialect == "sqlite":
            await db.execute(text("UPDATE execution_states SET updated_at = updated_at WHERE 0"))
        else:
            raise RuntimeError(
                "managed restart state-admission serialization is unsupported "
                f"for dialect {dialect or 'unknown'}"
            )
        return RestartStateAdmissionLock(db)
    except BaseException:
        try:
            await db.rollback()
        finally:
            await db.close()
        raise


def restart_dispatch_lock_path() -> Path:
    configured = str(os.getenv(_RESTART_DISPATCH_LOCK_ENV) or "").strip()
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[2] / _DEFAULT_RESTART_DISPATCH_LOCK_RELATIVE_PATH


def _restart_dispatch_lock_ttl_seconds() -> int:
    try:
        parsed = int(os.getenv(_RESTART_DISPATCH_LOCK_TTL_ENV) or _RESTART_DISPATCH_LOCK_TTL_SECONDS)
    except (TypeError, ValueError):
        parsed = _RESTART_DISPATCH_LOCK_TTL_SECONDS
    return max(30, min(parsed, 3600))


def _coerce_epoch_seconds(raw_value: Any) -> float | None:
    try:
        parsed = float(raw_value)
    except (TypeError, ValueError):
        return None
    if parsed <= 0:
        return None
    return parsed


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True
    return True


def _is_restart_dispatch_lock_stale(payload: dict[str, Any]) -> bool:
    source = str(payload.get("source") or "").strip().lower()
    status = str(payload.get("status") or "").strip().lower()
    if source == _SUPERVISOR_RESTART_COMMAND_SOURCE and status == "verification_required":
        from uuid import UUID

        token = str(payload.get("token") or "").strip()
        operation_id = str(payload.get("operation_id") or "").strip()
        try:
            UUID(token)
            UUID(operation_id)
        except (TypeError, ValueError):
            return True
        return False

    created_epoch = _coerce_epoch_seconds(payload.get("created_at_epoch"))
    if created_epoch is None:
        return True
    if (time.time() - created_epoch) >= _restart_dispatch_lock_ttl_seconds():
        return True

    if source == _SUPERVISOR_RESTART_COMMAND_SOURCE and status in _ACTIVE_RESTART_STATUSES:
        return False

    try:
        owner_pid = int(payload.get("owner_pid") or 0)
    except (TypeError, ValueError):
        owner_pid = 0
    return owner_pid > 0 and not _is_pid_alive(owner_pid)


def restart_admission_fence_snapshot() -> dict[str, Any]:
    path = restart_dispatch_lock_path()
    if not path.exists():
        return {
            "blocked": False,
            "reason": None,
            "lock": None,
        }

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {
            "blocked": True,
            "reason": "restart_admission_lock_state_corrupt",
            "lock": None,
        }
    if not isinstance(payload, dict):
        return {
            "blocked": True,
            "reason": "restart_admission_lock_state_corrupt",
            "lock": None,
        }
    if _is_restart_dispatch_lock_stale(payload):
        return {
            "blocked": False,
            "reason": "restart_admission_lock_stale",
            "lock": payload,
        }
    return {
        "blocked": True,
        "reason": "restart_admission_fenced",
        "lock": payload,
    }


def transient_admission_fence_reason(detail: Any) -> str | None:
    """Return the self-clearing fence reason in ``detail``, or None."""

    if not isinstance(detail, dict):
        return None
    reason = str(detail.get("reason") or "").strip()
    return reason if reason in TRANSIENT_ADMISSION_FENCE_REASONS else None


def assert_execution_admission_open() -> None:
    snapshot = restart_admission_fence_snapshot()
    if bool(snapshot.get("blocked")):
        raise RestartAdmissionBlockedError(snapshot)


__all__ = [
    "RestartAdmissionBlockedError",
    "RestartStateAdmissionLock",
    "acquire_restart_state_admission_lock",
    "assert_execution_admission_open",
    "assert_managed_restart_operation_admission_open",
    "TRANSIENT_ADMISSION_FENCE_REASONS",
    "transient_admission_fence_reason",
    "acquire_execution_state_create_admission",
    "restart_admission_fence_snapshot",
    "restart_dispatch_lock_path",
]
