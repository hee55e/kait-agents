from __future__ import annotations

"""Screenshot and full-page overview capture for Browser-Use viewport sessions."""

import asyncio
import base64
import io
import math
from collections.abc import Awaitable, Callable, Mapping

from kait_os_main.contracts.browser import resolve_browser_screenshot_capture_timeout_ms
from kait_os_main.core.viewport.slots.browser_use.runtime_support import (
    materialize_browser_page_overview_bytes,
    materialize_browser_screenshot_base64,
    materialize_browser_screenshot_bytes,
)
from kait_os_main.core.viewport.slots.browser_use.session_contracts import (
    browser_screenshot_coordinate_space,
    normalize_optional_text,
    normalize_summary_screenshot_base64,
    positive_int,
)
from kait_os_main.core.viewport.slots.browser_use.session_focus import (
    FocusEmulationOutcome,
    ScreencastFramePump,
    ensure_focus_emulation,
    frame_pump_for,
    frame_timeout_details,
    is_emulated_kait_group_tab,
    is_outside_kait_window,
    outside_kait_window_recovery,
)

_BROWSER_USE_OVERVIEW_CAPTURE_TIMEOUT_SECONDS = 12.0

# A capture that never returns is the 2026-09-23 live defect: one bounded attempt
# plus retries beats one unbounded attempt, because the compositor that withheld a
# frame from the first attempt usually delivers one to the next (measured: attempt 1
# still pending at 3 s, attempt 2 returned in 2.53 s on the same tab).
BROWSER_SCREENSHOT_CAPTURE_ATTEMPTS = 3
_CAPTURE_ATTEMPT_BACKOFF_SECONDS = 0.2
# Below this an attempt cannot even pay for the CDP round trip, so a tiny caller
# budget buys one honest attempt instead of three that were never going to finish.
_MIN_CAPTURE_ATTEMPT_SECONDS = 0.25


class BrowserPageOverviewCaptureError(RuntimeError):
    """Structured fail-closed overview capture failure."""

    error_code = "browser_overview_capture_failed"

    def __init__(
        self,
        message: str,
        *,
        provenance: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.provenance = dict(provenance or {})


class BrowserCaptureTargetHiddenError(RuntimeError):
    """A capture of a tab the browser is not drawing cannot complete: refuse at once.

    Measured 2026-09-23 against the owner's Chrome: ``Page.captureScreenshot`` of a hidden
    shared tab had still not returned after 25 seconds, and the recording loop turned that
    into a 10 s "PNG capture timed out". In the owner's browser KAIT emulates focus only on
    tabs of its KAIT group (decision D10, ``session_focus``), so this error is what a tab
    outside the group gets (decision D5), or a group tab whose focus emulation the browser
    refused. ``focus_emulation`` says which. ``browser_name`` is how the owner's browser is
    named ("Chrome", "Edge", or "browser").
    """

    error_code = "browser_screenshot_target_hidden"

    def __init__(
        self,
        message: str,
        *,
        visibility_state: str,
        input_latency_ms: int,
        browser_name: str = "browser",
        focus_emulation: Mapping[str, object] | None = None,
        outside_kait_window: bool = False,
    ) -> None:
        super().__init__(message)
        self.visibility_state = visibility_state
        self.input_latency_ms = input_latency_ms
        self.side_effect_started = False
        # Carried into the tool result as-is (the browser manager copies ``payload``).
        self.payload: dict[str, object] = {"focus_emulation": dict(focus_emulation)} if focus_emulation else {}
        if outside_kait_window:
            # A pop-up window a KAIT tab opened: never emulated (decision D10).
            self.recovery = outside_kait_window_recovery(browser_name)
            return
        self.recovery = {
            "next_action": "tab_select",
            "safe_retry": True,
            "requires_owner_attention": True,
            "hint": (
                f"The owner's {browser_name} is not drawing this tab, so it cannot be captured. Select it with "
                "tab_select first: it becomes the front tab of the KAIT window. If it already is, the KAIT window "
                "is covered or minimized, and KAIT never raises or restores a window of the owner's browser: ask "
                "the owner to show it. Keyboard, evaluate, navigate and snapshot still work on a hidden tab."
                # Edge puts background tabs to sleep by default; selecting the tab wakes it.
                + (" Edge may have put this tab to sleep; selecting it wakes it." if browser_name == "Edge" else "")
            ),
        }


class BrowserScreenshotFrameTimeoutError(RuntimeError):
    """Every bounded capture attempt expired before the browser delivered a frame.

    Measured 2026-09-23 on the live runtime and again against a disposable Chromium:
    ``Page.captureScreenshot`` of a tab the browser is not drawing - a background tab,
    or any tab of a covered or minimized window - stays pending for tens of seconds,
    and a capture issued right after that tab scrolled reaches that state reliably.
    Without a budget of its own the capture eats the whole action timeout and the only
    thing the caller learns is ``browser_screenshot_timeout``. This says what happened.
    """

    error_code = "browser_screenshot_target_hidden"

    def __init__(
        self,
        message: str,
        *,
        capture_timeout_ms: int,
        attempts: list[dict[str, object]],
        focus_emulation: Mapping[str, object] | None = None,
        frame_pump: Mapping[str, object] | None = None,
        recovery: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.capture_timeout_ms = int(capture_timeout_ms)
        self.attempts = [dict(attempt) for attempt in attempts]
        self.side_effect_started = False
        # runtime='user_chrome' (decision D10): what focus emulation and the frame pump did for
        # this tab; the adapter carries both into the result (``session_focus.frame_timeout_details``).
        self.focus_emulation = dict(focus_emulation) if focus_emulation else None
        self.frame_pump = dict(frame_pump) if frame_pump else None
        self.recovery = dict(recovery) if recovery else {
            "next_action": "tab_select",
            "safe_retry": True,
            "hint": (
                "The browser produced no frame for this tab inside the capture budget, so there "
                "are no pixels to report. Select it with tab_select (and bring its window "
                "forward) and capture again; snapshot, extract and evaluate keep working."
            ),
        }


def browser_screenshot_capture_attempt_plan(
    capture_timeout_ms: int,
    *,
    attempts: int = BROWSER_SCREENSHOT_CAPTURE_ATTEMPTS,
) -> list[float]:
    """Per-attempt deadlines in seconds that together stay inside one capture budget.

    ``0`` means the caller deliberately disabled its own action cap, so the capture
    stays unbounded and gets one attempt: there is no budget left to retry inside.
    """
    if capture_timeout_ms <= 0:
        return [0.0]
    budget = capture_timeout_ms / 1000.0
    count = max(1, int(attempts))
    per_attempt = (budget - _CAPTURE_ATTEMPT_BACKOFF_SECONDS * (count - 1)) / count
    if per_attempt < _MIN_CAPTURE_ATTEMPT_SECONDS:
        return [budget]
    return [per_attempt] * count


async def run_bounded_screenshot_capture(
    attempt: Callable[[], Awaitable[bytes | None]],
    *,
    capture_timeout_ms: int,
    attempts: int = BROWSER_SCREENSHOT_CAPTURE_ATTEMPTS,
) -> tuple[bytes | None, list[dict[str, object]]]:
    """Capture under a bounded per-attempt deadline, retrying a missed frame.

    Returns the bytes and the attempt journal, or ``None`` and the journal. Every
    attempt is recorded as it really ended - ``timeout``, ``empty`` or ``error`` -
    so a caller can neither hide a failure nor invent pixels for one.
    """
    journal: list[dict[str, object]] = []
    plan = browser_screenshot_capture_attempt_plan(capture_timeout_ms, attempts=attempts)
    for index, deadline_seconds in enumerate(plan):
        try:
            if deadline_seconds <= 0:
                image_bytes = await attempt()
            else:
                image_bytes = await asyncio.wait_for(attempt(), timeout=deadline_seconds)
        except TimeoutError:
            journal.append(
                {
                    "attempt": index + 1,
                    "status": "timeout",
                    "timeout_seconds": round(deadline_seconds, 3),
                }
            )
        except Exception as exc:
            journal.append({"attempt": index + 1, "status": "error", "error": str(exc)})
        else:
            if image_bytes:
                journal.append(
                    {"attempt": index + 1, "status": "captured", "image_bytes": len(image_bytes)}
                )
                return bytes(image_bytes), journal
            journal.append({"attempt": index + 1, "status": "empty"})
        if index + 1 < len(plan):
            await asyncio.sleep(_CAPTURE_ATTEMPT_BACKOFF_SECONDS)
    return None, journal


def _capture_attempt_error_text(attempt: dict[str, object]) -> str:
    status = attempt.get("status")
    if status == "error":
        return str(attempt.get("error") or "Browser-Use screenshot failed")
    if status == "timeout":
        return (
            "Browser-Use screenshot attempt timed out after "
            f"{attempt.get('timeout_seconds')}s without a frame"
        )
    return "Browser-Use screenshot returned empty image bytes"


def screenshot_capture_starved_of_frames(attempts: list[dict[str, object]]) -> bool:
    """Did every attempt end on the deadline rather than on an error the page raised?

    Only then is "the browser drew nothing" the honest diagnosis; a runtime that
    raised keeps reporting its own error.
    """
    return bool(attempts) and all(attempt.get("status") == "timeout" for attempt in attempts)


class BrowserUseSessionCaptureMixin:
    _CAPTURE_VISIBILITY_TIMEOUT_SECONDS = 0.75

    async def _assert_capture_target_ready(self, *, capture: str) -> FocusEmulationOutcome | None:
        """Refuse a capture a held dialog or an undrawn tab could never finish.

        Returns what happened to focus emulation for the tab (runtime='user_chrome'), else None.
        """
        controller = self.dialog_controller() if callable(getattr(self, "dialog_controller", None)) else None
        target_id = normalize_optional_text(getattr(self.browser_session, "agent_focus_target_id", None))
        if controller is not None:
            blocker = controller.blocking_dialog(target_id)
            if blocker is not None:
                from kait_os_main.services.browser.runtime_adapters.browser_use_dialogs import (
                    DialogHeldError,
                    dialog_open_payload,
                )

                payload = dialog_open_payload(
                    blocker, target_id=target_id,
                    user_chrome=bool(self._resolved_user_chrome()), controller=controller,
                )
                payload["blocked_action"] = capture
                raise DialogHeldError(payload, message=str(payload.get("hint")))
        if not self._resolved_user_chrome():
            return None
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            cdp_session = await self.browser_session.get_or_create_cdp_session(target_id, focus=False)
        except Exception:
            # An unreachable page session is not proof the tab is hidden; let the capture run.
            return None
        # Decision D10: a tab of the KAIT group gets focus emulation (once per page session)
        # and is then drawn even while the KAIT window is covered or minimized.
        emulation = await ensure_focus_emulation(self, cdp_session)
        try:
            observation = await asyncio.wait_for(
                cdp_session.cdp_client.send.Runtime.evaluate(
                    params={"expression": "document.visibilityState", "returnByValue": True, "timeout": 750},
                    session_id=cdp_session.session_id,
                ),
                timeout=self._CAPTURE_VISIBILITY_TIMEOUT_SECONDS,
            )
        except Exception:
            # An unreadable visibility is not proof the tab is hidden; let the capture run.
            return emulation
        result = observation.get("result") if isinstance(observation, Mapping) else None
        visibility = result.get("value") if isinstance(result, Mapping) else None
        if visibility != "hidden":
            return emulation
        label = getattr(self, "owner_browser_label", None)
        browser_name = label() if callable(label) else "browser"
        raise BrowserCaptureTargetHiddenError(
            f"The owner's {browser_name} is not drawing this tab, so it cannot be captured",
            visibility_state="hidden",
            input_latency_ms=int((loop.time() - started) * 1000),
            browser_name=browser_name,
            focus_emulation=emulation.report(),
            outside_kait_window=is_outside_kait_window(self, target_id),
        )

    async def _capture_frame_pump(self, emulation: FocusEmulationOutcome | None) -> ScreencastFramePump | None:
        """The frame pump for a capture of a focus-emulated KAIT-group tab (session_focus), else None."""
        if not is_emulated_kait_group_tab(emulation):
            return None
        target_id = normalize_optional_text(getattr(self.browser_session, "agent_focus_target_id", None))
        try:
            cdp_session = await self.browser_session.get_or_create_cdp_session(target_id, focus=False)
        except Exception:
            # No page session, no pump: the capture keeps its own honest attempts.
            return None
        return frame_pump_for(self, cdp_session, emulation)

    async def capture_screenshot_artifact(
        self,
        *,
        full_page: bool = False,
        resize_to_coordinate_space: bool = True,
        capture_timeout_ms: int | None = None,
    ) -> dict[str, object]:
        emulation = await self._assert_capture_target_ready(capture="screenshot")
        state = await self.refresh_runtime_state()
        capture_budget_ms = resolve_browser_screenshot_capture_timeout_ms(capture_timeout_ms)
        # A focus-emulated KAIT-group tab: the browser draws it while the pump runs, even with the
        # KAIT window minimized (session_focus). Started before the first attempt: a capture already
        # waiting on an undrawn tab is not rescued by a pump started after it.
        pump = await self._capture_frame_pump(emulation)
        if pump is not None:
            await pump.start()
        try:
            image_bytes, capture_attempts = await run_bounded_screenshot_capture(
                lambda: self.browser_session.take_screenshot(full_page=full_page),
                capture_timeout_ms=capture_budget_ms,
                # A minimized KAIT window answers a re-issued capture, not the first (session_focus).
                attempts=emulation.capture_attempts(BROWSER_SCREENSHOT_CAPTURE_ATTEMPTS)
                if emulation is not None
                else BROWSER_SCREENSHOT_CAPTURE_ATTEMPTS,
            )
        finally:
            if pump is not None:
                await pump.stop()
        if image_bytes:
            artifact = dict(
                materialize_browser_screenshot_bytes(
                    session_id=self.session_id,
                    image_bytes=image_bytes,
                    source="browser_use",
                    url=normalize_optional_text(state.get("current_url")),
                    title=normalize_optional_text(state.get("current_title")),
                    coordinate_space=browser_screenshot_coordinate_space(state),
                    resize_to_coordinate_space=resize_to_coordinate_space,
                )
            )
            if pump is not None and pump.state != "stopped":
                artifact["frame_pump"] = pump.report()  # the pump did not run as planned: say so
            return artifact
        if screenshot_capture_starved_of_frames(capture_attempts):
            # No error to report and no pixels either: the browser simply never drew
            # this tab. The summary fallback below goes through the same compositor,
            # so it would only spend the rest of the action budget on the same wait.
            raise BrowserScreenshotFrameTimeoutError(
                "The browser delivered no frame for this tab inside the screenshot capture budget",
                capture_timeout_ms=capture_budget_ms,
                attempts=capture_attempts,
                **frame_timeout_details(emulation, pump),
            )
        screenshot_errors: list[str] = [
            _capture_attempt_error_text(attempt) for attempt in capture_attempts
        ]

        try:
            summary = await self.browser_session.get_browser_state_summary(include_screenshot=True)
            summary_screenshot = getattr(summary, "screenshot", None)
            if isinstance(summary_screenshot, (bytes, bytearray)) and summary_screenshot:
                return dict(
                    materialize_browser_screenshot_bytes(
                        session_id=self.session_id,
                        image_bytes=bytes(summary_screenshot),
                        source="browser_use",
                        url=normalize_optional_text(state.get("current_url")),
                        title=normalize_optional_text(state.get("current_title")),
                        coordinate_space=browser_screenshot_coordinate_space(state),
                        resize_to_coordinate_space=resize_to_coordinate_space,
                    )
                )
            summary_screenshot_b64 = normalize_summary_screenshot_base64(summary_screenshot)
            if summary_screenshot_b64:
                return dict(
                    materialize_browser_screenshot_base64(
                        session_id=self.session_id,
                        screenshot_b64=summary_screenshot_b64,
                        source="browser_use",
                        url=normalize_optional_text(state.get("current_url")),
                        title=normalize_optional_text(state.get("current_title")),
                        coordinate_space=browser_screenshot_coordinate_space(state),
                        resize_to_coordinate_space=resize_to_coordinate_space,
                    )
                )
        except Exception as exc:
            screenshot_errors.append(str(exc))

        error_text = "; ".join(
            error for error in screenshot_errors if normalize_optional_text(error)
        )
        if "display" in error_text.lower() or "vnc" in error_text.lower():
            raise RuntimeError(
                "Browser screenshot is unavailable in the current runtime environment "
                "(display/session not available)"
            )
        raise RuntimeError(
            error_text or "Browser screenshot is unavailable in the current runtime environment"
        )

    @staticmethod
    def _decode_page_overview_cdp_image(payload: object, *, method: str) -> bytes:
        if not isinstance(payload, Mapping):
            raise RuntimeError(f"Browser-Use {method} returned an invalid payload")
        encoded = normalize_optional_text(payload.get("data"))
        if encoded is None:
            raise RuntimeError(f"Browser-Use {method} returned empty image data")
        try:
            image_bytes = base64.b64decode(encoded)
        except Exception as exc:
            raise RuntimeError(f"Browser-Use {method} returned invalid base64") from exc
        if not image_bytes:
            raise RuntimeError(f"Browser-Use {method} returned empty image bytes")
        return image_bytes

    async def _capture_page_overview_viewport_stitch(
        self,
        cdp_session: object,
        *,
        page_width: int | None,
        page_height: int | None,
        viewport_height: int | None,
        max_height: int,
        max_steps: int,
    ) -> tuple[bytes, dict[str, object]]:
        """Compose bounded viewport captures while virtualized DOM content is mounted."""
        from PIL import Image

        cdp_client = getattr(cdp_session, "cdp_client")
        send = getattr(cdp_client, "send")
        runtime_sender = getattr(getattr(send, "Runtime"), "evaluate")
        page_sender = getattr(getattr(send, "Page"), "captureScreenshot")
        session_id = getattr(cdp_session, "session_id")

        async def _evaluate(expression: str) -> dict[str, object]:
            payload = await asyncio.wait_for(runtime_sender(
                params={
                    "expression": expression,
                    "returnByValue": True,
                    "awaitPromise": True,
                    "userGesture": False,
                },
                session_id=session_id,
            ), timeout=.75)
            result = payload.get("result") if isinstance(payload, Mapping) else None
            value = result.get("value") if isinstance(result, Mapping) else None
            return {str(key): item for key, item in value.items()} if isinstance(value, Mapping) else {}

        initial = await _evaluate(
            "(() => { const root = document.scrollingElement || document.documentElement || document.body; return { x: Math.round(window.scrollX || root?.scrollLeft || 0), y: Math.round(window.scrollY || root?.scrollTop || 0), viewportWidth: Math.round(window.innerWidth || document.documentElement?.clientWidth || 0), viewportHeight: Math.round(window.innerHeight || document.documentElement?.clientHeight || 0), pageWidth: Math.round(Math.max(root?.scrollWidth || 0, document.documentElement?.scrollWidth || 0, document.body?.scrollWidth || 0)), pageHeight: Math.round(Math.max(root?.scrollHeight || 0, document.documentElement?.scrollHeight || 0, document.body?.scrollHeight || 0)) }; })()"
        )
        original_x = int(initial.get("x") or 0)
        original_y = int(initial.get("y") or 0)
        resolved_page_width = max(
            positive_int(page_width) or positive_int(initial.get("pageWidth")) or 1,
            1,
        )
        resolved_page_height = max(
            positive_int(page_height) or positive_int(initial.get("pageHeight")) or 1,
            1,
        )
        resolved_viewport_height = max(
            positive_int(viewport_height)
            or positive_int(initial.get("viewportHeight"))
            or 720,
            1,
        )
        bounded_height = min(resolved_page_height, max(int(max_height), 1))
        bands = await _evaluate("(() => { let top=0,bottom=0; const h=innerHeight; for (const n of document.querySelectorAll('body *')) { const s=getComputedStyle(n),r=n.getBoundingClientRect(); if (!['fixed','sticky'].includes(s.position)||r.width<=0||r.height<=0) continue; if(r.top<=2 && r.bottom>0 && r.bottom<h/3) top=Math.max(top,r.bottom); if(r.bottom>=h-2 && r.top>h*2/3 && r.top<h) bottom=Math.max(bottom,h-r.top); } return {top:Math.ceil(top),bottom:Math.ceil(bottom)}; })()")
        top_band = max(0, int(bands.get("top") or 0))
        bottom_band = max(0, int(bands.get("bottom") or 0))
        step_height = max(1, resolved_viewport_height - top_band - bottom_band)
        positions = list(range(0, bounded_height, step_height))[: max(int(max_steps), 1)]
        captures: list[tuple[int, bytes]] = []
        restored = False
        restore_error: str | None = None
        deadline = asyncio.get_running_loop().time() + 10.0
        emulation = await ensure_focus_emulation(self, cdp_session)
        stop_reason = None
        try:
            for requested_y in positions:
                if asyncio.get_running_loop().time() >= deadline:
                    stop_reason = "capture_budget_exhausted"
                    break
                scroll_state = await _evaluate(
                    f"(() => {{ const root = document.scrollingElement || document.documentElement || document.body; window.scrollTo({{ left: 0, top: {int(requested_y)}, behavior: 'instant' }}); return {{ y: Math.round(window.scrollY || root?.scrollTop || 0) }}; }})()"
                )
                await asyncio.sleep(0.05)
                measured_y = scroll_state.get("y")
                if isinstance(measured_y, bool) or not isinstance(measured_y, (int, float)) or not math.isfinite(measured_y) or measured_y < 0:
                    stop_reason = "scroll_position_unverified"
                    break
                actual_y = int(measured_y)
                # A pump has two unacknowledged frames. Renew it for each
                # scroll position rather than assuming it runs for a whole feed.
                pump = ScreencastFramePump(self, cdp_session) if emulation.enabled and emulation.scope in {"kait_owned_browser", "kait_group_tab"} else None
                if pump is not None:
                    await pump.start()
                    # Starting frame production is not a paint acknowledgement.
                    # Let the newly scrolled viewport reach the compositor before
                    # asking for pixels; stale-frame detection below remains required.
                    await asyncio.sleep(0.1)
                try:
                    payload = await asyncio.wait_for(page_sender(
                        params={
                            "format": "png",
                            "captureBeyondViewport": False,
                            "fromSurface": True,
                            "optimizeForSpeed": True,
                        },
                        session_id=session_id,
                    ), timeout=max(.05, min(1.0, deadline - asyncio.get_running_loop().time())))
                except TimeoutError:
                    stop_reason = "viewport_frame_timeout"
                    break
                finally:
                    if pump is not None:
                        await pump.stop()
                frame_bytes = self._decode_page_overview_cdp_image(payload, method="CDP viewport overview capture")
                # A successful CDP reply can still contain a stale compositor
                # frame. Never paste identical pixels at a new document offset.
                # Identical-looking sections are ambiguous, not proof of coverage.
                import hashlib
                with Image.open(io.BytesIO(frame_bytes)) as frame_image:
                    frame_digest = hashlib.sha256(frame_image.convert("RGB").tobytes()).digest()
                if captures and actual_y > captures[-1][0]:
                    with Image.open(io.BytesIO(captures[-1][1])) as previous_image:
                        previous_digest = hashlib.sha256(previous_image.convert("RGB").tobytes()).digest()
                    if frame_digest == previous_digest:
                        stop_reason = "repeated_viewport_pixels_unverified"
                        break
                captures.append((actual_y, frame_bytes))
        finally:
            try:
                restored_state = await _evaluate(
                    f"(() => {{ window.scrollTo({{ left: {original_x}, top: {original_y}, behavior: 'instant' }}); return {{ x: Math.round(window.scrollX || 0), y: Math.round(window.scrollY || 0) }}; }})()"
                )
                restored = restored_state.get("x") == original_x and restored_state.get("y") == original_y
                if not restored:
                    restore_error = "scroll_restore_not_observed"
            except Exception as exc:
                restore_error = str(exc)

        if not captures:
            raise RuntimeError("Browser-Use viewport overview stitch captured no image tiles")
        _first_y, first_bytes = captures[0]
        with Image.open(io.BytesIO(first_bytes)) as first_image:
            first_rgb = first_image.convert("RGB")
            pixel_width = first_rgb.width
            css_to_pixel = float(pixel_width) / float(positive_int(initial.get("viewportWidth")) or resolved_page_width)
            target_pixel_height = max(1, int(math.ceil(bounded_height * css_to_pixel)))
            canvas = Image.new(
                "RGB",
                (pixel_width, target_pixel_height),
                color=(255, 255, 255),
            )
        pasted_until = 0
        for actual_y, raw in captures:
            with Image.open(io.BytesIO(raw)) as image:
                rgb = image.convert("RGB")
                if rgb.width != pixel_width:
                    target_height = max(
                        1,
                        int(round(rgb.height * (pixel_width / float(max(rgb.width, 1))))),
                    )
                    rgb = rgb.resize((pixel_width, target_height), Image.Resampling.LANCZOS)
                pixel_y = max(0, int(round(actual_y * css_to_pixel)))
                remaining = target_pixel_height - pixel_y
                if remaining <= 0:
                    continue
                # Overlap supplies content behind fixed/sticky viewport bands.
                # Crop repeated chrome from later tiles without page CSS edits.
                crop_top = max(0, int(round(top_band * css_to_pixel))) if actual_y else 0
                crop_bottom = int(round(bottom_band * css_to_pixel)) if actual_y + resolved_viewport_height < bounded_height else 0
                crop_top = max(crop_top, pasted_until - pixel_y)
                crop_end = min(rgb.height - crop_bottom, remaining)
                if crop_end <= crop_top:
                    continue
                if pixel_y + crop_top > pasted_until:
                    # A scroll handler may skip ahead. The white canvas between
                    # measured frames is not captured content; retain only the
                    # contiguous prefix instead of claiming its farthest extent.
                    stop_reason = "document_capture_gap"
                    break
                rgb = rgb.crop((0, crop_top, rgb.width, crop_end))
                canvas.paste(rgb, (0, pixel_y + crop_top))
                pasted_until = max(pasted_until, pixel_y + crop_end)
        if pasted_until <= 0:
            raise RuntimeError("Browser-Use viewport overview stitch produced no composed pixels")
        if pasted_until < target_pixel_height:
            canvas = canvas.crop((0, 0, pixel_width, pasted_until))
        output = io.BytesIO()
        canvas.save(output, format="PNG", optimize=True)
        covered_document_height = min(
            bounded_height,
            max(1, int(round(pasted_until / max(css_to_pixel, 1e-9)))),
        )
        provenance: dict[str, object] = {
            "method": "cdp_viewport_scroll_stitch",
            "capture_beyond_viewport": False,
            "from_surface": True,
            "optimize_for_speed": True,
            "viewport_capture_count": len(captures),
            **({"fixed_sticky_bands": {"top": top_band, "bottom": bottom_band, "method": "overlap_crop"}} if top_band or bottom_band else {}),
            "max_steps": int(max_steps),
            "document_height": int(covered_document_height),
            "requested_document_height": int(resolved_page_height),
            "complete": covered_document_height >= resolved_page_height and stop_reason is None,
            "scroll_restored": restored,
            **({"stop_reason": stop_reason} if stop_reason else {}),
        }
        if restore_error:
            provenance["scroll_restore_error"] = restore_error
        return output.getvalue(), provenance

    async def _capture_page_overview_image_bytes(
        self,
        *,
        page_width: int | None = None,
        page_height: int | None = None,
        viewport_height: int | None = None,
        max_height: int = 30000,
        max_steps: int = 80,
        prefer_viewport_stitch: bool = False,
    ) -> tuple[bytes, dict[str, object]]:
        """Capture overview pixels with bounded strategies and no hanging fallback."""
        browser_session = self.browser_session
        get_cdp_session = getattr(browser_session, "get_or_create_cdp_session", None)
        attempted_strategies: list[dict[str, object]] = []
        if callable(get_cdp_session):
            target_id = normalize_optional_text(
                getattr(browser_session, "agent_focus_target_id", None)
            )
            cdp_session = await get_cdp_session(target_id, focus=False)
            # Direct overview calls must apply the same ownership-scoped rendering
            # policy as pointer input; a prior pointer action is not a prerequisite.
            emulation = await ensure_focus_emulation(self, cdp_session)

            async def _capture_atomic() -> tuple[bytes, dict[str, object]]:
                # Bound the source allocation, not just the derived contact sheet.
                # Desktop's full-document capture uses the same explicit clip.
                width = positive_int(page_width)
                height = positive_int(page_height)
                capture_height = min(height, max(int(max_height), 1)) if height else None
                clip = (
                    {"clip": {"x": 0, "y": 0, "width": width, "height": capture_height, "scale": 1}}
                    if width and capture_height else {}
                )
                cdp_client = getattr(cdp_session, "cdp_client")
                sender = getattr(getattr(getattr(cdp_client, "send"), "Page"), "captureScreenshot")
                # Fixed/sticky geometry is viewport-relative even in a document
                # clip. Normalize to the origin without altering page styles.
                evaluate = getattr(getattr(getattr(cdp_client, "send"), "Runtime", None), "evaluate", None)
                original: dict[str, object] = {}

                async def _scroll(expression: str) -> dict[str, object]:
                    reply = await asyncio.wait_for(evaluate(
                        params={"expression": expression, "returnByValue": True, "userGesture": False},
                        session_id=getattr(cdp_session, "session_id"),
                    ), timeout=.75)
                    return dict(reply.get("result", {}).get("value") or {})

                if callable(evaluate):
                    original = await _scroll("(() => { const p = {x: window.scrollX, y: window.scrollY}; window.scrollTo({left: 0, top: 0, behavior: 'instant'}); return p; })()")
                try:
                    async def _attempt() -> bytes:
                        payload = await sender(
                            params={
                                "format": "png",
                                "captureBeyondViewport": True,
                                "fromSurface": True,
                                "optimizeForSpeed": True,
                                **clip,
                            },
                            session_id=getattr(cdp_session, "session_id"),
                        )
                        return self._decode_page_overview_cdp_image(payload, method="CDP full-page overview capture")
                    image_bytes, attempts = await run_bounded_screenshot_capture(
                        _attempt, capture_timeout_ms=10500,
                    )
                    if not image_bytes:
                        raise BrowserPageOverviewCaptureError("Full-document capture produced no pixels", provenance={"attempts": attempts})
                finally:
                    if original:
                        await _scroll(f"(() => {{ window.scrollTo({{left: {int(original.get('x') or 0)}, top: {int(original.get('y') or 0)}, behavior: 'instant'}}); return {{x: window.scrollX, y: window.scrollY}}; }})()")
                return image_bytes, {
                    **({"attempts": attempts} if len(attempts) > 1 else {}),
                    "method": "cdp_page_capture_screenshot",
                    "capture_beyond_viewport": True,
                    "from_surface": True,
                    "optimize_for_speed": True,
                    "document_height": capture_height,
                    "complete": bool(height and capture_height == height),
                }

            # A stalled large surface capture can outlive Python cancellation
            # and starve the following strategy. The viewport producer yielded
            # pixels on the same minimized Wikipedia page when run first.
            prefer_viewport_stitch = prefer_viewport_stitch or bool(
                emulation.enabled and emulation.scope == "kait_owned_browser"
                and (positive_int(page_height) or 0) > 8192
            )
            strategies = (["viewport_stitch", "atomic"] if prefer_viewport_stitch else ["atomic", "viewport_stitch"])
            for strategy in strategies:
                try:
                    # Focus emulation is not a compositor frame guarantee. Run
                    # the existing bounded pump before each capture, including
                    # repeated captures of an unchanged minimized owned page.
                    pump = ScreencastFramePump(self, cdp_session) if strategy == "atomic" and emulation.enabled and emulation.scope in {"kait_owned_browser", "kait_group_tab"} else None
                    if pump is not None:
                        await pump.start()
                    try:
                        if strategy == "atomic":
                            result = await asyncio.wait_for(
                                _capture_atomic(),
                                timeout=_BROWSER_USE_OVERVIEW_CAPTURE_TIMEOUT_SECONDS,
                            )
                        else:
                            result = await asyncio.wait_for(
                                self._capture_page_overview_viewport_stitch(
                                    cdp_session,
                                    page_width=page_width,
                                    page_height=page_height,
                                    viewport_height=viewport_height,
                                    max_height=max_height,
                                    max_steps=max_steps,
                                ),
                                timeout=_BROWSER_USE_OVERVIEW_CAPTURE_TIMEOUT_SECONDS,
                            )
                    finally:
                        if pump is not None:
                            await pump.stop()
                    image_bytes, provenance = result
                    if pump is not None:
                        provenance["frame_pump"] = pump.report()
                    if emulation.scope is not None:
                        provenance["focus_emulation"] = emulation.report()
                    provenance["attempted_strategies"] = [
                        *attempted_strategies,
                        {"strategy": strategy, "status": "succeeded"},
                    ]
                    return image_bytes, provenance
                except TimeoutError:
                    attempted_strategies.append(
                        {"strategy": strategy, "status": "timed_out"}
                    )
                except Exception as exc:
                    attempted_strategies.append(
                        {"strategy": strategy, "status": "failed", "error": str(exc)}
                    )
            raise BrowserPageOverviewCaptureError(
                "Browser-Use overview capture failed after bounded CDP strategies",
                provenance={
                    "attempted_strategies": attempted_strategies,
                    "fallback_surface_capture_attempted": False,
                    "timeout_seconds": _BROWSER_USE_OVERVIEW_CAPTURE_TIMEOUT_SECONDS,
                },
            )

        try:
            image_bytes = await asyncio.wait_for(
                browser_session.take_screenshot(full_page=True),
                timeout=_BROWSER_USE_OVERVIEW_CAPTURE_TIMEOUT_SECONDS,
            )
        except TimeoutError as exc:
            raise BrowserPageOverviewCaptureError(
                "Browser-Use full-page overview fallback capture timed out",
                provenance={
                    "attempted_strategies": [
                        {"strategy": "browser_use_take_screenshot", "status": "timed_out"}
                    ],
                    "fallback_surface_capture_attempted": True,
                },
            ) from exc
        if not image_bytes:
            raise BrowserPageOverviewCaptureError(
                "Browser-Use full-page overview capture returned empty image bytes",
                provenance={
                    "attempted_strategies": [
                        {"strategy": "browser_use_take_screenshot", "status": "failed"}
                    ],
                    "fallback_surface_capture_attempted": True,
                },
            )
        return bytes(image_bytes), {
            "method": "browser_use_take_screenshot",
            "full_page": True,
            "document_height": positive_int(page_height),
            "complete": True,
            "attempted_strategies": [
                {"strategy": "browser_use_take_screenshot", "status": "succeeded"}
            ],
        }

    async def capture_page_overview_artifact(
        self,
        *,
        page_width: int | None = None,
        page_height: int | None = None,
        coordinate_space: Mapping[str, object] | None = None,
        columns: int | str | None = None,
        tile_height: int = 1200,
        max_tiles: int = 24,
        max_height: int = 30000,
        max_capture_steps: int = 80,
        prefer_viewport_stitch: bool = False,
        extra: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        """Capture Browser-Use owned page pixels and compose its overview artifact."""
        await self._assert_capture_target_ready(capture="overview")
        state = await self.refresh_runtime_state()
        image_bytes, capture_provenance = await self._capture_page_overview_image_bytes(
            page_width=page_width,
            page_height=page_height,
            viewport_height=positive_int((coordinate_space or {}).get("viewport_height")),
            max_height=max_height,
            max_steps=max_capture_steps,
            prefer_viewport_stitch=prefer_viewport_stitch,
        )
        resolved_coordinate_space = dict(
            coordinate_space or browser_screenshot_coordinate_space(state) or {}
        )
        overview_extra = dict(extra or {})
        overview_extra["capture"] = capture_provenance
        return dict(
            materialize_browser_page_overview_bytes(
                session_id=self.session_id,
                image_bytes=image_bytes,
                source="browser_use",
                url=normalize_optional_text(state.get("current_url")),
                title=normalize_optional_text(state.get("current_title")),
                page_width=page_width or positive_int(state.get("page_width")),
                page_height=page_height or positive_int(state.get("page_height")),
                coordinate_space=resolved_coordinate_space or None,
                columns=columns,
                tile_height=tile_height,
                max_tiles=max_tiles,
                max_height=max_height,
                extra=overview_extra,
            )
        )


__all__ = [
    "BROWSER_SCREENSHOT_CAPTURE_ATTEMPTS",
    "BrowserCaptureTargetHiddenError",
    "BrowserPageOverviewCaptureError",
    "BrowserScreenshotFrameTimeoutError",
    "BrowserUseSessionCaptureMixin",
    "browser_screenshot_capture_attempt_plan",
    "run_bounded_screenshot_capture",
    "screenshot_capture_starved_of_frames",
]
