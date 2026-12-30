"""Runtime wake and durable journal observation for recursion iterations."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from kait_os_main.core.common.enums import RuntimeTransitionReason
from kait_os_main.core.common.events import EventType
from kait_os_main.core.execution.final_synthesis_cursor import (
    RUNTIME_WAKE_CATCHUP_CURSOR_KEY,
    freeze_final_synthesis_input_cursor,
)
from kait_os_main.core.execution.steering_intent import (
    STEER_INTENT_FIELD,
    normalize_steer_intent,
)
from kait_os_main.core.runtime.wake_facts import (
    RuntimeWakeSource,
    extract_runtime_event_data,
    normalize_runtime_wake_event,
)
from kait_os_main.utils.json_utils import clone_json_value, safe_json_dumps

from .runtime_wake_application import (
    RuntimeWakeApplicationPorts as _RuntimeWakeApplicationPorts,
    apply_runtime_abort_signal,
)


@dataclass(frozen=True)
class RuntimeWakeApplicationPorts:
    """Callbacks used to apply an already-classified runtime wake."""

    intercept_pending_input_injection: Callable[[object], AsyncGenerator[object, None]]
    refresh_messages_from_context_builder: Callable[..., Awaitable[bool]]
    append_tool_result_from_journal_signal: Callable[..., Awaitable[bool]]

# Preserve the historical executor logger category after moving implementation.
logger = logging.getLogger(f"{__package__}.loop_iteration_executor")
observability_logger = logging.getLogger("kait_os_main.core.context.observability")

RUNTIME_JOURNAL_CATCHUP_HARD_MAX_PAGE_SIZE = 512
RUNTIME_JOURNAL_CATCHUP_MAX_PAGES_PER_SLICE = 8

# Opening the live runtime subscription is an observation concern. A transient
# local socket failure (measured 2026-12-11: WinError 10055 during BindLocal while
# ~60 connections/s were opened and closed) must degrade live wake delivery,
# never abort the provider turn that the subscription only observes.
RUNTIME_SUBSCRIPTION_OPEN_ATTEMPTS = 3
RUNTIME_SUBSCRIPTION_OPEN_BACKOFF_SECONDS = 0.25

_ABORTABLE_RUNTIME_WAKE_SOURCES = frozenset(
    {
        RuntimeWakeSource.TOOL_RESULT,
        RuntimeWakeSource.WORKER_FACT,
        # Generic background tool tasks (subagent worker terminal, discovery,
        # generate, ...) settle into a running parent through the same durable
        # journal fact they already write for the terminal-parent continuation.
        RuntimeWakeSource.TOOL_BACKGROUND_TASK,
        # Shell background terminal facts and notify_pattern match facts settle
        # the same way; without them a running parent advanced its cursor past
        # the fact and the result never reached model context.
        RuntimeWakeSource.SHELL_BACKGROUND_TASK,
        RuntimeWakeSource.SHELL_OUTPUT_MATCH,
    }
)


class RuntimeJournalCatchupError(RuntimeError):
    pass


class RuntimeSubscriptionDisconnected(RuntimeError):
    pass


@dataclass(frozen=True)
class RuntimeWakeObservationPorts:
    get_event_bus: Callable[[], Any]
    read_execution_journal_page: Callable[..., Awaitable[Any]]
    load_execution_pending_input_snapshot: Callable[[str], Awaitable[Any]]
    list_execution_input_injections: Callable[[str], list[dict[str, Any]]]
    enqueue_execution_input_injection: Callable[..., Any]
    catchup_page_size: Callable[[], int]


class RuntimeWakeJournalObserver:
    """Own subscription, durable catch-up, cursor, and wake classification mechanics."""

    def __init__(
        self,
        runner: Any,
        ports: RuntimeWakeObservationPorts,
        application_ports: RuntimeWakeApplicationPorts,
    ) -> None:
        self.runner = runner
        self._ports = ports
        self._application_ports = application_ports
        # Fresh observer instances always replay durable runtime wake truth from zero.
        # These cursors are runtime-only and are never restored from pipeline_state.
        self.last_observed_journal_seq = 0
        self.last_pending_input_revision = 0

    @staticmethod
    def _journal_seq_from_runtime_event(event: Any) -> int:
        wake_fact = normalize_runtime_wake_event(event)
        return int(wake_fact.journal_seq or 0) if wake_fact.is_journal_fact else 0

    def _runtime_journal_cursor(self) -> int:
        return max(0, int(self.last_observed_journal_seq or 0))

    def _mirror_runtime_wake_cursors(self) -> None:
        pipeline_state = getattr(self.runner, "pipeline_state", None)
        execution_id = str(getattr(self.runner, "execution_id_str", "") or "").strip()
        if not isinstance(pipeline_state, dict) or not execution_id:
            return
        pipeline_state[RUNTIME_WAKE_CATCHUP_CURSOR_KEY] = {
            "execution_id": execution_id,
            "journal_seq": self._runtime_journal_cursor(),
            "pending_input_revision": self._runtime_pending_input_revision(),
        }

    def _freeze_final_synthesis_input_cursor(self) -> dict[str, Any] | None:
        return freeze_final_synthesis_input_cursor(
            getattr(self.runner, "pipeline_state", None),
            execution_id=getattr(self.runner, "execution_id_str", None),
            journal_seq=self._runtime_journal_cursor(),
            pending_input_revision=self._runtime_pending_input_revision(),
        )

    def _advance_runtime_journal_cursor(self, journal_seq: int) -> None:
        normalized_seq = max(0, int(journal_seq or 0))
        if normalized_seq > self._runtime_journal_cursor():
            self.last_observed_journal_seq = normalized_seq
            self._mirror_runtime_wake_cursors()

    def _runtime_pending_input_revision(self) -> int:
        return max(0, int(self.last_pending_input_revision or 0))

    def _advance_runtime_pending_input_revision(self, revision: int) -> None:
        normalized_revision = max(0, int(revision or 0))
        if normalized_revision > self._runtime_pending_input_revision():
            self.last_pending_input_revision = normalized_revision
            self._mirror_runtime_wake_cursors()

    @staticmethod
    async def _close_runtime_subscription(subscription: Any | None) -> None:
        if subscription is None:
            return
        close_subscription = getattr(subscription, "aclose", None)
        if callable(close_subscription):
            await close_subscription()

    @staticmethod
    async def _open_runtime_subscription(
        execution_id: str,
        *,
        bus: Any,
    ) -> Any | None:
        """Open the acknowledged live subscription, or ``None`` if unavailable.

        A missing subscription degrades live wake delivery only. Durable journal
        catch-up still runs, so the turn continues and no fact is lost; raising
        here instead propagated a local socket error through the recursion loop
        and terminated an otherwise healthy provider turn.
        """

        open_subscription = getattr(bus, "open_subscription", None)
        if not callable(open_subscription):
            raise RuntimeError(
                "runtime event bus must expose acknowledged open_subscription()"
            )

        last_error: BaseException | None = None
        for attempt in range(1, RUNTIME_SUBSCRIPTION_OPEN_ATTEMPTS + 1):
            try:
                subscription = await open_subscription(execution_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_error = exc
                if attempt >= RUNTIME_SUBSCRIPTION_OPEN_ATTEMPTS:
                    break
                await asyncio.sleep(RUNTIME_SUBSCRIPTION_OPEN_BACKOFF_SECONDS * attempt)
                continue
            if subscription is None:
                last_error = RuntimeError(
                    "runtime event bus returned no acknowledged subscription"
                )
                if attempt >= RUNTIME_SUBSCRIPTION_OPEN_ATTEMPTS:
                    break
                await asyncio.sleep(RUNTIME_SUBSCRIPTION_OPEN_BACKOFF_SECONDS * attempt)
                continue
            return subscription

        logger.warning(
            "[Recursion] Live runtime subscription unavailable after %s attempt(s); "
            "continuing with durable catch-up only (execution=%s): %s",
            RUNTIME_SUBSCRIPTION_OPEN_ATTEMPTS,
            execution_id,
            last_error,
        )
        return None

    async def _read_runtime_journal_page(
        self,
        execution_id: str,
        *,
        after_seq: int,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        resolved_limit = self._ports.catchup_page_size() if limit is None else limit
        normalized_limit = min(
            max(1, int(resolved_limit or 1)),
            RUNTIME_JOURNAL_CATCHUP_HARD_MAX_PAGE_SIZE,
        )
        rows = await self._ports.read_execution_journal_page(
            execution_id=execution_id,
            after_seq=after_seq,
            limit=normalized_limit,
            tail_window=False,
        )
        if not isinstance(rows, list):
            raise RuntimeError("execution journal read port returned a non-list page")
        return [row for row in rows if isinstance(row, dict)]

    @staticmethod
    def _pending_input_identity(payload: Any) -> str:
        if not isinstance(payload, dict):
            return ""
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        injection_id = str(
            metadata.get("injection_id")
            or metadata.get("input_injection_id")
            or payload.get("injection_id")
            or ""
        ).strip()
        if injection_id:
            return f"id:{injection_id}"
        bounded_payload = {
            "user_message": payload.get("user_message", payload.get("text", "")),
            "attachments": payload.get("attachments") if isinstance(payload.get("attachments"), list) else [],
            "metadata": metadata,
        }
        digest = sha256(
            safe_json_dumps(bounded_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return f"digest:{digest}"

    async def _catch_up_runtime_pending_input(
        self,
        execution_id: str,
        *,
        owner_steering_only: bool = False,
    ) -> dict[str, Any] | None:
        snapshot = await self._ports.load_execution_pending_input_snapshot(execution_id)
        if not isinstance(snapshot, dict):
            raise RuntimeError("pending input snapshot port returned a non-dict snapshot")
        revision = max(0, int(snapshot.get("revision", 0) or 0))
        queue = snapshot.get("pending_input_injections")
        durable_queue = [item for item in queue if isinstance(item, dict)] if isinstance(queue, list) else []
        previous_revision = self._runtime_pending_input_revision()
        if revision <= previous_revision:
            return None
        if not durable_queue:
            self._advance_runtime_pending_input_revision(revision)
            return None

        def _build_signal(pending: dict[str, Any]) -> dict[str, Any]:
            return {
                "reason": RuntimeTransitionReason.INPUT_INJECTION_REIGNITION.value,
                "event": {
                    "event": EventType.EXECUTION_PENDING_INPUT_APPENDED.value,
                    "data": {
                        "execution_id": execution_id,
                        "pending_count": len(durable_queue),
                        "payload": clone_json_value(pending),
                        "revision": revision,
                        "source": "durable_pending_input_catchup",
                    },
                },
            }

        pending_prefix = durable_queue[:1]
        signal = _build_signal(pending_prefix[0])
        if owner_steering_only:
            owner_index = next(
                (
                    index
                    for index, pending in enumerate(durable_queue)
                    if self._runtime_signal_preempts_active_generation(_build_signal(pending))
                ),
                None,
            )
            if owner_index is None:
                # Do not consume the snapshot revision merely because a synthetic
                # FIFO head was observed. A later owner append in the same durable
                # queue must remain visible to this owner-only watcher.
                return None
            pending_prefix = durable_queue[: owner_index + 1]
            owner_pending = durable_queue[owner_index]
            signal = _build_signal(owner_pending)
            signal["pending_input_target_identity"] = self._pending_input_identity(owner_pending)
            signal["pending_input_apply_limit"] = len(pending_prefix)

        local_identities = {
            self._pending_input_identity(item)
            for item in self._ports.list_execution_input_injections(execution_id)
        }
        for pending in pending_prefix:
            if pending.get("replayable") is False:
                raise RuntimeError(
                    f"pending input catch-up is not replayable: execution_id={execution_id} "
                    f"reason={pending.get('replay_error') or 'unknown'}"
                )
            durable_identity = self._pending_input_identity(pending)
            if durable_identity in local_identities:
                continue
            self._ports.enqueue_execution_input_injection(execution_id, pending, ensure_identity=False)
            local_identities.add(durable_identity)

        self._advance_runtime_pending_input_revision(revision)
        return signal

    async def _signal_from_live_runtime_event(
        self,
        execution_id: str,
        event: Any,
        *,
        owner_steering_only: bool = False,
    ) -> dict[str, Any] | None:
        wake_fact = normalize_runtime_wake_event(event)
        if wake_fact.source_type == RuntimeWakeSource.PENDING_INPUT:
            # Pub/Sub is only a hint. The replayable pending snapshot is durable truth.
            return await self._catch_up_runtime_pending_input(
                execution_id,
                owner_steering_only=owner_steering_only,
            )
        if owner_steering_only:
            return None
        if wake_fact.is_journal_fact:
            journal_seq = int(wake_fact.journal_seq or 0)
            if journal_seq <= self._runtime_journal_cursor():
                return None
            # Never apply live journal payload directly. Read the ordered durable rows
            # through the hinted sequence and classify the normalized durable envelope.
            return await self._catch_up_runtime_journal(
                execution_id,
                target_seq=journal_seq,
            )
        return self._classify_runtime_abort_signal(event)

    async def _catch_up_runtime_journal(
        self,
        execution_id: str,
        *,
        target_seq: int | None = None,
    ) -> dict[str, Any] | None:
        target = max(0, int(target_seq or 0))
        pages_in_slice = 0
        while True:
            cursor = self._runtime_journal_cursor()
            if target and cursor >= target:
                return None
            page = await self._read_runtime_journal_page(
                execution_id,
                after_seq=cursor,
                limit=self._ports.catchup_page_size(),
            )
            if not page:
                if target and cursor < target:
                    raise RuntimeJournalCatchupError(
                        f"runtime journal catch-up gap: execution_id={execution_id} "
                        f"cursor={cursor} target_seq={target}"
                    )
                return None

            pages_in_slice += 1
            expected_seq = cursor + 1
            for event in page:
                journal_seq = self._journal_seq_from_runtime_event(event)
                if journal_seq <= cursor:
                    continue
                if journal_seq != expected_seq:
                    raise RuntimeJournalCatchupError(
                        f"runtime journal catch-up gap: execution_id={execution_id} "
                        f"expected_seq={expected_seq} observed_seq={journal_seq}"
                    )
                self._advance_runtime_journal_cursor(journal_seq)
                cursor = journal_seq
                expected_seq = cursor + 1
                classified_signal = self._classify_runtime_abort_signal(event)
                if classified_signal is not None:
                    # Stop at the first applicable fact. Later rows from this fetched
                    # page remain semantically unread and are replayed from durability
                    # after the current wake has been applied.
                    return classified_signal
                if target and cursor >= target:
                    return None
            if len(page) < self._ports.catchup_page_size():
                if target and self._runtime_journal_cursor() < target:
                    raise RuntimeJournalCatchupError(
                        f"runtime journal catch-up gap: execution_id={execution_id} "
                        f"cursor={self._runtime_journal_cursor()} target_seq={target}"
                    )
                return None
            if pages_in_slice >= RUNTIME_JOURNAL_CATCHUP_MAX_PAGES_PER_SLICE:
                pages_in_slice = 0
                await asyncio.sleep(0)

    def _classify_runtime_abort_signal(self, event: Any) -> dict[str, Any] | None:
        wake_fact = normalize_runtime_wake_event(event)
        if wake_fact.source_type == RuntimeWakeSource.PENDING_INPUT and wake_fact.should_resume:
            return {"reason": RuntimeTransitionReason.INPUT_INJECTION_REIGNITION.value, "event": event, "runtime_wake_fact": wake_fact}

        if not wake_fact.is_journal_fact or wake_fact.source_type not in _ABORTABLE_RUNTIME_WAKE_SOURCES:
            return None

        if not wake_fact.should_resume:
            return None

        signal_data = extract_runtime_event_data(event)
        current_processor_id = str(getattr(getattr(self.runner, "processor", None), "processor_id", "") or "").strip()
        signal_processor_id = ""
        payload = signal_data.get("payload")
        if isinstance(payload, dict):
            payload_data = payload.get("data")
            if isinstance(payload_data, dict):
                signal_processor_id = str(payload_data.get("processor_id") or "").strip()
        if current_processor_id and signal_processor_id and current_processor_id != signal_processor_id:
            return None
        return {
            "reason": RuntimeTransitionReason.JOURNAL_APPEND_REIGNITION.value,
            "event": event,
            "signal_data": signal_data,
            "journal_event_type": wake_fact.journal_event_type,
            "runtime_wake_fact": wake_fact,
        }

    async def _drain_buffered_runtime_subscription(
        self,
        execution_id: str,
        subscription: Any,
        *,
        owner_steering_only: bool = False,
    ) -> dict[str, Any] | None:
        if subscription is None:
            return None
        get_nowait = getattr(subscription, "get_nowait", None)
        if not callable(get_nowait):
            raise RuntimeError(
                "acknowledged runtime subscription must expose get_nowait()"
            )
        while True:
            event = await get_nowait()
            if event is None:
                return None
            signal = await self._signal_from_live_runtime_event(
                execution_id,
                event,
                owner_steering_only=owner_steering_only,
            )
            if signal is not None:
                return signal

    async def _bootstrap_runtime_watcher(
        self,
        execution_id: str,
        *,
        subscription: Any,
        owner_steering_only: bool = False,
    ) -> dict[str, Any] | None:
        pending_input_signal = await self._catch_up_runtime_pending_input(
            execution_id,
            owner_steering_only=owner_steering_only,
        )
        if pending_input_signal is not None:
            return pending_input_signal
        if not owner_steering_only:
            catchup_signal = await self._catch_up_runtime_journal(execution_id)
            if catchup_signal is not None:
                return catchup_signal
        return await self._drain_buffered_runtime_subscription(
            execution_id,
            subscription,
            owner_steering_only=owner_steering_only,
        )

    async def _consume_runtime_subscription(
        self,
        execution_id: str,
        subscription: Any,
        *,
        owner_steering_only: bool = False,
    ) -> dict[str, Any] | None:
        iterator = subscription.__aiter__()
        while True:
            try:
                event = await anext(iterator)
            except StopAsyncIteration as exc:
                raise RuntimeSubscriptionDisconnected("runtime subscription ended") from exc
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                raise RuntimeSubscriptionDisconnected(str(exc)) from exc

            signal = await self._signal_from_live_runtime_event(
                execution_id,
                event,
                owner_steering_only=owner_steering_only,
            )
            if signal is not None:
                return signal

    async def _wait_for_runtime_abort_signal(
        self,
        execution_id: str,
        *,
        subscription: Any | None = None,
        bus: Any | None = None,
        ready_event: asyncio.Event | None = None,
        owner_steering_only: bool = False,
    ) -> dict[str, Any] | None:
        runtime_bus = bus or self._ports.get_event_bus()
        active_subscription = subscription
        try:
            while True:
                try:
                    if active_subscription is None:
                        active_subscription = await self._open_runtime_subscription(
                            execution_id,
                            bus=runtime_bus,
                        )
                        if active_subscription is None:
                            # No live subscription: durable catch-up already ran and
                            # the provider stream keeps its own ownership.
                            return None

                    bootstrap_signal = await self._bootstrap_runtime_watcher(
                        execution_id,
                        subscription=active_subscription,
                        owner_steering_only=owner_steering_only,
                    )
                    if bootstrap_signal is not None:
                        return bootstrap_signal

                    if ready_event is not None:
                        ready_event.set()
                    return await self._consume_runtime_subscription(
                        execution_id,
                        active_subscription,
                        owner_steering_only=owner_steering_only,
                    )
                except RuntimeSubscriptionDisconnected as exc:
                    logger.warning(
                        "[Recursion] Runtime subscription disconnected; reopening with durable catch-up: %s",
                        exc,
                    )
                    await self._close_runtime_subscription(active_subscription)
                    active_subscription = None
                    if ready_event is not None:
                        ready_event.clear()
                    continue
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[Recursion] Runtime abort watcher failed closed")
            raise
        finally:
            await self._close_runtime_subscription(active_subscription)

    async def _apply_runtime_abort_signal(
        self,
        *,
        cycle: object,
        messages_for_llm: list[object],
        signal: dict[str, object],
    ) -> AsyncGenerator[object, None]:
        async for event in apply_runtime_abort_signal(
            runner=self.runner,
            ports=self._application_ports,
            cycle=cycle,
            messages_for_llm=messages_for_llm,
            signal=signal,
            list_execution_input_injections=(
                self._ports.list_execution_input_injections
            ),
            pending_input_identity=self._pending_input_identity,
        ):
            yield event

    @staticmethod
    def _pending_input_metadata_from_runtime_signal(signal: dict[str, Any]) -> dict[str, Any]:
        event = signal.get("event") if isinstance(signal.get("event"), dict) else {}
        event_data = event.get("data") if isinstance(event.get("data"), dict) else {}
        payload = event_data.get("payload") if isinstance(event_data.get("payload"), dict) else {}
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        return metadata

    def _runtime_signal_preempts_active_generation(self, signal: dict[str, Any]) -> bool:
        """Record the observed steering intent, then apply the unchanged decision.

        Step 1 of the provider-native steering design observes intent without routing
        on it. The decision itself is unchanged: nothing below branches on intent yet.
        """

        preempts = self._decide_runtime_signal_preemption(signal)
        self._record_steering_intent_observation(signal=signal, preempts=preempts)
        return preempts

    def _record_steering_intent_observation(self, *, signal: dict[str, Any], preempts: bool) -> None:
        """Record owner steering intent without acting on it.

        Absence and unrecognized values are recorded as such rather than defaulted.
        The measurement this step exists to produce is whether producers send intent
        at all, so writing a default here would destroy the only signal we want.
        """

        try:
            reason = str(signal.get("reason") or "").strip().lower()
            if reason not in {
                RuntimeTransitionReason.INPUT_INJECTION_REIGNITION.value,
                "pending_input_appended",
            }:
                return
            metadata = self._pending_input_metadata_from_runtime_signal(signal)
            raw_intent = metadata.get(STEER_INTENT_FIELD) if isinstance(metadata, dict) else None
            normalized = normalize_steer_intent(raw_intent)
            if raw_intent is None:
                observed = "absent"
            elif normalized is None:
                observed = "unrecognized"
            else:
                observed = normalized
            observability_logger.info(
                "[Recursion] Steering intent observed: intent=%s preempts=%s",
                observed,
                preempts,
            )
        except Exception:
            logger.debug("[Recursion] Steering intent observation failed", exc_info=True)

    def _decide_runtime_signal_preemption(self, signal: dict[str, Any]) -> bool:
        """Only explicit owner steering may preempt an active provider generation.

        Journal facts are already durable and are therefore applied after provider
        settlement. Pending-input compatibility keeps legacy metadata-free/UI owner
        input preemptive, while known synthetic, Skill, resident-AI, and worker input
        can never take ownership of the active generation.
        """

        reason = str(signal.get("reason") or "").strip().lower()
        if reason not in {
            RuntimeTransitionReason.INPUT_INJECTION_REIGNITION.value,
            "pending_input_appended",
        }:
            return False

        metadata = self._pending_input_metadata_from_runtime_signal(signal)
        if not metadata:
            return True
        if (
            metadata.get("synthetic") is True
            or metadata.get("is_meta") is True
            or isinstance(metadata.get("skill_invocation"), dict)
            or str(metadata.get("input_injection_owner") or "").strip().lower() == "skill"
            or str(metadata.get("visibility") or "").strip().lower() == "model_context"
            or metadata.get("user_visible_projection") is False
            or metadata.get("durable_actor_input_boundary") is True
        ):
            return False

        actor = metadata.get("actor") if isinstance(metadata.get("actor"), dict) else None
        if actor is None and isinstance(metadata.get("ingress_actor"), dict):
            actor = metadata.get("ingress_actor")
        if isinstance(actor, dict):
            actor_kind = str(actor.get("kind") or actor.get("type") or "").strip().lower()
            if actor_kind:
                return actor_kind == "owner_user" and actor.get("synthetic") is not True

        # Trusted legacy UI producers historically supplied only {origin: "ui"}
        # (or no metadata, handled above). Any other unidentified metadata is not
        # sufficient authority to cancel the active provider generation.
        return str(metadata.get("origin") or "").strip().lower() == "ui"

__all__ = [
    "RuntimeJournalCatchupError",
    "RuntimeSubscriptionDisconnected",
    "RuntimeWakeApplicationPorts",
    "RuntimeWakeJournalObserver",
    "RuntimeWakeObservationPorts",
]
