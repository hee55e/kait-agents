from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
from contextvars import ContextVar
from functools import lru_cache
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlparse

from kait_os_main.services.browser.browser_use_patch_contracts import (
    DialogHoldPopupsWatchdogLike,
    DialogHoldSessionManagerLike,
    TabCreatedEventLike,
)
from kait_os_main.services.browser.browser_use_window_policy import (
    BROWSER_USE_NONACTIVATING_WINDOW_PATCH_VERSION,
    apply_browser_use_subprocess_window_policy,
    capture_browser_use_foreground_window,
    is_browser_use_local_owned_chromium_launch,
    patch_browser_use_local_watchdog_window_policy,
    start_browser_use_post_launch_window_guard,
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def browser_use_source_root() -> Path:
    spec = importlib.util.find_spec("browser_use")
    if spec is None:
        raise RuntimeError(
            "browser_use package is not installed. Install the pinned browser runtime dependencies first "
            "(for example: python -m pip install -r kait_os_main/requirements-browser-use-pinned.txt)."
        )
    search_locations = list(spec.submodule_search_locations or [])
    if search_locations:
        return Path(search_locations[0]).resolve().parent
    origin = spec.origin
    if not origin:
        raise RuntimeError("browser_use package spec did not expose an import origin")
    return Path(origin).resolve().parent


def _browser_use_runtime_dir() -> Path:
    return _repo_root() / ".kait-runtime" / "browser_use"


_BROWSER_DEPENDENCY_LOGGER_NAMES = (
    # cdp_use.client installs a WebSocketLogFilter on websockets.client and rewrites
    # those DEBUG records to logger.name="cdp_use.client" after websockets.client
    # already passed its own level check. Clamp both names together.
    "websockets",
    "websockets.client",
    "cdp_use",
    "cdp_use.client",
    "cdp_use.cdp",
    "cdp_use.connection",
    "browser_use",
    "browser_use.browser",
    "browser_use.browser.watchdogs",
    "browser_use.browser.watchdogs.local_browser_watchdog",
    "bubus",
)

_BROWSER_USE_ASYNC_PROCESSES: dict[int, Any] = {}
_BROWSER_USE_LAUNCH_SCOPE: ContextVar[object | None] = ContextVar("browser_use_launch_scope", default=None)
_BROWSER_USE_LAUNCH_PIDS: dict[object, set[int]] = {}

_BROWSER_USE_SAFE_CHROMIUM_FLAGS_PATCH_VERSION = 1
_BROWSER_USE_AUTOMATION_CONTROLLED_FEATURE = "AutomationControlled"
_BROWSER_USE_AUTOMATION_CONTROLLED_SWITCH_PREFIXES = (
    "--disable-blink-features=",
    "--disable-features=",
)


def configure_browser_dependency_logging(level: int = logging.WARNING) -> None:
    """Clamp noisy browser/CDP dependency loggers regardless of root DEBUG mode."""
    for logger_name in _BROWSER_DEPENDENCY_LOGGER_NAMES:
        dependency_logger = logging.getLogger(logger_name)
        dependency_logger.setLevel(level)


def _remove_chromium_feature_from_switch(argument: Any, *, feature: str) -> str | None:
    text = str(argument)
    for prefix in _BROWSER_USE_AUTOMATION_CONTROLLED_SWITCH_PREFIXES:
        if not text.startswith(prefix):
            continue
        remaining = [
            value.strip()
            for value in text[len(prefix) :].split(",")
            if value.strip() and value.strip() != feature
        ]
        return f"{prefix}{','.join(remaining)}" if remaining else None
    return text


def patch_browser_use_safe_chromium_flags() -> None:
    """Remove Browser-Use's unsupported automation flag without broad default loss.

    The pinned Browser-Use profile adds ``AutomationControlled`` both as a
    ``--disable-blink-features`` switch and inside its combined
    ``--disable-features`` value. Chromium-family headed browsers surface an
    unsupported-command-line warning for the former. Rewrite only that feature
    token while retaining every other Browser-Use default and KAIT's CDP
    init-script adaptations.
    """

    try:
        profile_module = import_module("browser_use.browser.profile")
        disabled_components = getattr(profile_module, "CHROME_DISABLED_COMPONENTS", None)
        if isinstance(disabled_components, list):
            disabled_components[:] = [
                component
                for component in disabled_components
                if str(component).strip() != _BROWSER_USE_AUTOMATION_CONTROLLED_FEATURE
            ]

        default_args = getattr(profile_module, "CHROME_DEFAULT_ARGS", None)
        if isinstance(default_args, list):
            rewritten_args: list[str] = []
            for argument in default_args:
                rewritten = _remove_chromium_feature_from_switch(
                    argument,
                    feature=_BROWSER_USE_AUTOMATION_CONTROLLED_FEATURE,
                )
                if rewritten is not None:
                    rewritten_args.append(rewritten)
            default_args[:] = rewritten_args

        setattr(
            profile_module,
            "_kait_safe_chromium_flags_patch_version",
            _BROWSER_USE_SAFE_CHROMIUM_FLAGS_PATCH_VERSION,
        )
    except Exception as exc:
        logging.getLogger(__name__).warning("Failed to patch Browser-Use Chromium flags: %s", exc)


def _configure_browser_use_environment() -> None:
    runtime_dir = _browser_use_runtime_dir()
    runtime_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("BROWSER_USE_SETUP_LOGGING", "false")
    os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")
    os.environ.setdefault("BROWSER_USE_CONFIG_DIR", str(runtime_dir))
    configure_browser_dependency_logging()


def _local_file_url_allowed_by_kait_policy(url: str) -> bool | None:
    try:
        parsed = urlparse(str(url or "").strip())
    except Exception:
        return None
    if parsed.scheme.lower() != "file":
        return None
    hostname = (parsed.hostname or "").strip().lower()
    return hostname in {"", "localhost"}


def patch_browser_use_security_watchdog_file_urls() -> None:
    """Keep Browser-Use domain security from preempting KAIT's file:// policy owner.

    Browser-Use's SecurityWatchdog treats hostless URLs as invalid before it
    reaches its default "no allowed_domains means allow" branch, so local
    file:/// navigation is blocked even after KAIT's own navigation guard allows
    it.  KAIT keeps file URL safety in navigation_guard/browser connector config:
    local file URLs are allowed by default, remote file authorities remain
    blocked, and explicit native connector config can deny file navigation before
    Browser-Use receives it.
    """

    try:
        module = import_module("browser_use.browser.watchdogs.security_watchdog")
        watchdog_type = getattr(module, "SecurityWatchdog", None)
        original = getattr(watchdog_type, "_is_url_allowed", None)
        if watchdog_type is None or not callable(original):
            return
        if getattr(watchdog_type, "_kait_file_url_policy_patch", False):
            return

        def _is_url_allowed_with_file_policy(self, url: str) -> bool:  # noqa: ANN001
            file_decision = _local_file_url_allowed_by_kait_policy(url)
            if file_decision is not None:
                return file_decision
            return original(self, url)

        watchdog_type._kait_original_is_url_allowed = original
        watchdog_type._is_url_allowed = _is_url_allowed_with_file_policy
        watchdog_type._kait_file_url_policy_patch = True
    except Exception as exc:
        logging.getLogger(__name__).debug("Failed to patch Browser-Use file URL security watchdog: %s", exc)


_BROWSER_USE_AX_TREE_FRAME_DETACH_PATCH_VERSION = 1


def patch_browser_use_dom_ax_tree_frame_detach() -> None:
    """Preserve the main AX tree when a child iframe detaches during capture.

    Browser-Use 0.12.5 gathers every frame AX request without
    ``return_exceptions=True``. Dynamic/ad iframes can disappear after
    ``Page.getFrameTree`` and before ``Accessibility.getFullAXTree``; one such
    child error then discards the valid root AX tree and fails the whole DOM
    build. Keep root-frame failure authoritative, but skip only detached or
    otherwise unreachable child-frame results, matching the upstream repair.
    """

    try:
        module = import_module("browser_use.dom.service")
        dom_service_type = getattr(module, "DomService", None)
        if dom_service_type is None:
            return

        if (
            getattr(dom_service_type, "_kait_ax_tree_frame_detach_native_version", 0)
            >= _BROWSER_USE_AX_TREE_FRAME_DETACH_PATCH_VERSION
        ):
            return
        if (
            getattr(dom_service_type, "_kait_ax_tree_frame_detach_patch_version", 0)
            == _BROWSER_USE_AX_TREE_FRAME_DETACH_PATCH_VERSION
        ):
            return

        original = getattr(
            dom_service_type,
            "_kait_original_get_ax_tree_for_all_frames",
            dom_service_type._get_ax_tree_for_all_frames,
        )

        async def _get_ax_tree_for_all_frames_with_detach_tolerance(
            self: Any,
            target_id: Any,
        ) -> dict[str, list[Any]]:
            cdp_session = await self.browser_session.get_or_create_cdp_session(
                target_id=target_id,
                focus=False,
            )
            frame_tree = await cdp_session.cdp_client.send.Page.getFrameTree(session_id=cdp_session.session_id)

            def collect_all_frame_ids(frame_tree_node: dict[str, Any]) -> list[str]:
                frame_ids = [str(frame_tree_node["frame"]["id"])]
                for child_frame in frame_tree_node.get("childFrames") or ():
                    frame_ids.extend(collect_all_frame_ids(child_frame))
                return frame_ids

            all_frame_ids = collect_all_frame_ids(frame_tree["frameTree"])
            ax_trees = await asyncio.gather(
                *(
                    cdp_session.cdp_client.send.Accessibility.getFullAXTree(
                        params={"frameId": frame_id},
                        session_id=cdp_session.session_id,
                    )
                    for frame_id in all_frame_ids
                ),
                return_exceptions=True,
            )

            root_result = ax_trees[0]
            if isinstance(root_result, BaseException):
                raise root_result

            merged_nodes = list(root_result["nodes"])
            for frame_id, ax_tree in zip(all_frame_ids[1:], ax_trees[1:], strict=True):
                if isinstance(ax_tree, BaseException):
                    self.logger.debug(
                        "Skipping AX tree for detached/unreachable child frame %s: %s",
                        frame_id,
                        ax_tree,
                    )
                    continue
                merged_nodes.extend(ax_tree["nodes"])
            return {"nodes": merged_nodes}

        dom_service_type._kait_original_get_ax_tree_for_all_frames = original
        dom_service_type._get_ax_tree_for_all_frames = _get_ax_tree_for_all_frames_with_detach_tolerance
        dom_service_type._kait_ax_tree_frame_detach_patch_version = _BROWSER_USE_AX_TREE_FRAME_DETACH_PATCH_VERSION
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Failed to patch Browser-Use AX tree iframe-detach handling: %s",
            exc,
        )


_BROWSER_USE_OWNED_LAST_PAGE_CLOSE_PATCH_VERSION = 3
_BROWSER_USE_OWNED_LAST_PAGE_CLOSE_ATTRIBUTE = "_kait_close_when_last_page_closes"


def _browser_use_should_close_when_last_page_closes(browser_session: Any) -> bool:
    return bool(getattr(browser_session, _BROWSER_USE_OWNED_LAST_PAGE_CLOSE_ATTRIBUTE, False))


def patch_browser_use_owned_last_page_close() -> None:
    """Let a user close the last window of a KAIT-owned headed Browser-Use runtime.

    Browser-Use normally has two independent last-page recovery owners:
    ``AboutBlankWatchdog`` creates an about:blank page, and ``SessionManager``
    creates an emergency focus target.  That behavior turns a human window-close
    into a newly reopened about:blank window.  Suppress only those automatic
    recovery paths for sessions explicitly marked by KAIT; external CDP, cloud,
    headless, and ordinary upstream Browser-Use sessions retain their defaults.
    """

    try:
        aboutblank_module = import_module("browser_use.browser.watchdogs.aboutblank_watchdog")
        watchdog_type = getattr(aboutblank_module, "AboutBlankWatchdog", None)
        if watchdog_type is not None:
            current_version = getattr(watchdog_type, "_kait_owned_last_page_close_patch_version", 0)
            if current_version != _BROWSER_USE_OWNED_LAST_PAGE_CLOSE_PATCH_VERSION:
                original = getattr(
                    watchdog_type,
                    "_kait_original_on_TabClosedEvent_for_owned_last_page",
                    watchdog_type.on_TabClosedEvent,
                )

                async def on_without_owned_reopen_TabClosedEvent(self: Any, event: Any) -> None:  # noqa: N802
                    if _browser_use_should_close_when_last_page_closes(self.browser_session):
                        if not self.browser_session.is_cdp_connected:
                            await original(self, event)
                            return
                        page_targets = await self.browser_session._cdp_get_all_pages()
                        if not page_targets:
                            return
                    await original(self, event)

                watchdog_type._kait_original_on_TabClosedEvent_for_owned_last_page = original
                watchdog_type.on_TabClosedEvent = on_without_owned_reopen_TabClosedEvent
                watchdog_type._kait_owned_last_page_close_patch_version = (
                    _BROWSER_USE_OWNED_LAST_PAGE_CLOSE_PATCH_VERSION
                )

        session_manager_module = import_module("browser_use.browser.session_manager")
        manager_type = getattr(session_manager_module, "SessionManager", None)
        if manager_type is not None:
            current_version = getattr(manager_type, "_kait_owned_last_page_close_patch_version", 0)
            if current_version != _BROWSER_USE_OWNED_LAST_PAGE_CLOSE_PATCH_VERSION:
                original_recover = getattr(
                    manager_type,
                    "_kait_original_recover_agent_focus_for_owned_last_page",
                    manager_type._recover_agent_focus,
                )

                async def _recover_agent_focus_without_owned_reopen(self: Any, crashed_target_id: Any) -> None:
                    if (
                        _browser_use_should_close_when_last_page_closes(self.browser_session)
                        and not self.get_all_page_targets()
                    ):
                        self.logger.debug(
                            "[SessionManager] KAIT-owned headed browser has no pages; preserving user close intent"
                        )
                        return
                    await original_recover(self, crashed_target_id)

                manager_type._kait_original_recover_agent_focus_for_owned_last_page = original_recover
                manager_type._recover_agent_focus = _recover_agent_focus_without_owned_reopen
                manager_type._kait_owned_last_page_close_patch_version = (
                    _BROWSER_USE_OWNED_LAST_PAGE_CLOSE_PATCH_VERSION
                )
    except Exception as exc:
        logging.getLogger(__name__).warning("Failed to patch Browser-Use owned last-page close: %s", exc)


BROWSER_USE_POPUPS_HOLD_PATCH_VERSION = 1


def _browser_use_holds_js_dialogs(browser_session: object) -> bool:
    from kait_os_main.services.browser.runtime_adapters.browser_use_dialogs import (
        BROWSER_USE_HOLDS_JS_DIALOGS_ATTRIBUTE,
    )

    return bool(getattr(browser_session, BROWSER_USE_HOLDS_JS_DIALOGS_ATTRIBUTE, False))


def patch_browser_use_popups_hold_policy() -> None:
    """Hold JavaScript dialogs for KAIT instead of letting Browser-Use answer them.

    Two edits, both version-stamped so ``BrowserUseViewportSession.start()`` can fail
    closed when the pinned Browser-Use changed under them:

    * ``PopupsWatchdog.on_TabCreatedEvent`` keeps enabling the Page domain (the dialog
      events depend on it) but registers no ``Page.javascriptDialogOpening`` handler for
      a held session, on the tab or on the root client.
    * ``SessionManager.start_monitoring`` installs KAIT's dialog controller first. That
      call runs on connect *and* on every websocket reconnect, ahead of ``setAutoAttach``
      and ``Page.enable``, so no dialog event arrives before the controller exists.
    """

    from kait_os_main.services.browser.runtime_adapters.browser_use_dialogs import install_dialog_controller

    try:
        popups_module = import_module("browser_use.browser.watchdogs.popups_watchdog")
        watchdog_type = getattr(popups_module, "PopupsWatchdog", None)
        if watchdog_type is not None and (
            getattr(watchdog_type, "_kait_popups_hold_patch_version", 0) != BROWSER_USE_POPUPS_HOLD_PATCH_VERSION
        ):
            original_on_tab_created = getattr(
                watchdog_type,
                "_kait_original_on_TabCreatedEvent_for_dialog_hold",
                watchdog_type.on_TabCreatedEvent,
            )

            # Browser-Use asserts a handler's name ends with its event class name.
            async def on_holding_dialogs_TabCreatedEvent(self: DialogHoldPopupsWatchdogLike, event: TabCreatedEventLike) -> None:  # noqa: N802
                browser_session = self.browser_session
                if not _browser_use_holds_js_dialogs(browser_session):
                    await original_on_tab_created(self, event)
                    return
                target_id = getattr(event, "target_id", None)
                if target_id in self._dialog_listeners_registered:
                    return
                try:
                    cdp_session = await browser_session.get_or_create_cdp_session(target_id, focus=False)
                    await cdp_session.cdp_client.send.Page.enable(session_id=cdp_session.session_id)
                    if browser_session._cdp_client_root:
                        await browser_session._cdp_client_root.send.Page.enable()
                except Exception as enable_error:
                    self.logger.debug(
                        "[PopupsWatchdog] KAIT dialog hold could not enable the Page domain for %s: %s",
                        target_id,
                        enable_error,
                    )
                    return
                self._dialog_listeners_registered.add(target_id)

            watchdog_type._kait_original_on_TabCreatedEvent_for_dialog_hold = original_on_tab_created
            watchdog_type.on_TabCreatedEvent = on_holding_dialogs_TabCreatedEvent
            watchdog_type._kait_popups_hold_patch_version = BROWSER_USE_POPUPS_HOLD_PATCH_VERSION

        session_manager_module = import_module("browser_use.browser.session_manager")
        manager_type = getattr(session_manager_module, "SessionManager", None)
        if manager_type is not None and (
            getattr(manager_type, "_kait_popups_hold_patch_version", 0) != BROWSER_USE_POPUPS_HOLD_PATCH_VERSION
        ):
            original_start_monitoring = getattr(
                manager_type,
                "_kait_original_start_monitoring_for_dialog_hold",
                manager_type.start_monitoring,
            )

            async def start_monitoring_with_dialog_controller(self: DialogHoldSessionManagerLike) -> None:
                if _browser_use_holds_js_dialogs(self.browser_session):
                    install_dialog_controller(self.browser_session)
                await original_start_monitoring(self)

            manager_type._kait_original_start_monitoring_for_dialog_hold = original_start_monitoring
            manager_type.start_monitoring = start_monitoring_with_dialog_controller
            manager_type._kait_popups_hold_patch_version = BROWSER_USE_POPUPS_HOLD_PATCH_VERSION
    except Exception as exc:
        logging.getLogger(__name__).warning("Failed to patch Browser-Use JavaScript dialog hold policy: %s", exc)


def browser_use_popups_hold_patch_state() -> dict[str, int]:
    """Installed patch versions, so a session can refuse to start when they drifted."""
    state = {"popups_watchdog": 0, "session_manager": 0}
    try:
        popups_module = import_module("browser_use.browser.watchdogs.popups_watchdog")
        watchdog_type = getattr(popups_module, "PopupsWatchdog", None)
        state["popups_watchdog"] = int(getattr(watchdog_type, "_kait_popups_hold_patch_version", 0) or 0)
        session_manager_module = import_module("browser_use.browser.session_manager")
        manager_type = getattr(session_manager_module, "SessionManager", None)
        state["session_manager"] = int(getattr(manager_type, "_kait_popups_hold_patch_version", 0) or 0)
    except Exception as exc:
        logging.getLogger(__name__).debug("Browser-Use dialog hold patch state is unreadable: %s", exc)
    return state


def patch_browser_use_local_watchdog_lifecycle() -> None:
    """Own Browser-Use local Chrome process transports without patching global asyncio.

    The pinned Browser-Use fork launches Chrome with unread PIPE handles, keeps
    only a psutil.Process, and dispatches BrowserKillEvent without awaiting its
    handler.  On Windows this can leak Chrome roots and Proactor pipe transports.
    Patch only the local-watchdog module: Chrome stdio goes to DEVNULL, the
    asyncio Process is retained by PID and reaped with the psutil owner, failed
    launch attempts are cleaned, and BrowserStop awaits local cleanup directly.
    """

    try:
        module = import_module("browser_use.browser.watchdogs.local_browser_watchdog")
        watchdog_type = getattr(module, "LocalBrowserWatchdog", None)
        if watchdog_type is None:
            return
        if getattr(watchdog_type, "_kait_process_transport_patch", False):
            patch_browser_use_local_watchdog_window_policy(
                asyncio_proxy=getattr(module, "asyncio", None),
            )
            return

        original_asyncio = module.asyncio
        original_launch = watchdog_type._launch_browser
        original_cleanup = watchdog_type._cleanup_process
        browser_kill_event_type = module.BrowserKillEvent
        psutil_module = module.psutil

        async def _reap_async_process(process: Any, *, terminate_if_running: bool) -> None:
            if terminate_if_running and getattr(process, "returncode", None) is None:
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
            try:
                await original_asyncio.wait_for(process.wait(), timeout=5.0)
            except TimeoutError:
                if getattr(process, "returncode", None) is None:
                    process.kill()
                await original_asyncio.wait_for(process.wait(), timeout=5.0)

        async def _cleanup_process_with_transport(process: Any) -> None:
            pid = int(process.pid)
            try:
                await original_cleanup(process)
            finally:
                async_process = _BROWSER_USE_ASYNC_PROCESSES.pop(pid, None)
                if async_process is not None:
                    await _reap_async_process(async_process, terminate_if_running=True)

        async def _cleanup_pid(pid: int) -> None:
            try:
                process = psutil_module.Process(pid)
            except psutil_module.NoSuchProcess:
                process = None
            if process is not None:
                await _cleanup_process_with_transport(process)
                return
            async_process = _BROWSER_USE_ASYNC_PROCESSES.pop(pid, None)
            if async_process is not None:
                await _reap_async_process(async_process, terminate_if_running=False)

        class _LocalWatchdogAsyncioProxy:
            _kait_nonactivating_window_patch_version = BROWSER_USE_NONACTIVATING_WINDOW_PATCH_VERSION

            def __getattr__(self, name: str) -> Any:
                return getattr(original_asyncio, name)

            async def create_subprocess_exec(self, program: Any, *args: Any, **kwargs: Any) -> Any:
                launch_args = tuple(str(value) for value in args)
                is_local_chrome = is_browser_use_local_owned_chromium_launch(launch_args)
                baseline_hwnd = capture_browser_use_foreground_window(launch_args) if is_local_chrome else None
                resolved_kwargs = dict(kwargs)
                if is_local_chrome:
                    resolved_kwargs["stdout"] = original_asyncio.subprocess.DEVNULL
                    resolved_kwargs["stderr"] = original_asyncio.subprocess.DEVNULL
                    resolved_kwargs = apply_browser_use_subprocess_window_policy(
                        launch_args,
                        resolved_kwargs,
                    )
                process = await original_asyncio.create_subprocess_exec(program, *args, **resolved_kwargs)
                if is_local_chrome:
                    start_browser_use_post_launch_window_guard(process, launch_args, baseline_hwnd)
                    pid = int(process.pid)
                    _BROWSER_USE_ASYNC_PROCESSES[pid] = process
                    scope = _BROWSER_USE_LAUNCH_SCOPE.get()
                    if scope is not None:
                        _BROWSER_USE_LAUNCH_PIDS.setdefault(scope, set()).add(pid)
                return process

        async def _launch_browser_with_owned_transport(self: Any, *args: Any, **kwargs: Any) -> Any:
            scope = object()
            token = _BROWSER_USE_LAUNCH_SCOPE.set(scope)
            _BROWSER_USE_LAUNCH_PIDS[scope] = set()
            try:
                result = await original_launch(self, *args, **kwargs)
                current_pid = int(result[0].pid)
                stale_pids = _BROWSER_USE_LAUNCH_PIDS.get(scope, set()) - {current_pid}
                for pid in stale_pids:
                    await _cleanup_pid(pid)
                return result
            except BaseException:
                for pid in tuple(_BROWSER_USE_LAUNCH_PIDS.get(scope, set())):
                    await _cleanup_pid(pid)
                raise
            finally:
                _BROWSER_USE_LAUNCH_PIDS.pop(scope, None)
                _BROWSER_USE_LAUNCH_SCOPE.reset(token)

        async def on_with_awaited_cleanup_BrowserStopEvent(self: Any, event: Any) -> None:  # noqa: N802
            del event
            if self.browser_session.is_local and self._subprocess:
                self.logger.debug("[LocalBrowserWatchdog] BrowserStopEvent received, awaiting BrowserKillEvent")
                await self.on_BrowserKillEvent(browser_kill_event_type())

        module.asyncio = _LocalWatchdogAsyncioProxy()
        watchdog_type._kait_original_launch_browser = original_launch
        watchdog_type._kait_original_cleanup_process = original_cleanup
        watchdog_type._launch_browser = _launch_browser_with_owned_transport
        watchdog_type._cleanup_process = staticmethod(_cleanup_process_with_transport)
        watchdog_type.on_BrowserStopEvent = on_with_awaited_cleanup_BrowserStopEvent
        watchdog_type._kait_process_transport_patch = True
    except Exception as exc:
        logging.getLogger(__name__).warning("Failed to patch Browser-Use local watchdog lifecycle: %s", exc)


@lru_cache(maxsize=1)
def ensure_browser_use_source() -> Path:
    source_root = browser_use_source_root()
    if not source_root.exists():
        raise RuntimeError(f"Browser-Use package root not found: {source_root}")
    _configure_browser_use_environment()
    configure_browser_dependency_logging()
    patch_browser_use_security_watchdog_file_urls()
    patch_browser_use_safe_chromium_flags()
    patch_browser_use_dom_ax_tree_frame_detach()
    patch_browser_use_owned_last_page_close()
    patch_browser_use_popups_hold_policy()
    patch_browser_use_local_watchdog_lifecycle()
    return source_root


@lru_cache(maxsize=None)
def import_browser_use_module(module_name: str) -> ModuleType:
    ensure_browser_use_source()
    patch_browser_use_security_watchdog_file_urls()
    patch_browser_use_safe_chromium_flags()
    patch_browser_use_dom_ax_tree_frame_detach()
    patch_browser_use_owned_last_page_close()
    patch_browser_use_popups_hold_policy()
    patch_browser_use_local_watchdog_lifecycle()
    return import_module(module_name)
