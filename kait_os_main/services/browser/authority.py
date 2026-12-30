from __future__ import annotations

import asyncio
import contextlib
import html

import inspect
import json
import logging
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from kait_os_main.utils.text_coercion import coerce_optional_text
import kait_os_main.contracts.browser.timeouts as browser_timeouts
from kait_os_main.services.browser import runtime_adapters as _browser_runtime_adapters_pkg
from kait_os_main.contracts.browser import (
    BROWSER_DEFAULT_EXTRACT_LIMIT,
    BROWSER_DEFAULT_TEXT_MAX_CHARS,
    BROWSER_DEFAULT_GRID_LIMIT,
    BrowserActionKind,
    BrowserActionRequest,
    BrowserActionResult,
    BrowserActionTarget,
    BrowserExtractKind,
    BrowserFormField,
    BrowserPolicyContract,
    BrowserTabContract,
    BrowserSessionContract,
    BrowserSnapshotContract,
    BrowserTargetIdentity,
    BrowserSnapshotOptions,
    BrowserSnapshotRef,
    SurfaceSessionContract,
    canonicalize_visible_browser_slot_type,
    is_browser_modal_response_action,
    is_browser_mutation_action,
    resolve_browser_result_limit,
    resolve_browser_overview_params,
    resolve_browser_text_max_chars,
)

from kait_os_main.contracts.browser.compatibility import (
    BROWSER_USE_EPHEMERAL_REUSE_SIGNATURE_FIELD,
    build_browser_use_ephemeral_reuse_signature,
)
from kait_os_main.core.execution.backend_resolver import is_arq_backend
from kait_os_main.core.runtime.service_ports import get_arq_pool
from kait_os_main.core.viewport.base import BaseViewportSession
from kait_os_main.core.viewport.browser_control_subscription import BrowserControlSubscriptionIdentity
from kait_os_main.core.viewport.manager import (
    RemoteViewportOwnerRoutingError,
    RemoteViewportSession,
    ViewportOwnerRoutingMetadata,
    ViewportSessionManager,
    build_viewport_owner_proxy_headers,
    build_viewport_session_occupancy_payload,
    get_viewport_manager,
    resolve_viewport_control_plane_routing_metadata,
)

from .policy import BrowserPolicyEvaluator
from .interaction import BrowserBackgroundTargetUnsupportedError, BrowserSnapshotRefStaleError, BrowserTargetResolutionError
from .runtime_state import (
    BrowserRuntimeMutationLaneLease,
    build_browser_runtime_scope_key,
    get_browser_runtime_state_store,
)
from .runtime_artifacts import _screenshot_root
from .control_presence import BrowserControlPresenceProjector, browser_control_action_id
from kait_os_main.utils.text_truncation import truncate_text_head, truncate_text_middle
from .runtime_adapters.base import BrowserRuntimeAdapter
from .runtime_adapters.registry import BrowserRuntimeAdapterRegistry

logger = logging.getLogger(__name__)

_EXTRACT_TEXT_FIELDS = frozenset({"content", "excerpt", "text", "markdown"})
# Reading kinds are written front to back; a middle cut removes the argument.
_EXTRACT_HEAD_FIRST_KINDS = frozenset({"text", "text_excerpt", "markdown", "content", "visible_text"})


def _truncate_extract_text_payload(value: Any, *, max_chars: int) -> Any:
    """Apply the caller's extract budget as the single owner of text truncation.

    One extract answer repeats the same page text under several names
    (``content``/``text``/``markdown``/``excerpt``, and again inside
    ``item``/``items``). The budget charges that one fact once: the canonical
    field is cut first, every exact copy of it is re-derived from that one cut,
    and every other string in a text field is charged what is left. Nothing
    leaves here outside the budget, so the reported character counts describe
    the text the caller actually receives.
    """

    remaining = max(0, int(max_chars))
    canonical_key = next(
        (
            key
            for key in ("content", "text", "markdown", "excerpt")
            if isinstance(value, dict) and isinstance(value.get(key), str)
        ),
        None,
    )
    canonical_original = value.get(canonical_key) if isinstance(value, dict) and canonical_key is not None else None
    kind = str(value.get("kind") or "").strip() if isinstance(value, dict) else ""
    apply_budget = truncate_text_head if kind in _EXTRACT_HEAD_FIRST_KINDS else truncate_text_middle
    text_chars_seen = 0
    text_chars_returned = 0
    truncated = False

    # The canonical text is the answer that was asked for, so it is charged
    # before anything that echoes it; otherwise a copy sitting earlier in the
    # payload could spend the budget and leave the real answer empty.
    canonical_rendered: str | None = None
    canonical_cut = False
    if isinstance(canonical_original, str):
        canonical_rendered = apply_budget(canonical_original, max_chars=remaining) if remaining > 0 else ""
        text_chars_seen += len(canonical_original)
        text_chars_returned += len(canonical_rendered)
        remaining = max(0, remaining - len(canonical_rendered))
        canonical_cut = canonical_rendered != canonical_original
        truncated = truncated or canonical_cut

    def _visit(item: Any, *, parent_key: str | None = None, at_root: bool = False) -> Any:
        nonlocal remaining, text_chars_seen, text_chars_returned, truncated
        if isinstance(item, dict):
            return {key: _visit(child, parent_key=str(key)) for key, child in item.items()}
        if isinstance(item, list):
            return [_visit(child, parent_key=parent_key) for child in item]
        if isinstance(item, str) and parent_key in _EXTRACT_TEXT_FIELDS:
            if canonical_rendered is not None:
                if at_root and parent_key == canonical_key:
                    return canonical_rendered
                if item == canonical_original:
                    # The same string is one fact under two names. It is
                    # re-derived from the single cut instead of being charged
                    # again (which would halve the real content and then call
                    # it truncated) or waved through (which would return text
                    # the budget never accounted for).
                    return canonical_rendered
            # A lead, a line or a block is its own text even when it opens with
            # the same words: it is charged like any other string.
            text_chars_seen += len(item)
            if remaining <= 0:
                truncated = truncated or bool(item)
                return ""
            rendered = apply_budget(item, max_chars=remaining)
            used = len(rendered)
            text_chars_returned += used
            remaining = max(0, remaining - used)
            truncated = truncated or rendered != item
            return rendered
        return item

    if isinstance(value, dict):
        result: Any = {key: _visit(child, parent_key=str(key), at_root=True) for key, child in value.items()}
    else:
        result = _visit(value)
    if not isinstance(result, dict):
        return result

    if canonical_rendered is not None:
        # These counters report the canonical reading projection, the same fact
        # the DOM producer measures. Copies are slices of that one text, so
        # summing them would claim the page holds more characters than it does.
        text_chars_seen = len(canonical_original or "")
        text_chars_returned = len(canonical_rendered)

    # The producer's own flags already speak about the canonical text.
    producer_truncated = bool(result.get("truncated") or result.get("content_truncated"))
    # ``truncated`` answers "was anything you would have received dropped?";
    # ``content_truncated`` answers the narrower "was the page text itself cut?".
    # Emptying a spent copy is the first, not the second.
    final_truncated = producer_truncated or truncated
    content_truncated = producer_truncated or canonical_cut
    # The DOM producer may already have applied max_chars. Its measured full
    # size remains authoritative; do not reset omitted=0 from the bounded copy.
    full_text_chars = max(int(result.get("full_text_chars") or 0), text_chars_seen)
    result["returned_text_chars"] = text_chars_returned
    result["omitted_text_chars"] = max(0, full_text_chars - text_chars_returned)
    result["full_text_chars"] = full_text_chars
    if final_truncated:
        result["truncated"] = True
    if content_truncated and "content_truncated" in result:
        result["content_truncated"] = True
    stats = result.get("stats")
    if isinstance(stats, dict):
        stats["total_chars"] = max(int(stats.get("total_chars") or 0), full_text_chars)
        stats["returned_chars"] = text_chars_returned
        stats["omitted_chars"] = max(0, stats["total_chars"] - text_chars_returned)
        stats["max_chars"] = max_chars
        if content_truncated:
            stats["content_truncated"] = True
    return result


class BrowserSessionScopeMismatch(LookupError):
    """Explicit browser session target exists, but not in the caller's current owner/bound scope."""

    error_code = "browser_scope_mismatch"

    def __init__(
        self,
        *,
        requested_session_id: str,
        requested_owner_profile_id: str | None,
        requested_bound_ai_id: str | None,
        actual_owner_profile_id: str | None,
        actual_bound_ai_id: str | None,
        mismatch_fields: tuple[str, ...],
    ) -> None:
        self.requested_session_id = requested_session_id
        self.requested_owner_profile_id = requested_owner_profile_id
        self.requested_bound_ai_id = requested_bound_ai_id
        self.actual_owner_profile_id = actual_owner_profile_id
        self.actual_bound_ai_id = actual_bound_ai_id
        self.mismatch_fields = mismatch_fields
        mismatch_summary = ", ".join(mismatch_fields) or "scope"
        super().__init__(
            f"Browser session '{requested_session_id}' exists but is outside the current browser tool scope "
            f"(mismatch: {mismatch_summary})."
        )

    def to_browser_error_payload(self, *, action: str) -> dict[str, Any]:
        return {
            "ok": False,
            "action": action,
            "error": str(self),
            "error_code": self.error_code,
            "scope_mismatch": {
                "requested_session_id": self.requested_session_id,
                "mismatch_fields": list(self.mismatch_fields),
                "requested": {
                    "owner_profile_id": self.requested_owner_profile_id,
                    "bound_ai_id": self.requested_bound_ai_id,
                },
                "actual": {
                    "owner_profile_id": self.actual_owner_profile_id,
                    "bound_ai_id": self.actual_bound_ai_id,
                },
                "hint": (
                    "This is a current scope mismatch; it does not prove the session's ownership changed. "
                    "Call browser.discover and re-resolve the same explicit session_id only if it is connected and authorized. "
                    "Do not override owner/bound identifiers or silently open a replacement session."
                ),
            },
            "recovery": {"next_action": "discover", "safe_retry": False},
        }


@dataclass(frozen=True, slots=True)
class BrowserSessionAccess:
    """Resolved runtime target plus the exact scope required for follow-up operations."""

    runtime_session: BaseViewportSession
    runtime_session_id: str
    browser_session: BrowserSessionContract
    surface_session: SurfaceSessionContract
    user_id: str | None
    owner_profile_id: str | None
    bound_ai_id: str | None
    browser_workspace_id: str | None


def _session_recency_value(session: dict[str, Any]) -> float:
    for key in ("updated_at", "created_at"):
        raw = session.get(key)
        if not isinstance(raw, str):
            continue
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
    return 0.0


def _call_accepts_keyword(callable_value: Any, keyword: str) -> bool:
    """Return whether a current or compatibility callable accepts one keyword."""

    try:
        parameters = tuple(inspect.signature(callable_value).parameters.values())
    except (TypeError, ValueError):
        return False
    return any(
        parameter.name == keyword or parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )


def _operator_adapter_kwargs(callable_value: Any, operator_ai_id: str | None) -> dict[str, str]:
    resolved_operator_ai_id = coerce_optional_text(operator_ai_id)
    if resolved_operator_ai_id is None or not _call_accepts_keyword(callable_value, "operator_ai_id"):
        return {}
    return {"operator_ai_id": resolved_operator_ai_id}


def _decode_remote_session_id(raw_session_id: Any) -> str | None:
    if isinstance(raw_session_id, bytes):
        raw_session_id = raw_session_id.decode()
    return coerce_optional_text(raw_session_id)


def _decode_remote_session_summary(raw_payload: Any) -> dict[str, Any] | None:
    if raw_payload is None:
        return None
    if isinstance(raw_payload, bytes):
        raw_payload = raw_payload.decode()
    if isinstance(raw_payload, str):
        try:
            decoded = json.loads(raw_payload)
        except json.JSONDecodeError:
            return None
        return dict(decoded) if isinstance(decoded, dict) else None
    if isinstance(raw_payload, dict):
        return dict(raw_payload)
    return None


def _default_runtime_adapters() -> tuple[BrowserRuntimeAdapter, ...]:
    from .runtime_adapters.browser_use import BrowserUseRuntimeAdapter
    from .runtime_adapters.remote_browser_use import RemoteBrowserUseRuntimeAdapter, RemoteChromiumRuntimeAdapter
    from .runtime_adapters import chromium_attached as chromium_attached_module

    try:
        setattr(_browser_runtime_adapters_pkg, "chromium_attached", chromium_attached_module)
    except Exception:
        logger.debug("Browser runtime adapter compatibility projection failed", exc_info=True)
    return (
        RemoteChromiumRuntimeAdapter(),
        chromium_attached_module.ChromiumAttachedBrowserRuntimeAdapter(),
        RemoteBrowserUseRuntimeAdapter(),
        BrowserUseRuntimeAdapter(),
    )


def _current_get_arq_pool() -> Callable[[], Any]:
    """Resolve Redis pool accessor through the current module for hot-reload/test isolation."""
    current_module = sys.modules.get(__name__)
    candidate = getattr(current_module, "get_arq_pool", None) if current_module is not None else None
    return candidate if callable(candidate) else get_arq_pool


def _explicit_target_scope(
    adapter: Any,
    session: BaseViewportSession,
    target_id: str | None,
    target_generation: int | None,
    policy: BrowserPolicyContract,
) -> Any:
    scope = getattr(adapter, "explicit_target_scope", None)
    if callable(scope):
        return scope(session, target_id, target_generation, policy)
    if target_id is None:
        return contextlib.nullcontext()
    raise BrowserBackgroundTargetUnsupportedError(
        "This browser runtime cannot run commands on an explicit tab; use tab_select first.",
        payload={"target_id": target_id, "side_effect_started": False},
    )


def _explicit_target_generation(params: dict[str, Any]) -> int | None:
    if not (params.get("target_id") or params.get("targetId")):
        return None
    generation = params.get("target_generation", params.get("targetGeneration"))
    return generation if type(generation) is int and generation > 0 else None


def _evidence_screenshot_request(request: BrowserActionRequest) -> BrowserActionRequest:
    """Evidence for an action is a capture of the tab it ran on, not the tab in front."""
    target_id = coerce_optional_text(request.params.get("target_id") or request.params.get("targetId"))
    if target_id is None or request.kind in {BrowserActionKind.TAB_NEW, BrowserActionKind.TAB_SELECT, BrowserActionKind.TAB_CLOSE}:
        return BrowserActionRequest(kind=BrowserActionKind.SCREENSHOT)
    generation = request.target_generation if request.target_generation is not None else _explicit_target_generation(request.params)
    params: dict[str, Any] = {"target_id": target_id}
    if generation is not None:
        params["target_generation"] = generation
    return BrowserActionRequest(kind=BrowserActionKind.SCREENSHOT, params=params, target_generation=generation)


class BrowserAuthorityService:
    """Canonical browser-domain service that sits above viewport/runtime details."""

    def __init__(
        self,
        viewport_manager_getter: Callable[[], ViewportSessionManager] = get_viewport_manager,
        runtime_adapters: Sequence[BrowserRuntimeAdapter] | None = None,
        *,
        allow_same_user_session_sharing: bool = False,
        upload_admission: Any = None,
        upload_browser_config: Any = None,
    ) -> None:
        self._upload_browser_config = upload_browser_config
        self._upload_admission = upload_admission
        self._viewport_manager_getter = viewport_manager_getter
        self._allow_same_user_session_sharing = bool(allow_same_user_session_sharing)
        self._runtime_adapter_registry = BrowserRuntimeAdapterRegistry(
            tuple(runtime_adapters or _default_runtime_adapters())
        )
        self._runtime_state = get_browser_runtime_state_store()
        self._control_presence_projector = BrowserControlPresenceProjector()

    @staticmethod
    def browser_session_id_for_runtime_session(session_id: str) -> str:
        return f"browser:{session_id}"

    @staticmethod
    def surface_session_id_for_runtime_session(session_id: str) -> str:
        return f"surface:browser:{session_id}"

    @staticmethod
    def runtime_session_id_from_any(raw_id: str) -> str:
        if raw_id.startswith("browser:"):
            return raw_id.removeprefix("browser:")
        if raw_id.startswith("surface:browser:"):
            return raw_id.removeprefix("surface:browser:")
        return raw_id

    @staticmethod
    def _format_timeout_seconds(timeout_seconds: float) -> int | float:
        if float(timeout_seconds).is_integer():
            return int(timeout_seconds)
        return round(float(timeout_seconds), 3)

    @staticmethod
    def _consume_timed_out_adapter_task(
        task: asyncio.Task[Any],
        *,
        browser_session_id: str,
        action: str,
    ) -> None:
        try:
            task.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.debug(
                "Timed-out browser adapter action later failed session=%s action=%s error=%s",
                browser_session_id,
                action,
                exc,
                exc_info=True,
            )

    @staticmethod
    def _browser_action_timeout_error_code(action: BrowserActionKind) -> str:
        if action is BrowserActionKind.GET_STATE:
            return "browser_state_timeout"
        if action is BrowserActionKind.SCREENSHOT:
            return "browser_screenshot_timeout"
        return "browser_action_timeout"

    async def _salvage_timed_out_navigation_result(
        self,
        *,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        browser_session_id: str,
        runtime_session_id: str,
        timeout_seconds: float,
        phase: str,
        cancellation_requested: bool,
        policy: BrowserPolicyContract,
    ) -> BrowserActionResult | None:
        if request.kind is not BrowserActionKind.NAVIGATE:
            return None
        try:
            adapter = self._resolve_adapter(session)
            probe = await asyncio.wait_for(
                adapter.execute_action(session, BrowserActionRequest(kind=BrowserActionKind.GET_STATE), policy),
                timeout=1.0,
            )
        except Exception:
            return None
        if not probe.success:
            return None
        final_url = probe.payload.get("url") or probe.payload.get("current_url")
        requested_url = request.url or ""
        requested_matches = bool(
            final_url
            and (
                final_url == requested_url
                or str(final_url).startswith(requested_url)
            )
        )
        payload = {
            "url": requested_url,
            "current_url": final_url,
            "current_title": probe.payload.get("title") or probe.payload.get("current_title"),
            "final_url": final_url,
            "status": "late_success_after_timeout",
            "timeout_seconds": self._format_timeout_seconds(timeout_seconds),
            "phase": phase,
            "browser_session_id": browser_session_id,
            "runtime_session_id": runtime_session_id,
            "cancellation_requested": cancellation_requested,
            "warning": "Navigation exceeded the adapter timeout but the post-timeout browser state matches the requested URL.",
        }
        if requested_matches:
            return BrowserActionResult(kind=request.kind, success=True, payload=payload)
        return None

    @classmethod
    def _build_timed_out_mutation_acknowledgement_result(
        cls,
        *,
        request: BrowserActionRequest,
        browser_session_id: str,
        runtime_session_id: str,
        timeout_seconds: float,
        phase: str,
        cancellation_requested: bool,
        timed_acknowledgement: dict[str, Any],
    ) -> BrowserActionResult | None:
        effect_status = str(timed_acknowledgement.get("effect_status") or "").strip().lower()
        acknowledgement = timed_acknowledgement.get("acknowledgement")
        if effect_status not in {"committed", "partial", "not_applied", "unknown"}:
            return None
        if not isinstance(acknowledgement, dict):
            acknowledgement = {"status": effect_status}
        timeout_value = cls._format_timeout_seconds(timeout_seconds)
        outcome_unknown = effect_status in {"partial", "unknown"}
        side_effect_possible = effect_status in {"committed", "partial", "unknown"}
        status_by_effect = {
            "committed": "committed_after_timeout",
            "partial": "timeout_partial",
            "not_applied": "timeout_not_applied",
            "unknown": "timeout",
        }
        payload = {
            "error_code": cls._browser_action_timeout_error_code(request.kind),
            "status": status_by_effect[effect_status],
            "outcome_unknown": outcome_unknown,
            "side_effect_possible": side_effect_possible,
            "effect_status": effect_status,
            "timeout_seconds": timeout_value,
            "phase": phase,
            "browser_session_id": browser_session_id,
            "runtime_session_id": runtime_session_id,
            "cancellation_requested": cancellation_requested,
            "acknowledgement": acknowledgement,
            "recovery": {
                "safe_retry": False,
                "next_action": (
                    "continue_from_verified_postcondition"
                    if effect_status == "committed"
                    else "inspect_acknowledgement_before_manual_recovery"
                ),
                "fallback_action": "stop_and_reopen_session_if_repeated",
                "do_not_poll_indefinitely": True,
                "reason": f"browser_mutation_{effect_status}_after_timeout",
            },
        }
        if outcome_unknown:
            cls._apply_evaluate_retry_ambiguity(request=request, payload=payload)
        if effect_status == "committed":
            return BrowserActionResult(kind=request.kind, success=True, payload=payload)
        return BrowserActionResult(
            kind=request.kind,
            success=False,
            payload=payload,
            error=f"Browser {request.kind.value} timed out after {timeout_value}s during {phase}.",
        )

    @classmethod
    def _apply_evaluate_retry_ambiguity(
        cls,
        *,
        request: BrowserActionRequest,
        payload: dict[str, Any],
    ) -> None:
        """Report evaluate's real ambiguity: whether the script started.

        evaluate is mutation-classified because arbitrary script *may* mutate. That is
        correct for permission gating and wrong as a retry verdict: a read-only script
        that timed out is safe to retry, and a blanket safe_retry=false leaves the caller
        unable to tell the two cases apart. Report the ambiguity where it actually is -
        whether the script started - rather than asserting an effect never observed.

        Both timeout builders must report this. When only one did, the verdict depended
        on which internal path produced the timeout: the acknowledgement path (taken
        whenever the adapter can acknowledge a mutation) still said plain
        ``browser_mutation_unknown_after_timeout``.
        """
        if request.kind is not BrowserActionKind.EVALUATE:
            return
        recovery = payload.get("recovery")
        if not isinstance(recovery, dict):
            return
        recovery["retry_safety"] = "unknown"
        recovery["retry_condition"] = (
            "Retry only if the script is read-only or idempotent; a timed-out script may still be running in the page."
        )
        recovery["reason"] = "browser_evaluate_script_start_unknown"
        # The evaluate wrapper always returns a marker envelope, so a timeout means no
        # envelope arrived: the script may never have started or may still be running.
        payload["script_started"] = "unknown"

    @classmethod
    def _build_adapter_action_timeout_result(
        cls,
        *,
        request: BrowserActionRequest,
        browser_session_id: str,
        runtime_session_id: str,
        timeout_seconds: float,
        phase: str,
        cancellation_requested: bool,
        post_timeout_state: dict[str, Any] | None = None,
        runtime_task_pending: bool = False,
    ) -> BrowserActionResult:
        timeout_value = cls._format_timeout_seconds(timeout_seconds)
        error_code = cls._browser_action_timeout_error_code(request.kind)
        error_message = (
            f"Browser {request.kind.value} timed out after {timeout_value}s during {phase}."
        )
        # Overview is read-classified for permission/presence, but its lazy
        # sweep scrolls the document and can trigger page handlers. A timeout
        # cannot prove restoration or absence of those effects.
        mutation_outcome_unknown = is_browser_mutation_action(request.kind) or request.kind is BrowserActionKind.OVERVIEW
        recovery: dict[str, Any] = {
            "safe_retry": not mutation_outcome_unknown,
            "next_action": (
                "inspect_post_timeout_state_before_manual_recovery"
                if mutation_outcome_unknown
                else "discover_then_retry_once"
            ),
            "fallback_action": "stop_and_reopen_session_if_repeated",
            "do_not_poll_indefinitely": True,
        }
        if mutation_outcome_unknown:
            recovery["reason"] = "browser_mutation_outcome_unknown"
        payload: dict[str, Any] = {
            "error_code": error_code,
            "status": "timeout",
            "outcome_unknown": mutation_outcome_unknown,
            "side_effect_possible": mutation_outcome_unknown,
            "effect_status": "unknown" if mutation_outcome_unknown else "not_applicable",
            "timeout_seconds": timeout_value,
            "phase": phase,
            "browser_session_id": browser_session_id,
            "runtime_session_id": runtime_session_id,
            "cancellation_requested": cancellation_requested,
            "recovery": recovery,
        }
        cls._apply_evaluate_retry_ambiguity(request=request, payload=payload)
        if runtime_task_pending:
            payload["runtime_task_pending"] = True
        if post_timeout_state:
            payload["post_timeout_state"] = post_timeout_state
        return BrowserActionResult(
            kind=request.kind,
            success=False,
            payload=payload,
            error=error_message,
        )

    async def _execute_adapter_action_bounded(
        self,
        adapter: BrowserRuntimeAdapter,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
        *,
        browser_session_id: str,
        phase: str = "adapter_action",
        operator_ai_id: str | None = None,
        mutation_lease: BrowserRuntimeMutationLaneLease | None = None,
    ) -> BrowserActionResult:
        adapter_kwargs = _operator_adapter_kwargs(adapter.execute_action, operator_ai_id)
        timeout_ms = browser_timeouts.resolve_browser_action_timeout_ms(
            request.kind, request.timeout_ms, wait_ms=request.time_ms
        )
        if timeout_ms <= 0:
            return await adapter.execute_action(session, request, policy, **adapter_kwargs)
        timeout_seconds = max(timeout_ms / 1000.0, 0.001)
        pre_action_evidence: dict[str, Any] | None = None
        if is_browser_mutation_action(request.kind):
            try:
                pre_action_evidence = await asyncio.wait_for(
                    adapter.capture_pre_action_evidence(session, request, policy),
                    timeout=min(max(timeout_seconds * 0.2, 0.05), 0.25),
                )
            except Exception:
                pre_action_evidence = None
        task = asyncio.create_task(
            adapter.execute_action(session, request, policy, **adapter_kwargs),
            name=f"browser-adapter:{request.kind.value}:{browser_session_id}",
        )
        if mutation_lease is not None:
            mutation_lease.hold_until(task)
        try:
            done, _pending = await asyncio.wait({task}, timeout=timeout_seconds)
        except BaseException:
            task.add_done_callback(
                lambda finished: self._consume_timed_out_adapter_task(
                    finished,
                    browser_session_id=browser_session_id,
                    action=request.kind.value,
                )
            )
            raise
        if task in done:
            return await task
        if is_browser_mutation_action(request.kind):
            late_completion_grace_seconds = min(max(timeout_seconds * 0.15, 0.025), 0.25)
            try:
                return await asyncio.wait_for(asyncio.shield(task), timeout=late_completion_grace_seconds)
            except TimeoutError:
                pass
        cancellation_requested = task.cancel()
        task.add_done_callback(
            lambda finished: self._consume_timed_out_adapter_task(
                finished,
                browser_session_id=browser_session_id,
                action=request.kind.value,
            )
        )
        cancellation_settle_seconds = min(max(timeout_seconds * 0.1, 0.01), 0.1)
        await asyncio.wait({task}, timeout=cancellation_settle_seconds)
        if not task.done():
            logger.warning(
                "Browser adapter mutation remains pending after cancellation session=%s action=%s; suppressing same-runtime timeout probes",
                browser_session_id,
                request.kind.value,
            )
            return self._build_adapter_action_timeout_result(
                request=request,
                browser_session_id=browser_session_id,
                runtime_session_id=getattr(
                    session,
                    "session_id",
                    self.runtime_session_id_from_any(browser_session_id),
                ),
                timeout_seconds=timeout_seconds,
                phase=phase,
                cancellation_requested=cancellation_requested,
                runtime_task_pending=True,
            )
        salvaged = await self._salvage_timed_out_navigation_result(
            session=session,
            request=request,
            browser_session_id=browser_session_id,
            runtime_session_id=getattr(session, "session_id", self.runtime_session_id_from_any(browser_session_id)),
            timeout_seconds=timeout_seconds,
            phase=phase,
            cancellation_requested=cancellation_requested,
            policy=policy,
        )
        if salvaged is not None:
            return salvaged

        if is_browser_mutation_action(request.kind):
            try:
                timed_acknowledgement = await asyncio.wait_for(
                    adapter.verify_timed_out_mutation(
                        session,
                        request,
                        policy,
                        pre_action_evidence=pre_action_evidence,
                    ),
                    timeout=1.0,
                )
            except Exception:
                timed_acknowledgement = None
            if isinstance(timed_acknowledgement, dict):
                acknowledged = self._build_timed_out_mutation_acknowledgement_result(
                    request=request,
                    browser_session_id=browser_session_id,
                    runtime_session_id=getattr(
                        session,
                        "session_id",
                        self.runtime_session_id_from_any(browser_session_id),
                    ),
                    timeout_seconds=timeout_seconds,
                    phase=phase,
                    cancellation_requested=cancellation_requested,
                    timed_acknowledgement=timed_acknowledgement,
                )
                if acknowledged is not None:
                    return acknowledged

        logger.warning(
            "Browser adapter action timed out session=%s action=%s timeout_seconds=%s phase=%s cancellation_requested=%s",
            browser_session_id,
            request.kind.value,
            self._format_timeout_seconds(timeout_seconds),
            phase,
            cancellation_requested,
        )
        post_timeout_state: dict[str, Any] | None = None
        try:
            probe = await asyncio.wait_for(
                adapter.execute_action(session, BrowserActionRequest(kind=BrowserActionKind.GET_STATE), policy),
                timeout=1.0,
            )
            if probe.success:
                post_timeout_state = {
                    key: probe.payload.get(key)
                    for key in (
                        "url",
                        "current_url",
                        "title",
                        "current_title",
                        "text_excerpt",
                        "text_length",
                        "target_id",
                        "active_element",
                        "active_element_value",
                        "checked",
                        "is_loading",
                    )
                    if probe.payload.get(key) not in (None, "")
                }
        except Exception:
            logger.debug(
                "Browser post-timeout state probe failed for session %s",
                browser_session_id,
                exc_info=True,
            )
        return self._build_adapter_action_timeout_result(
            request=request,
            browser_session_id=browser_session_id,
            runtime_session_id=getattr(session, "session_id", self.runtime_session_id_from_any(browser_session_id)),
            timeout_seconds=timeout_seconds,
            phase=phase,
            cancellation_requested=cancellation_requested,
            post_timeout_state=post_timeout_state,
        )

    def _manager(self) -> ViewportSessionManager:
        return self._viewport_manager_getter()


    async def _manager_get_session(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        allow_same_user_session_sharing: bool = False,
        **kwargs: Any,
    ) -> BaseViewportSession | None:
        """Resolve one manager session with exact scope only.

        Same-user visible sharing is an authority-owned fallback. The manager
        primitive must never widen this exact lookup, even when a compatibility
        caller still supplies the legacy policy keyword.
        """

        del allow_same_user_session_sharing
        get_session = self._manager().get_session
        call_kwargs: dict[str, Any] = {
            "user_id": user_id,
            "owner_profile_id": owner_profile_id,
            "bound_ai_id": bound_ai_id,
            **kwargs,
        }
        if _call_accepts_keyword(get_session, "allow_same_user_session_sharing"):
            call_kwargs["allow_same_user_session_sharing"] = False
        session = await get_session(session_id, **call_kwargs)
        if session is None or not self._session_is_admitted(
            session,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            allow_same_user_session_sharing=False,
        ):
            return None
        return session

    @staticmethod
    def _viewport_api_owner_route() -> ViewportOwnerRoutingMetadata:
        return resolve_viewport_control_plane_routing_metadata()

    @staticmethod
    def _viewport_api_base_url(owner_route: ViewportOwnerRoutingMetadata) -> str:
        return owner_route.api_base_url

    @staticmethod
    def _internal_viewport_api_headers(
        owner_route: ViewportOwnerRoutingMetadata,
    ) -> dict[str, str]:
        return build_viewport_owner_proxy_headers(owner_route)

    @staticmethod
    def _session_from_api_summary(
        summary: dict[str, Any],
        *,
        owner_route: ViewportOwnerRoutingMetadata,
    ) -> RemoteViewportSession | None:
        session_id = coerce_optional_text(summary.get("session_id"))
        if session_id is None:
            return None
        slot_type = canonicalize_visible_browser_slot_type(coerce_optional_text(summary.get("slot_type"))) or coerce_optional_text(summary.get("slot_type")) or "unknown"
        config = summary.get("config") if isinstance(summary.get("config"), dict) else {}
        summary_user_id = coerce_optional_text(summary.get("user_id"))
        if summary_user_id is None:
            summary_user_id = coerce_optional_text(config.get("user_id"))
        session = RemoteViewportSession(
            session_id=session_id,
            slot_type=slot_type,
            config=dict(config),
            user_id=summary_user_id,
            owner_profile_id=coerce_optional_text(summary.get("owner_profile_id") or summary.get("owner_id")),
            bound_ai_id=coerce_optional_text(summary.get("bound_ai_id") or summary.get("bound_ai_instance_id")),
            owner_api_base_url=owner_route.api_base_url,
            browser_workspace_id=coerce_optional_text(
                summary.get("browser_workspace_id") or config.get("browser_workspace_id")
            ),
            owner_runtime_instance_id=owner_route.runtime_instance_id,
        )
        session.apply_remote_summary(summary)
        return session

    @staticmethod
    def _api_scope_params(
        *,
        user_id: str | None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        slot_type: str | None = None,
    ) -> dict[str, str]:
        params: dict[str, str] = {}
        if user_id:
            params["user_id"] = str(user_id)
        if owner_profile_id:
            params["owner_profile_id"] = str(owner_profile_id)
        if bound_ai_id:
            params["bound_ai_id"] = str(bound_ai_id)
        if slot_type:
            params["slot_type"] = str(slot_type)
        return params

    async def _fetch_api_runtime_session(
        self,
        runtime_session_id: str,
        *,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        allow_same_user_session_sharing: bool = False,
    ) -> RemoteViewportSession | None:
        if user_id is None:
            return None
        import httpx

        del allow_same_user_session_sharing
        params = self._api_scope_params(
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        try:
            owner_route = self._viewport_api_owner_route()
            url = f"{self._viewport_api_base_url(owner_route)}/sessions/{runtime_session_id}"
            # This is an authenticated exact-owner HTTP hop. Avoid ambient OS
            # proxy settings so routing cannot escape the configured endpoint.
            async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
                response = await client.get(
                    url,
                    params=params,
                    headers=self._internal_viewport_api_headers(owner_route),
                )
            if response.status_code == 404:
                return None
            response.raise_for_status()
            summary = response.json()
        except httpx.TimeoutException:
            # Failed observation is not authoritative session absence. Preserve
            # the transport failure for the public manager's typed diagnostic.
            raise
        except Exception as exc:
            logger.debug("[BrowserAuthority] Viewport API session lookup failed(session=%s): %s", runtime_session_id, exc)
            return None
        session = (
            self._session_from_api_summary(summary, owner_route=owner_route)
            if isinstance(summary, dict)
            else None
        )
        if session is None or not self._session_is_admitted(
            session,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            allow_same_user_session_sharing=False,
        ):
            return None
        return session

    async def _list_api_runtime_sessions(
        self,
        *,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        slot_type: str | None = None,
        allow_same_user_session_sharing: bool = False,
    ) -> list[RemoteViewportSession]:
        if user_id is None:
            return []
        import httpx

        del allow_same_user_session_sharing
        params = self._api_scope_params(
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            slot_type=slot_type,
        )
        try:
            owner_route = self._viewport_api_owner_route()
            async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
                response = await client.get(
                    f"{self._viewport_api_base_url(owner_route)}/sessions",
                    params=params,
                    headers=self._internal_viewport_api_headers(owner_route),
                )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            logger.debug("[BrowserAuthority] Viewport API session list failed(slot=%s): %s", slot_type, exc)
            return []

        raw_sessions = payload.get("sessions") if isinstance(payload, dict) else None
        if not isinstance(raw_sessions, list):
            return []
        sessions: list[RemoteViewportSession] = []
        for raw_session in raw_sessions:
            if not isinstance(raw_session, dict):
                continue
            session = self._session_from_api_summary(raw_session, owner_route=owner_route)
            if session is not None and self._session_is_admitted(
                session,
                user_id=user_id,
                owner_profile_id=owner_profile_id,
                bound_ai_id=bound_ai_id,
                allow_same_user_session_sharing=False,
            ):
                sessions.append(session)
        return sessions

    async def _create_api_visible_runtime_session(
        self,
        viewport_id: str,
        *,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
    ) -> RemoteViewportSession | None:
        if user_id is None:
            return None
        import httpx

        config: dict[str, Any] = {"viewport_id": viewport_id}
        if owner_profile_id:
            config["owner_profile_id"] = owner_profile_id
        if bound_ai_id:
            config["bound_ai_id"] = bound_ai_id
        payload: dict[str, Any] = {
            "slot_type": "chromium_browser",
            "config": config,
            "session_id": viewport_id,
        }
        params = self._api_scope_params(user_id=user_id)
        try:
            owner_route = self._viewport_api_owner_route()
            async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
                response = await client.post(
                    f"{self._viewport_api_base_url(owner_route)}/sessions",
                    json=payload,
                    params=params,
                    headers=self._internal_viewport_api_headers(owner_route),
                )
            response.raise_for_status()
            summary = response.json()
        except Exception as exc:
            logger.debug("[BrowserAuthority] Viewport API visible session create failed(viewport=%s): %s", viewport_id, exc)
            return None
        return (
            self._session_from_api_summary(summary, owner_route=owner_route)
            if isinstance(summary, dict)
            else None
        )

    def _snapshot_scope_key(self, session: BaseViewportSession) -> str:
        browser_session_id = self.browser_session_id_for_runtime_session(session.session_id)
        return build_browser_runtime_scope_key(session, browser_session_id)

    def _resolve_adapter(self, session: BaseViewportSession) -> BrowserRuntimeAdapter:
        return self._runtime_adapter_registry.resolve(session)


    def _session_is_admitted(
        self,
        session: BaseViewportSession,
        *,
        user_id: str | None,
        owner_profile_id: str | None,
        bound_ai_id: str | None,
        allow_same_user_session_sharing: bool = False,
    ) -> bool:
        requested_user_id = coerce_optional_text(user_id)
        actual_user_id = coerce_optional_text(getattr(session, "user_id", None))
        if requested_user_id is not None and actual_user_id is not None and actual_user_id != requested_user_id:
            return False
        is_visible = getattr(session, "slot_type", None) == "chromium_browser"
        requested_owner = coerce_optional_text(owner_profile_id)
        actual_owner = coerce_optional_text(getattr(session, "owner_profile_id", None))
        owner_mismatch = requested_owner is not None and actual_owner != requested_owner
        if owner_mismatch:
            if not (is_visible and allow_same_user_session_sharing):
                return False
            # Sharing is an authorization expansion, so unknown user identity is
            # insufficient when owner scope is actually being relaxed.
            if requested_user_id is None or actual_user_id is None or actual_user_id != requested_user_id:
                return False
        if is_visible:
            # One visible Chromium transport can be operated by changing AI callers;
            # bound_ai_id is caller context, not the physical session owner guard.
            return True
        requested_bound = coerce_optional_text(bound_ai_id)
        actual_bound = coerce_optional_text(getattr(session, "bound_ai_id", None))
        return requested_bound is None or actual_bound == requested_bound

    def _discovery_payload_is_admitted(
        self,
        payload: dict[str, Any],
        *,
        user_id: str | None,
        owner_profile_id: str | None,
        bound_ai_id: str | None,
        allow_same_user_session_sharing: bool = False,
    ) -> bool:
        requested_user_id = coerce_optional_text(user_id)
        actual_user_id = coerce_optional_text(payload.get("user_id"))
        if requested_user_id is not None and actual_user_id is not None and actual_user_id != requested_user_id:
            return False
        is_visible = coerce_optional_text(payload.get("attachment")) == "visible"
        requested_owner = coerce_optional_text(owner_profile_id)
        actual_owner = coerce_optional_text(payload.get("owner_profile_id"))
        owner_mismatch = requested_owner is not None and actual_owner != requested_owner
        if owner_mismatch:
            if not (is_visible and allow_same_user_session_sharing):
                return False
            if requested_user_id is None or actual_user_id is None or actual_user_id != requested_user_id:
                return False
        if is_visible:
            return True
        requested_bound = coerce_optional_text(bound_ai_id)
        actual_bound = coerce_optional_text(payload.get("bound_ai_id"))
        return requested_bound is None or actual_bound == requested_bound

    @staticmethod
    def _touch_session(session: BaseViewportSession) -> None:
        try:
            session.updated_at = datetime.now(UTC)
        except Exception:
            logger.debug("Browser session timestamp update failed", exc_info=True)

    async def _ensure_visible_runtime_session(
        self,
        viewport_id: str,
        *,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
    ) -> BaseViewportSession:
        api_session = await self._create_api_visible_runtime_session(
            viewport_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if api_session is not None:
            return api_session
        if is_arq_backend():
            raise RemoteViewportOwnerRoutingError(
                "API-owned visible viewport creation requires a reachable exact control-plane owner route"
            )
        return await self._manager().ensure_active_session(
            viewport_id=viewport_id,
            slot_type="chromium_browser",
            user_id=user_id,
            session_id=viewport_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )

    async def _get_runtime_session(
        self,
        runtime_session_id: str,
        *,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        allow_same_user_session_sharing: bool = False,
    ) -> BaseViewportSession | None:
        """Resolve one runtime session under the supplied exact scope."""

        del allow_same_user_session_sharing
        session = await self._manager_get_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            allow_same_user_session_sharing=False,
        )
        if session is not None:
            return session
        return await self._fetch_api_runtime_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            allow_same_user_session_sharing=False,
        )


    @staticmethod
    def _session_identity_values(
        session: BaseViewportSession,
        browser_session: BrowserSessionContract,
        surface_session: SurfaceSessionContract,
    ) -> set[str]:
        values = {
            coerce_optional_text(getattr(session, "session_id", None)),
            coerce_optional_text(getattr(session, "viewport_id", None)),
            coerce_optional_text(browser_session.browser_session_id),
            coerce_optional_text(browser_session.viewport_id),
            coerce_optional_text(surface_session.surface_session_id),
            coerce_optional_text(surface_session.viewport_id),
        }
        config = getattr(session, "config", None)
        if isinstance(config, dict):
            values.add(coerce_optional_text(config.get("viewport_id")))
        return {value for value in values if value is not None}

    def _connected_visible_session_contracts(
        self,
        session: BaseViewportSession,
    ) -> tuple[BrowserSessionContract, SurfaceSessionContract] | None:
        if canonicalize_visible_browser_slot_type(getattr(session, "slot_type", None)) != "chromium_browser":
            return None
        try:
            browser_session, surface_session = self._build_session_contracts(session)
        except Exception:
            return None
        attachment = getattr(surface_session.attachment, "value", surface_session.attachment)
        if str(attachment) != "visible" or not browser_session.is_connected:
            return None
        return browser_session, surface_session

    async def _strict_refetch_candidate_session(
        self,
        candidate: BaseViewportSession,
        *,
        user_id: str,
    ) -> BaseViewportSession | None:
        actual_user_id = coerce_optional_text(getattr(candidate, "user_id", None))
        if actual_user_id != user_id:
            return None
        runtime_session_id = coerce_optional_text(getattr(candidate, "session_id", None))
        if runtime_session_id is None:
            return None
        return await self._get_runtime_session(
            runtime_session_id,
            user_id=actual_user_id,
            owner_profile_id=coerce_optional_text(getattr(candidate, "owner_profile_id", None)),
            bound_ai_id=coerce_optional_text(getattr(candidate, "bound_ai_id", None)),
            allow_same_user_session_sharing=False,
        )

    async def _strict_refetch_discovery_payload(
        self,
        payload: dict[str, Any],
        *,
        user_id: str,
    ) -> BaseViewportSession | None:
        actual_user_id = coerce_optional_text(payload.get("user_id"))
        if actual_user_id != user_id:
            return None
        runtime_session_id = coerce_optional_text(payload.get("session_id"))
        if runtime_session_id is None:
            return None
        session = await self._get_runtime_session(
            runtime_session_id,
            user_id=actual_user_id,
            owner_profile_id=coerce_optional_text(payload.get("owner_profile_id")),
            bound_ai_id=coerce_optional_text(payload.get("bound_ai_id")),
            allow_same_user_session_sharing=False,
        )
        if session is not None:
            return session
        return await self._strict_refetch_redis_runtime_session(
            runtime_session_id,
            payload=payload,
            user_id=actual_user_id,
        )

    async def _strict_refetch_redis_runtime_session(
        self,
        runtime_session_id: str,
        *,
        payload: dict[str, Any],
        user_id: str,
    ) -> BaseViewportSession | None:
        """Rehydrate one exact Redis discovery record using its stored target scope."""

        pool = await _current_get_arq_pool()()
        if pool is None:
            return None
        try:
            raw_payload = await pool.hget("kait:viewport:sessions", runtime_session_id)
        except Exception:
            logger.debug(
                "[BrowserAuthority] Strict Redis session refetch failed(session=%s)",
                runtime_session_id,
                exc_info=True,
            )
            return None
        summary = _decode_remote_session_summary(raw_payload)
        if summary is None:
            return None
        if coerce_optional_text(summary.get("user_id")) != user_id:
            return None
        expected_owner = coerce_optional_text(payload.get("owner_profile_id"))
        expected_bound = coerce_optional_text(payload.get("bound_ai_id"))
        if coerce_optional_text(summary.get("owner_profile_id")) != expected_owner:
            return None
        if coerce_optional_text(summary.get("bound_ai_id")) != expected_bound:
            return None
        build_remote_session = getattr(self._manager(), "_build_remote_session", None)
        if not callable(build_remote_session):
            return None
        try:
            return build_remote_session(summary)
        except Exception:
            logger.debug(
                "[BrowserAuthority] Strict Redis session shell build failed(session=%s)",
                runtime_session_id,
                exc_info=True,
            )
            return None

    async def _list_same_user_connected_visible_sessions(
        self,
        *,
        user_id: str | None,
    ) -> list[BaseViewportSession]:
        normalized_user_id = coerce_optional_text(user_id)
        if not self._allow_same_user_session_sharing or normalized_user_id is None:
            return []

        manager_list = self._manager().list_sessions
        manager_kwargs: dict[str, Any] = {
            "user_id": normalized_user_id,
            "slot_type": "chromium_browser",
            "owner_profile_id": None,
            "bound_ai_id": None,
            "refresh_remote": True,
        }
        if _call_accepts_keyword(manager_list, "allow_same_user_session_sharing"):
            manager_kwargs["allow_same_user_session_sharing"] = False
        manager_sessions, api_sessions = await asyncio.gather(
            manager_list(**manager_kwargs),
            self._list_api_runtime_sessions(
                user_id=normalized_user_id,
                owner_profile_id=None,
                bound_ai_id=None,
                slot_type="chromium_browser",
                allow_same_user_session_sharing=False,
            ),
        )

        strict_by_session_id: dict[str, BaseViewportSession] = {}
        for candidate in [*manager_sessions, *api_sessions]:
            strict_session = await self._strict_refetch_candidate_session(
                candidate,
                user_id=normalized_user_id,
            )
            if strict_session is None or self._connected_visible_session_contracts(strict_session) is None:
                continue
            strict_by_session_id[strict_session.session_id] = strict_session
        return list(strict_by_session_id.values())

    async def _resolve_same_user_connected_visible_session(
        self,
        browser_or_surface_session_id: str,
        *,
        user_id: str | None,
    ) -> BaseViewportSession | None:
        normalized_user_id = coerce_optional_text(user_id)
        if normalized_user_id is None:
            return None
        requested_ids = {
            browser_or_surface_session_id,
            self.runtime_session_id_from_any(browser_or_surface_session_id),
        }
        candidates: list[tuple[BaseViewportSession, dict[str, Any]]] = []
        for candidate in await self._list_same_user_connected_visible_sessions(user_id=normalized_user_id):
            contracts = self._connected_visible_session_contracts(candidate)
            if contracts is None:
                continue
            browser_session, surface_session = contracts
            if not requested_ids.intersection(
                self._session_identity_values(candidate, browser_session, surface_session)
            ):
                continue
            candidates.append((candidate, self._serialize_discovered_session(candidate)))
        selected = self.select_session_candidate(
            [payload for _candidate, payload in candidates],
            requested_ids=requested_ids,
            preferred_user_id=normalized_user_id,
        )
        if selected is None:
            return None
        selected_session_id = coerce_optional_text(selected.get("session_id"))
        return next(
            (
                candidate
                for candidate, payload in candidates
                if coerce_optional_text(payload.get("session_id")) == selected_session_id
            ),
            None,
        )

    @staticmethod
    def _occupancy_payload_for_session(session: BaseViewportSession) -> dict[str, Any] | None:
        try:
            payload = build_viewport_session_occupancy_payload(session)
        except Exception:
            logger.debug("[BrowserAuthority] Failed to build manager-owned occupancy payload", exc_info=True)
            return None
        return payload if isinstance(payload, dict) and payload else None

    def _build_session_contracts(
        self,
        session: BaseViewportSession,
    ) -> tuple[BrowserSessionContract, SurfaceSessionContract]:
        adapter = self._resolve_adapter(session)
        occupancy = self._occupancy_payload_for_session(session)
        browser_session = adapter.build_browser_session_contract(session)
        surface_session = adapter.build_surface_session_contract(session)
        if occupancy is not None:
            browser_session = replace(browser_session, occupancy=occupancy)
            surface_session = replace(surface_session, occupancy=occupancy)
        return (browser_session, surface_session)

    def _serialize_discovered_session(self, session: BaseViewportSession) -> dict[str, Any]:
        browser_session, surface_session = self._build_session_contracts(session)
        payload = browser_session.to_dict()
        payload.update(
            {
                "session_id": session.session_id,
                "surface_session_id": surface_session.surface_session_id,
                "viewport_id": surface_session.viewport_id or browser_session.viewport_id,
                "user_id": surface_session.user_id,
                "owner_profile_id": surface_session.owner_profile_id,
                "bound_ai_id": surface_session.bound_ai_id,
                "browser_workspace_id": surface_session.browser_workspace_id
                or browser_session.browser_workspace_id,
                "spatial_mode": getattr(session, "spatial_mode", None),
                "authority_profile": getattr(session, "authority_profile", None),
                "authority_owner_kind": getattr(session, "authority_owner_kind", None),
                "semantic_owner_id": getattr(session, "semantic_owner_id", None),
                "operator_ai_id": getattr(session, "operator_ai_id", None),
                "handoff_policy": getattr(session, "handoff_policy", None),
                "interrupt_policy": getattr(session, "interrupt_policy", None),
            }
        )
        if getattr(session, "slot_type", None) == "browser_use":
            reuse_signature = build_browser_use_ephemeral_reuse_signature(getattr(session, "config", None))
            if reuse_signature is not None:
                payload[BROWSER_USE_EPHEMERAL_REUSE_SIGNATURE_FIELD] = reuse_signature
        return payload

    @staticmethod
    def summarize_discovery_counts(sessions: Sequence[dict[str, Any]]) -> dict[str, int]:
        return {
            "total": len(sessions),
            "connected": sum(1 for session in sessions if session.get("is_connected")),
            "pending": sum(1 for session in sessions if session.get("status") == "pending"),
        }

    @staticmethod
    def _diagnostic_sort_key(session: dict[str, Any]) -> tuple[int, float, str]:
        return (
            1 if session.get("is_connected") else 0,
            _session_recency_value(session),
            str(session.get("browser_session_id") or session.get("viewport_id") or session.get("session_id") or ""),
        )

    @classmethod
    def _sort_diagnostic_sessions(cls, sessions: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(sessions, key=cls._diagnostic_sort_key, reverse=True)

    @staticmethod
    def _diagnostic_session_identity(session: dict[str, Any]) -> str | None:
        for key in ("session_id", "browser_session_id", "surface_session_id", "viewport_id"):
            value = coerce_optional_text(session.get(key))
            if value is not None:
                return value
        return None

    @staticmethod
    def _session_matches_hint(session: dict[str, Any], session_hint: str | None) -> bool:
        if not session_hint:
            return False
        ids = {
            session.get("session_id"),
            session.get("viewport_id"),
            session.get("browser_session_id"),
            session.get("surface_session_id"),
        }
        return session_hint in ids

    @staticmethod
    def _scope_debug_session_payload(session: dict[str, Any], *, session_hint: str | None = None) -> dict[str, Any]:
        ids = {
            session.get("session_id"),
            session.get("viewport_id"),
            session.get("browser_session_id"),
            session.get("surface_session_id"),
        }
        return {
            "session_id": session.get("session_id"),
            "viewport_id": session.get("viewport_id"),
            "browser_session_id": session.get("browser_session_id"),
            "surface_session_id": session.get("surface_session_id"),
            "attachment": session.get("attachment"),
            "status": session.get("status"),
            "is_connected": session.get("is_connected"),
            "owner_profile_id": session.get("owner_profile_id"),
            "bound_ai_id": session.get("bound_ai_id"),
            "spatial_mode": session.get("spatial_mode"),
            "authority_profile": session.get("authority_profile"),
            "authority_owner_kind": session.get("authority_owner_kind"),
            "semantic_owner_id": session.get("semantic_owner_id"),
            "operator_ai_id": session.get("operator_ai_id"),
            "handoff_policy": session.get("handoff_policy"),
            "interrupt_policy": session.get("interrupt_policy"),
            "updated_at": session.get("updated_at"),
            "matches_session_hint": bool(session_hint and session_hint in ids),
        }

    def _build_remote_diagnostic_session(
        self,
        *,
        session_id: str,
        summary: dict[str, Any],
    ) -> dict[str, Any] | None:
        normalized_slot_type = canonicalize_visible_browser_slot_type(
            coerce_optional_text(summary.get("slot_type"))
        )
        if normalized_slot_type not in self._runtime_adapter_registry.supported_slot_types():
            return None

        config_payload = summary.get("config") if isinstance(summary.get("config"), dict) else {}
        state_payload = summary.get("state") if isinstance(summary.get("state"), dict) else {}
        attachment = (
            "visible"
            if normalized_slot_type == "chromium_browser"
            else "detached"
            if normalized_slot_type == "browser_use"
            else None
        )
        viewport_id = (
            coerce_optional_text(summary.get("viewport_id"))
            or coerce_optional_text(config_payload.get("viewport_id"))
            or session_id
        )
        return {
            "session_id": session_id,
            "viewport_id": viewport_id,
            "browser_session_id": self.browser_session_id_for_runtime_session(session_id),
            "surface_session_id": self.surface_session_id_for_runtime_session(session_id),
            "attachment": attachment,
            "status": coerce_optional_text(summary.get("status")),
            "is_connected": bool(state_payload.get("connected")),
            "user_id": coerce_optional_text(summary.get("user_id")),
            "owner_profile_id": coerce_optional_text(summary.get("owner_profile_id") or summary.get("owner_id")),
            "bound_ai_id": coerce_optional_text(
                summary.get("bound_ai_id") or summary.get("bound_ai_instance_id")
            ),
            "spatial_mode": coerce_optional_text(summary.get("spatial_mode")),
            "authority_profile": coerce_optional_text(summary.get("authority_profile")),
            "authority_owner_kind": coerce_optional_text(summary.get("authority_owner_kind")),
            "semantic_owner_id": coerce_optional_text(summary.get("semantic_owner_id"))
            or coerce_optional_text(summary.get("owner_profile_id") or summary.get("owner_id")),
            "operator_ai_id": coerce_optional_text(summary.get("operator_ai_id"))
            or coerce_optional_text(summary.get("bound_ai_id") or summary.get("bound_ai_instance_id")),
            "handoff_policy": coerce_optional_text(summary.get("handoff_policy")),
            "interrupt_policy": coerce_optional_text(summary.get("interrupt_policy")),
            "created_at": coerce_optional_text(summary.get("created_at")),
            "updated_at": coerce_optional_text(summary.get("updated_at")),
        }

    async def _collect_remote_same_user_any_scope_sessions(
        self,
        *,
        user_id: str | None,
        seen_session_ids: set[str],
    ) -> list[dict[str, Any]]:
        normalized_user_id = coerce_optional_text(user_id)
        if normalized_user_id is None:
            return []

        try:
            redis = await _current_get_arq_pool()()
        except Exception as exc:
            logger.debug(
                "[BrowserAuthority] Failed to acquire Redis pool for same-user any-scope diagnostics: %s",
                exc,
            )
            return []
        if not redis:
            return []

        remote_summaries: dict[str, dict[str, Any]] = {}
        try:
            hgetall = getattr(redis, "hgetall", None)
            if callable(hgetall):
                raw_mapping = await hgetall("kait:viewport:sessions")
                for raw_session_id, raw_payload in dict(raw_mapping or {}).items():
                    session_id = _decode_remote_session_id(raw_session_id)
                    if session_id is None or session_id in seen_session_ids:
                        continue
                    summary = _decode_remote_session_summary(raw_payload)
                    if summary is not None:
                        remote_summaries[session_id] = summary
            else:
                hkeys = getattr(redis, "hkeys", None)
                if not callable(hkeys):
                    return []
                raw_session_ids = await hkeys("kait:viewport:sessions")
                session_ids = [
                    session_id
                    for raw_session_id in raw_session_ids or []
                    if (session_id := _decode_remote_session_id(raw_session_id)) is not None
                    and session_id not in seen_session_ids
                ]
                if not session_ids:
                    return []

                hmget = getattr(redis, "hmget", None)
                if callable(hmget):
                    try:
                        raw_payloads = await hmget("kait:viewport:sessions", session_ids)
                    except TypeError:
                        raw_payloads = await hmget("kait:viewport:sessions", *session_ids)
                    for session_id, raw_payload in zip(session_ids, raw_payloads or []):
                        summary = _decode_remote_session_summary(raw_payload)
                        if summary is not None:
                            remote_summaries[session_id] = summary
                else:
                    hget = getattr(redis, "hget", None)
                    if not callable(hget):
                        return []
                    for session_id in session_ids:
                        raw_payload = await hget("kait:viewport:sessions", session_id)
                        summary = _decode_remote_session_summary(raw_payload)
                        if summary is not None:
                            remote_summaries[session_id] = summary
        except Exception as exc:
            logger.debug(
                "[BrowserAuthority] Same-user any-scope remote diagnostics lookup failed: %s",
                exc,
            )
            return []

        sessions: list[dict[str, Any]] = []
        for session_id, summary in remote_summaries.items():
            session = self._build_remote_diagnostic_session(session_id=session_id, summary=summary)
            if session is None:
                continue
            if coerce_optional_text(session.get("user_id")) != normalized_user_id:
                continue
            session_identity = self._diagnostic_session_identity(session)
            if session_identity is not None and session_identity in seen_session_ids:
                continue
            if session_identity is not None:
                seen_session_ids.add(session_identity)
            sessions.append(session)
        return sessions

    async def collect_scope_diagnostics(
        self,
        *,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        session_hint: str | None = None,
        limit: int = 8,
    ) -> dict[str, Any]:
        resolved_limit = resolve_browser_result_limit(limit, default=BROWSER_DEFAULT_GRID_LIMIT)
        scoped_sessions = self._sort_diagnostic_sessions(
            await self.discover_sessions(
                user_id=user_id,
                owner_profile_id=owner_profile_id,
                bound_ai_id=bound_ai_id,
            )
        )
        process_local_sessions: list[dict[str, Any]] = []
        same_user_local_sessions: list[dict[str, Any]] = []
        seen_session_ids: set[str] = set()
        normalized_requested_user_id = coerce_optional_text(user_id)
        manager_sessions = getattr(self._manager(), "sessions", {})
        for runtime_session in manager_sessions.values():
            if getattr(runtime_session, "slot_type", None) not in self._runtime_adapter_registry.supported_slot_types():
                continue
            runtime_user_id = coerce_optional_text(getattr(runtime_session, "user_id", None))
            if user_id is not None and runtime_user_id and runtime_user_id != str(user_id):
                continue
            try:
                payload = self._serialize_discovered_session(runtime_session)
            except Exception:
                logger.warning(
                    "Skipping malformed process-local browser session during discovery",
                    exc_info=True,
                )
                continue
            session_identity = self._diagnostic_session_identity(payload)
            if session_identity is not None and session_identity in seen_session_ids:
                continue
            if session_identity is not None:
                seen_session_ids.add(session_identity)
            process_local_sessions.append(payload)
            if normalized_requested_user_id is None or runtime_user_id == normalized_requested_user_id:
                same_user_local_sessions.append(payload)
        process_local_sessions = self._sort_diagnostic_sessions(process_local_sessions)
        same_user_local_sessions = self._sort_diagnostic_sessions(same_user_local_sessions)

        same_user_any_scope_sessions = list(same_user_local_sessions)
        same_user_any_scope_seen_session_ids = {
            session_identity
            for session in same_user_local_sessions
            if (session_identity := self._diagnostic_session_identity(session)) is not None
        }
        same_user_any_scope_sessions.extend(
            await self._collect_remote_same_user_any_scope_sessions(
                user_id=user_id,
                seen_session_ids=same_user_any_scope_seen_session_ids,
            )
        )
        same_user_any_scope_sessions = self._sort_diagnostic_sessions(same_user_any_scope_sessions)
        session_hint_any_scope_sessions = [
            session
            for session in same_user_any_scope_sessions
            if self._session_matches_hint(session, session_hint)
        ]

        return {
            "requested": {
                "user_id": user_id,
                "owner_profile_id": owner_profile_id,
                "bound_ai_id": bound_ai_id,
                "session_hint": session_hint,
            },
            "scoped_counts": self.summarize_discovery_counts(scoped_sessions),
            "scoped_sessions": [
                self._scope_debug_session_payload(session, session_hint=session_hint)
                for session in scoped_sessions[:resolved_limit]
            ],
            "process_local_counts": self.summarize_discovery_counts(process_local_sessions),
            "process_local_sessions": [
                self._scope_debug_session_payload(session, session_hint=session_hint)
                for session in process_local_sessions[:resolved_limit]
            ],
            "same_user_any_scope_counts": self.summarize_discovery_counts(same_user_any_scope_sessions),
            "same_user_any_scope_sessions": [
                self._scope_debug_session_payload(session, session_hint=session_hint)
                for session in same_user_any_scope_sessions[:resolved_limit]
            ],
            "session_hint_any_scope_sessions": [
                self._scope_debug_session_payload(session, session_hint=session_hint)
                for session in session_hint_any_scope_sessions[:resolved_limit]
            ],
        }

    @staticmethod
    def select_session_candidate(
        sessions: Sequence[dict[str, Any]],
        *,
        requested_ids: set[str] | None = None,
        preferred_user_id: str | None = None,
    ) -> dict[str, Any] | None:
        best_session: dict[str, Any] | None = None
        best_score: tuple[int, int, int, int, float, str] | None = None
        normalized_requested_ids = {candidate for candidate in (requested_ids or set()) if candidate}

        for session in sessions:
            session_ids = {
                session.get("session_id"),
                session.get("viewport_id"),
                session.get("browser_session_id"),
                session.get("surface_session_id"),
            }
            normalized_session_ids = {sid for sid in session_ids if isinstance(sid, str)}
            score = (
                1 if normalized_requested_ids and normalized_requested_ids.intersection(normalized_session_ids) else 0,
                1 if session.get("is_connected") else 0,
                1 if str(session.get("attachment") or "") == "visible" else 0,
                1 if preferred_user_id and str(session.get("user_id") or "") == preferred_user_id else 0,
                _session_recency_value(session),
                str(session.get("browser_session_id") or session.get("viewport_id") or session.get("session_id") or ""),
            )
            if best_score is None or score > best_score:
                best_score = score
                best_session = session

        return best_session

    async def discover_sessions(
        self,
        *,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        allow_same_user_session_sharing: bool | None = None,
    ) -> list[dict[str, Any]]:
        manager = self._manager()
        sharing_enabled = bool(
            self._allow_same_user_session_sharing
            and (allow_same_user_session_sharing is not False)
        )
        slot_types = self._runtime_adapter_registry.supported_slot_types()

        async def list_exact_manager_sessions(slot_type: str) -> list[BaseViewportSession]:
            list_sessions = manager.list_sessions
            kwargs: dict[str, Any] = {
                "user_id": user_id,
                "slot_type": slot_type,
                "owner_profile_id": owner_profile_id,
                "bound_ai_id": bound_ai_id,
                "refresh_remote": True,
            }
            if _call_accepts_keyword(list_sessions, "allow_same_user_session_sharing"):
                kwargs["allow_same_user_session_sharing"] = False
            return list(await list_sessions(**kwargs))

        session_groups = await asyncio.gather(
            *(list_exact_manager_sessions(slot_type) for slot_type in slot_types)
        )
        discovered_by_session_id: dict[str, dict[str, Any]] = {}

        def add_discovered_session(session: Any, *, shared_visible: bool = False) -> None:
            if shared_visible:
                if self._connected_visible_session_contracts(session) is None:
                    return
                requested_user_id = coerce_optional_text(user_id)
                actual_user_id = coerce_optional_text(getattr(session, "user_id", None))
                if requested_user_id is None or actual_user_id != requested_user_id:
                    return
            elif not self._session_is_admitted(
                session,
                user_id=user_id,
                owner_profile_id=owner_profile_id,
                bound_ai_id=bound_ai_id,
                allow_same_user_session_sharing=False,
            ):
                return
            try:
                payload = self._serialize_discovered_session(session)
            except Exception:
                return
            session_id = str(getattr(session, "session_id", "") or payload.get("session_id") or "").strip()
            if not session_id:
                return
            existing = discovered_by_session_id.get(session_id)
            if existing is None:
                discovered_by_session_id[session_id] = payload
                return
            selected = self.select_session_candidate(
                [existing, payload],
                requested_ids={session_id},
                preferred_user_id=user_id,
            )
            if selected is not None:
                discovered_by_session_id[session_id] = selected

        for sessions in session_groups:
            for session in sessions:
                add_discovered_session(session)

        # API/remote state can be fresher than the process-local projection after
        # a backend restart or Desktop bridge reconnect. Merge exact-scope state
        # only; same-user sharing is collected separately and strictly re-fetched.
        local_payloads = list(discovered_by_session_id.values())
        needs_api_merge = (not any(session.get("is_connected") for session in local_payloads)) or any(
            session.get("attachment") == "visible" and not session.get("is_connected")
            for session in local_payloads
        )
        api_merge_slot_types = (
            slot_types
            if needs_api_merge
            else tuple(slot_type for slot_type in slot_types if slot_type == "browser_use")
        )
        if api_merge_slot_types:
            api_session_groups = await asyncio.gather(
                *(
                    self._list_api_runtime_sessions(
                        user_id=user_id,
                        owner_profile_id=owner_profile_id,
                        bound_ai_id=bound_ai_id,
                        slot_type=slot_type,
                        allow_same_user_session_sharing=False,
                    )
                    for slot_type in api_merge_slot_types
                )
            )
            for sessions in api_session_groups:
                for session in sessions:
                    add_discovered_session(session)

        if sharing_enabled:
            for session in await self._list_same_user_connected_visible_sessions(user_id=user_id):
                add_discovered_session(session, shared_visible=True)

        return list(discovered_by_session_id.values())

    async def _build_scope_mismatch_error(
        self,
        runtime_session_id: str,
        *,
        user_id: str | None,
        owner_profile_id: str | None,
        bound_ai_id: str | None,
        allow_same_user_session_sharing: bool = False,
    ) -> BrowserSessionScopeMismatch | None:
        if user_id is None:
            return None
        unscoped_session = await self._get_runtime_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=None,
            bound_ai_id=None,
            allow_same_user_session_sharing=allow_same_user_session_sharing,
        )
        if unscoped_session is None:
            return None
        mismatch_fields: list[str] = []
        actual_owner_profile_id = unscoped_session.owner_profile_id
        actual_bound_ai_id = unscoped_session.bound_ai_id
        if owner_profile_id is not None and actual_owner_profile_id != owner_profile_id:
            mismatch_fields.append("owner_profile_id")
        bound_ai_mismatch = bool(bound_ai_id is not None and actual_bound_ai_id != bound_ai_id)
        if bound_ai_mismatch:
            try:
                is_visible_chromium = self._resolve_adapter(unscoped_session).supported_slot_types() == ("chromium_browser",)
            except Exception:
                is_visible_chromium = False
            if not (is_visible_chromium and allow_same_user_session_sharing):
                mismatch_fields.append("bound_ai_id")
        if not mismatch_fields:
            return None
        return BrowserSessionScopeMismatch(
            requested_session_id=runtime_session_id,
            requested_owner_profile_id=owner_profile_id,
            requested_bound_ai_id=bound_ai_id,
            actual_owner_profile_id=actual_owner_profile_id,
            actual_bound_ai_id=actual_bound_ai_id,
            mismatch_fields=tuple(mismatch_fields),
        )

    def _build_session_access(self, session: BaseViewportSession) -> BrowserSessionAccess:
        browser_session, surface_session = self._build_session_contracts(session)
        return BrowserSessionAccess(
            runtime_session=session,
            runtime_session_id=str(session.session_id),
            browser_session=browser_session,
            surface_session=surface_session,
            user_id=coerce_optional_text(surface_session.user_id)
            or coerce_optional_text(getattr(session, "user_id", None)),
            owner_profile_id=coerce_optional_text(surface_session.owner_profile_id)
            or coerce_optional_text(getattr(session, "owner_profile_id", None)),
            bound_ai_id=coerce_optional_text(surface_session.bound_ai_id)
            or coerce_optional_text(getattr(session, "bound_ai_id", None)),
            browser_workspace_id=coerce_optional_text(surface_session.browser_workspace_id)
            or coerce_optional_text(browser_session.browser_workspace_id)
            or coerce_optional_text(getattr(session, "browser_workspace_id", None)),
        )

    async def _resolve_exact_connected_session_alias(
        self,
        browser_or_surface_session_id: str,
        *,
        user_id: str | None,
        owner_profile_id: str | None,
        bound_ai_id: str | None,
    ) -> BaseViewportSession | None:
        """Resolve a connected alias without leaving the caller's exact scope."""

        exact_matches = [
            candidate
            for candidate in await self.discover_sessions(
                user_id=user_id,
                owner_profile_id=owner_profile_id,
                bound_ai_id=bound_ai_id,
                allow_same_user_session_sharing=False,
            )
            if browser_or_surface_session_id
            in {
                candidate.get("session_id"),
                candidate.get("viewport_id"),
                candidate.get("browser_session_id"),
                candidate.get("surface_session_id"),
            }
            and candidate.get("is_connected")
        ]
        selected_candidate = self.select_session_candidate(
            exact_matches,
            requested_ids={browser_or_surface_session_id},
            preferred_user_id=user_id,
        )
        selected_runtime_session_id = (
            coerce_optional_text(selected_candidate.get("session_id"))
            if isinstance(selected_candidate, dict)
            else None
        )
        if selected_runtime_session_id is None:
            return None
        return await self._get_runtime_session(
            selected_runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            allow_same_user_session_sharing=False,
        )

    async def resolve_existing_session_access(
        self,
        browser_or_surface_session_id: str,
        *,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        allow_same_user_session_sharing: bool = False,
    ) -> BrowserSessionAccess:
        """Resolve an explicit browser target and return its authoritative runtime scope.

        Exact caller scope is always tried first.  The only cross-owner/bound
        admission is an explicitly requested, connected visible Chromium session
        owned by the same user, and only when request policy plus service policy
        both enable same-user session sharing.
        """

        normalized_target_id = coerce_optional_text(browser_or_surface_session_id)
        if normalized_target_id is None:
            raise LookupError("Browser session not found: empty session identifier")
        runtime_session_id = self.runtime_session_id_from_any(normalized_target_id)
        session = await self._get_runtime_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            allow_same_user_session_sharing=False,
        )
        current_browser_session: BrowserSessionContract | None = None
        if session is not None:
            try:
                current_browser_session, _surface_session = self._build_session_contracts(session)
            except Exception:
                current_browser_session = None
            if current_browser_session is not None and current_browser_session.is_connected:
                return self._build_session_access(session)

        exact_alias_session = await self._resolve_exact_connected_session_alias(
            normalized_target_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if exact_alias_session is not None:
            return self._build_session_access(exact_alias_session)
        if session is not None:
            return self._build_session_access(session)

        sharing_enabled = bool(
            allow_same_user_session_sharing and self._allow_same_user_session_sharing
        )
        if sharing_enabled:
            logger.debug(
                "[BrowserAuthority] same-user visible fallback started "
                "session_id=%s requested_user_id=%s requested_owner_profile_id=%s "
                "requested_bound_ai_id=%s",
                runtime_session_id,
                user_id,
                owner_profile_id,
                bound_ai_id,
            )
            # An exact control-plane target can outlive or temporarily miss its
            # Redis scope/list index. Resolve that one explicit ID without owner
            # or bound filters, then admit it only after same-user + connected
            # visible validation and an exact re-fetch under the stored scope.
            exact_shared_candidate = await self._get_runtime_session(
                runtime_session_id,
                user_id=user_id,
                owner_profile_id=None,
                bound_ai_id=None,
                allow_same_user_session_sharing=False,
            )
            if exact_shared_candidate is not None:
                actual_user_id = coerce_optional_text(
                    getattr(exact_shared_candidate, "user_id", None)
                )
                if (
                    actual_user_id is not None
                    and actual_user_id == coerce_optional_text(user_id)
                    and self._connected_visible_session_contracts(exact_shared_candidate) is not None
                ):
                    strict_shared_session = await self._strict_refetch_candidate_session(
                        exact_shared_candidate,
                        user_id=actual_user_id,
                    )
                    if (
                        strict_shared_session is not None
                        and self._connected_visible_session_contracts(strict_shared_session) is not None
                    ):
                        logger.debug(
                            "[BrowserAuthority] same-user visible fallback admitted "
                            "session_id=%s path=exact_unscoped_refetch actual_user_id=%s "
                            "actual_owner_profile_id=%s actual_bound_ai_id=%s",
                            runtime_session_id,
                            actual_user_id,
                            getattr(strict_shared_session, "owner_profile_id", None),
                            getattr(strict_shared_session, "bound_ai_id", None),
                        )
                        return self._build_session_access(strict_shared_session)

            shared_session = await self._resolve_same_user_connected_visible_session(
                normalized_target_id,
                user_id=user_id,
            )
            if shared_session is not None:
                logger.debug(
                    "[BrowserAuthority] same-user visible fallback admitted "
                    "session_id=%s path=discovery actual_user_id=%s "
                    "actual_owner_profile_id=%s actual_bound_ai_id=%s",
                    getattr(shared_session, "session_id", runtime_session_id),
                    getattr(shared_session, "user_id", None),
                    getattr(shared_session, "owner_profile_id", None),
                    getattr(shared_session, "bound_ai_id", None),
                )
                return self._build_session_access(shared_session)

            logger.debug(
                "[BrowserAuthority] same-user visible fallback exhausted "
                "session_id=%s requested_user_id=%s requested_owner_profile_id=%s "
                "requested_bound_ai_id=%s result=not_admitted",
                runtime_session_id,
                user_id,
                owner_profile_id,
                bound_ai_id,
            )

        scope_mismatch = await self._build_scope_mismatch_error(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            allow_same_user_session_sharing=False,
        )
        if scope_mismatch is not None:
            logger.warning(
                "[BrowserAuthority] browser session scope rejected "
                "session_id=%s mismatch_fields=%s requested_owner_profile_id=%s "
                "requested_bound_ai_id=%s actual_owner_profile_id=%s actual_bound_ai_id=%s",
                runtime_session_id,
                ",".join(scope_mismatch.mismatch_fields),
                scope_mismatch.requested_owner_profile_id,
                scope_mismatch.requested_bound_ai_id,
                scope_mismatch.actual_owner_profile_id,
                scope_mismatch.actual_bound_ai_id,
            )
            raise scope_mismatch
        raise LookupError(f"Browser session not found: {browser_or_surface_session_id}")

    async def resolve_existing_session(
        self,
        browser_or_surface_session_id: str,
        *,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
    ) -> tuple[BrowserSessionContract, SurfaceSessionContract]:
        """Compatibility tuple resolver; intentionally exact-scope only."""

        access = await self.resolve_existing_session_access(
            browser_or_surface_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            allow_same_user_session_sharing=False,
        )
        return access.browser_session, access.surface_session

    async def ensure_visible_browser_session(
        self,
        viewport_id: str,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
    ) -> BrowserSessionContract:
        session = await self._ensure_visible_runtime_session(
            viewport_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        browser_session, _surface_session = self._build_session_contracts(session)
        return browser_session

    async def wait_for_connection(
        self,
        *,
        viewport_id: str,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        timeout_ms: int = browser_timeouts.BROWSER_CONNECTION_TIMEOUT_MS,
        poll_interval_ms: int = browser_timeouts.BROWSER_CONNECTION_POLL_INTERVAL_MS,
    ) -> tuple[BrowserSessionContract, SurfaceSessionContract]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (max(timeout_ms, 0) / 1000.0)
        resolved_poll_interval = max(poll_interval_ms, 1) / 1000.0

        try:
            browser_session, surface_session = await self.resolve_existing_session(
                viewport_id,
                user_id=user_id,
                owner_profile_id=owner_profile_id,
                bound_ai_id=bound_ai_id,
            )
        except LookupError:
            session = await self._ensure_visible_runtime_session(
                viewport_id,
                user_id=user_id,
                owner_profile_id=owner_profile_id,
                bound_ai_id=bound_ai_id,
            )
            browser_session, surface_session = self._build_session_contracts(session)

        while not browser_session.is_connected and loop.time() < deadline:
            await asyncio.sleep(resolved_poll_interval)
            browser_session, surface_session = await self.resolve_existing_session(
                browser_session.browser_session_id,
                user_id=user_id,
                owner_profile_id=owner_profile_id,
                bound_ai_id=bound_ai_id,
            )

        return browser_session, surface_session

    async def ensure_visible_surface_session(
        self,
        viewport_id: str,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
    ) -> SurfaceSessionContract:
        session = await self._ensure_visible_runtime_session(
            viewport_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        _browser_session, surface_session = self._build_session_contracts(session)
        return surface_session

    async def get_browser_session(
        self,
        browser_session_id: str,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
    ) -> BrowserSessionContract | None:
        runtime_session_id = self.runtime_session_id_from_any(browser_session_id)
        session = await self._get_runtime_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if session is None:
            return None
        browser_session, _surface_session = self._build_session_contracts(session)
        return browser_session

    async def get_surface_session(
        self,
        surface_session_id: str,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
    ) -> SurfaceSessionContract | None:
        runtime_session_id = self.runtime_session_id_from_any(surface_session_id)
        session = await self._get_runtime_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if session is None:
            return None
        _browser_session, surface_session = self._build_session_contracts(session)
        return surface_session

    async def stop_session(
        self,
        browser_or_surface_session_id: str,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
    ) -> bool:
        runtime_session_id = self.runtime_session_id_from_any(browser_or_surface_session_id)
        manager = self._manager()
        closed = await manager.close_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if not closed:
            # The exact viewport owner can be reachable even when this worker's
            # Redis/process-local projection is empty or stale. Resolve the
            # management shell directly from the owner API so close(session_id)
            # remains operable for centrally owned Browser-Use runtimes.
            remote_session = await self._fetch_api_runtime_session(
                runtime_session_id,
                user_id=user_id,
                owner_profile_id=owner_profile_id,
                bound_ai_id=bound_ai_id,
            )
            if isinstance(remote_session, RemoteViewportSession):
                try:
                    closed = await remote_session.close_remote(
                        user_id=user_id,
                        owner_profile_id=owner_profile_id,
                        bound_ai_id=bound_ai_id,
                    )
                except Exception as exc:
                    logger.debug(
                        "[BrowserAuthority] Viewport API session close failed(session=%s): %s",
                        runtime_session_id,
                        exc,
                    )
                    closed = False
        if closed:
            self._runtime_state.clear_runtime_state(
                self.browser_session_id_for_runtime_session(runtime_session_id)
            )
        return closed

    async def list_tabs(
        self,
        browser_session_id: str,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        policy: BrowserPolicyContract | None = None,
    ) -> list[BrowserTabContract]:
        runtime_session_id = self.runtime_session_id_from_any(browser_session_id)
        session = await self._get_runtime_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if session is None:
            raise LookupError(f"Browser session not found: {browser_session_id}")
        adapter = self._resolve_adapter(session)
        resolved_policy = policy or BrowserPolicyContract()
        runtime_lease: BrowserRuntimeMutationLaneLease | None = None
        if self._is_local_browser_use_session(session):
            runtime_lease = await self._runtime_state.acquire_mutation_lane(
                self.browser_session_id_for_runtime_session(session.session_id),
                self._snapshot_scope_key(session),
            )
        try:
            return await adapter.list_tabs(session, resolved_policy)
        finally:
            if runtime_lease is not None:
                runtime_lease.close()
            self._touch_session(session)

    @staticmethod
    def _is_local_browser_use_session(session: BaseViewportSession) -> bool:
        return (
            not isinstance(session, RemoteViewportSession)
            and getattr(session, "slot_type", None) == "browser_use"
        )

    @staticmethod
    def _browser_target_admission_failure(
        request: BrowserActionRequest,
        *,
        error_code: str,
        error: str,
        target_id: str | None = None,
        requested_generation: int | None = None,
        current_generation: int | None = None,
    ) -> BrowserActionResult:
        payload: dict[str, Any] = {
            "error_code": error_code,
            "side_effect_started": False,
            "recovery": {
                "next_action": "list_tabs_then_retry_with_fresh_target_generation",
                "use_target_id": True,
                "use_target_generation": True,
            },
        }
        if target_id is not None:
            payload["target_id"] = target_id
        if requested_generation is not None:
            payload["requested_target_generation"] = requested_generation
        if current_generation is not None:
            payload["current_target_generation"] = current_generation
        return BrowserActionResult(
            kind=request.kind,
            success=False,
            payload=payload,
            error=error,
        )

    async def _admit_local_browser_use_target(
        self,
        adapter: BrowserRuntimeAdapter,
        session: BaseViewportSession,
        request: BrowserActionRequest,
        policy: BrowserPolicyContract,
    ) -> tuple[BrowserActionRequest, BrowserActionResult | None]:
        if not self._uses_local_browser_use_mutation_lane(session, request):
            return request, None

        params = dict(request.params)
        target_id = coerce_optional_text(params.get("target_id") or params.get("targetId"))
        tab_index = params.get("tab") if request.kind in {BrowserActionKind.TAB_SELECT, BrowserActionKind.TAB_CLOSE} else None
        tabs: list[BrowserTabContract] | None = None
        binds_implicit_current_target = (
            target_id is None
            and tab_index is None
            and request.kind
            not in {
                BrowserActionKind.TAB_NEW,
                BrowserActionKind.TAB_SELECT,
                BrowserActionKind.TAB_CLOSE,
            }
        )
        if target_id is not None or tab_index is not None or binds_implicit_current_target:
            # Identity only: this runs before every raw input event, so it must not
            # serialize the DOM the way the public tab listing does.
            tabs = await adapter.list_tab_identities(session, policy)

        if binds_implicit_current_target:
            active_tabs = [tab for tab in tabs or () if tab.active]
            if len(active_tabs) != 1:
                return request, self._browser_target_admission_failure(
                    request,
                    error_code="browser_target_ambiguous",
                    error=(
                        "Browser-Use mutation could not bind one current control target from the latest complete enumeration."
                    ),
                )
            active_tab = active_tabs[0]
            target_id = coerce_optional_text(active_tab.target_id)
            current_generation = active_tab.target_generation
            if target_id is None or current_generation is None:
                return request, self._browser_target_admission_failure(
                    request,
                    error_code="browser_target_ambiguous",
                    error="Browser-Use active target did not provide a stable target identity.",
                )
            params.pop("targetId", None)
            params["target_id"] = target_id
            request = replace(
                request,
                target_generation=current_generation,
                params=params,
            )

        if target_id is None and tab_index is not None:
            if isinstance(tab_index, bool):
                tab_index_value = -1
            else:
                try:
                    tab_index_value = int(tab_index)
                except (TypeError, ValueError):
                    tab_index_value = -1
            if tabs is None or tab_index_value < 0 or tab_index_value >= len(tabs):
                return request, self._browser_target_admission_failure(
                    request,
                    error_code="browser_target_not_found",
                    error=f"Browser tab index is not available: {tab_index!r}",
                )
            selected_tab = tabs[tab_index_value]
            target_id = coerce_optional_text(selected_tab.target_id)
            current_generation = selected_tab.target_generation
            if target_id is None or current_generation is None:
                return request, self._browser_target_admission_failure(
                    request,
                    error_code="browser_target_not_found",
                    error="Browser tab enumeration did not provide a stable target identity.",
                )
            params.pop("targetId", None)
            params["target_id"] = target_id
            params["tab"] = tab_index_value
            request = replace(
                request,
                target_generation=current_generation,
                params=params,
            )

        if target_id is None:
            return request, None

        selected_tab = next(
            (
                tab
                for tab in tabs or ()
                if coerce_optional_text(tab.target_id) == target_id
            ),
            None,
        )
        if selected_tab is None or selected_tab.target_generation is None:
            return request, self._browser_target_admission_failure(
                request,
                error_code="browser_target_not_found",
                error=f"Browser target is not present in the latest complete enumeration: {target_id}",
                target_id=target_id,
                requested_generation=request.target_generation,
            )
        current_generation = int(selected_tab.target_generation)
        if request.target_generation is None:
            return request, self._browser_target_admission_failure(
                request,
                error_code="browser_target_generation_required",
                error="Browser target_generation is required for explicit Browser-Use target mutation.",
                target_id=target_id,
                current_generation=current_generation,
            )
        if request.target_generation != current_generation:
            return request, self._browser_target_admission_failure(
                request,
                error_code="browser_target_stale",
                error=(
                    f"Browser target generation is stale for {target_id}: "
                    f"requested {request.target_generation}, current {current_generation}."
                ),
                target_id=target_id,
                requested_generation=request.target_generation,
                current_generation=current_generation,
            )

        # The explicit tab exists in the latest complete enumeration with the requested
        # generation. It need not be the focused tab: the adapter pins every enclosed
        # CDP call to it (explicit_target_scope) instead of acting on the focused one.
        return request, None

    @staticmethod
    def _uses_local_browser_use_mutation_lane(
        session: BaseViewportSession,
        request: BrowserActionRequest,
    ) -> bool:
        return (
            BrowserAuthorityService._is_local_browser_use_session(session)
            and is_browser_mutation_action(request.kind)
            and not is_browser_modal_response_action(request.kind)
        )

    async def execute_action(
        self,
        browser_session_id: str,
        request: BrowserActionRequest,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        operator_ai_id: str | None = None,
        policy: BrowserPolicyContract | None = None,
    ) -> BrowserActionResult:
        runtime_session_id = self.runtime_session_id_from_any(browser_session_id)
        session = await self._get_runtime_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if session is None:
            raise LookupError(f"Browser session not found: {browser_session_id}")

        adapter = self._resolve_adapter(session)
        browser_session = adapter.build_browser_session_contract(session)
        surface_session = adapter.build_surface_session_contract(session)
        resolved_operator_ai_id = coerce_optional_text(operator_ai_id)
        if resolved_operator_ai_id is not None:
            # This is call context only: do not mutate session ownership/binding.
            browser_session = replace(browser_session, operator_ai_id=resolved_operator_ai_id)
            surface_session = replace(surface_session, operator_ai_id=resolved_operator_ai_id)
        resolved_policy = policy or BrowserPolicyContract()
        mutation_lease: BrowserRuntimeMutationLaneLease | None = None
        if self._uses_local_browser_use_mutation_lane(session, request):
            mutation_lease = await self._runtime_state.acquire_mutation_lane(
                browser_session.browser_session_id,
                self._snapshot_scope_key(session),
            )
        try:
            # Remote Browser-Use refs are owned by the exact owner authority. The caller
            # forwards the canonical request without hydrating against a duplicate cache.
            if not isinstance(session, RemoteViewportSession):
                explicit_target_id = coerce_optional_text(request.params.get("target_id") or request.params.get("targetId"))
                current_identity = (
                    await self._current_target_identity(
                        adapter, session, resolved_policy,
                        target_id=explicit_target_id,
                        target_generation=request.target_generation if explicit_target_id is not None else None,
                    )
                    if self._request_uses_snapshot_ref(request)
                    else None
                )
                request = self._hydrate_request_ref_hint(request, session, current_identity=current_identity)
            request, target_failure = await self._admit_local_browser_use_target(
                adapter,
                session,
                request,
                resolved_policy,
            )
            if target_failure is not None:
                if mutation_lease is not None:
                    mutation_lease.close()
                self._touch_session(session)
                return target_failure
            BrowserPolicyEvaluator.assert_action_allowed(resolved_policy, request, browser_session)
            if request.kind is BrowserActionKind.UPLOAD and not isinstance(session, RemoteViewportSession):
                from kait_os_main.services.browser.form_controls import admit_upload_sources, materialize_upload_sources
                # Caller admission preserves workspace/worker restrictions. Repeat on
                # the actual runtime owner; request markers never authorize files.
                owner_context = {
                    "user_id": user_id,
                    "owner_profile_id": owner_profile_id,
                    "bound_ai_id": bound_ai_id,
                    "operator_ai_id": resolved_operator_ai_id,
                }
                if self._upload_admission is not None:
                    owner_context["_browser_upload_admission"] = self._upload_admission
                sources = await admit_upload_sources(request.sources, context=owner_context)
                sources = await materialize_upload_sources(session, sources, context=owner_context)
                request = replace(request, sources=sources)
        except BaseException:
            if mutation_lease is not None:
                mutation_lease.close()
            self._touch_session(session)
            raise

        if isinstance(session, RemoteViewportSession):
            # The exact owner is the single authority for typed execution, presence,
            # recording, timeout acknowledgement, ref hydration and side effects.
            try:
                if request.kind is BrowserActionKind.UPLOAD and self._upload_admission is not None:
                    # Legacy browser-operation has no signed file-policy projection.
                    # Use the existing one-use whole-command transport even when a
                    # remote session was discovered after initial route resolution.
                    from kait_os_main.services.browser.command_owner import build_browser_command_envelope, execute_browser_command_on_owner
                    from kait_os_main.services.browser.form_controls import admit_upload_sources

                    sources = await admit_upload_sources(request.sources, context={
                        "user_id": user_id, "_browser_upload_admission": self._upload_admission,
                    })
                    envelope = build_browser_command_envelope(
                        command_args={"action": "act", "session_id": browser_session_id,
                                      "request": replace(request, sources=sources).to_dict(), "compact": False},
                        context={"user_id": user_id, "owner_profile_id": owner_profile_id,
                                 "bound_ai_id": bound_ai_id, "operator_ai_id": resolved_operator_ai_id,
                                 "browser_workspace_id": session.browser_workspace_id or session.session_id},
                        config=self._upload_browser_config,
                        upload_sources=tuple(source for source in self._upload_admission.sources if source in sources),
                    )
                    response = await execute_browser_command_on_owner(route=session._require_owner_route(), envelope=envelope)
                    raw = response.get("result")
                    if not isinstance(raw, dict):
                        error = response.get("error")
                        return BrowserActionResult(
                            kind=request.kind, success=False,
                            payload={"error_code": error.get("code")} if isinstance(error, dict) else {},
                            error=str(error or "Browser upload owner failed"),
                        )
                    return BrowserActionResult(kind=request.kind, success=bool(raw.get("success", response.get("ok"))),
                                               payload=dict(raw.get("payload") or {}), error=raw.get("error"))
                return await adapter.execute_action(
                    session,
                    request,
                    resolved_policy,
                    **({"operator_ai_id": resolved_operator_ai_id} if resolved_operator_ai_id is not None else {}),
                )
            finally:
                self._touch_session(session)

        should_emit_presence = self._control_presence_projector.should_emit_for_request(request)
        action_id = browser_control_action_id(browser_session.browser_session_id, request.kind.value) if should_emit_presence else None
        if action_id is not None:
            await self._push_browser_control_events(
                runtime_session_id=runtime_session_id,
                session=session,
                events=self._control_presence_projector.build_started_events(
                    browser_session=browser_session,
                    surface_session=surface_session,
                    request=request,
                    action_id=action_id,
                ),
                user_id=user_id,
                owner_profile_id=owner_profile_id,
                bound_ai_id=bound_ai_id,
            )
            await self._note_browser_control_subscription(
                runtime_session_id=runtime_session_id,
                browser_session=browser_session,
                surface_session=surface_session,
                user_id=user_id,
                owner_profile_id=owner_profile_id,
                bound_ai_id=bound_ai_id,
                operator_ai_id=resolved_operator_ai_id,
            )
        try:
            try:
                result = await self._execute_adapter_action_bounded(
                    adapter,
                    session,
                    request,
                    resolved_policy,
                    browser_session_id=browser_session.browser_session_id,
                    phase="adapter_action",
                    operator_ai_id=resolved_operator_ai_id,
                    mutation_lease=mutation_lease,
                )
            except BrowserTargetResolutionError as exc:
                failure_payload: dict[str, Any] = {"error_code": getattr(exc, "error_code", "browser_target_resolution_failed")}
                if isinstance(getattr(exc, "payload", None), dict):
                    failure_payload["resolved_target"] = dict(exc.payload)
                result = BrowserActionResult(
                    kind=request.kind,
                    success=False,
                    payload=failure_payload,
                    error=str(exc),
                )
            runtime_task_pending = result.payload.get("runtime_task_pending") is True
            if (
                request.include_screenshot
                and request.kind is not BrowserActionKind.SCREENSHOT
                and not runtime_task_pending
            ):
                screenshot_result = await self._execute_adapter_action_bounded(
                    adapter,
                    session,
                    _evidence_screenshot_request(request),
                    resolved_policy,
                    browser_session_id=browser_session.browser_session_id,
                    phase="adapter_screenshot_evidence",
                    operator_ai_id=resolved_operator_ai_id,
                    mutation_lease=mutation_lease,
                )
                payload = dict(result.payload)
                if screenshot_result.success:
                    payload["screenshot"] = dict(screenshot_result.payload)
                else:
                    payload["screenshot"] = screenshot_result.to_dict()
                    if screenshot_result.error:
                        payload["screenshot_error"] = screenshot_result.error
                enriched_result = BrowserActionResult(
                    kind=result.kind,
                    success=result.success,
                    payload=payload,
                    error=result.error,
                )
                await adapter.append_recording_event(
                    session,
                    "action",
                    {"kind": request.kind.value, "result": enriched_result.to_dict()},
                )
                if action_id is not None:
                    await self._push_browser_control_events(
                        runtime_session_id=runtime_session_id,
                        session=session,
                        events=self._control_presence_projector.build_completed_events(
                            browser_session=browser_session,
                            surface_session=surface_session,
                            request=request,
                            result=enriched_result,
                            action_id=action_id,
                        ),
                        user_id=user_id,
                        owner_profile_id=owner_profile_id,
                        bound_ai_id=bound_ai_id,
                    )
                return enriched_result
            if not runtime_task_pending:
                await adapter.append_recording_event(
                    session,
                    "action",
                    {"kind": request.kind.value, "result": result.to_dict()},
                )
            if action_id is not None:
                await self._push_browser_control_events(
                    runtime_session_id=runtime_session_id,
                    session=session,
                    events=self._control_presence_projector.build_completed_events(
                        browser_session=browser_session,
                        surface_session=surface_session,
                        request=request,
                        result=result,
                        action_id=action_id,
                    ),
                    user_id=user_id,
                    owner_profile_id=owner_profile_id,
                    bound_ai_id=bound_ai_id,
                )
            return result
        except Exception as exc:
            if action_id is not None:
                await self._push_browser_control_events(
                    runtime_session_id=runtime_session_id,
                    session=session,
                    events=self._control_presence_projector.build_failed_events(
                        browser_session=browser_session,
                        surface_session=surface_session,
                        request=request,
                        action_id=action_id,
                        error=exc,
                    ),
                    user_id=user_id,
                    owner_profile_id=owner_profile_id,
                    bound_ai_id=bound_ai_id,
                )
            raise
        finally:
            if mutation_lease is not None:
                mutation_lease.close()
            self._touch_session(session)

    async def _push_browser_control_events(
        self,
        *,
        runtime_session_id: str,
        session: BaseViewportSession,
        events: list[dict[str, Any]],
        user_id: str | None,
        owner_profile_id: str | None,
        bound_ai_id: str | None,
    ) -> None:
        if not events:
            return
        push = getattr(self._manager(), "push_session_events", None)
        if not callable(push):
            return
        try:
            # Presence targets the admitted session's concrete stream. A shared
            # caller may have different owner/bound-AI request metadata.
            session_user_id = str(session.user_id) if getattr(session, "user_id", None) else None
            await push(
                session_id=runtime_session_id,
                events=[event for event in events if isinstance(event, dict)],
                user_id=session_user_id or user_id,
                owner_profile_id=coerce_optional_text(getattr(session, "owner_profile_id", None))
                or owner_profile_id,
                bound_ai_id=coerce_optional_text(getattr(session, "bound_ai_id", None)) or bound_ai_id,
            )
        except Exception as exc:
            logger.debug("Failed to push browser control presence events(session=%s): %s", runtime_session_id, exc)

    async def _note_browser_control_subscription(
        self,
        *,
        runtime_session_id: str,
        browser_session: BrowserSessionContract,
        surface_session: SurfaceSessionContract,
        user_id: str | None,
        owner_profile_id: str | None,
        bound_ai_id: str | None,
        operator_ai_id: str | None = None,
    ) -> None:
        """Best-effort: announce AI control activity so the manager can maintain the session-level
        control subscription lifecycle. Tolerant of managers that do not support it (older/fake)."""
        manager = self._manager()
        note = getattr(manager, "note_browser_control_activity", None)
        if not callable(note):
            return
        operator_ai_id = (
            coerce_optional_text(operator_ai_id)
            or coerce_optional_text(browser_session.operator_ai_id)
            or coerce_optional_text(surface_session.operator_ai_id)
        )
        if operator_ai_id is None:
            return  # subscription lifecycle is AI-operated only
        viewport_id = coerce_optional_text(browser_session.viewport_id) or coerce_optional_text(
            surface_session.viewport_id
        )
        resolved_owner = coerce_optional_text(surface_session.owner_profile_id) or coerce_optional_text(
            owner_profile_id
        )
        if viewport_id is None or resolved_owner is None:
            return
        identity = BrowserControlSubscriptionIdentity(
            session_id=runtime_session_id,
            owner_profile_id=resolved_owner,
            user_id=coerce_optional_text(user_id),
            bound_ai_id=coerce_optional_text(surface_session.bound_ai_id) or coerce_optional_text(bound_ai_id),
            browser_session_id=browser_session.browser_session_id,
            viewport_id=viewport_id,
            operator_ai_id=operator_ai_id,
            operator_label=operator_ai_id,
            surface_session_id=coerce_optional_text(surface_session.surface_session_id),
            semantic_owner_id=coerce_optional_text(surface_session.semantic_owner_id)
            or coerce_optional_text(browser_session.semantic_owner_id),
            authority_owner_kind=coerce_optional_text(surface_session.authority_owner_kind)
            or coerce_optional_text(browser_session.authority_owner_kind),
        )
        try:
            await note(identity)
        except Exception as exc:  # pragma: no cover - never break action execution
            logger.debug("Failed to note browser control subscription(session=%s): %s", runtime_session_id, exc)

    async def extract(
        self,
        browser_session_id: str,
        kind: BrowserExtractKind | str,
        *,
        limit: int = 8,
        max_chars: int = BROWSER_DEFAULT_TEXT_MAX_CHARS,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        operator_ai_id: str | None = None,
        policy: BrowserPolicyContract | None = None,
        target_id: str | None = None,
        target_generation: int | None = None,
    ) -> dict[str, Any]:
        runtime_session_id = self.runtime_session_id_from_any(browser_session_id)
        session = await self._get_runtime_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if session is None:
            raise LookupError(f"Browser session not found: {browser_session_id}")

        adapter = self._resolve_adapter(session)
        browser_session = adapter.build_browser_session_contract(session)
        resolved_policy = policy or BrowserPolicyContract()
        BrowserPolicyEvaluator.assert_visible_attachment_requirement(resolved_policy, browser_session)
        if not resolved_policy.allows_state_query:
            raise PermissionError("Browser state queries are disabled by policy")
        resolved_kind = kind if isinstance(kind, BrowserExtractKind) else BrowserExtractKind(str(kind).strip().lower())
        resolved_limit = resolve_browser_result_limit(limit, default=BROWSER_DEFAULT_EXTRACT_LIMIT)
        resolved_max_chars = resolve_browser_text_max_chars(max_chars, default=BROWSER_DEFAULT_TEXT_MAX_CHARS)
        try:
            async with _explicit_target_scope(adapter, session, target_id, target_generation, resolved_policy):
                result = await adapter.extract(
                    session,
                    resolved_kind,
                    resolved_policy,
                    limit=resolved_limit,
                    max_chars=resolved_max_chars,
                    **(
                        {"operator_ai_id": coerce_optional_text(operator_ai_id)}
                        if coerce_optional_text(operator_ai_id) is not None
                        else {}
                    ),
                )
            if isinstance(session, RemoteViewportSession):
                return result
            return _truncate_extract_text_payload(result, max_chars=resolved_max_chars)
        finally:
            self._touch_session(session)

    async def execute_native_command(
        self,
        browser_session_id: str,
        command: str,
        params: dict[str, Any] | None = None,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        policy: BrowserPolicyContract | None = None,
    ) -> dict[str, Any]:
        runtime_session_id = self.runtime_session_id_from_any(browser_session_id)
        session = await self._manager_get_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if session is None:
            raise LookupError(f"Browser session not found: {browser_session_id}")

        adapter = self._resolve_adapter(session)
        browser_session = adapter.build_browser_session_contract(session)
        resolved_policy = policy or BrowserPolicyContract()
        BrowserPolicyEvaluator.assert_native_command_allowed(command, params, resolved_policy, browser_session)
        try:
            return await adapter.execute_native_command(session, command, dict(params or {}), resolved_policy)
        finally:
            self._touch_session(session)


    async def capture_asset(
        self,
        browser_session_id: str,
        kind: str,
        params: dict[str, Any] | None = None,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        operator_ai_id: str | None = None,
        policy: BrowserPolicyContract | None = None,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Capture visible browser content into a KAIT workspace/runtime asset.

        This is an authority-owned browser primitive. Scope resolution remains identical
        to other browser actions, while crop/materialization details are delegated to
        services.browser.asset_capture.
        """
        from kait_os_main.services.browser.asset_capture import capture_browser_asset

        runtime_session_id = self.runtime_session_id_from_any(browser_session_id)
        session = await self._get_runtime_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if session is None:
            raise LookupError(f"Browser session not found: {browser_session_id}")

        adapter = self._resolve_adapter(session)
        browser_session = adapter.build_browser_session_contract(session)
        resolved_policy = policy or BrowserPolicyContract()
        BrowserPolicyEvaluator.assert_visible_attachment_requirement(resolved_policy, browser_session)
        normalized_kind = str(kind or "").strip().lower()
        capture_params = dict(params or {})

        if isinstance(session, RemoteViewportSession):
            try:
                result = await adapter.capture_asset(
                    session,
                    normalized_kind,
                    capture_params,
                    resolved_policy,
                    context=context,
                    **(
                        {"operator_ai_id": coerce_optional_text(operator_ai_id)}
                        if coerce_optional_text(operator_ai_id) is not None
                        else {}
                    ),
                )
                await adapter.append_recording_event(
                    session,
                    "asset_capture",
                    {"kind": normalized_kind, "params": capture_params, "result": result},
                )
                return result
            finally:
                self._touch_session(session)

        if normalized_kind == "click_and_collect_download" and capture_params.get("ref") is not None:
            current_identity = await self._current_target_identity(adapter, session, resolved_policy)
            ref_request = self._hydrate_request_ref_hint(
                BrowserActionRequest(
                    kind=BrowserActionKind.SCROLL_INTO_VIEW,
                    ref=str(capture_params.get("ref")),
                ),
                session,
                current_identity=current_identity,
            )
            resolved = await adapter.execute_action(
                session,
                ref_request,
                resolved_policy,
                **(
                    {"operator_ai_id": coerce_optional_text(operator_ai_id)}
                    if coerce_optional_text(operator_ai_id) is not None
                    else {}
                ),
            )
            if not resolved.success:
                failure = {
                    "success": False,
                    "kind": normalized_kind,
                    "error_code": str(
                        resolved.payload.get("error_code")
                        or "browser_download_ref_unresolved"
                    ),
                    "error": resolved.error or "Download ref could not be resolved on the current page",
                }
                if isinstance(resolved.payload.get("resolved_target"), dict):
                    failure["resolved_target"] = dict(resolved.payload["resolved_target"])
                failure["recovery"] = {
                    "safe_retry": True,
                    "next_action": "browser.snapshot_then_download",
                    "retry_sequence": ["browser.snapshot", "browser.download"],
                    "refresh_ref_before_retry": True,
                    "stale_or_missing_ref": str(capture_params.get("ref")),
                }
                return failure
            resolved_target = resolved.payload.get("resolved_target")
            if not isinstance(resolved_target, dict):
                return {
                    "success": False,
                    "kind": normalized_kind,
                    "error_code": "browser_download_ref_unresolved",
                    "error": "Download ref resolved without usable target geometry",
                    "recovery": {
                        "safe_retry": True,
                        "next_action": "browser.snapshot_then_download",
                        "retry_sequence": ["browser.snapshot", "browser.download"],
                        "refresh_ref_before_retry": True,
                        "stale_or_missing_ref": str(capture_params.get("ref")),
                    },
                }
            capture_params["point"] = {
                "x": resolved_target.get("x"),
                "y": resolved_target.get("y"),
            }
            capture_params["point_source"] = "snapshot_ref"
            ref_hint = ref_request.ref_hint
            if ref_hint is not None:
                target: dict[str, Any] = {
                    "role": ref_hint.role,
                    "name": ref_hint.name,
                    "nth": ref_hint.nth,
                    "selector": ref_hint.selector_hint,
                    "element_token": ref_hint.element_token,
                }
                capture_params["target"] = {
                    key: value for key, value in target.items() if value is not None
                }


        if (
            normalized_kind == "click_and_collect_download"
            and not isinstance(capture_params.get("point"), dict)
            and isinstance(capture_params.get("target"), dict)
        ):
            semantic_target = BrowserActionTarget.from_payload(capture_params.get("target"))
            if semantic_target is None:
                return {
                    "success": False,
                    "kind": normalized_kind,
                    "error_code": "browser_download_target_unresolved",
                    "error": "Download target did not contain a usable selector or semantic identity",
                    "recovery": {
                        "safe_retry": True,
                        "next_action": "browser.snapshot_then_download",
                        "retry_sequence": ["browser.snapshot", "browser.download"],
                    },
                }
            resolved = await adapter.execute_action(
                session,
                BrowserActionRequest(
                    kind=BrowserActionKind.SCROLL_INTO_VIEW,
                    target=semantic_target,
                ),
                resolved_policy,
                **(
                    {"operator_ai_id": coerce_optional_text(operator_ai_id)}
                    if coerce_optional_text(operator_ai_id) is not None
                    else {}
                ),
            )
            resolved_target = resolved.payload.get("resolved_target")
            if not resolved.success or not isinstance(resolved_target, dict):
                failure = {
                    "success": False,
                    "kind": normalized_kind,
                    "error_code": str(
                        resolved.payload.get("error_code")
                        or "browser_download_target_unresolved"
                    ),
                    "error": resolved.error or "Download target could not be resolved on the current page",
                    "recovery": {
                        "safe_retry": True,
                        "next_action": "browser.snapshot_then_download",
                        "retry_sequence": ["browser.snapshot", "browser.download"],
                    },
                }
                if isinstance(resolved_target, dict):
                    failure["resolved_target"] = dict(resolved_target)
                return failure
            capture_params["point"] = {
                "x": resolved_target.get("x"),
                "y": resolved_target.get("y"),
            }
            capture_params["point_source"] = "semantic_target"

        if normalized_kind in {"capture_region", "save_at_point"}:
            if not resolved_policy.allows_screenshot:
                raise PermissionError("Browser asset capture requires screenshot permission")
        if normalized_kind in {"save_at_point", "select_copy_to_asset"} and not resolved_policy.allows_state_query:
            raise PermissionError(f"Browser {normalized_kind} requires state query permission")
        if normalized_kind == "click_and_collect_download" and not resolved_policy.allows_pointer_actions:
            raise PermissionError("Browser click_and_collect_download requires pointer action permission")

        try:
            result = await capture_browser_asset(
                service=self,
                session=session,
                adapter=adapter,
                browser_session=browser_session,
                kind=normalized_kind,
                params=capture_params,
                policy=resolved_policy,
                context=context,
            )
            await adapter.append_recording_event(
                session,
                "asset_capture",
                {"kind": normalized_kind, "params": capture_params, "result": result},
            )
            return result
        finally:
            self._touch_session(session)



    async def manage_network(
        self,
        browser_session_id: str,
        kind: str,
        params: dict[str, Any] | None = None,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        policy: BrowserPolicyContract | None = None,
        target_id: str | None = None,
        target_generation: int | None = None,
    ) -> dict[str, Any]:
        runtime_session_id = self.runtime_session_id_from_any(browser_session_id)
        session = await self._manager_get_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if session is None:
            raise LookupError(f"Browser session not found: {browser_session_id}")
        adapter = self._resolve_adapter(session)
        browser_session = adapter.build_browser_session_contract(session)
        resolved_policy = policy or BrowserPolicyContract()
        BrowserPolicyEvaluator.assert_visible_attachment_requirement(resolved_policy, browser_session)
        normalized_kind = str(kind or "").strip().lower()
        if not resolved_policy.allows_state_query:
            raise PermissionError("Browser state queries are disabled by policy")
        if normalized_kind not in {"list", "status", "routes", "response_body"} and not resolved_policy.allows_script_execution:
            raise PermissionError("Browser network mutation requires allow_script_execution=true")
        try:
            # Observation is per tab: an explicit (possibly background) tab must be observed
            # there, never silently on the selected one.
            async with _explicit_target_scope(adapter, session, target_id, target_generation, resolved_policy):
                result = await adapter.manage_network(session, normalized_kind, dict(params or {}), resolved_policy)
            await adapter.append_recording_event(
                session,
                "network",
                {"kind": normalized_kind, "params": dict(params or {}), "result": result},
            )
            return result
        finally:
            self._touch_session(session)

    async def manage_storage(
        self,
        browser_session_id: str,
        kind: str,
        params: dict[str, Any] | None = None,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        policy: BrowserPolicyContract | None = None,
    ) -> dict[str, Any]:
        runtime_session_id = self.runtime_session_id_from_any(browser_session_id)
        session = await self._manager_get_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if session is None:
            raise LookupError(f"Browser session not found: {browser_session_id}")
        adapter = self._resolve_adapter(session)
        browser_session = adapter.build_browser_session_contract(session)
        resolved_policy = policy or BrowserPolicyContract()
        BrowserPolicyEvaluator.assert_visible_attachment_requirement(resolved_policy, browser_session)
        normalized_kind = str(kind or "").strip().lower()
        if not resolved_policy.allows_state_query:
            raise PermissionError("Browser state queries are disabled by policy")
        if normalized_kind not in {"get", "list"} and not resolved_policy.allows_script_execution:
            raise PermissionError("Browser storage mutation requires allow_script_execution=true")
        try:
            result = await adapter.manage_storage(session, normalized_kind, dict(params or {}), resolved_policy)
            await adapter.append_recording_event(
                session,
                "storage",
                {"kind": normalized_kind, "params": dict(params or {}), "result": result},
            )
            return result
        finally:
            self._touch_session(session)

    async def manage_recording(
        self,
        browser_session_id: str,
        kind: str,
        params: dict[str, Any] | None = None,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        policy: BrowserPolicyContract | None = None,
    ) -> dict[str, Any]:
        runtime_session_id = self.runtime_session_id_from_any(browser_session_id)
        session = await self._manager_get_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if session is None:
            raise LookupError(f"Browser session not found: {browser_session_id}")
        adapter = self._resolve_adapter(session)
        browser_session = adapter.build_browser_session_contract(session)
        resolved_policy = policy or BrowserPolicyContract()
        BrowserPolicyEvaluator.assert_visible_attachment_requirement(resolved_policy, browser_session)
        if not resolved_policy.allows_state_query:
            raise PermissionError("Browser state queries are disabled by policy")
        if str(kind or "").strip().lower() in {"video", "gif"} and not resolved_policy.allows_screenshot:
            raise PermissionError("Browser video/gif recording requires screenshot permission")
        try:
            result = await adapter.manage_recording(session, str(kind or "").strip().lower(), dict(params or {}), resolved_policy)
            return result
        finally:
            self._touch_session(session)

    @staticmethod
    def _grid_record_image_href(result: BrowserActionResult) -> str | None:
        payload = result.payload if isinstance(result.payload, dict) else {}
        content = payload.get("content")
        if isinstance(content, list):
            for item in content:
                if not isinstance(item, dict):
                    continue
                image_url = item.get("image_url")
                if isinstance(image_url, dict) and isinstance(image_url.get("url"), str):
                    return image_url["url"]
        output_segments = payload.get("output_segments")
        if isinstance(output_segments, list):
            for item in output_segments:
                if not isinstance(item, dict):
                    continue
                image_url = item.get("image_url")
                if isinstance(image_url, dict) and isinstance(image_url.get("url"), str):
                    return image_url["url"]
        return None

    @staticmethod
    def _write_grid_snapshot_svg(cards: list[dict[str, Any]], *, include_inline_preview: bool = False) -> dict[str, Any]:
        columns = 2 if len(cards) > 1 else 1
        cell_width = 420
        cell_height = 310
        width = columns * cell_width
        rows = max(1, (len(cards) + columns - 1) // columns)
        height = rows * cell_height
        parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
            '<rect width="100%" height="100%" fill="#0b1020"/>',
        ]
        for index, card in enumerate(cards):
            col = index % columns
            row = index // columns
            x = col * cell_width + 16
            y = row * cell_height + 16
            title = html.escape(str(card.get("title") or card.get("browser_session_id") or "Browser"))
            url = html.escape(str(card.get("url") or ""))
            session_id = html.escape(str(card.get("browser_session_id") or ""))
            parts.append(f'<rect x="{x}" y="{y}" width="388" height="278" rx="18" fill="#111827" stroke="#38bdf8" stroke-opacity="0.55"/>')
            parts.append(f'<text x="{x + 18}" y="{y + 30}" fill="#e5e7eb" font-size="15" font-family="Inter,Arial">{title}</text>')
            parts.append(f'<text x="{x + 18}" y="{y + 52}" fill="#93c5fd" font-size="11" font-family="monospace">{url[:72]}</text>')
            href = card.get("image_href") if include_inline_preview else None
            if isinstance(href, str) and href.startswith("data:image"):
                parts.append(f'<image x="{x + 18}" y="{y + 70}" width="352" height="178" preserveAspectRatio="xMidYMid meet" href="{html.escape(href)}"/>')
            else:
                parts.append(f'<rect x="{x + 18}" y="{y + 70}" width="352" height="178" rx="10" fill="#020617" stroke="#334155"/>')
                parts.append(f'<text x="{x + 36}" y="{y + 160}" fill="#94a3b8" font-size="13" font-family="Inter,Arial">No embeddable thumbnail</text>')
            parts.append(f'<text x="{x + 18}" y="{y + 268}" fill="#64748b" font-size="10" font-family="monospace">{session_id}</text>')
        parts.append('</svg>')
        svg_text = "\n".join(parts)
        grid_dir = _screenshot_root() / "grid"
        grid_dir.mkdir(parents=True, exist_ok=True)
        path = grid_dir / f"browser_grid_{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}.svg"
        path.write_text(svg_text, encoding="utf-8")
        artifact = {
            "path": str(path),
            "file_uri": path.resolve().as_uri(),
            "mime_type": "image/svg+xml",
            "output_segments": [
                {"type": "image_url", "image_url": {"url": path.resolve().as_uri()}, "mime_type": "image/svg+xml"}
            ],
        }
        if include_inline_preview:
            artifact["content"] = [
                {"type": "image_url", "image_url": {"url": path.resolve().as_uri()}, "mime_type": "image/svg+xml"}
            ]
        return artifact

    async def grid_snapshot(
        self,
        *,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        limit: int = 8,
        include_inline_preview: bool = False,
        policy: BrowserPolicyContract | None = None,
    ) -> dict[str, Any]:
        resolved_policy = policy or BrowserPolicyContract()
        if not resolved_policy.allows_screenshot:
            raise PermissionError("Screenshots are disabled by policy")
        sessions = await self.discover_sessions(
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        connected = [session for session in sessions if session.get("is_connected")]
        cards: list[dict[str, Any]] = []
        resolved_limit = resolve_browser_result_limit(limit, default=BROWSER_DEFAULT_GRID_LIMIT)
        for session_payload in connected[:resolved_limit]:
            browser_session_id = coerce_optional_text(session_payload.get("browser_session_id"))
            card = dict(session_payload)
            if browser_session_id:
                try:
                    screenshot = await self.screenshot(
                        browser_session_id,
                        user_id=user_id,
                        owner_profile_id=owner_profile_id,
                        bound_ai_id=bound_ai_id,
                        policy=resolved_policy,
                    )
                    image_href = self._grid_record_image_href(screenshot)
                    if include_inline_preview and image_href is not None:
                        card["image_href"] = image_href
                except Exception as exc:
                    card["thumbnail_error"] = str(exc)
            cards.append(card)
        artifact = self._write_grid_snapshot_svg(cards, include_inline_preview=include_inline_preview)
        return {
            "ok": True,
            "kind": "grid_snapshot",
            "sessions": cards,
            "count": len(cards),
            "result": artifact,
            "output_segments": artifact.get("output_segments", []),
        }

    @staticmethod
    def _request_uses_snapshot_ref(request: BrowserActionRequest) -> bool:
        drag_params_use_snapshot_ref = (
            request.kind is BrowserActionKind.DRAG_AND_DROP
            and isinstance(request.params, dict)
            and any(request.params.get(key) for key in ("source_ref", "sourceRef", "target_ref", "targetRef"))
        )
        request_uses_snapshot_ref = (
            request.ref is not None
            or drag_params_use_snapshot_ref
            or (
                request.target is not None
                and request.target.ref is not None
                and not any(
                    value is not None
                    for value in (
                        request.target.selector,
                        request.target.role,
                        request.target.name,
                        request.target.text,
                        request.target.near_text,
                    )
                )
            )
        )
        field_uses_snapshot_ref = any(
            field.ref is not None
            or (
                field.target is not None
                and field.target.ref is not None
                and not any(
                    value is not None
                    for value in (
                        field.target.selector,
                        field.target.role,
                        field.target.name,
                        field.target.text,
                        field.target.near_text,
                    )
                )
            )
            for field in request.fields
        )
        return request_uses_snapshot_ref or field_uses_snapshot_ref

    @staticmethod
    def _target_identity_from_payload(payload: dict[str, Any] | None) -> BrowserTargetIdentity | None:
        if not isinstance(payload, dict):
            return None
        raw_generation = payload.get("target_generation", payload.get("targetGeneration"))
        try:
            target_generation = int(raw_generation or 0)
        except (TypeError, ValueError):
            target_generation = 0
        return BrowserTargetIdentity(
            target_id=payload.get("target_id") if isinstance(payload.get("target_id"), str) else payload.get("targetId") if isinstance(payload.get("targetId"), str) else None,
            url=payload.get("current_url") if isinstance(payload.get("current_url"), str) else payload.get("url") if isinstance(payload.get("url"), str) else None,
            title=payload.get("current_title") if isinstance(payload.get("current_title"), str) else payload.get("title") if isinstance(payload.get("title"), str) else None,
            epoch=target_generation if target_generation > 0 else 0,
        )

    async def _current_target_identity(
        self,
        adapter: BrowserRuntimeAdapter,
        session: BaseViewportSession,
        policy: BrowserPolicyContract,
        *,
        target_id: str | None = None,
        target_generation: int | None = None,
    ) -> BrowserTargetIdentity | None:
        """Identity of the tab a command will act on: the explicit tab, else the selected one."""
        try:
            state = await adapter.execute_action(
                session,
                BrowserActionRequest(
                    kind=BrowserActionKind.GET_STATE,
                    params={"target_id": target_id} if target_id is not None else {},
                    target_generation=target_generation if target_id is not None else None,
                ),
                policy,
            )
        except Exception:
            return None
        if not state.success:
            return None
        return self._target_identity_from_payload(state.payload)

    def _hydrate_request_ref_hint(
        self,
        request: BrowserActionRequest,
        session: BaseViewportSession,
        *,
        current_identity: BrowserTargetIdentity | None = None,
    ) -> BrowserActionRequest:
        if not self._request_uses_snapshot_ref(request):
            return request
        browser_session_id = self.browser_session_id_for_runtime_session(session.session_id)
        scope_key = self._snapshot_scope_key(session)
        snapshot = self._runtime_state.get_snapshot_or_raise(
            browser_session_id,
            scope_key,
            current_identity=current_identity,
        )

        def ref_hint_for(ref_id: str) -> BrowserSnapshotRef | None:
            # Ids are stable per session, so a ref shown by an earlier snapshot still
            # names its one element; the live DOM token check rejects it once gone.
            return snapshot.refs.get(ref_id) or self._runtime_state.get_ledger_ref_hint(browser_session_id, scope_key, ref_id)

        drag_params_use_snapshot_ref = (
            request.kind is BrowserActionKind.DRAG_AND_DROP
            and isinstance(request.params, dict)
            and any(request.params.get(key) for key in ("source_ref", "sourceRef", "target_ref", "targetRef"))
        )
        ref_hint = request.ref_hint
        resolved_request_ref = request.ref or (request.target.ref if request.target is not None else None)
        if resolved_request_ref is not None and ref_hint is None:
            ref_hint = ref_hint_for(resolved_request_ref)
            if ref_hint is None:
                raise LookupError(
                    f"Ref '{resolved_request_ref}' not found in latest snapshot for browser session '{browser_session_id}'. Run browser.snapshot again."
                )

        hydrated_params = dict(request.params)
        if drag_params_use_snapshot_ref:
            for raw_key, hint_key in (("source_ref", "source_hint"), ("sourceRef", "source_hint"), ("target_ref", "target_hint"), ("targetRef", "target_hint")):
                ref_value = hydrated_params.get(raw_key)
                if ref_value is None:
                    continue
                hint = ref_hint_for(str(ref_value))
                if hint is None:
                    raise LookupError(
                        f"Drag ref '{ref_value}' not found in latest snapshot for browser session '{browser_session_id}'. Run browser.snapshot again."
                    )
                hydrated_params[hint_key] = hint

        hydrated_fields = request.fields
        if request.fields:
            fields: list[BrowserFormField] = []
            for field in request.fields:
                resolved_field_ref = field.ref or (field.target.ref if field.target is not None else None)
                field_hint = field.ref_hint or (ref_hint_for(resolved_field_ref) if resolved_field_ref is not None else None)
                if field_hint is None:
                    raise LookupError(
                        f"Field ref '{resolved_field_ref}' not found in latest snapshot for browser session '{browser_session_id}'. Run browser.snapshot again."
                    )
                fields.append(replace(field, ref_hint=field_hint))
            hydrated_fields = tuple(fields)

        return replace(request, ref_hint=ref_hint, fields=hydrated_fields, params=hydrated_params)

    async def navigate(
        self,
        browser_session_id: str,
        url: str,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        operator_ai_id: str | None = None,
        policy: BrowserPolicyContract | None = None,
        timeout_ms: int | None = None,
        target_id: str | None = None,
        target_generation: int | None = None,
    ) -> BrowserActionResult:
        return await self.execute_action(
            browser_session_id,
            BrowserActionRequest(
                kind=BrowserActionKind.NAVIGATE,
                url=url,
                timeout_ms=timeout_ms,
                params={"target_id": target_id} if target_id is not None else {},
                target_generation=target_generation if target_id is not None else None,
            ),
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            operator_ai_id=operator_ai_id,
            policy=policy,
        )

    async def screenshot(
        self,
        browser_session_id: str,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        operator_ai_id: str | None = None,
        policy: BrowserPolicyContract | None = None,
        timeout_ms: int | None = None,
        params: dict[str, Any] | None = None,
    ) -> BrowserActionResult:
        screenshot_params = dict(params or {})
        return await self.execute_action(
            browser_session_id,
            BrowserActionRequest(
                kind=BrowserActionKind.SCREENSHOT,
                timeout_ms=timeout_ms,
                params=screenshot_params,
                target_generation=_explicit_target_generation(screenshot_params),
            ),
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            operator_ai_id=operator_ai_id,
            policy=policy,
        )

    async def overview(
        self,
        browser_session_id: str,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        operator_ai_id: str | None = None,
        policy: BrowserPolicyContract | None = None,
        timeout_ms: int | None = None,
        params: dict[str, Any] | None = None,
    ) -> BrowserActionResult:
        overview_params = resolve_browser_overview_params(params)
        return await self.execute_action(
            browser_session_id,
            BrowserActionRequest(
                kind=BrowserActionKind.OVERVIEW,
                timeout_ms=timeout_ms,
                params=overview_params,
            ),
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            operator_ai_id=operator_ai_id,
            policy=policy,
        )

    async def get_state(
        self,
        browser_session_id: str,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        operator_ai_id: str | None = None,
        policy: BrowserPolicyContract | None = None,
        timeout_ms: int | None = None,
        target_id: str | None = None,
        target_generation: int | None = None,
    ) -> BrowserActionResult:
        return await self.execute_action(
            browser_session_id,
            BrowserActionRequest(
                kind=BrowserActionKind.GET_STATE,
                timeout_ms=timeout_ms,
                params={"target_id": target_id} if target_id is not None else {},
                target_generation=target_generation if target_id is not None else None,
            ),
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            operator_ai_id=operator_ai_id,
            policy=policy,
        )

    async def snapshot(
        self,
        browser_session_id: str,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
        operator_ai_id: str | None = None,
        policy: BrowserPolicyContract | None = None,
        options: BrowserSnapshotOptions | None = None,
        root_ref: str | None = None,
        defer_ref_cache: bool = False,
        target_id: str | None = None,
        target_generation: int | None = None,
    ) -> BrowserSnapshotContract:
        """Capture a snapshot; ``defer_ref_cache`` leaves the current refs in force.

        A sequence composes every step before any runs, so its ref steps name the
        pre-sequence snapshot. It adopts a mid-sequence snapshot only after the
        last step through ``adopt_snapshot_refs``.
        """
        runtime_session_id = self.runtime_session_id_from_any(browser_session_id)
        session = await self._get_runtime_session(
            runtime_session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if session is None:
            raise LookupError(f"Browser session not found: {browser_session_id}")

        adapter = self._resolve_adapter(session)
        browser_session = adapter.build_browser_session_contract(session)
        resolved_policy = policy or BrowserPolicyContract()
        BrowserPolicyEvaluator.assert_visible_attachment_requirement(resolved_policy, browser_session)
        resolved_options = options or BrowserSnapshotOptions()
        if root_ref is not None:
            resolved_options = await self._subtree_snapshot_options(
                adapter, session, resolved_policy, resolved_options, root_ref=root_ref,
                target_id=target_id, target_generation=target_generation,
            )
        runtime_lease: BrowserRuntimeMutationLaneLease | None = None
        if self._is_local_browser_use_session(session):
            runtime_lease = await self._runtime_state.acquire_mutation_lane(
                browser_session.browser_session_id,
                self._snapshot_scope_key(session),
            )
        # This process owns the refs of a local full snapshot: ids come from the session
        # ledger so an element keeps its id and an id never names another element.
        # A remote session's owner process applies its own ledger.
        owns_refs = root_ref is None and not isinstance(session, RemoteViewportSession)
        scope_key = self._snapshot_scope_key(session)
        # Same key as the snapshot cache (remember_snapshot / get_snapshot_or_raise).
        ledger_session_id = self.browser_session_id_for_runtime_session(session.session_id)
        ref_mint_lock = self._runtime_state.ref_mint_lock(ledger_session_id) if owns_refs else None
        ref_mint_lock_held = False
        try:
            if ref_mint_lock is not None:
                await ref_mint_lock.acquire()
                ref_mint_lock_held = True
            if owns_refs:
                stable_ref_ids, issued_ref_ids = self._runtime_state.ref_ledger_options(ledger_session_id, scope_key)
                resolved_options = replace(resolved_options, stable_ref_ids=stable_ref_ids, issued_ref_ids=issued_ref_ids)
            async with _explicit_target_scope(adapter, session, target_id, target_generation, resolved_policy):
                snapshot = await adapter.capture_snapshot(
                    session,
                    resolved_options,
                    resolved_policy,
                    **(
                        {"operator_ai_id": coerce_optional_text(operator_ai_id)}
                        if coerce_optional_text(operator_ai_id) is not None
                        else {}
                    ),
                )
            if root_ref is not None:
                # A subtree view is read-only evidence: the full snapshot stays the ref owner.
                return replace(snapshot, root_ref=root_ref)
            if owns_refs:
                # Shown ids are issued even when a sequence defers adopting this snapshot.
                self._runtime_state.record_snapshot_refs(scope_key, snapshot)
                if not defer_ref_cache:
                    self._runtime_state.remember_snapshot(scope_key, snapshot)
            return snapshot
        finally:
            if ref_mint_lock_held:
                ref_mint_lock.release()
            if runtime_lease is not None:
                runtime_lease.close()
            self._touch_session(session)

    async def adopt_snapshot_refs(
        self,
        browser_session_id: str,
        snapshot: BrowserSnapshotContract,
        user_id: str | None = None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
    ) -> bool:
        """Make a deferred full snapshot the ref owner; identity checks still apply on use."""
        if snapshot.root_ref is not None:
            return False
        session = await self._get_runtime_session(
            self.runtime_session_id_from_any(browser_session_id),
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if session is None or isinstance(session, RemoteViewportSession):
            return False
        self._runtime_state.remember_snapshot(self._snapshot_scope_key(session), snapshot)
        return True

    async def _subtree_snapshot_options(
        self,
        adapter: BrowserRuntimeAdapter,
        session: BaseViewportSession,
        policy: BrowserPolicyContract,
        options: BrowserSnapshotOptions,
        *,
        root_ref: str,
        target_id: str | None = None,
        target_generation: int | None = None,
    ) -> BrowserSnapshotOptions:
        if isinstance(session, RemoteViewportSession):
            raise BrowserTargetResolutionError(
                "Subtree snapshot must run on the browser owner that holds the ref cache."
            )
        browser_session_id = self.browser_session_id_for_runtime_session(session.session_id)
        try:
            full_snapshot = self._runtime_state.get_snapshot_or_raise(
                browser_session_id,
                self._snapshot_scope_key(session),
                current_identity=await self._current_target_identity(
                    adapter, session, policy, target_id=target_id, target_generation=target_generation,
                ),
            )
        except LookupError as error:
            raise LookupError(f"{error} A subtree snapshot by ref needs a full snapshot first.") from None
        scope_key = self._snapshot_scope_key(session)
        root_hint = full_snapshot.refs.get(root_ref) or self._runtime_state.get_ledger_ref_hint(browser_session_id, scope_key, root_ref)
        if root_hint is None:
            raise LookupError(
                f"Ref '{root_ref}' not found in latest snapshot for browser session '{browser_session_id}'. Run browser.snapshot again."
            )
        if not root_hint.element_token:
            raise BrowserSnapshotRefStaleError(
                f"Ref '{root_ref}' has no exact element identity; run a full snapshot again before a subtree snapshot."
            )
        # Label every element the session already shows with its stable id.
        known = {ref.element_token: ref_id for ref_id, ref in full_snapshot.refs.items() if ref.element_token}
        known.update(dict(self._runtime_state.ref_ledger_options(browser_session_id, scope_key)[0]))
        known_ref_ids = tuple(known.items())
        return replace(
            options,
            root_element_token=root_hint.element_token,
            known_ref_ids=known_ref_ids,
            root_frame_path=tuple(root_hint.frame_path or ()),
        )
