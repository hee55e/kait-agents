"""Pre-dispatch model-identity and spend guard for hosted custom connections.

Why this exists
---------------
Meta Model API has no spend hard cap: it emails at a threshold and bills the
overage. KAIT's own metering cannot stand in for a cap either — ``metered_call``
records an admission denial on the attempt row but the call body still runs, and
metering ships disabled (``KAIT_LLM_METERING`` defaults to ``0``). So the only
place a request can actually be stopped is here, before it leaves the process.

What it enforces, per canonical base URL, from a versioned policy file:

1. **Model identity allowlist.** The same key opens ``muse-wonder-1.0`` (57x the
   price) and ``muse-spark-1.3`` (18x). A wrong model ID is the largest financial
   risk this connection carries, and it is not the kind of mistake an alert
   catches before the bill.
2. **Daily estimated-value cap.** A conservative pre-charge that treats
   ``max_tokens`` as the output size, so it over-estimates and stops early rather
   than late. The ledger tracks estimated list-price value, not billed amount —
   during a free window nothing is billed, and the number is still a truthful
   ceiling on what the same traffic would cost.
3. **Expiry.** The free window ends. Past it the connection is denied until the
   Owner edits ``expires_at``; that edit is the re-approval.

A base URL with no policy entry is a no-op, so unrelated connections keep their
existing behaviour exactly.

Single-writer assumption: one backend process owns the ledger. Writes are atomic
(``os.replace``) and serialized by a module lock, which is enough for that case
and deliberately not a distributed lock.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from kait_os_main.core.system.path_provider import get_app_data_root

POLICY_PATH_ENV = "KAIT_MANAGED_CUSTOM_GUARD_POLICY"
LEDGER_PATH_ENV = "KAIT_MANAGED_CUSTOM_GUARD_LEDGER"
DEFAULT_POLICY_PATH = Path(__file__).absolute().parents[2] / "config" / "managed_custom_guard_policies.json"
LEDGER_FILENAME = "managed_custom_guard_ledger.json"
LEDGER_RETAIN_DAYS = 7

_LOCK = threading.Lock()
_policy_cache: tuple[str, float, dict[str, Any]] | None = None


class ManagedCustomSpendError(ValueError):
    """Stable, input-free denial. Never carries the prompt, key or body."""


def _policy_path() -> Path:
    override = os.getenv(POLICY_PATH_ENV)
    return Path(override).expanduser() if override else DEFAULT_POLICY_PATH


def _ledger_path() -> Path:
    override = os.getenv(LEDGER_PATH_ENV)
    if override:
        return Path(override).expanduser()
    return get_app_data_root() / LEDGER_FILENAME


def _load_policy() -> dict[str, Any]:
    """Read the policy file, reusing the parse while its mtime is unchanged."""
    global _policy_cache
    path = _policy_path()
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return {}
    if _policy_cache is not None and _policy_cache[0] == str(path) and _policy_cache[1] == stamp:
        return _policy_cache[2]
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # A malformed policy must not silently become "no policy": that would turn
        # the guard off exactly when someone is editing it. Fail closed instead.
        raise ManagedCustomSpendError("The custom connection guard policy is unreadable.") from None
    connections = document.get("connections") if isinstance(document, dict) else None
    if not isinstance(connections, dict):
        raise ManagedCustomSpendError("The custom connection guard policy is unreadable.")
    _policy_cache = (str(path), stamp, connections)
    return connections


def policy_for(base_url: str) -> dict[str, Any] | None:
    """The policy governing one canonical base URL, or None when ungoverned."""
    entry = _load_policy().get(base_url)
    return entry if isinstance(entry, dict) else None


def _utc_day(now: datetime) -> str:
    return now.astimezone(UTC).strftime("%Y-%m-%d")


def _read_ledger(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": 1, "days": {}}
    if not isinstance(document, dict) or not isinstance(document.get("days"), dict):
        return {"version": 1, "days": {}}
    return document


def _write_ledger(path: Path, document: dict[str, Any]) -> None:
    cutoff = datetime.now(UTC) - timedelta(days=LEDGER_RETAIN_DAYS)
    days = {
        key: value
        for key, value in document.get("days", {}).items()
        if key >= cutoff.strftime("%Y-%m-%d")
    }
    payload = json.dumps({"version": 1, "days": days}, ensure_ascii=True, sort_keys=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    temporary.write_text(payload, encoding="utf-8")
    os.replace(temporary, path)


def _prompt_tokens_estimate(body: dict[str, Any]) -> int:
    """Rough prompt size from the request itself: ~4 characters per token."""
    characters = 0
    messages = body.get("messages")
    if isinstance(messages, list):
        for message in messages:
            if isinstance(message, dict):
                content = message.get("content")
                if isinstance(content, str):
                    characters += len(content)
                elif isinstance(content, list):
                    characters += len(json.dumps(content, ensure_ascii=True))
    tools = body.get("tools")
    if isinstance(tools, list):
        characters += len(json.dumps(tools, ensure_ascii=True))
    return max(characters // 4, 0)


def _estimate_usd(policy: dict[str, Any], model: str, body: dict[str, Any]) -> float:
    pricing = (policy.get("pricing") or {}).get(model)
    if not isinstance(pricing, dict):
        # Priced-unknown is a denial, not a zero: an unpriced model on a governed
        # connection is exactly the case where the cap would silently not apply.
        raise ManagedCustomSpendError("The requested model has no guard pricing.")
    input_rate = float(pricing.get("input_per_mtok") or 0.0)
    output_rate = float(pricing.get("output_per_mtok") or 0.0)
    prompt_tokens = _prompt_tokens_estimate(body)
    max_output = body.get("max_tokens") or body.get("max_completion_tokens") or 0
    try:
        max_output_tokens = max(int(max_output), 0)
    except (TypeError, ValueError):
        max_output_tokens = 0
    if max_output_tokens == 0:
        # No declared output bound means the provider may generate to its own
        # ceiling; charge that ceiling so the cap cannot be dodged by omitting it.
        max_output_tokens = int(policy.get("assumed_max_output_tokens") or 0)
    return (prompt_tokens * input_rate + max_output_tokens * output_rate) / 1_000_000


def _parse_expiry(policy: dict[str, Any]) -> datetime | None:
    raw = policy.get("expires_at")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ManagedCustomSpendError("The custom connection guard expiry is invalid.") from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def enforce(base_url: str, body: bytes | None, *, now: datetime | None = None) -> None:
    """Admit or deny one already-rendered request. Raises to deny.

    Called from the guarded client's request hook, so a raise happens before any
    socket is opened.
    """
    policy = policy_for(base_url)
    if policy is None:
        return

    instant = now or datetime.now(UTC)
    expiry = _parse_expiry(policy)
    if expiry is not None and instant >= expiry:
        raise ManagedCustomSpendError(
            "This connection's approval window has ended; the Owner must extend the policy."
        )

    if not isinstance(body, (bytes, bytearray)) or not body:
        # Cannot read the model, so cannot verify identity. Deny rather than admit
        # an unverifiable request on a governed connection.
        raise ManagedCustomSpendError("The guarded request body is unavailable.")

    try:
        payload = json.loads(bytes(body).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ManagedCustomSpendError("The guarded request body is unavailable.") from None
    if not isinstance(payload, dict):
        raise ManagedCustomSpendError("The guarded request body is unavailable.")

    model = payload.get("model")
    allowed = policy.get("allowed_models")
    if not isinstance(allowed, list) or not allowed:
        raise ManagedCustomSpendError("The custom connection guard has no model allowlist.")
    if not isinstance(model, str) or model not in allowed:
        raise ManagedCustomSpendError(
            "The requested model is not on this connection's allowlist."
        )

    estimate = _estimate_usd(policy, model, payload)
    raw_cap = policy.get("daily_estimated_usd")
    if raw_cap is None:
        return
    try:
        cap = float(raw_cap)
    except (TypeError, ValueError):
        raise ManagedCustomSpendError("The custom connection guard budget is invalid.") from None

    path = _ledger_path()
    day = _utc_day(instant)
    with _LOCK:
        document = _read_ledger(path)
        entry = document["days"].get(day)
        entry = entry if isinstance(entry, dict) else {}
        spent = float(entry.get("estimated_usd") or 0.0)
        calls = int(entry.get("calls") or 0)
        if spent + estimate > cap:
            raise ManagedCustomSpendError(
                "This connection has reached its daily estimated-value cap."
            )
        document["days"][day] = {
            "estimated_usd": round(spent + estimate, 6),
            "calls": calls + 1,
        }
        _write_ledger(path, document)


def reset_policy_cache() -> None:
    """Drop the parsed policy. For tests and for an Owner policy edit."""
    global _policy_cache
    _policy_cache = None


__all__ = [
    "DEFAULT_POLICY_PATH",
    "LEDGER_PATH_ENV",
    "ManagedCustomSpendError",
    "POLICY_PATH_ENV",
    "enforce",
    "policy_for",
    "reset_policy_cache",
]
