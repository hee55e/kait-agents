from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Callable
from uuid import UUID

from kait_os_main.core.runtime.service_ports import create_orchestration_unit_of_work

from .contracts import (
    AdmissionDecision,
    AttemptUsageReceipt,
    AudienceContext,
    BudgetAccountSpec,
    BudgetAccountState,
    LogicalCallContext,
    PricingQuote,
    ProviderPolicySnapshotInput,
    ReservationHandle,
    SettlementReceipt,
)
from .errors import CostControlUnavailableError
from .lifecycle import AttemptLifecycleSnapshot
from .pricing import build_pricing_quote
from .provisioning import observe_budget_account_spec
from .repository import MonetaryCostControlRepository


class MonetaryCostControlService:
    """Bounded-UoW facade for the independent processor-LLM monetary authority."""

    def __init__(
        self,
        *,
        unit_of_work: Any | None = None,
        repository: MonetaryCostControlRepository | None = None,
        now_factory: Callable[[], datetime] | None = None,
        reservation_ttl: timedelta = timedelta(minutes=10),
        reserved_attempt_ttl: timedelta = timedelta(minutes=2),
        invoking_attempt_ttl: timedelta = timedelta(minutes=5),
    ) -> None:
        self._unit_of_work = unit_of_work or create_orchestration_unit_of_work()
        self._repository = repository or MonetaryCostControlRepository()
        self._now_factory = now_factory or (lambda: datetime.now(UTC))
        self._reservation_ttl = reservation_ttl
        self._reserved_attempt_ttl = reserved_attempt_ttl
        self._invoking_attempt_ttl = invoking_attempt_ttl

    def _now(self) -> datetime:
        value = self._now_factory()
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)

    def quote(
        self,
        *,
        provider: str | None,
        model: str,
        prompt_tokens_estimate: int,
        max_output_tokens: int | None,
        output_cap_verified: bool,
        known_surcharge_microusd: int = 0,
        request_conditions: dict[str, Any] | None = None,
    ) -> PricingQuote:
        return build_pricing_quote(
            provider=provider,
            model=model,
            prompt_tokens_estimate=prompt_tokens_estimate,
            max_output_tokens=max_output_tokens,
            output_cap_verified=output_cap_verified,
            known_surcharge_microusd=known_surcharge_microusd,
            request_conditions=request_conditions,
        )

    async def upsert_budget_account(self, spec: BudgetAccountSpec) -> BudgetAccountState:
        async with self._unit_of_work.open("processor.cost_control.budget") as db:
            state = await self._repository.upsert_budget_account(db, spec=spec)
            await db.commit()
            return state

    async def ensure_observe_budget_account(
        self,
        *,
        user_id: UUID,
        at: datetime | None = None,
    ) -> BudgetAccountState:
        """Guarantee this user has a monthly account to record money against.

        RAISES on every real failure — unknown user, unusable existing period,
        unsupported dialect, pool timeout. Request paths must not call this directly;
        they go through ``ObserveAccountProvisioner``, which owns the decision that a
        bookkeeping failure is not the user's problem.

        ``at`` must be the SAME instant later passed to ``open_or_get_reservation``.
        Left to default, the two calls read the clock independently and a request
        that straddles a month boundary provisions July and then looks for August.
        """

        instant = at or self._now()
        spec = observe_budget_account_spec(user_id=user_id, at=instant)
        async with self._unit_of_work.open("processor.cost_control.provision") as db:
            state = await self._repository.ensure_budget_account(db, spec=spec, at=instant)
            await db.commit()
            return state

    async def upsert_provider_policy_snapshot(
        self,
        value: ProviderPolicySnapshotInput,
    ) -> UUID:
        async with self._unit_of_work.open("processor.cost_control.policy") as db:
            snapshot_id = await self._repository.upsert_provider_policy_snapshot(db, value=value)
            await db.commit()
            return snapshot_id

    async def open_or_get_reservation(
        self,
        context: LogicalCallContext,
        *,
        at: datetime | None = None,
    ) -> ReservationHandle:
        """``at`` pins the instant the account is looked up for.

        Callers that provisioned an account first MUST pass the same instant they
        provisioned for. Reading the clock twice makes a request that crosses a month
        boundary between the two calls provision one month and search the next —
        which surfaces as "no active budget account covers the current time" on a
        user whose account was just created, and, on a retry, as a reservation
        idempotency conflict against the previous month's account.
        """

        now = at or self._now()
        expires_at = context.expires_at or (now + self._reservation_ttl)
        async with self._unit_of_work.open("processor.cost_control.reserve") as db:
            account = await self._repository.find_active_budget_account(
                db,
                user_id=context.user_id,
                at=now,
            )
            if account is None:
                raise CostControlUnavailableError(
                    "no active processor_llm_only USD budget account covers the current time"
                )
            handle = await self._repository.open_or_get_reservation(
                db,
                account=account,
                context=context,
                now=now,
                expires_at=expires_at,
            )
            await db.commit()
            return handle

    async def reserve_attempt(
        self,
        handle: ReservationHandle,
        *,
        attempt_ordinal: int,
        attempt_key: str,
        quote: PricingQuote,
        policy_snapshot_id: UUID | None = None,
        audience_context: AudienceContext | None = None,
        require_audience_policy: bool = False,
    ) -> AdmissionDecision:
        now = self._now()
        async with self._unit_of_work.open("processor.cost_control.reserve") as db:
            decision = await self._repository.reserve_attempt(
                db,
                handle=handle,
                attempt_ordinal=attempt_ordinal,
                attempt_key=attempt_key,
                quote=quote,
                now=now,
                lease_expires_at=now + self._reserved_attempt_ttl,
                policy_snapshot_id=policy_snapshot_id,
                audience_context=audience_context,
                require_audience_policy=require_audience_policy,
            )
            await db.commit()
            return decision

    async def mark_invoking(self, attempt_id: UUID) -> None:
        now = self._now()
        async with self._unit_of_work.open("processor.cost_control.mark_invoking") as db:
            await self._repository.mark_invoking(
                db,
                attempt_id=attempt_id,
                now=now,
                lease_expires_at=now + self._invoking_attempt_ttl,
            )
            await db.commit()

    async def heartbeat_attempt(self, attempt_id: UUID) -> bool:
        now = self._now()
        async with self._unit_of_work.open("processor.cost_control.heartbeat") as db:
            updated = await self._repository.heartbeat_attempt(
                db,
                attempt_id=attempt_id,
                now=now,
                lease_expires_at=now + self._invoking_attempt_ttl,
            )
            await db.commit()
            return updated

    async def settle_attempt(
        self,
        attempt_id: UUID,
        *,
        usage: AttemptUsageReceipt | None = None,
        lifecycle_snapshot: AttemptLifecycleSnapshot | None = None,
    ) -> SettlementReceipt:
        if usage is not None and lifecycle_snapshot is not None:
            raise ValueError("provide usage or lifecycle_snapshot, not both")
        effective_usage = usage
        if lifecycle_snapshot is not None:
            if lifecycle_snapshot.attempt_id != attempt_id:
                raise ValueError("lifecycle snapshot belongs to a different attempt")
            effective_usage = lifecycle_snapshot.best_usage
            if effective_usage is None and not lifecycle_snapshot.transport_started:
                effective_usage = AttemptUsageReceipt(quality="not_started")
        now = self._now()
        async with self._unit_of_work.open("processor.cost_control.settle") as db:
            receipt = await self._repository.settle_attempt(
                db,
                attempt_id=attempt_id,
                usage=effective_usage,
                now=now,
            )
            await db.commit()
            return receipt

    async def close_reservation(self, reservation_id: UUID) -> ReservationHandle:
        now = self._now()
        async with self._unit_of_work.open("processor.cost_control.close") as db:
            handle = await self._repository.close_reservation(
                db,
                reservation_id=reservation_id,
                now=now,
            )
            await db.commit()
            return handle

    async def reconcile_stale_attempts(self, *, limit: int = 100) -> list[SettlementReceipt]:
        now = self._now()
        async with self._unit_of_work.open("processor.cost_control.expire.scan") as db:
            attempt_ids = await self._repository.list_stale_attempt_ids(db, now=now, limit=limit)
            await db.commit()

        receipts: list[SettlementReceipt] = []
        for attempt_id in attempt_ids:
            async with self._unit_of_work.open("processor.cost_control.expire") as db:
                try:
                    receipt = await self._repository.settle_attempt(
                        db,
                        attempt_id=attempt_id,
                        usage=None,
                        now=now,
                        require_expired_at=now,
                    )
                except CostControlUnavailableError:
                    await db.rollback()
                    continue
                await db.commit()
                receipts.append(receipt)
        return receipts


__all__ = ["MonetaryCostControlService"]
