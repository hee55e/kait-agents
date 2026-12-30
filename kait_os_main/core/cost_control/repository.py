from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Mapping
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.cost_control import (
    CostBudgetAccount,
    CostProviderAttempt,
    CostProviderPolicySnapshot,
    CostReservation,
    CostSettlementReceipt,
)

from .audience import evaluate_audience_policy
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
from .errors import (
    CostControlConflictError,
    CostControlUnavailableError,
    CostSettlementInvariantError,
)
from .pricing import settlement_microusd
from .provisioning import carried_forward_policy


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _same_uuid(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return left is right
    return str(left) == str(right)


def _json_dict(value: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return dict(value) if value is not None else None


def _usage_snapshot(usage: AttemptUsageReceipt) -> dict[str, Any]:
    return {
        "quality": usage.quality,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cached_tokens": usage.cached_tokens,
        "cache_creation_tokens": usage.cache_creation_tokens,
        "provider_request_id": usage.provider_request_id,
        "response_model": usage.response_model,
        "raw_usage": _json_dict(usage.raw_usage),
    }


class MonetaryCostControlRepository:
    """Database authority for processor-LLM micro-USD admission and settlement."""

    @staticmethod
    def _insert_do_nothing(
        db: AsyncSession,
        model: Any,
        values: Mapping[str, Any],
        *,
        index_elements: list[str],
    ) -> Any:
        dialect_name = db.get_bind().dialect.name
        if dialect_name == "sqlite":
            return sqlite_insert(model).values(**values).on_conflict_do_nothing(index_elements=index_elements)
        if dialect_name == "postgresql":
            return postgresql_insert(model).values(**values).on_conflict_do_nothing(index_elements=index_elements)
        raise CostControlUnavailableError(
            f"cost-control idempotency is unsupported for database dialect {dialect_name!r}"
        )

    @staticmethod
    def account_state(account: CostBudgetAccount) -> BudgetAccountState:
        return BudgetAccountState(
            budget_account_id=account.budget_account_id,
            user_id=account.user_id,
            period_key=account.period_key,
            period_start=_as_utc(account.period_start),
            period_end=_as_utc(account.period_end),
            enforcement_effective_at=_as_utc(account.enforcement_effective_at),
            enforcement_mode=account.enforcement_mode,
            soft_limit_microusd=account.soft_limit_microusd,
            hard_limit_microusd=account.hard_limit_microusd,
            spent_microusd=int(account.spent_microusd),
            reserved_microusd=int(account.reserved_microusd),
            allow_estimated_pricing=bool(account.allow_estimated_pricing),
            coverage_scope=account.coverage_scope,
            currency=account.currency,
        )

    async def upsert_budget_account(
        self,
        db: AsyncSession,
        *,
        spec: BudgetAccountSpec,
    ) -> BudgetAccountState:
        values = {
            "budget_account_id": uuid4(),
            "user_id": spec.user_id,
            "period_key": spec.period_key,
            "period_start": _as_utc(spec.period_start),
            "period_end": _as_utc(spec.period_end),
            "currency": spec.currency,
            "coverage_scope": spec.coverage_scope,
            "status": "active",
            "enforcement_mode": spec.enforcement_mode,
            "soft_limit_microusd": spec.soft_limit_microusd,
            "hard_limit_microusd": spec.hard_limit_microusd,
            "spent_microusd": 0,
            "reserved_microusd": 0,
            "allow_estimated_pricing": spec.allow_estimated_pricing,
            "enforcement_effective_at": _as_utc(spec.enforcement_effective_at),
        }
        await db.execute(
            self._insert_do_nothing(
                db,
                CostBudgetAccount,
                values,
                index_elements=["user_id", "period_key", "currency"],
            )
        )
        account = await db.scalar(
            select(CostBudgetAccount).where(
                CostBudgetAccount.user_id == spec.user_id,
                CostBudgetAccount.period_key == spec.period_key,
                CostBudgetAccount.currency == spec.currency,
            )
        )
        if account is None:
            raise CostControlUnavailableError("budget account claim did not produce a durable row")

        immutable_matches = (
            _as_utc(account.period_start) == _as_utc(spec.period_start)
            and _as_utc(account.period_end) == _as_utc(spec.period_end)
            and account.coverage_scope == spec.coverage_scope
        )
        if not immutable_matches:
            raise CostControlConflictError(
                "budget account period or coverage cannot change after the monetary account exists"
            )
        account.enforcement_mode = spec.enforcement_mode
        account.soft_limit_microusd = spec.soft_limit_microusd
        account.hard_limit_microusd = spec.hard_limit_microusd
        account.allow_estimated_pricing = spec.allow_estimated_pricing
        account.enforcement_effective_at = _as_utc(spec.enforcement_effective_at)
        account.status = "active"
        await db.flush()
        return self.account_state(account)

    @staticmethod
    def _assert_account_serves(account: CostBudgetAccount, *, at: datetime) -> None:
        """Fail loudly when a row exists under this period key but cannot be used.

        ``ensure_budget_account`` finds accounts by the table's identity —
        (user_id, period_key, currency) — but the next step in the chain,
        ``find_active_budget_account``, selects by ``status='active'`` and
        ``period_start <= at < period_end``. Nothing keeps those in agreement: a
        period_key is a plain string, and ``upsert_budget_account`` accepts any
        bounds satisfying ``period_start < period_end``. Returning such a row as if
        provisioning had succeeded is the worst outcome available — the caller is
        told it has an account, and the reservation immediately fails to find one.
        """

        at_utc = _as_utc(at)
        if account.status != "active":
            raise CostControlConflictError(
                f"budget account {account.period_key} exists but its status is {account.status!r}"
            )
        if not (_as_utc(account.period_start) <= at_utc < _as_utc(account.period_end)):
            raise CostControlConflictError(
                f"budget account {account.period_key} exists but its period does not cover {at_utc.isoformat()}"
            )

    async def _latest_prior_account(
        self,
        db: AsyncSession,
        *,
        spec: BudgetAccountSpec,
    ) -> CostBudgetAccount | None:
        return await db.scalar(
            select(CostBudgetAccount)
            .where(
                CostBudgetAccount.user_id == spec.user_id,
                CostBudgetAccount.currency == spec.currency,
                CostBudgetAccount.coverage_scope == spec.coverage_scope,
                CostBudgetAccount.period_start < _as_utc(spec.period_start),
            )
            .order_by(CostBudgetAccount.period_start.desc())
            .limit(1)
        )

    async def ensure_budget_account(
        self,
        db: AsyncSession,
        *,
        spec: BudgetAccountSpec,
        at: datetime,
    ) -> BudgetAccountState:
        """Create the account covering ``at`` when absent; never rewrite an existing one.

        Distinct from ``upsert_budget_account`` on purpose. That method overwrites
        enforcement mode, both limits and ``allow_estimated_pricing`` because it IS
        the owner's configuration path. This one runs on the way to an LLM call, so
        travelling that path would reset an owner-configured hard limit to "observe,
        unlimited" on every request. An existing row is returned exactly as found.

        A NEW month inherits the previous account's enforcement policy rather than
        the recording-only default. Without that, a monthly budget the owner set in
        July would silently lapse at 00:00 on August 1st, because this method — not
        the owner — is what creates August's row.
        """

        existing = await db.scalar(
            select(CostBudgetAccount).where(
                CostBudgetAccount.user_id == spec.user_id,
                CostBudgetAccount.period_key == spec.period_key,
                CostBudgetAccount.currency == spec.currency,
            )
        )
        if existing is not None:
            self._assert_account_serves(existing, at=at)
            return self.account_state(existing)

        policy = carried_forward_policy(await self._latest_prior_account(db, spec=spec)) or {
            "enforcement_mode": spec.enforcement_mode,
            "soft_limit_microusd": spec.soft_limit_microusd,
            "hard_limit_microusd": spec.hard_limit_microusd,
            "allow_estimated_pricing": spec.allow_estimated_pricing,
        }
        await db.execute(
            self._insert_do_nothing(
                db,
                CostBudgetAccount,
                {
                    "budget_account_id": uuid4(),
                    "user_id": spec.user_id,
                    "period_key": spec.period_key,
                    "period_start": _as_utc(spec.period_start),
                    "period_end": _as_utc(spec.period_end),
                    "currency": spec.currency,
                    "coverage_scope": spec.coverage_scope,
                    "status": "active",
                    "spent_microusd": 0,
                    "reserved_microusd": 0,
                    # The period's own start, never the previous month's effective_at:
                    # that instant is inside a month already past, and copying it
                    # forward would date this account's enforcement to a moment the
                    # owner never stated.
                    "enforcement_effective_at": _as_utc(spec.period_start),
                    **policy,
                },
                index_elements=["user_id", "period_key", "currency"],
            )
        )
        # Re-read rather than trusting the insert: a concurrent provisioner may have
        # won the race, in which case THEIR row is the account and ours did nothing.
        account = await db.scalar(
            select(CostBudgetAccount).where(
                CostBudgetAccount.user_id == spec.user_id,
                CostBudgetAccount.period_key == spec.period_key,
                CostBudgetAccount.currency == spec.currency,
            )
        )
        if account is None:
            raise CostControlUnavailableError("budget account claim did not produce a durable row")
        self._assert_account_serves(account, at=at)
        return self.account_state(account)

    async def get_budget_account(
        self,
        db: AsyncSession,
        *,
        budget_account_id: UUID,
    ) -> CostBudgetAccount | None:
        return await db.scalar(
            select(CostBudgetAccount).where(CostBudgetAccount.budget_account_id == budget_account_id)
        )

    async def find_active_budget_account(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        at: datetime,
    ) -> CostBudgetAccount | None:
        at_utc = _as_utc(at)
        return await db.scalar(
            select(CostBudgetAccount)
            .where(
                CostBudgetAccount.user_id == user_id,
                CostBudgetAccount.status == "active",
                CostBudgetAccount.currency == "USD",
                CostBudgetAccount.coverage_scope == "processor_llm_only",
                CostBudgetAccount.period_start <= at_utc,
                CostBudgetAccount.period_end > at_utc,
            )
            .order_by(CostBudgetAccount.period_start.desc())
            .limit(1)
        )

    async def upsert_provider_policy_snapshot(
        self,
        db: AsyncSession,
        *,
        value: ProviderPolicySnapshotInput,
    ) -> UUID:
        expected = {
            "provider": value.provider,
            "audience_rule": value.audience_rule,
            "minimum_age": value.minimum_age,
            "guardian_consent_required": value.guardian_consent_required,
            "institution_contract_required": value.institution_contract_required,
            "contract_exception_ref": value.contract_exception_ref,
            "source_name": value.source_name,
            "source_ref": value.source_ref,
            "source_sha256": value.source_sha256,
            "reviewed_at": _as_utc(value.reviewed_at),
            "effective_at": _as_utc(value.effective_at) if value.effective_at else None,
            "expires_at": _as_utc(value.expires_at) if value.expires_at else None,
            "policy_snapshot": dict(value.policy_snapshot),
            "created_by_user_id": value.created_by_user_id,
        }
        policy_snapshot_id = uuid4()
        await db.execute(
            self._insert_do_nothing(
                db,
                CostProviderPolicySnapshot,
                {
                    "policy_snapshot_id": policy_snapshot_id,
                    "user_id": value.user_id,
                    "snapshot_key": value.snapshot_key,
                    "status": "active",
                    **expected,
                },
                index_elements=["user_id", "snapshot_key"],
            )
        )
        existing = await db.scalar(
            select(CostProviderPolicySnapshot).where(
                CostProviderPolicySnapshot.user_id == value.user_id,
                CostProviderPolicySnapshot.snapshot_key == value.snapshot_key,
            )
        )
        if existing is None:
            raise CostControlUnavailableError("provider policy claim did not produce a durable row")
        for field_name, expected_value in expected.items():
            actual = getattr(existing, field_name)
            if isinstance(actual, datetime):
                actual = _as_utc(actual)
            if field_name.endswith("_user_id"):
                matches = _same_uuid(actual, expected_value)
            else:
                matches = actual == expected_value
            if not matches:
                raise CostControlConflictError(
                    f"provider policy snapshot key reused with different {field_name}"
                )
        return existing.policy_snapshot_id

    async def open_or_get_reservation(
        self,
        db: AsyncSession,
        *,
        account: CostBudgetAccount,
        context: LogicalCallContext,
        now: datetime,
        expires_at: datetime,
    ) -> ReservationHandle:
        reservation_id = uuid4()
        values = {
            "reservation_id": reservation_id,
            "budget_account_id": account.budget_account_id,
            "idempotency_key": context.idempotency_key,
            "source": "processor_llm",
            "coverage_scope": context.coverage_scope,
            "status": "open",
            "user_id": context.user_id,
            "execution_id": context.execution_id,
            "session_id": context.session_id,
            "ai_instance_id": context.ai_instance_id,
            "processor_id": context.processor_id,
            "turn_id": context.turn_id,
            "recursion_id": context.recursion_id,
            "step": context.step,
            "logical_iteration": context.logical_iteration,
            "attempt_count": 0,
            "total_reserved_microusd": 0,
            "total_settled_microusd": 0,
            "total_released_microusd": 0,
            "expires_at": _as_utc(expires_at),
        }
        statement = self._insert_do_nothing(
            db,
            CostReservation,
            values,
            index_elements=["idempotency_key"],
        )
        result = await db.execute(statement)
        inserted = result.rowcount == 1
        reservation = await db.scalar(
            select(CostReservation).where(CostReservation.idempotency_key == context.idempotency_key)
        )
        if reservation is None:
            raise CostControlUnavailableError("reservation claim did not produce a durable row")
        immutable_matches = all(
            (
                _same_uuid(reservation.budget_account_id, account.budget_account_id),
                _same_uuid(reservation.user_id, context.user_id),
                _same_uuid(reservation.execution_id, context.execution_id),
                _same_uuid(reservation.session_id, context.session_id),
                _same_uuid(reservation.ai_instance_id, context.ai_instance_id),
                _same_uuid(reservation.processor_id, context.processor_id),
                reservation.turn_id == context.turn_id,
                reservation.recursion_id == context.recursion_id,
                reservation.step == context.step,
                reservation.logical_iteration == context.logical_iteration,
                reservation.coverage_scope == context.coverage_scope,
            )
        )
        if not immutable_matches:
            raise CostControlConflictError(
                "logical reservation idempotency key was reused with incompatible immutable facts"
            )
        return ReservationHandle(
            reservation_id=reservation.reservation_id,
            budget_account_id=reservation.budget_account_id,
            user_id=reservation.user_id,
            idempotency_key=reservation.idempotency_key,
            status=reservation.status,
            attempt_count=int(reservation.attempt_count),
            expires_at=_as_utc(reservation.expires_at),
            replayed=not inserted,
        )

    async def _account_snapshot(
        self,
        db: AsyncSession,
        *,
        account_id: UUID,
    ) -> dict[str, Any]:
        row = (
            await db.execute(
                select(
                    CostBudgetAccount.spent_microusd,
                    CostBudgetAccount.reserved_microusd,
                    CostBudgetAccount.hard_limit_microusd,
                    CostBudgetAccount.enforcement_mode,
                    CostBudgetAccount.allow_estimated_pricing,
                    CostBudgetAccount.status,
                    CostBudgetAccount.enforcement_effective_at,
                ).where(CostBudgetAccount.budget_account_id == account_id)
            )
        ).mappings().first()
        if row is None:
            raise CostControlUnavailableError("budget account no longer exists")
        return dict(row)

    async def _reserve_account(
        self,
        db: AsyncSession,
        *,
        account_id: UUID,
        hold_microusd: int,
        hard: bool,
        now: datetime,
    ) -> dict[str, Any] | None:
        conditions = [
            CostBudgetAccount.budget_account_id == account_id,
            CostBudgetAccount.status == "active",
            CostBudgetAccount.enforcement_effective_at <= _as_utc(now),
        ]
        if hard:
            conditions.extend(
                [
                    CostBudgetAccount.enforcement_mode == "hard",
                    CostBudgetAccount.hard_limit_microusd.is_not(None),
                    CostBudgetAccount.spent_microusd
                    + CostBudgetAccount.reserved_microusd
                    + hold_microusd
                    <= CostBudgetAccount.hard_limit_microusd,
                ]
            )
        else:
            conditions.append(CostBudgetAccount.enforcement_mode == "observe")
        statement = (
            update(CostBudgetAccount)
            .where(*conditions)
            .values(
                reserved_microusd=CostBudgetAccount.reserved_microusd + hold_microusd,
                updated_at=_as_utc(now),
            )
            .returning(
                CostBudgetAccount.spent_microusd,
                CostBudgetAccount.reserved_microusd,
                CostBudgetAccount.hard_limit_microusd,
                CostBudgetAccount.enforcement_mode,
                CostBudgetAccount.allow_estimated_pricing,
                CostBudgetAccount.status,
                CostBudgetAccount.enforcement_effective_at,
            )
        )
        row = (await db.execute(statement)).mappings().first()
        return dict(row) if row is not None else None

    @staticmethod
    def _available(snapshot: Mapping[str, Any]) -> int | None:
        hard_limit = snapshot.get("hard_limit_microusd")
        if hard_limit is None:
            return None
        return int(hard_limit) - int(snapshot["spent_microusd"]) - int(snapshot["reserved_microusd"])

    async def _decision_from_attempt(
        self,
        db: AsyncSession,
        *,
        attempt: CostProviderAttempt,
        replayed: bool,
    ) -> AdmissionDecision:
        reservation = await db.scalar(
            select(CostReservation).where(CostReservation.reservation_id == attempt.reservation_id)
        )
        if reservation is None:
            raise CostSettlementInvariantError("attempt reservation is missing")
        return AdmissionDecision(
            admitted=attempt.admission_decision in {"admitted", "bypassed_observe"},
            decision=attempt.admission_decision,
            reason=attempt.admission_reason,
            budget_account_id=reservation.budget_account_id,
            reservation_id=attempt.reservation_id,
            attempt_id=attempt.attempt_id,
            attempt_ordinal=int(attempt.attempt_ordinal),
            requested_hold_microusd=int(attempt.requested_hold_microusd),
            hard_limit_microusd=attempt.hard_limit_microusd,
            spent_microusd=int(attempt.account_spent_microusd),
            reserved_microusd=int(attempt.account_reserved_microusd),
            available_microusd=attempt.available_microusd,
            pricing_status=attempt.pricing_status,
            retryable_after_budget_change=attempt.admission_decision == "denied",
            replayed=replayed,
        )

    @staticmethod
    def _attempt_matches(
        attempt: CostProviderAttempt,
        *,
        reservation_id: UUID,
        attempt_ordinal: int,
        quote: PricingQuote,
        policy_snapshot_id: UUID | None,
    ) -> bool:
        snapshot = quote.rate_snapshot
        return all(
            (
                _same_uuid(attempt.reservation_id, reservation_id),
                attempt.attempt_ordinal == attempt_ordinal,
                attempt.provider == snapshot.provider,
                attempt.requested_model == snapshot.requested_model,
                attempt.resolved_model_key == snapshot.resolved_model_key,
                attempt.pricing_status == snapshot.pricing_status,
                attempt.rate_card_version == snapshot.rate_card_version,
                attempt.rate_card_source == snapshot.rate_card_source,
                dict(attempt.rate_snapshot or {}) == snapshot.as_json(),
                attempt.prompt_tokens_estimate == quote.prompt_tokens_estimate,
                attempt.max_output_tokens == quote.max_output_tokens,
                bool(attempt.output_cap_verified) == quote.output_cap_verified,
                attempt.input_ceiling_microusd == quote.input_ceiling_microusd,
                attempt.output_ceiling_microusd == quote.output_ceiling_microusd,
                attempt.known_surcharge_microusd == quote.known_surcharge_microusd,
                attempt.requested_hold_microusd == int(quote.hold_microusd or 0),
                _same_uuid(attempt.policy_snapshot_id, policy_snapshot_id),
            )
        )

    async def reserve_attempt(
        self,
        db: AsyncSession,
        *,
        handle: ReservationHandle,
        attempt_ordinal: int,
        attempt_key: str,
        quote: PricingQuote,
        now: datetime,
        lease_expires_at: datetime,
        policy_snapshot_id: UUID | None = None,
        audience_context: AudienceContext | None = None,
        require_audience_policy: bool = False,
    ) -> AdmissionDecision:
        if attempt_ordinal < 1:
            raise ValueError("attempt_ordinal must be at least 1")
        policy = None
        if policy_snapshot_id is not None:
            policy = await db.scalar(
                select(CostProviderPolicySnapshot).where(
                    CostProviderPolicySnapshot.policy_snapshot_id == policy_snapshot_id,
                    CostProviderPolicySnapshot.user_id == handle.user_id,
                    CostProviderPolicySnapshot.provider == quote.rate_snapshot.provider,
                )
            )
            if policy is None:
                raise CostControlUnavailableError(
                    "provider policy snapshot is unavailable for this user/provider"
                )

        requested_hold = int(quote.hold_microusd or 0)
        attempt_id = uuid4()
        provisional = {
            "attempt_id": attempt_id,
            "reservation_id": handle.reservation_id,
            "policy_snapshot_id": policy_snapshot_id,
            "attempt_ordinal": attempt_ordinal,
            "idempotency_key": attempt_key,
            "status": "denied",
            "provider": quote.rate_snapshot.provider,
            "requested_model": quote.rate_snapshot.requested_model,
            "resolved_model_key": quote.rate_snapshot.resolved_model_key,
            "pricing_status": quote.rate_snapshot.pricing_status,
            "rate_card_version": quote.rate_snapshot.rate_card_version,
            "rate_card_source": quote.rate_snapshot.rate_card_source,
            "rate_snapshot": quote.rate_snapshot.as_json(),
            "audience_policy_snapshot": None,
            "prompt_tokens_estimate": quote.prompt_tokens_estimate,
            "max_output_tokens": quote.max_output_tokens,
            "output_cap_verified": quote.output_cap_verified,
            "input_ceiling_microusd": quote.input_ceiling_microusd,
            "output_ceiling_microusd": quote.output_ceiling_microusd,
            "known_surcharge_microusd": quote.known_surcharge_microusd,
            "requested_hold_microusd": requested_hold,
            "reserved_microusd": 0,
            "hard_limit_microusd": None,
            "account_spent_microusd": 0,
            "account_reserved_microusd": 0,
            "available_microusd": None,
            "admission_mode": "observe",
            "admission_decision": "denied",
            "admission_reason": "admission_pending",
            "transport_state": "not_started",
            "emitted_payload": False,
            "lease_expires_at": _as_utc(lease_expires_at),
        }
        statement = self._insert_do_nothing(
            db,
            CostProviderAttempt,
            provisional,
            index_elements=["idempotency_key"],
        )
        result = await db.execute(statement)
        inserted = result.rowcount == 1
        attempt = await db.scalar(
            select(CostProviderAttempt).where(CostProviderAttempt.idempotency_key == attempt_key)
        )
        if attempt is None:
            raise CostControlUnavailableError("attempt claim did not produce a durable row")
        if not self._attempt_matches(
            attempt,
            reservation_id=handle.reservation_id,
            attempt_ordinal=attempt_ordinal,
            quote=quote,
            policy_snapshot_id=policy_snapshot_id,
        ):
            raise CostControlConflictError(
                "attempt idempotency key was reused with incompatible immutable facts"
            )
        if not inserted:
            if attempt.admission_reason == "admission_pending":
                raise CostControlUnavailableError("attempt admission claim is incomplete")
            return await self._decision_from_attempt(db, attempt=attempt, replayed=True)

        reservation = await db.scalar(
            select(CostReservation).where(CostReservation.reservation_id == handle.reservation_id)
        )
        if reservation is None or not _same_uuid(reservation.user_id, handle.user_id):
            raise CostControlConflictError("reservation handle does not match durable reservation")
        if not _same_uuid(reservation.budget_account_id, handle.budget_account_id):
            raise CostControlConflictError("reservation handle points to a different budget account")

        account_snapshot = await self._account_snapshot(db, account_id=handle.budget_account_id)
        admission_mode = str(account_snapshot["enforcement_mode"])
        admitted = False
        decision = "denied"
        reason: str | None = None
        reserved_amount = 0
        audience_snapshot: dict[str, Any] | None = None

        audience_decision = evaluate_audience_policy(
            policy,
            context=audience_context,
            now=now,
            required=require_audience_policy or policy_snapshot_id is not None,
        )
        audience_snapshot = audience_decision.snapshot

        if reservation.status != "open":
            reason = "reservation_not_open"
        elif account_snapshot["status"] != "active":
            reason = "budget_account_inactive"
        elif not audience_decision.allowed:
            reason = audience_decision.reason
        elif _as_utc(account_snapshot["enforcement_effective_at"]) > _as_utc(now):
            admitted = True
            decision = "bypassed_observe"
            reason = "enforcement_not_effective"
        elif admission_mode == "hard":
            if quote.pricing_status == "unpriced_model":
                reason = "unpriced_model"
            elif quote.pricing_status == "estimated_family_rate" and not bool(
                account_snapshot["allow_estimated_pricing"]
            ):
                reason = "estimated_pricing_not_allowed"
            elif quote.hold_microusd is None:
                reason = quote.unavailable_reason or "pricing_quote_unavailable"
            elif account_snapshot["hard_limit_microusd"] is None:
                reason = "hard_limit_unavailable"
            else:
                reserved_snapshot = await self._reserve_account(
                    db,
                    account_id=handle.budget_account_id,
                    hold_microusd=requested_hold,
                    hard=True,
                    now=now,
                )
                if reserved_snapshot is None:
                    account_snapshot = await self._account_snapshot(
                        db,
                        account_id=handle.budget_account_id,
                    )
                    reason = "hard_limit_exceeded"
                else:
                    account_snapshot = reserved_snapshot
                    admitted = True
                    decision = "admitted"
                    reserved_amount = requested_hold
        elif admission_mode == "observe":
            if quote.hold_microusd is None:
                admitted = True
                decision = "bypassed_observe"
                reason = quote.unavailable_reason or "pricing_quote_unavailable"
            else:
                reserved_snapshot = await self._reserve_account(
                    db,
                    account_id=handle.budget_account_id,
                    hold_microusd=requested_hold,
                    hard=False,
                    now=now,
                )
                if reserved_snapshot is None:
                    account_snapshot = await self._account_snapshot(
                        db,
                        account_id=handle.budget_account_id,
                    )
                    reason = "budget_account_unavailable"
                else:
                    account_snapshot = reserved_snapshot
                    admitted = True
                    decision = "admitted"
                    reserved_amount = requested_hold
        else:
            reason = "unknown_enforcement_mode"

        attempt.status = "reserved" if admitted else "denied"
        attempt.audience_policy_snapshot = audience_snapshot
        attempt.reserved_microusd = reserved_amount
        attempt.hard_limit_microusd = account_snapshot["hard_limit_microusd"]
        attempt.account_spent_microusd = int(account_snapshot["spent_microusd"])
        attempt.account_reserved_microusd = int(account_snapshot["reserved_microusd"])
        attempt.available_microusd = self._available(account_snapshot)
        attempt.admission_mode = admission_mode if admission_mode in {"observe", "hard"} else "observe"
        attempt.admission_decision = decision
        attempt.admission_reason = reason

        reservation.attempt_count = int(reservation.attempt_count) + 1
        reservation.total_reserved_microusd = int(reservation.total_reserved_microusd) + reserved_amount
        if not admitted:
            reservation.status = "denied"
            reservation.deny_reason = reason
            reservation.closed_at = _as_utc(now)
        await db.flush()
        return await self._decision_from_attempt(db, attempt=attempt, replayed=False)

    async def mark_invoking(
        self,
        db: AsyncSession,
        *,
        attempt_id: UUID,
        now: datetime,
        lease_expires_at: datetime,
    ) -> None:
        result = await db.execute(
            update(CostProviderAttempt)
            .where(
                CostProviderAttempt.attempt_id == attempt_id,
                CostProviderAttempt.status == "reserved",
                CostProviderAttempt.transport_state == "not_started",
            )
            .values(
                status="invoking",
                transport_state="invoke_committed",
                invocation_committed_at=_as_utc(now),
                last_heartbeat_at=_as_utc(now),
                lease_expires_at=_as_utc(lease_expires_at),
            )
        )
        if result.rowcount == 1:
            return
        attempt = await db.scalar(
            select(CostProviderAttempt).where(CostProviderAttempt.attempt_id == attempt_id)
        )
        if attempt is None:
            raise CostControlUnavailableError("attempt does not exist")
        if attempt.status in {"invoking", "settled", "released"}:
            return
        raise CostSettlementInvariantError(
            f"attempt {attempt_id} cannot transition to invoking from status {attempt.status!r}"
        )

    async def heartbeat_attempt(
        self,
        db: AsyncSession,
        *,
        attempt_id: UUID,
        now: datetime,
        lease_expires_at: datetime,
    ) -> bool:
        result = await db.execute(
            update(CostProviderAttempt)
            .where(
                CostProviderAttempt.attempt_id == attempt_id,
                CostProviderAttempt.status == "invoking",
            )
            .values(
                last_heartbeat_at=_as_utc(now),
                lease_expires_at=_as_utc(lease_expires_at),
            )
        )
        return result.rowcount == 1

    @staticmethod
    def _settlement_from_model(
        receipt: CostSettlementReceipt,
        *,
        replayed: bool,
    ) -> SettlementReceipt:
        return SettlementReceipt(
            settlement_receipt_id=receipt.settlement_receipt_id,
            attempt_id=receipt.attempt_id,
            kind=receipt.kind,
            usage_quality=receipt.usage_quality,
            reserved_before_microusd=int(receipt.reserved_before_microusd),
            settled_microusd=int(receipt.settled_microusd),
            released_microusd=int(receipt.released_microusd),
            overage_microusd=int(receipt.overage_microusd),
            input_tokens=receipt.input_tokens,
            output_tokens=receipt.output_tokens,
            cached_tokens=receipt.cached_tokens,
            cache_creation_tokens=receipt.cache_creation_tokens,
            replayed=replayed,
        )

    async def settle_attempt(
        self,
        db: AsyncSession,
        *,
        attempt_id: UUID,
        usage: AttemptUsageReceipt | None,
        now: datetime,
        require_expired_at: datetime | None = None,
    ) -> SettlementReceipt:
        receipt_id = uuid4()
        settlement_key = f"v1:attempt:{attempt_id}:settlement"
        provisional = {
            "settlement_receipt_id": receipt_id,
            "attempt_id": attempt_id,
            "idempotency_key": settlement_key,
            "kind": "no_transport_release",
            "usage_quality": "not_started",
            "reserved_before_microusd": 0,
            "settled_microusd": 0,
            "released_microusd": 0,
            "overage_microusd": 0,
            "currency": "USD",
            "rate_card_version": "pending",
            "rate_snapshot": {},
        }
        statement = self._insert_do_nothing(
            db,
            CostSettlementReceipt,
            provisional,
            index_elements=["attempt_id"],
        )
        result = await db.execute(statement)
        inserted = result.rowcount == 1
        receipt = await db.scalar(
            select(CostSettlementReceipt).where(CostSettlementReceipt.attempt_id == attempt_id)
        )
        if receipt is None:
            raise CostControlUnavailableError("settlement claim did not produce a durable row")
        if not inserted:
            if receipt.rate_card_version == "pending":
                raise CostControlUnavailableError("settlement claim is incomplete")
            return self._settlement_from_model(receipt, replayed=True)

        attempt = await db.scalar(
            select(CostProviderAttempt).where(CostProviderAttempt.attempt_id == attempt_id)
        )
        if attempt is None:
            raise CostSettlementInvariantError("settlement attempt is missing")
        if attempt.status not in {"reserved", "invoking"}:
            raise CostSettlementInvariantError(
                f"attempt {attempt_id} cannot settle from status {attempt.status!r}"
            )
        if require_expired_at is not None and _as_utc(attempt.lease_expires_at) > _as_utc(
            require_expired_at
        ):
            raise CostControlUnavailableError("attempt lease is no longer expired")

        reservation = await db.scalar(
            select(CostReservation).where(CostReservation.reservation_id == attempt.reservation_id)
        )
        if reservation is None:
            raise CostSettlementInvariantError("attempt reservation is missing")

        effective_usage = usage
        if effective_usage is None:
            quality = (
                "not_started"
                if attempt.status == "reserved" and attempt.transport_state == "not_started"
                else "missing_after_transport"
            )
            effective_usage = AttemptUsageReceipt(quality=quality)
        elif effective_usage.quality == "not_started" and attempt.transport_state != "not_started":
            effective_usage = AttemptUsageReceipt(quality="missing_after_transport")

        reserved_before = int(attempt.reserved_microusd)
        if effective_usage.quality == "not_started":
            kind = "no_transport_release"
            final_status = "released"
            settled = 0
        else:
            kind = (
                "conservative_ceiling"
                if effective_usage.quality == "missing_after_transport"
                else "observed"
            )
            final_status = (
                "expired_unknown"
                if require_expired_at is not None and effective_usage.quality == "missing_after_transport"
                else "settled"
            )
            if attempt.pricing_status == "unpriced_model":
                settled = 0
            else:
                settled = settlement_microusd(
                    rate_snapshot=dict(attempt.rate_snapshot or {}),
                    usage=effective_usage,
                    input_ceiling_microusd=int(attempt.input_ceiling_microusd),
                    output_ceiling_microusd=int(attempt.output_ceiling_microusd),
                    known_surcharge_microusd=int(attempt.known_surcharge_microusd),
                )
        released = max(0, reserved_before - settled)
        overage = max(0, settled - reserved_before)

        account_result = await db.execute(
            update(CostBudgetAccount)
            .where(
                CostBudgetAccount.budget_account_id == reservation.budget_account_id,
                CostBudgetAccount.reserved_microusd >= reserved_before,
            )
            .values(
                reserved_microusd=CostBudgetAccount.reserved_microusd - reserved_before,
                spent_microusd=CostBudgetAccount.spent_microusd + settled,
                updated_at=_as_utc(now),
            )
        )
        if account_result.rowcount != 1:
            raise CostSettlementInvariantError(
                "budget account does not contain the attempt's reserved amount"
            )

        attempt.status = final_status
        attempt.finalized_at = _as_utc(now)
        if effective_usage.quality in {"provider_reported", "partial_reported"}:
            attempt.transport_state = "response_observed"
        attempt.provider_request_id = effective_usage.provider_request_id
        attempt.response_model = effective_usage.response_model

        reservation.total_settled_microusd = int(reservation.total_settled_microusd) + settled
        reservation.total_released_microusd = int(reservation.total_released_microusd) + released

        receipt.kind = kind
        receipt.usage_quality = effective_usage.quality
        receipt.input_tokens = effective_usage.input_tokens
        receipt.output_tokens = effective_usage.output_tokens
        receipt.cached_tokens = effective_usage.cached_tokens
        receipt.cache_creation_tokens = effective_usage.cache_creation_tokens
        receipt.reserved_before_microusd = reserved_before
        receipt.settled_microusd = settled
        receipt.released_microusd = released
        receipt.overage_microusd = overage
        receipt.rate_card_version = attempt.rate_card_version
        receipt.rate_snapshot = dict(attempt.rate_snapshot or {})
        receipt.usage_snapshot = _usage_snapshot(effective_usage)
        provider_receipt = {
            "provider_request_id": effective_usage.provider_request_id,
            "response_model": effective_usage.response_model,
        }
        receipt.provider_receipt = (
            provider_receipt if any(value is not None for value in provider_receipt.values()) else None
        )
        await db.flush()
        return self._settlement_from_model(receipt, replayed=False)

    async def list_stale_attempt_ids(
        self,
        db: AsyncSession,
        *,
        now: datetime,
        limit: int,
    ) -> list[UUID]:
        if limit < 1:
            return []
        return list(
            (
                await db.scalars(
                    select(CostProviderAttempt.attempt_id)
                    .where(
                        CostProviderAttempt.status.in_(("reserved", "invoking")),
                        CostProviderAttempt.lease_expires_at <= _as_utc(now),
                    )
                    .order_by(CostProviderAttempt.lease_expires_at, CostProviderAttempt.attempt_id)
                    .limit(limit)
                )
            ).all()
        )

    async def close_reservation(
        self,
        db: AsyncSession,
        *,
        reservation_id: UUID,
        now: datetime,
    ) -> ReservationHandle:
        active_attempts = await db.scalar(
            select(func.count())
            .select_from(CostProviderAttempt)
            .where(
                CostProviderAttempt.reservation_id == reservation_id,
                CostProviderAttempt.status.in_(("reserved", "invoking")),
            )
        )
        if int(active_attempts or 0) > 0:
            raise CostControlUnavailableError("reservation still has an active provider attempt")
        reservation = await db.scalar(
            select(CostReservation).where(CostReservation.reservation_id == reservation_id)
        )
        if reservation is None:
            raise CostControlUnavailableError("reservation does not exist")
        changed = reservation.status == "open"
        if changed:
            reservation.status = "closed"
            reservation.closed_at = _as_utc(now)
            await db.flush()
        return ReservationHandle(
            reservation_id=reservation.reservation_id,
            budget_account_id=reservation.budget_account_id,
            user_id=reservation.user_id,
            idempotency_key=reservation.idempotency_key,
            status=reservation.status,
            attempt_count=int(reservation.attempt_count),
            expires_at=_as_utc(reservation.expires_at),
            replayed=not changed,
        )


__all__ = ["MonetaryCostControlRepository"]
