"""The monetary lifecycle of one LLM invocation, written once.

WHY ONE OBJECT AND NOT FOUR CALL SITES
--------------------------------------
``core/execution`` invokes an LLM in four places (non-streaming, the streaming loop,
and structured output's streaming and non-streaming branches). Spelling out
quote → reserve → mark_invoking → settle at each of them would be four copies of a
five-step protocol whose steps must not drift, and a fifth call site added later
would silently produce no rated record at all. A partially metered billing table is
worse than none: it looks complete and is not. So the protocol lives here, and
``tests/test_llm_metering_coverage_contract.py`` fails if any invocation in
``core/execution`` sits outside it.

WHY NOT WRAP THE LLM OBJECT INSTEAD
-----------------------------------
That was the obvious alternative — one proxy, zero call-site edits. It was rejected
on evidence: ``retry_service`` and ``execution_pipeline`` REPLACE the instance
mid-turn (``current_llm = resolution.llm``), so a wrapper is silently dropped exactly
when a call is retried, and nothing reports the loss. The surrounding code also
duck-types the instance heavily (``getattr(llm, "direct_llm")``, ``llm.provider``,
``hasattr(llm, "astream")``), so a transparent proxy would have to forward every one
of those correctly on the hottest path in the system.

FAILING OPEN IS THE WHOLE POINT
-------------------------------
Nothing here may break a user's LLM call. Every step is guarded, and when any of them
fails this yields an INERT handle with the same API, so a call site reads identically
whether metering succeeded or not. ``MeteredCall.recorded`` says which happened, and
``MeteredCall.unavailable_reason`` says why — the failure is visible, never silent.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, AsyncIterator, Mapping
from uuid import UUID

from kait_os_main.core.common.token_usage import normalize_usage_payload
from kait_os_main.core.cost_control.contracts import AttemptUsageReceipt, LogicalCallContext
from kait_os_main.core.cost_control.lifecycle import AttemptLifecycleRecorder
from kait_os_main.core.cost_control.provisioning import ObserveAccountProvisioner

logger = logging.getLogger("kait_os_main.core.execution.metering")

_IDENTITY_KEYS = {
    "user_id": ("runtime_user_id", "user_id"),
    "session_id": ("runtime_session_id", "session_id"),
    "ai_instance_id": ("runtime_ai_instance_id", "ai_instance_id"),
    "processor_id": ("processor_id",),
    "execution_id": ("runtime_execution_id", "execution_id"),
}


def _coerce_uuid(value: Any) -> UUID | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value).strip())
    except (ValueError, AttributeError, TypeError):
        return None


def _read_identity_value(processor: Any, keys: tuple[str, ...]) -> Any:
    """Read one identity field from the places processor_router writes it.

    ``_build_processor_proxy`` copies the runtime identity into BOTH ``config`` and
    ``metadata`` and also exposes some of it as attributes, and which of those a
    given execution path carries is not uniform. Reading all three in a fixed order
    keeps this from being a per-call-site guess.
    """

    for source in (
        getattr(processor, "config", None),
        getattr(processor, "metadata", None),
    ):
        if isinstance(source, Mapping):
            for key in keys:
                value = source.get(key)
                if value:
                    return value
    for key in keys:
        value = getattr(processor, key, None)
        if value:
            return value
    return None


@dataclass(frozen=True)
class MeteredCallIdentity:
    user_id: UUID
    session_id: UUID | None = None
    ai_instance_id: UUID | None = None
    processor_id: UUID | None = None
    execution_id: UUID | None = None

    @classmethod
    def from_processor(cls, processor: Any) -> "MeteredCallIdentity | None":
        """The identity this call is billed against, or ``None`` if unbilled.

        ``user_id`` is the only required field — it is what a budget account hangs
        from. ``session_id`` is what ``SessionCostAttribution`` joins on to answer
        "what did this course cost", so losing it costs the per-scope report even
        though the receipt itself still lands.
        """

        user_id = _coerce_uuid(_read_identity_value(processor, _IDENTITY_KEYS["user_id"]))
        if user_id is None:
            return None
        return cls(
            user_id=user_id,
            session_id=_coerce_uuid(_read_identity_value(processor, _IDENTITY_KEYS["session_id"])),
            ai_instance_id=_coerce_uuid(
                _read_identity_value(processor, _IDENTITY_KEYS["ai_instance_id"])
            ),
            processor_id=_coerce_uuid(_read_identity_value(processor, _IDENTITY_KEYS["processor_id"])),
            execution_id=_coerce_uuid(_read_identity_value(processor, _IDENTITY_KEYS["execution_id"])),
        )


def resolve_output_cap(llm: Any, processor: Any) -> tuple[int | None, bool]:
    """The output ceiling this call will actually be held to, and whether it is real.

    ``output_cap_verified`` must mean the provider WILL refuse to exceed the number,
    not that we hope it will — it is what a hold is computed from, and a hold that is
    not binding is a guess wearing a ceiling's name. ``llm_factory`` resolves the
    processor's output limit into ``config["max_tokens"]``, and the provider request
    builders read that same key (anthropic ``request_contract``, openai ``config``,
    google ``config_tools``, antigravity ``provider``), so its presence on the
    resolved instance is the verification. Absent, the cap is unverified and the
    quote correctly carries no hold.
    """

    for source in (getattr(llm, "config", None), getattr(processor, "config", None)):
        if not isinstance(source, Mapping):
            continue
        raw = source.get("max_tokens")
        if raw is None:
            continue
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value, True
    return None, False


def prompt_tokens_estimate(context_token_trace: Mapping[str, Any] | None) -> int:
    """The pre-request prompt size, used for the hold and nothing else.

    ContextBuilder stamps ``"billing_equivalent": False`` on this trace and says why:
    it counts ``ContextPart.content`` locally, before provider serialization. That is
    exactly the right input to a QUOTE, which is an estimate by construction, and the
    wrong input to a bill — settlement re-prices against provider-reported usage and
    re-adjudicates the long-context threshold rather than trusting this number.
    """

    if not isinstance(context_token_trace, Mapping):
        return 0
    totals = context_token_trace.get("totals")
    if not isinstance(totals, Mapping):
        return 0
    try:
        return max(int(totals.get("estimated_tokens") or 0), 0)
    except (TypeError, ValueError):
        return 0


def usage_receipt(usage: Mapping[str, Any] | None, **fields: Any) -> AttemptUsageReceipt | None:
    """Normalize a provider usage blob into the settlement engine's receipt shape."""

    normalized = normalize_usage_payload(dict(usage) if isinstance(usage, Mapping) else {})
    if not normalized:
        return None
    input_tokens = normalized.get("input_tokens")
    output_tokens = normalized.get("output_tokens")
    if input_tokens is None and output_tokens is None:
        return None
    quality = (
        "provider_reported"
        if input_tokens is not None and output_tokens is not None
        else "partial_reported"
    )
    return AttemptUsageReceipt(
        quality=quality,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=normalized.get("cached_tokens"),
        cache_creation_tokens=normalized.get("cache_creation_tokens"),
        provider_request_id=fields.get("provider_request_id"),
        response_model=fields.get("response_model"),
        raw_usage=dict(usage) if isinstance(usage, Mapping) else None,
    )


class MeteredCall:
    """Handle yielded by :func:`metered_call`. Inert when metering is unavailable.

    An inert handle answers every method without doing anything, so a call site never
    branches on whether metering worked. Read ``recorded`` to know.
    """

    def __init__(
        self,
        *,
        recorder: AttemptLifecycleRecorder | None = None,
        unavailable_reason: str | None = None,
    ) -> None:
        self._recorder = recorder
        self.unavailable_reason = unavailable_reason

    @property
    def recorded(self) -> bool:
        return self._recorder is not None

    @property
    def attempt_id(self) -> UUID | None:
        return self._recorder.attempt_id if self._recorder is not None else None

    async def transport_started(self) -> None:
        """Announce that bytes are about to leave for the provider.

        This is what separates "we never called" (settles to zero, releases the hold)
        from "we called and lost the answer" (settles to the ceiling). Calling it late
        would bill a failed call as free; calling it eagerly on a call that never
        happened would bill a ceiling for nothing.
        """

        if self._recorder is None:
            return
        try:
            await self._recorder.mark_transport_started()
        except Exception as exc:  # noqa: BLE001 — bookkeeping never breaks the call.
            logger.warning("[metering] mark_invoking failed: %s: %s", type(exc).__name__, exc)

    def observe_usage(
        self,
        usage: Mapping[str, Any] | None,
        *,
        partial: bool = False,
        provider_request_id: str | None = None,
        response_model: str | None = None,
    ) -> None:
        """Record provider-reported usage. Partial observations never overwrite a seal."""

        if self._recorder is None:
            return
        receipt = usage_receipt(
            usage, provider_request_id=provider_request_id, response_model=response_model
        )
        if receipt is None:
            return
        if partial:
            self._recorder.observe_partial_usage(receipt)
        else:
            self._recorder.seal_terminal_usage(receipt)


_UNMETERED = MeteredCall(unavailable_reason="metering_disabled")


@asynccontextmanager
async def metered_call(
    *,
    processor: Any,
    llm: Any,
    provider: str | None,
    model: str | None,
    prompt_tokens_estimate: int,
    step: int,
    logical_iteration: int,
    turn_id: str | None = None,
    recursion_id: str | None = None,
    service: Any = None,
    provisioner: ObserveAccountProvisioner | None = None,
    now: datetime | None = None,
) -> AsyncIterator[MeteredCall]:
    """Run one LLM invocation inside its monetary lifecycle.

    Entering reserves; leaving settles, whether the body returned or raised. The
    handle is inert — every method a no-op — when any step could not complete, so the
    body is written once and the call site never branches on bookkeeping.
    """

    try:
        from kait_os_main.core.execution.metering_runtime import resolve_metering_runtime

        resolved_service, resolved_provisioner, enabled = resolve_metering_runtime(
            service=service, provisioner=provisioner
        )
    except Exception as exc:  # noqa: BLE001
        # Building the runtime is itself a step that can fail — a missing provider
        # registration, an import error under a pruned startup profile. Outside a
        # guard it would be the one line here able to kill a user's call.
        logger.warning(
            "[metering] runtime unavailable: %s: %s", type(exc).__name__, exc
        )
        yield MeteredCall(unavailable_reason=f"runtime_unavailable:{type(exc).__name__}")
        return
    if not enabled:
        yield _UNMETERED
        return

    identity = MeteredCallIdentity.from_processor(processor)
    if identity is None:
        # No user to bill: a system/internal processor, or an execution path that
        # never carried the runtime identity. Saying so beats inventing an owner.
        yield MeteredCall(unavailable_reason="no_billable_identity")
        return

    instant = now or datetime.now(UTC)
    handle = _UNMETERED
    settle_target: AttemptLifecycleRecorder | None = None
    try:
        account = await resolved_provisioner.ensure(user_id=identity.user_id, at=instant)
        if account is None:
            handle = MeteredCall(unavailable_reason="budget_account_unavailable")
        else:
            max_output_tokens, output_cap_verified = resolve_output_cap(llm, processor)
            quote = resolved_service.quote(
                provider=provider,
                model=str(model or ""),
                prompt_tokens_estimate=max(int(prompt_tokens_estimate or 0), 0),
                max_output_tokens=max_output_tokens,
                output_cap_verified=output_cap_verified,
            )
            logical_key = _logical_key(identity, step=step, logical_iteration=logical_iteration, turn_id=turn_id)
            reservation = await resolved_service.open_or_get_reservation(
                LogicalCallContext(
                    user_id=identity.user_id,
                    idempotency_key=logical_key,
                    step=max(int(step or 0), 0),
                    logical_iteration=max(int(logical_iteration or 0), 0),
                    execution_id=identity.execution_id,
                    session_id=identity.session_id,
                    ai_instance_id=identity.ai_instance_id,
                    processor_id=identity.processor_id,
                    turn_id=turn_id,
                    recursion_id=recursion_id,
                ),
                at=instant,
            )
            # Derived from durable state rather than threaded through the call sites:
            # a retry re-enters here and must become attempt 2, not replay attempt 1.
            attempt_ordinal = max(int(reservation.attempt_count or 0), 0) + 1
            decision = await resolved_service.reserve_attempt(
                reservation,
                attempt_ordinal=attempt_ordinal,
                attempt_key=f"{logical_key}:{attempt_ordinal}",
                quote=quote,
            )
            if not decision.admitted:
                # A denied attempt cannot settle, so there is no receipt to write.
                # It is recorded as a denial on the attempt row either way.
                handle = MeteredCall(unavailable_reason=decision.reason or "admission_denied")
            else:
                settle_target = AttemptLifecycleRecorder(
                    attempt_id=decision.attempt_id,
                    on_transport_start=resolved_service.mark_invoking,
                )
                handle = MeteredCall(recorder=settle_target)
    except Exception as exc:  # noqa: BLE001 — see module docstring: fail open, loudly.
        logger.warning(
            "[metering] could not open a metered call for user=%s model=%s: %s: %s",
            identity.user_id,
            model,
            type(exc).__name__,
            exc,
        )
        handle = MeteredCall(unavailable_reason=f"open_failed:{type(exc).__name__}")
        settle_target = None

    try:
        yield handle
    finally:
        if settle_target is not None:
            try:
                await resolved_service.settle_attempt(
                    settle_target.attempt_id, lifecycle_snapshot=settle_target.snapshot()
                )
            except Exception as exc:  # noqa: BLE001
                # The attempt keeps its lease and is picked up by
                # reconcile_stale_attempts rather than being lost.
                logger.warning(
                    "[metering] settlement failed for attempt=%s: %s: %s",
                    settle_target.attempt_id,
                    type(exc).__name__,
                    exc,
                )


def _logical_key(
    identity: MeteredCallIdentity,
    *,
    step: int,
    logical_iteration: int,
    turn_id: str | None,
) -> str:
    """Identity of the LOGICAL call, stable across its retries.

    Retries of the same call must land on the same reservation — that is what makes
    them attempts 1..n of one call rather than n separate calls, and what keeps a
    retried turn from being billed n times. The execution id is preferred because it
    is what actually distinguishes two runs of the same step.
    """

    scope = identity.execution_id or identity.session_id or identity.user_id
    return f"v1:llm:{scope}:{turn_id or '-'}:{step}:{logical_iteration}"


__all__ = [
    "MeteredCall",
    "MeteredCallIdentity",
    "metered_call",
    "prompt_tokens_estimate",
    "resolve_output_cap",
    "usage_receipt",
]
