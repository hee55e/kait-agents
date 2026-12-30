"""Monthly budget accounts, provisioned on the way to an LLM call.

A settlement receipt cannot exist without an attempt, an attempt without a
reservation, and a reservation without an active budget account covering the moment
of the call (``open_or_get_reservation`` raises ``CostControlUnavailableError``
otherwise). So the account is the row money is recorded against, and a call made
while none exists leaves no rated record — its cost can afterwards only be
RE-computed against whatever the rate card says later.

WHAT THIS MODULE DOES
---------------------
* ``month_bounds`` / ``observe_budget_account_spec`` — pure: the UTC calendar month
  containing an instant, and the spec for a recording-only account in it.
* ``ObserveAccountProvisioner`` — the hot-path wrapper: memoizes the per-month
  result and converts every failure into ``None``. It is the only thing here that
  may be called from a request path.

WHAT IT DOES NOT DO
-------------------
``ensure_observe_budget_account`` on the service RAISES: unknown user (foreign key),
unsupported SQL dialect, pool timeout, and a period conflict are all real conditions
and it reports them. Provisioning is on the path to a user's LLM call, so something
must decide that a bookkeeping failure is not the user's problem — that decision is
``ObserveAccountProvisioner``'s, made in one place, where it can also be logged.
Callers on a request path must use the provisioner, never the service method.

ENFORCEMENT IS NOT DECIDED HERE
-------------------------------
A new account is created in ``observe`` with no limits, which admits every attempt —
including one whose quote could not be priced (``bypassed_observe``) — and still
settles it into a receipt. But when the user already had an account, its enforcement
policy is CARRIED FORWARD rather than reset: a monthly budget the owner configured
in July must not evaporate at 00:00 on August 1st because a provisioner ran first.
Turning enforcement on or off stays the owner's decision, made through
``upsert_budget_account``.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from .contracts import BudgetAccountSpec, BudgetAccountState

logger = logging.getLogger("kait_os_main.core.cost_control.provisioning")

# The account's period is a UTC CALENDAR MONTH, matching the
# ``uq_cost_budget_account_user_period_currency`` (user_id, period_key, currency)
# identity and the ``String(7)`` period_key column.
PERIOD_KEY_FORMAT = "%Y-%m"


def month_bounds(at: datetime) -> tuple[str, datetime, datetime]:
    """The UTC calendar month containing ``at``, as (period_key, start, end).

    ``end`` is exclusive, matching ``find_active_budget_account``'s
    ``period_start <= at < period_end`` and the ``period_start < period_end`` check
    constraint, so a boundary instant belongs to exactly one month.
    """

    at_utc = at.astimezone(UTC) if at.tzinfo is not None else at.replace(tzinfo=UTC)
    start = datetime(at_utc.year, at_utc.month, 1, tzinfo=UTC)
    if at_utc.month == 12:
        end = datetime(at_utc.year + 1, 1, 1, tzinfo=UTC)
    else:
        end = datetime(at_utc.year, at_utc.month + 1, 1, tzinfo=UTC)
    return start.strftime(PERIOD_KEY_FORMAT), start, end


def observe_budget_account_spec(*, user_id: UUID, at: datetime) -> BudgetAccountSpec:
    """The recording-only monthly account spec for one user.

    ``enforcement_effective_at`` is the period start, not a future date: the observe
    branch of ``_reserve_account`` requires ``enforcement_effective_at <= now`` before
    it will move a hold onto the account.
    """

    period_key, period_start, period_end = month_bounds(at)
    return BudgetAccountSpec(
        user_id=user_id,
        period_key=period_key,
        period_start=period_start,
        period_end=period_end,
        enforcement_effective_at=period_start,
        enforcement_mode="observe",
        soft_limit_microusd=None,
        hard_limit_microusd=None,
        # Only read on the `hard` branch. Left at the conservative default so whoever
        # turns enforcement on opts into estimated pricing deliberately.
        allow_estimated_pricing=False,
        coverage_scope="processor_llm_only",
        currency="USD",
    )


class _EnsuresAccounts(Protocol):
    async def ensure_observe_budget_account(
        self, *, user_id: UUID, at: datetime | None = ...
    ) -> BudgetAccountState: ...


class ObserveAccountProvisioner:
    """Hot-path provisioning: memoized, and never raises.

    Two properties the request path needs and the service deliberately does not have:

    * **Fail-open.** Every exception becomes ``None`` and a log line. A user's LLM
      call must not die because bookkeeping could not open a row — including on the
      failure modes that are NOT ``CostControlError`` subclasses (a foreign-key
      violation from a deleted user, a pool timeout, an unsupported dialect).
      ``None`` means "no receipt is possible for this call", which the caller
      surfaces rather than swallows.
    * **Memoized.** The account changes at most once per user per month, but without
      a cache this opens a transaction on every single LLM call. Only SUCCESS is
      cached, and only under (user_id, period_key), so a new month or a failed
      attempt re-runs. The cache is per-process and bounded; losing it costs one
      extra query.
    """

    def __init__(self, service: _EnsuresAccounts, *, max_entries: int = 4096) -> None:
        self._service = service
        self._max_entries = max_entries
        self._seen: dict[tuple[str, str], BudgetAccountState] = {}

    def _remember(self, key: tuple[str, str], state: BudgetAccountState) -> None:
        if len(self._seen) >= self._max_entries:
            # Bounded, not LRU: this is a correctness-neutral cache, so the cheapest
            # eviction that cannot grow without limit is the right one.
            self._seen.clear()
        self._seen[key] = state

    def forget(self, *, user_id: UUID | None = None) -> None:
        """Drop cached state — after the owner changes a budget, or in tests."""

        if user_id is None:
            self._seen.clear()
            return
        prefix = str(user_id)
        for key in [key for key in self._seen if key[0] == prefix]:
            del self._seen[key]

    async def ensure(self, *, user_id: UUID, at: datetime) -> BudgetAccountState | None:
        """The account covering ``at``, or ``None`` when one could not be opened."""

        key = (str(user_id), month_bounds(at)[0])
        cached = self._seen.get(key)
        if cached is not None:
            return cached
        try:
            state = await self._service.ensure_observe_budget_account(user_id=user_id, at=at)
        except Exception as exc:  # noqa: BLE001 — see class docstring: fail open, loudly.
            logger.warning(
                "[cost_control] budget account unavailable for user=%s period=%s: %s: %s",
                user_id,
                key[1],
                type(exc).__name__,
                exc,
            )
            return None
        self._remember(key, state)
        return state


def carried_forward_policy(previous: Any | None) -> dict[str, Any] | None:
    """The enforcement policy a new month should inherit from the user's last account.

    Returns ``None`` when there is nothing to inherit, in which case the caller uses
    the recording-only defaults. Only the POLICY fields travel — never balances,
    never the period. ``enforcement_effective_at`` is deliberately excluded: it is
    an instant inside the month it was set for, and copying it forward would date
    the new account's enforcement to a moment already past in a way the owner never
    stated. The new period's start is used instead.
    """

    if previous is None:
        return None
    return {
        "enforcement_mode": previous.enforcement_mode,
        "soft_limit_microusd": previous.soft_limit_microusd,
        "hard_limit_microusd": previous.hard_limit_microusd,
        "allow_estimated_pricing": bool(previous.allow_estimated_pricing),
    }


__all__ = [
    "PERIOD_KEY_FORMAT",
    "ObserveAccountProvisioner",
    "carried_forward_policy",
    "month_bounds",
    "observe_budget_account_spec",
]
