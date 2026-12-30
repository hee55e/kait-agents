from __future__ import annotations

import asyncio
import logging
import os
import random
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from kait_os_main.contracts.browser import (
    BrowserProfileStrategy,
    BrowserRuntimeMode,
    BrowserTransport,
)
from kait_os_main.core.viewport.base import BaseViewportSession, ViewportSessionStatus
from kait_os_main.core.viewport.slots.browser_use.runtime_support import (
    build_browser_viewport_metrics_script,
    import_browser_use_module,
)
from kait_os_main.core.viewport.slots.browser_use.session_capture import (
    BrowserPageOverviewCaptureError,
    BrowserUseSessionCaptureMixin,
)
from kait_os_main.core.viewport.slots.browser_use.session_contracts import (
    browser_use_result_success as _browser_use_result_success,
    is_opaque_like_browser_url as _is_opaque_like_browser_url,
    normalize_optional_text as _normalize_optional_text,
    positive_int as _positive_int,
)
from kait_os_main.core.viewport.slots.browser_use.session_interaction import (
    BrowserUseSessionInteractionMixin,
)
from kait_os_main.core.viewport.slots.browser_use.session_targets import (
    BrowserUseSessionTargetsMixin,
)
from kait_os_main.services.browser.browser_use_source import (
    BROWSER_USE_POPUPS_HOLD_PATCH_VERSION,
    browser_use_popups_hold_patch_state,
    patch_browser_use_popups_hold_policy,
)
from kait_os_main.services.browser.runtime_adapters.browser_use_dialogs import (
    BROWSER_USE_HOLDS_JS_DIALOGS_ATTRIBUTE,
    BrowserUseDialogController,
    controller_for,
)


logger = logging.getLogger(__name__)
_BROWSER_USE_DEFAULT_HEADED_WINDOW_WIDTH = 1280
_BROWSER_USE_DEFAULT_HEADED_WINDOW_HEIGHT = 800
_BROWSER_USE_STOP_TIMEOUT_SECONDS = 10.0
_BROWSER_USE_PROCESS_KILL_TIMEOUT_SECONDS = 5.0
_BROWSER_USE_OWNED_LAST_PAGE_CLOSE_ATTRIBUTE = "_kait_close_when_last_page_closes"
_BROWSER_USE_START_STATE_TIMEOUT_SECONDS = 10.0
_STEALTH_USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
)


def _browser_use_local_process(browser_session: Any) -> Any | None:
    watchdog = getattr(browser_session, "_local_browser_watchdog", None)
    return getattr(watchdog, "_subprocess", None) if watchdog is not None else None


def _browser_use_local_process_from_cdp_url(cdp_url: Any, *, expected_user_data_dir: str | None = None) -> Any | None:
    """Recover an owned local Browser-Use process when the watchdog handle was lost.

    Browser-Use can clear its private watchdog during ``kill()`` before the
    viewport lifecycle gets a chance to verify the OS process tree.  The local
    runtime's CDP port is still an ownership-scoped fingerprint, so use it only
    for temp ``browser-use-user-data-dir`` Chrome roots.
    """
    normalized_cdp_url = _normalize_optional_text(cdp_url)
    if normalized_cdp_url is None:
        return None

    from urllib.parse import urlparse

    try:
        port = urlparse(normalized_cdp_url).port
    except ValueError:
        return None
    if port is None:
        return None

    try:
        import psutil
    except Exception:
        return None

    port_flag = f"--remote-debugging-port={port}"
    for process in psutil.process_iter(["name", "cmdline"]):
        try:
            if str(process.info.get("name") or "").lower() not in {
                "chrome",
                "chrome.exe",
                "chromium",
                "chromium.exe",
                "msedge",
                "msedge.exe",
            }:
                continue
            command_line = [str(value) for value in (process.info.get("cmdline") or [])]
            if port_flag not in command_line:
                continue
            if not any("browser-use-user-data-dir" in value for value in command_line):
                continue
            if expected_user_data_dir is not None:
                profile_args = [arg.split("=", 1)[1].strip('"') for arg in command_line if arg.startswith("--user-data-dir=")]
                expected_profile = os.path.normcase(os.path.abspath(expected_user_data_dir))
                if len(profile_args) != 1 or os.path.normcase(os.path.abspath(profile_args[0])) != expected_profile:
                    continue
            if any(value.startswith("--type=") for value in command_line):
                continue
            return process
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
    return None


def _process_is_running(process: Any) -> bool:
    if process is None:
        return False
    is_running = getattr(process, "is_running", None)
    try:
        if callable(is_running):
            return bool(is_running())
        return getattr(process, "returncode", None) is None
    except Exception:
        return False


def _terminate_process_tree_sync(process: Any, *, timeout: float) -> None:
    if process is None:
        return
    try:
        import psutil
    except Exception:
        psutil = None  # type: ignore[assignment]

    processes: list[Any] = []
    try:
        children = process.children(recursive=True) if hasattr(process, "children") else []
    except Exception:
        children = []
    processes.extend(children or [])
    processes.append(process)

    for proc in processes:
        try:
            terminate = getattr(proc, "terminate", None)
            if callable(terminate):
                terminate()
        except Exception:
            continue

    alive = processes
    if psutil is not None:
        try:
            _gone, alive = psutil.wait_procs(processes, timeout=timeout)
        except Exception:
            alive = processes

    for proc in alive:
        try:
            if not _process_is_running(proc):
                continue
            kill = getattr(proc, "kill", None)
            if callable(kill):
                kill()
        except Exception:
            continue

    if psutil is not None and alive:
        waitable = [proc for proc in alive if callable(getattr(proc, "wait", None))]
        non_waitable = [proc for proc in alive if proc not in waitable]
        _gone, waitable_alive = psutil.wait_procs(waitable, timeout=timeout)
        alive = [*waitable_alive, *non_waitable]

    remaining = [proc for proc in alive if _process_is_running(proc)]
    if remaining:
        remaining_pids = [getattr(proc, "pid", None) for proc in remaining]
        raise RuntimeError(
            f"Owned browser process tree is still running after forced cleanup: pids={remaining_pids}"
        )


async def _terminate_process_tree(process: Any | None) -> None:
    if process is None:
        return
    await asyncio.to_thread(
        _terminate_process_tree_sync,
        process,
        timeout=_BROWSER_USE_PROCESS_KILL_TIMEOUT_SECONDS,
    )




















class BrowserUseViewportSession(
    BrowserUseSessionInteractionMixin,
    BrowserUseSessionCaptureMixin,
    BrowserUseSessionTargetsMixin,
    BaseViewportSession,
):
    """Viewport session that delegates browser lifecycle and actions to Browser-Use."""

    def __init__(self, session_id: str, config: dict[str, Any], **kwargs):
        super().__init__(session_id, config, **kwargs)
        self._session_info: Any | None = None
        self._owned_runtime_process: Any | None = None
        self._owned_runtime_cdp_url: str | None = None
        self._owned_runtime_user_data_dir: str | None = None
        self._held_browser_keys: dict[str, dict[str, Any]] = {}
        self._keyboard_release_pending = False
        self._keyboard_input_scope: tuple[str | None, str | None, str | None] | None = None
        self._held_mouse_buttons: dict[str, dict[str, Any]] = {}
        self._pointer_release_pending = False
        self._pointer_input_scope: tuple[str | None, str | None] | None = None
        # The owner's own Chrome, reached through the KAIT Browser Connector relay.
        self._user_chrome_connection: Any | None = None
        self._user_chrome_state: dict[str, Any] | None = None
        self._user_chrome_watch_task: asyncio.Task[None] | None = None
        # Why the owner's browser ended this session (relay end code), kept after the relay is gone
        # so an action that was running when it ended can say why.
        self._user_chrome_end_code: str | None = None
        # The owner's pick of the isolated binary (Studio browser panel), read before launch.
        self._owner_isolated_executable: str | None = None

    @property
    def slot_type(self) -> str:
        return "browser_use"

    @property
    def session_info(self) -> Any:
        if self._session_info is None:
            raise RuntimeError("Browser-Use viewport session has not been started")
        return self._session_info

    @property
    def browser_session(self) -> Any:
        return self.session_info.browser_session

    def _resolved_headed(self) -> bool:
        return bool(self.config.get("headed", False))

    def _resolved_profile(self) -> str | None:
        return _normalize_optional_text(self.config.get("profile"))

    def _resolved_isolated_profile(self) -> str | None:
        """A named profile KAIT owns, or None.

        This is deliberately a different key from ``profile``. ``profile`` names a profile
        directory inside the owner's installed Chrome (reuse of their browser); this names a
        store KAIT owns outright. Merging the two would silently change what an existing
        ``profile`` request means, so they stay separate.
        """
        from kait_os_main.services.browser.isolated_profile import ISOLATED_PROFILE_CONFIG_FIELD

        return _normalize_optional_text(self.config.get(ISOLATED_PROFILE_CONFIG_FIELD))

    def _resolved_cdp_url(self) -> str | None:
        return _normalize_optional_text(self.config.get("cdp_url"))

    def _resolved_use_cloud(self) -> bool:
        return bool(self.config.get("use_cloud", False))

    def _resolved_cloud_timeout(self) -> int | None:
        value = self.config.get("cloud_timeout")
        return int(value) if value is not None else None

    def _resolved_cloud_proxy_country_code(self) -> str | None:
        return _normalize_optional_text(self.config.get("cloud_proxy_country_code"))

    def _resolved_cloud_profile_id(self) -> str | None:
        return _normalize_optional_text(self.config.get("cloud_profile_id"))

    def _resolved_user_chrome(self) -> bool:
        return self.config.get("user_chrome") is True

    def _resolved_user_chrome_browser(self) -> str | None:
        """The owner's browser family chosen at plan time (``chrome``/``edge``), else None."""
        from kait_os_main.contracts.browser.compatibility import USER_CHROME_BROWSER_CONFIG_FIELD

        value = _normalize_optional_text(self.config.get(USER_CHROME_BROWSER_CONFIG_FIELD))
        return value.lower() if value is not None else None

    def user_chrome_browser_family(self) -> str | None:
        """The family of the owner's browser this session is (or will be) paired with.

        After pairing it is the browser the owner approved in; before that the one the plan
        asked for. None for runtimes that are not the owner's browser, or when the connect flow
        has not chosen yet.
        """
        if not self._resolved_user_chrome():
            return None
        connection = self._user_chrome_connection
        paired = getattr(connection, "browser", None) if connection is not None else None
        return paired or self._resolved_user_chrome_browser()

    def owner_browser_label(self) -> str:
        """How owner-facing messages name this session's browser: "Chrome", "Edge", or "browser"."""
        from kait_os_main.services.browser.user_chrome_relay.browsers import owner_browser_short_name

        return owner_browser_short_name(self.user_chrome_browser_family())

    def user_chrome_tab_origins(self) -> dict[str, str]:
        """runtime='user_chrome': target id -> how the tab joined the KAIT group.

        ``agent`` = KAIT opened it (or a tab KAIT opened did); ``user`` = the owner put it into the
        group; ``opener`` = an owner tab opened it. Empty for other runtimes or without a relay.
        """
        connection = self._user_chrome_connection
        if connection is None:
            return {}
        try:
            tabs = connection.handle.shared_tabs()
        except Exception:
            return {}
        return {str(tab.target_id): str(tab.origin) for tab in tabs}

    def user_chrome_tab_group_ids(self) -> dict[str, int | None]:
        """runtime='user_chrome': target id -> the tab group the relay reports it in (None: a pop-up)."""
        connection = self._user_chrome_connection
        if connection is None:
            return {}
        try:
            tabs = connection.handle.shared_tabs()
        except Exception:
            return {}
        return {str(tab.target_id): tab.group_id for tab in tabs}

    def user_chrome_allows_closing_owner_tabs(self) -> bool:
        """The owner's extension option: may KAIT close tabs the owner shared? (off by default)."""
        connection = self._user_chrome_connection
        if connection is None:
            return False
        try:
            info = connection.handle.extension_info()
        except Exception:
            return False
        return bool(getattr(info, "allow_close_shared_tabs", False)) if info is not None else False

    def user_chrome_end_code(self) -> str | None:
        """How the owner's browser ended this session (``owner_stop``, ``workspace_closed_by_owner``,
        ``revoked``, ...), or None while it runs (or for other runtimes)."""
        if not self._resolved_user_chrome():
            return None
        connection = self._user_chrome_connection
        if connection is not None:
            handle = connection.handle
            if getattr(handle, "state", None) == "closed":
                return getattr(handle, "end_reason_code", None) or "closed"
            return None
        return self._user_chrome_end_code

    @property
    def routes_downloads(self) -> bool:
        """Whether KAIT can route this runtime's downloads into its own session folder.

        The owner's own browser (Chrome or Edge) cannot: the relay extension has no way to
        change the browser's download directory, so the file lands in the owner's Downloads
        folder and KAIT never receives it.
        """
        return not self._resolved_user_chrome()

    def dialog_controller(self) -> BrowserUseDialogController | None:
        """KAIT's JavaScript dialog controller for this session, if one is installed."""
        if self._session_info is None:
            return None
        try:
            return controller_for(self.browser_session)
        except RuntimeError:
            return None

    @staticmethod
    def _assert_dialog_control_installed(browser_session: Any) -> None:
        """Refuse to run a session whose dialogs would be answered by the runtime.

        Holding dialogs without a controller would stall every page action instead, so a
        Browser-Use version the patch no longer matches must fail here, not later.
        """
        # Idempotent and version-guarded: applying it here means the state read below is
        # what is really installed right now, not what an earlier import happened to do.
        patch_browser_use_popups_hold_policy()
        state = browser_use_popups_hold_patch_state()
        expected = BROWSER_USE_POPUPS_HOLD_PATCH_VERSION
        if any(version != expected for version in state.values()):
            raise RuntimeError(
                "browser_dialog_control_unavailable: the pinned Browser-Use no longer matches KAIT's "
                f"JavaScript dialog hold patch (installed={state}, expected={expected})"
            )
        if controller_for(browser_session) is not None:
            return
        if getattr(browser_session, "_cdp_client_root", None) is not None:
            raise RuntimeError(
                "browser_dialog_control_unavailable: KAIT's JavaScript dialog controller could not be "
                "installed on this Browser-Use CDP connection"
            )
        # No CDP client to hook at all (a transport KAIT cannot observe). Holding dialogs
        # there would pause pages nobody could release, so give the runtime its own
        # behaviour back instead of pretending KAIT is in control.
        setattr(browser_session, BROWSER_USE_HOLDS_JS_DIALOGS_ATTRIBUTE, False)
        logger.warning(
            "[BrowserUseSession] No CDP event registry to hold JavaScript dialogs on; "
            "this runtime keeps its own dialog handling",
        )

    def _owns_runtime(self) -> bool:
        # The owner's Chrome is never KAIT's to kill: it is only ever detached from.
        return self._resolved_cdp_url() is None and not self._resolved_user_chrome()

    def resolved_runtime_mode(self) -> BrowserRuntimeMode:
        if self._resolved_user_chrome():
            return BrowserRuntimeMode.EXISTING_SESSION
        if self._resolved_use_cloud():
            return BrowserRuntimeMode.REMOTE_CDP
        if self._resolved_cdp_url():
            return BrowserRuntimeMode.EXISTING_SESSION
        if self._resolved_profile():
            return BrowserRuntimeMode.MANAGED_PERSISTENT
        if self._resolved_isolated_profile():
            return BrowserRuntimeMode.MANAGED_PERSISTENT
        return BrowserRuntimeMode.EPHEMERAL

    def resolved_transport(self) -> BrowserTransport:
        return BrowserTransport.CDP

    def resolved_profile_strategy(self) -> BrowserProfileStrategy:
        if self._resolved_cdp_url() or self._resolved_user_chrome():
            return BrowserProfileStrategy.USER_REUSE
        if self._resolved_profile():
            return BrowserProfileStrategy.MANAGED_PERSISTENT
        if self._resolved_isolated_profile():
            return BrowserProfileStrategy.MANAGED_PERSISTENT
        return BrowserProfileStrategy.EPHEMERAL


    def _resolved_stealth_config(self) -> dict[str, Any]:
        stealth = self.config.get("stealth")
        return dict(stealth) if isinstance(stealth, dict) else {}

    def _resolved_recording_config(self) -> dict[str, Any]:
        recording = self.config.get("recording")
        return dict(recording) if isinstance(recording, dict) else {}

    def _stealth_enabled(self) -> bool:
        stealth = self._resolved_stealth_config()
        return bool(stealth and stealth.get("enabled", True))

    def _resolve_stealth_user_agent(self) -> str | None:
        stealth = self._resolved_stealth_config()
        user_agent = _normalize_optional_text(stealth.get("user_agent"))
        if user_agent:
            return user_agent
        if not self._stealth_enabled():
            return None
        if stealth.get("rotate_user_agent", stealth.get("user_agent_rotation", True)) is False:
            return _STEALTH_USER_AGENTS[0]
        rng = random.Random(self.session_id)
        return rng.choice(_STEALTH_USER_AGENTS)

    def _resolve_stealth_proxy(self) -> Any | None:
        stealth = self._resolved_stealth_config()
        proxy = stealth.get("proxy")
        if proxy in (None, ""):
            return None
        profile_module = import_browser_use_module("browser_use.browser.profile")
        proxy_type = getattr(profile_module, "ProxySettings")
        if isinstance(proxy, str):
            return proxy_type(server=proxy)
        if isinstance(proxy, dict):
            return proxy_type(**{key: value for key, value in proxy.items() if value is not None})
        return proxy

    def _recording_root(self) -> str:
        from kait_os_main.core.viewport.slots.browser_use.runtime_support import _screenshot_root, _safe_session_id

        root = _screenshot_root() / "recordings" / _safe_session_id(self.session_id)
        root.mkdir(parents=True, exist_ok=True)
        return str(root)

    def _advanced_browser_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        user_agent = self._resolve_stealth_user_agent()
        if user_agent:
            kwargs["user_agent"] = user_agent
        proxy = self._resolve_stealth_proxy()
        if proxy is not None:
            kwargs["proxy"] = proxy
        # Keep optional stealth adaptations within the browser profile and
        # document-init-script layers. Do not pass Chrome switches that trigger
        # an unsupported-flag warning or weaken Site Isolation.
        recording = self._resolved_recording_config()
        if recording:
            recording_root = self._recording_root()
            if recording.get("video") or recording.get("kind") == "video":
                kwargs["record_video_dir"] = recording.get("video_dir") or recording_root
                if isinstance(recording.get("video_size"), dict):
                    kwargs["record_video_size"] = recording["video_size"]
                if recording.get("video_framerate") is not None:
                    kwargs["record_video_framerate"] = int(recording["video_framerate"])
            if recording.get("trace") or recording.get("kind") == "trace":
                kwargs["traces_dir"] = recording.get("traces_dir") or recording_root
            if recording.get("har_path"):
                kwargs["record_har_path"] = recording["har_path"]
                kwargs.setdefault("record_har_content", recording.get("har_content", "attach"))
                kwargs.setdefault("record_har_mode", recording.get("har_mode", "minimal"))
        return kwargs

    def _launches_local_isolated_binary(self) -> bool:
        """A profile-less local launch: an explicit profile keeps the user's Chrome, and
        attached CDP, cloud, and the owner's own browser launch nothing here."""
        return not (
            self._resolved_cdp_url() is not None
            or self._resolved_use_cloud()
            or self._resolved_user_chrome()
            or self._resolved_profile() is not None
        )

    async def _load_owner_isolated_executable(self) -> None:
        """Read the owner's pick (user env, client_local only) before the launch pins a binary."""
        if not self._launches_local_isolated_binary():
            return
        from kait_os_main.services.browser.local_runtime_settings import load_owner_isolated_executable_for_launch

        self._owner_isolated_executable = await load_owner_isolated_executable_for_launch(self.user_id)

    def _apply_local_browser_executable_policy(self, browser_session: Any) -> None:
        """Pin KAIT's own local runtime to the binary browser_executable.py picks.

        The owner's pick from Studio (``_load_owner_isolated_executable``) is layered over the
        process env exactly as the availability row resolves it (local_runtime_settings.py).
        """
        if not self._launches_local_isolated_binary():
            return
        browser_profile = getattr(browser_session, "browser_profile", None)
        if browser_profile is None or getattr(browser_profile, "executable_path", None):
            return
        from kait_os_main.services.browser.browser_executable import resolve_isolated_browser_executable

        if self._owner_isolated_executable:
            from kait_os_main.services.browser.local_runtime_settings import isolated_executable_environ

            executable = resolve_isolated_browser_executable(
                environ=isolated_executable_environ(self._owner_isolated_executable)
            )
        else:
            executable = resolve_isolated_browser_executable()
        if executable is None:
            return
        browser_profile.executable_path = str(executable)
        logger.info("[BrowserUseSession] Local runtime executable %s (session=%s)", executable, self.session_id)

    def _apply_local_headed_window_policy(self, browser_session: Any) -> None:
        if (
            not self._resolved_headed()
            or self._resolved_cdp_url() is not None
            or self._resolved_use_cloud()
            or self._resolved_user_chrome()
        ):
            return
        browser_profile = getattr(browser_session, "browser_profile", None)
        if browser_profile is None:
            return
        # Browser-Use otherwise expands a headed local window to the detected
        # screen size (or falls back to --start-maximized). Keep public isolated
        # visible, but open it as an ordinary bounded desktop window.
        browser_profile.window_size = {
            "width": _BROWSER_USE_DEFAULT_HEADED_WINDOW_WIDTH,
            "height": _BROWSER_USE_DEFAULT_HEADED_WINDOW_HEIGHT,
        }

    async def _create_browser_session(self) -> Any:
        if self._resolved_user_chrome():
            return await self._create_user_chrome_browser_session()
        sessions_module = import_browser_use_module("browser_use.skill_cli.sessions")
        create_browser_session = getattr(sessions_module, "create_browser_session")
        advanced_kwargs = self._advanced_browser_kwargs()
        if not advanced_kwargs:
            return await create_browser_session(
                headed=self._resolved_headed(),
                profile=self._resolved_profile(),
                cdp_url=self._resolved_cdp_url(),
                use_cloud=self._resolved_use_cloud(),
                cloud_timeout=self._resolved_cloud_timeout(),
                cloud_proxy_country_code=self._resolved_cloud_proxy_country_code(),
                cloud_profile_id=self._resolved_cloud_profile_id(),
            )

        browser_session_type = getattr(import_browser_use_module("browser_use.browser.session"), "BrowserSession")
        if self._resolved_cdp_url() is not None:
            return browser_session_type(cdp_url=self._resolved_cdp_url(), **advanced_kwargs)
        if self._resolved_use_cloud():
            kwargs: dict[str, Any] = {"use_cloud": True, **advanced_kwargs}
            if self._resolved_cloud_timeout() is not None:
                kwargs["cloud_timeout"] = self._resolved_cloud_timeout()
            if self._resolved_cloud_proxy_country_code() is not None:
                kwargs["cloud_proxy_country_code"] = self._resolved_cloud_proxy_country_code()
            if self._resolved_cloud_profile_id() is not None:
                kwargs["cloud_profile_id"] = self._resolved_cloud_profile_id()
            return browser_session_type(**kwargs)
        if self._resolved_isolated_profile() is not None:
            # A named profile of KAIT's own: the browser starts from this profile's store, not
            # from the owner's Chrome. Being signed into one account here leaves every other
            # profile untouched, which is the whole point of a named profile.
            from kait_os_main.services.browser.isolated_profile import ensure_isolated_profile_user_data_dir

            isolated_dir = ensure_isolated_profile_user_data_dir(self._resolved_isolated_profile())
            if isolated_dir is None:
                raise RuntimeError(
                    f"Unusable isolated profile name {self._resolved_isolated_profile()!r}: "
                    "a profile name must be 1-64 characters"
                )
            return browser_session_type(
                user_data_dir=str(isolated_dir),
                headless=not self._resolved_headed(),
                **advanced_kwargs,
            )
        if self._resolved_profile() is None:
            return browser_session_type(headless=not self._resolved_headed(), **advanced_kwargs)

        utils_module = import_browser_use_module("browser_use.skill_cli.utils")
        find_chrome_executable = getattr(utils_module, "find_chrome_executable")
        get_chrome_profile_path = getattr(utils_module, "get_chrome_profile_path")
        list_chrome_profiles = getattr(utils_module, "list_chrome_profiles")
        chrome_path = find_chrome_executable()
        if not chrome_path:
            raise RuntimeError("Could not find Chrome executable. Please install Chrome or omit profile to use Chromium.")
        known_profiles = list_chrome_profiles()
        directory_names = {profile["directory"] for profile in known_profiles}
        requested_profile = self._resolved_profile()
        if not known_profiles or requested_profile in directory_names:
            profile_directory = requested_profile
        else:
            profile_directory = None
            profile_lower = str(requested_profile).lower()
            for profile in known_profiles:
                if profile["name"].lower() == profile_lower or profile["directory"].lower() == profile_lower:
                    profile_directory = profile["directory"]
                    break
            if profile_directory is None:
                raise RuntimeError(f"Unknown profile {requested_profile!r}")
        return browser_session_type(
            executable_path=chrome_path,
            user_data_dir=get_chrome_profile_path(None),
            profile_directory=profile_directory,
            headless=not self._resolved_headed(),
            **advanced_kwargs,
        )

    async def _create_user_chrome_browser_session(self) -> Any:
        from kait_os_main.services.browser.user_chrome import connect_user_chrome

        connection = await connect_user_chrome(
            on_state=self._publish_user_chrome_state,
            browser=self._resolved_user_chrome_browser(),
            # Pairing trusts belong to one KAIT account: only that account's browsers are offered.
            user_id=self.user_id,
        )
        self._user_chrome_end_code = None
        self._user_chrome_connection = connection
        browser_session_type = getattr(import_browser_use_module("browser_use.browser.session"), "BrowserSession")
        # The owner's real tabs: no viewport emulation, no permission grants, no stealth or recording.
        return browser_session_type(
            cdp_url=connection.cdp_url,
            headers=connection.headers or None,
            permissions=[],
            no_viewport=True,
            headless=False,
        )

    async def _publish_user_chrome_state(self, state: dict[str, Any]) -> None:
        """Keep the pairing state on the session and show it to the owner while start() still blocks."""
        self._user_chrome_state = dict(state)
        self.update_state(user_chrome=dict(state))
        from kait_os_main.core.viewport.manager import get_viewport_manager

        await get_viewport_manager().publish_owner_event(
            user_id=self.user_id,
            owner_profile_id=self.owner_profile_id,
            event={"event": "browser_user_chrome_pairing", "data": {"session_id": self.session_id, **state}},
        )

    async def _watch_user_chrome(self, connection: Any) -> None:
        """When the owner disconnects in their browser, stop the session instead of reconnecting."""
        try:
            await connection.handle.wait_closed()
        except asyncio.CancelledError:
            return
        if self._user_chrome_connection is not connection:
            return
        end_code = getattr(connection.handle, "end_reason_code", None) or "closed"
        self._user_chrome_end_code = end_code
        from kait_os_main.services.browser.user_chrome import user_chrome_session_end_error

        ended = user_chrome_session_end_error(end_code, self.user_chrome_browser_family())
        # A typed reason (never parsed from prose): the owner stopped KAIT, closed the KAIT window,
        # revoked the pairing, switched the runtime off, or the browser went away.
        closed: dict[str, Any] = {
            "state": "closed",
            "reason": connection.handle.closed_reason,
            "end_reason": end_code,
            "error_code": ended.error_code,
        }
        # The notice keeps naming the browser the owner disconnected from: the connected state
        # published it (user_chrome.connect_user_chrome), so no brand is guessed here.
        paired = self._user_chrome_state or {}
        closed.update({key: paired[key] for key in ("browser", "browser_name") if paired.get(key)})
        await self._publish_user_chrome_state(closed)
        self.update_state(connected=False)
        try:
            await self.stop()
        except Exception:
            logger.warning("[BrowserUseSession] Stopping after the owner disconnected their browser failed(session=%s)", self.session_id, exc_info=True)

    async def _close_user_chrome_connection(self, reason: str) -> None:
        connection, self._user_chrome_connection = self._user_chrome_connection, None
        task, self._user_chrome_watch_task = self._user_chrome_watch_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        if connection is not None:
            await connection.handle.close(reason)

    async def _apply_stealth_init_script(self, browser_session: Any) -> str | None:
        if not self._stealth_enabled():
            return None
        script = """
(() => {
  const define = (obj, prop, value) => {
    try { Object.defineProperty(obj, prop, { get: () => value, configurable: true }); } catch (_) {}
  };
  define(Navigator.prototype, 'webdriver', undefined);
  define(navigator, 'webdriver', undefined);
  define(navigator, 'languages', ['en-US', 'en']);
  define(navigator, 'plugins', [1, 2, 3, 4, 5]);
  const canvasToDataURL = HTMLCanvasElement.prototype.toDataURL;
  HTMLCanvasElement.prototype.toDataURL = function(...args) {
    const ctx = this.getContext && this.getContext('2d');
    try {
      if (ctx) {
        const data = ctx.getImageData(0, 0, Math.min(this.width, 32), Math.min(this.height, 32));
        for (let i = 0; i < data.data.length; i += 16) data.data[i] = data.data[i] ^ 1;
        ctx.putImageData(data, 0, 0);
      }
    } catch (_) {}
    return canvasToDataURL.apply(this, args);
  };
  const getParameter = WebGLRenderingContext && WebGLRenderingContext.prototype.getParameter;
  if (getParameter) {
    WebGLRenderingContext.prototype.getParameter = function(parameter) {
      if (parameter === 37445) return 'Intel Inc.';
      if (parameter === 37446) return 'Intel Iris OpenGL Engine';
      return getParameter.call(this, parameter);
    };
  }
  const audioGetChannelData = AudioBuffer && AudioBuffer.prototype.getChannelData;
  if (audioGetChannelData) {
    AudioBuffer.prototype.getChannelData = function(...args) {
      const data = audioGetChannelData.apply(this, args);
      for (let i = 0; i < data.length; i += 100) data[i] = data[i] + 0.0000001;
      return data;
    };
  }
})();
"""
        try:
            return await browser_session._cdp_add_init_script(script)
        except Exception as exc:
            logger.warning("[BrowserUseSession] Failed to apply stealth init script(session=%s): %s", self.session_id, exc)
            return None

    def _validate_cloud_configuration(self) -> None:
        if not self._resolved_use_cloud():
            return

        try:
            auth_module = import_browser_use_module("browser_use.sync.auth")
            cloud_auth_config_type = getattr(auth_module, "CloudAuthConfig", None)
            if cloud_auth_config_type is None:
                raise ValueError("Browser-Use cloud auth module is not available")

            auth_config = cloud_auth_config_type.load_from_file()
            api_token = _normalize_optional_text(getattr(auth_config, "api_token", None))
            if api_token is None:
                raise ValueError(
                    "Browser-Use cloud requires authentication. Set BROWSER_USE_API_KEY or authenticate browser-use cloud first."
                )
        except ValueError:
            raise
        except Exception as exc:
            error_text = _normalize_optional_text(exc)
            raise ValueError(
                error_text
                or "Browser-Use cloud requires authentication. Set BROWSER_USE_API_KEY or authenticate browser-use cloud first."
            ) from exc

    async def start(self) -> None:
        self._validate_cloud_configuration()
        sessions_module = import_browser_use_module("browser_use.skill_cli.sessions")
        session_info_type = getattr(sessions_module, "SessionInfo")
        browser_session: Any | None = None

        try:
            browser_session = await self._create_browser_session()
            setattr(
                browser_session,
                _BROWSER_USE_OWNED_LAST_PAGE_CLOSE_ATTRIBUTE,
                bool(
                    (self._owns_runtime() and self._resolved_headed() and not self._resolved_use_cloud())
                    # Never open replacement tabs in the owner's own Chrome.
                    or self._resolved_user_chrome()
                ),
            )
            setattr(browser_session, BROWSER_USE_HOLDS_JS_DIALOGS_ATTRIBUTE, True)
            self._apply_local_headed_window_policy(browser_session)
            await self._load_owner_isolated_executable()
            self._apply_local_browser_executable_policy(browser_session)

            await browser_session.start()
            self._assert_dialog_control_installed(browser_session)
            if self._owns_runtime():
                self._owned_runtime_process = _browser_use_local_process(browser_session)
                self._owned_runtime_cdp_url = _normalize_optional_text(getattr(browser_session, "cdp_url", None))
                self._owned_runtime_user_data_dir = _normalize_optional_text(
                    getattr(getattr(browser_session, "browser_profile", None), "user_data_dir", None)
                )
            stealth_init_script_id = await self._apply_stealth_init_script(browser_session)
            self._session_info = session_info_type(
                name=self.session_id,
                headed=self._resolved_headed(),
                profile=self._resolved_profile(),
                cdp_url=browser_session.cdp_url,
                browser_session=browser_session,
                use_cloud=self._resolved_use_cloud(),
            )
            self.status = ViewportSessionStatus.RUNNING if browser_session.is_cdp_connected else ViewportSessionStatus.PENDING
            if self._user_chrome_connection is not None:
                self._user_chrome_watch_task = asyncio.create_task(self._watch_user_chrome(self._user_chrome_connection))
            if stealth_init_script_id:
                self.state = {**dict(self.state or {}), "stealth_init_script_id": stealth_init_script_id}
            # A first state read must not be able to hang the whole start: a dialog that
            # was already open when KAIT connected holds the page thread forever.
            try:
                await asyncio.wait_for(
                    self.refresh_runtime_state(), timeout=_BROWSER_USE_START_STATE_TIMEOUT_SECONDS,
                )
            except TimeoutError:
                logger.warning(
                    "[BrowserUseSession] First runtime state read timed out(session=%s); "
                    "the page may be held by a JavaScript dialog opened before KAIT connected",
                    self.session_id,
                )
        except Exception as exc:
            self.status = ViewportSessionStatus.ERROR
            self.update_state(connected=False)
            if browser_session is not None:
                try:
                    await self._shutdown_browser_session(browser_session)
                except Exception as cleanup_exc:
                    self._session_info = None
                    raise RuntimeError(
                        f"Browser-Use startup failed and owned runtime cleanup also failed: {cleanup_exc}"
                    ) from exc
            await self._close_user_chrome_connection("KAIT session failed to start")
            self._session_info = None
            from kait_os_main.services.browser.user_chrome import UserChromeConnectError

            if isinstance(exc, UserChromeConnectError):
                raise
            if isinstance(exc, ValueError):
                raise
            error_text = _normalize_optional_text(exc)
            if self._resolved_use_cloud():
                raise ValueError(error_text or "Failed to create Browser-Use cloud runtime") from exc
            raise RuntimeError(error_text or "Failed to create Browser-Use runtime") from exc

    async def _shutdown_browser_session(self, browser_session: Any) -> None:
        from kait_os_main.services.browser.form_controls import close_session_upload_files
        from kait_os_main.services.browser.video_recording import close_session_video_recording
        from kait_os_main.services.browser.runtime_adapters.browser_use_features import dispose_browser_use_session_features

        await close_session_video_recording(self)
        close_session_upload_files(self)
        dispose_browser_use_session_features(self)
        owns_runtime = self._owns_runtime()
        owned_runtime_process = (
            self._owned_runtime_process or _browser_use_local_process(browser_session)
            if owns_runtime
            else None
        )
        owned_runtime_cdp_url = (
            self._owned_runtime_cdp_url or _normalize_optional_text(getattr(browser_session, "cdp_url", None))
            if owns_runtime
            else None
        )
        # Windows launchers can exit while their Chromium root keeps running.
        # Bind the actual owned local root before kill() clears watchdog state;
        # psutil retains its PID/creation identity across cleanup and retries.
        owned_user_data_dir = self._owned_runtime_user_data_dir or _normalize_optional_text(
            getattr(getattr(browser_session, "browser_profile", None), "user_data_dir", None)
        )
        local_owned_cdp = (owns_runtime and not self._resolved_use_cloud()
                           and owned_runtime_cdp_url is not None and owned_user_data_dir is not None)
        if local_owned_cdp:
            current_root = await asyncio.to_thread(_browser_use_local_process_from_cdp_url, owned_runtime_cdp_url,
                                                   expected_user_data_dir=owned_user_data_dir)
            if current_root is not None:
                owned_runtime_process = current_root
            self._owned_runtime_process = owned_runtime_process
            self._owned_runtime_cdp_url = owned_runtime_cdp_url
            self._owned_runtime_user_data_dir = owned_user_data_dir
        stop_error: Exception | None = None
        try:
            if owns_runtime:
                await asyncio.wait_for(browser_session.kill(), timeout=_BROWSER_USE_STOP_TIMEOUT_SECONDS)
            else:
                await asyncio.wait_for(browser_session.stop(), timeout=_BROWSER_USE_STOP_TIMEOUT_SECONDS)
        except TimeoutError as exc:
            stop_error = exc
            logger.warning(
                "[BrowserUseSession] Timed out stopping browser runtime(session=%s); forcing process tree cleanup",
                self.session_id,
            )
        except Exception as exc:
            stop_error = exc
            logger.warning(
                "[BrowserUseSession] Browser runtime stop failed(session=%s); forcing process tree cleanup",
                self.session_id,
                exc_info=True,
            )

        if not owns_runtime:
            try:
                await self._close_user_chrome_connection("KAIT session closed")
            except Exception:
                logger.warning("[BrowserUseSession] Closing the owner's Chrome connection failed(session=%s)", self.session_id, exc_info=True)
            if stop_error is not None:
                raise RuntimeError("Failed to stop attached Browser-Use runtime") from stop_error
            return

        cleanup_process = owned_runtime_process
        if cleanup_process is not None:
            await _terminate_process_tree(cleanup_process)
        elif stop_error is not None:
            raise RuntimeError("Failed to locate owned browser process after runtime stop failed") from stop_error

        if local_owned_cdp:
            remaining = await asyncio.to_thread(_browser_use_local_process_from_cdp_url, owned_runtime_cdp_url,
                                                expected_user_data_dir=owned_user_data_dir)
            if remaining is not None:
                raise RuntimeError("Owned browser CDP process is still running after cleanup")

        self._owned_runtime_process = None
        self._owned_runtime_cdp_url = None
        self._owned_runtime_user_data_dir = None

    async def release_held_browser_keys(self) -> None:
        """Release only this session's injected keys on their original CDP target.

        Failed releases remain recorded, so a new operator/target cannot inherit
        uncertain input state. Owned runtime shutdown is the final cleanup fence.
        """
        if not self._held_browser_keys:
            self._keyboard_release_pending = False
            return
        self._keyboard_release_pending = True
        if self._session_info is None:
            self._held_browser_keys.clear()
            self._keyboard_release_pending = False
            self._keyboard_input_scope = None
            return
        modifier_bits = {"Alt": 1, "Control": 2, "Meta": 4, "Shift": 8}
        for code, held in list(self._held_browser_keys.items())[::-1]:
            target = held.get("target_id")
            cdp = await self.browser_session.get_or_create_cdp_session(target, focus=False)
            remaining = 0
            for other_code, other in self._held_browser_keys.items():
                if other_code != code and other.get("target_id") == target:
                    remaining |= modifier_bits.get(other.get("key"), 0)
            params = {key: value for key, value in held.items() if key not in {"target_id", "text", "unmodifiedText", "autoRepeat"}}
            params.update(type="keyUp", modifiers=remaining)
            await cdp.cdp_client.send.Input.dispatchKeyEvent(params=params, session_id=cdp.session_id)
            self._held_browser_keys.pop(code, None)
        self._keyboard_release_pending = False
        self._keyboard_input_scope = None

    async def release_held_mouse_buttons(self) -> None:
        """Release this session's injected mouse buttons on their original CDP target.

        Same fail-closed accounting as held keys: a button whose release failed stays
        recorded so the next operator/target cannot inherit a silent drag.
        """
        if not self._held_mouse_buttons:
            self._pointer_release_pending = False
            return
        self._pointer_release_pending = True
        if self._session_info is None:
            self._held_mouse_buttons.clear()
            self._pointer_release_pending = False
            self._pointer_input_scope = None
            return
        button_bits = {"left": 1, "right": 2, "middle": 4, "back": 8, "forward": 16}
        position = dict(self.state or {}).get("mouse_position") or {}
        for button, held in list(self._held_mouse_buttons.items())[::-1]:
            target = held.get("target_id")
            cdp = await self.browser_session.get_or_create_cdp_session(target, focus=False)
            remaining = 0
            for other_button, other in self._held_mouse_buttons.items():
                if other_button != button and other.get("target_id") == target:
                    remaining |= button_bits.get(other_button, 0)
            params = {
                "type": "mouseReleased",
                "x": position.get("x", held.get("x", 0)),
                "y": position.get("y", held.get("y", 0)),
                "button": button,
                "buttons": remaining,
                "clickCount": 1,
            }
            await cdp.cdp_client.send.Input.dispatchMouseEvent(params=params, session_id=cdp.session_id)
            self._held_mouse_buttons.pop(button, None)
        self._pointer_release_pending = False
        self._pointer_input_scope = None

    async def stop(self) -> None:
        from kait_os_main.services.browser.form_controls import close_session_upload_files
        from kait_os_main.services.browser.video_recording import close_session_video_recording
        from kait_os_main.services.browser.runtime_adapters.browser_use_features import dispose_browser_use_session_features

        await close_session_video_recording(self)
        close_session_upload_files(self)
        dispose_browser_use_session_features(self)
        if self._session_info is None:
            self.status = ViewportSessionStatus.STOPPED
            self.update_state(connected=False)
            return

        browser_session = self.browser_session
        try:
            try:
                await asyncio.wait_for(self.release_held_browser_keys(), timeout=2.0)
            except Exception:
                logger.warning("[BrowserUseSession] Held input release failed before runtime shutdown(session=%s)", self.session_id, exc_info=True)
            try:
                await asyncio.wait_for(self.release_held_mouse_buttons(), timeout=2.0)
            except Exception:
                logger.warning("[BrowserUseSession] Held mouse release failed before runtime shutdown(session=%s)", self.session_id, exc_info=True)
            await self._shutdown_browser_session(browser_session)
        except Exception:
            self.status = ViewportSessionStatus.ERROR
            self.update_state(connected=bool(getattr(browser_session, "is_cdp_connected", False)))
            raise

        self._session_info = None
        self._held_browser_keys.clear()
        self._keyboard_input_scope = None
        self._held_mouse_buttons.clear()
        self._pointer_input_scope = None
        self.status = ViewportSessionStatus.STOPPED
        self.update_state(connected=False)

    async def _read_dom_probe_safe(self) -> dict[str, Any]:
        if self._session_info is None:
            return {}
        browser_session = self.browser_session
        if not bool(getattr(browser_session, "is_cdp_connected", False)):
            return {}
        try:
            if callable(getattr(browser_session, "get_or_create_cdp_session", None)):
                target_id = _normalize_optional_text(getattr(browser_session, "agent_focus_target_id", None))
                cdp_session = (
                    await browser_session.get_or_create_cdp_session(target_id, focus=False)
                    if target_id
                    else await browser_session.get_or_create_cdp_session()
                )
                sender = getattr(getattr(cdp_session.cdp_client.send, "Runtime"), "evaluate")
                payload = await sender(
                    params={
                        "expression": build_browser_viewport_metrics_script(),
                        "returnByValue": True,
                        "awaitPromise": True,
                        # A state read must not grant user activation to the page.
                        "userGesture": False,
                    },
                    session_id=cdp_session.session_id,
                )
                if isinstance(payload, dict):
                    if payload.get("exceptionDetails"):
                        return {}
                    result = payload.get("result")
                    if isinstance(result, dict):
                        if "value" in result and isinstance(result.get("value"), dict):
                            return dict(result.get("value") or {})
                        if isinstance(result.get("description"), str):
                            return {}
            execute_command = getattr(self, "execute_browser_use_command", None)
            if callable(execute_command):
                payload = await execute_command("eval", {"js": build_browser_viewport_metrics_script()})
                if isinstance(payload, dict) and isinstance(payload.get("result"), dict):
                    return dict(payload.get("result") or {})
        except Exception:
            return {}
        return {}

    async def refresh_runtime_state(self, *, include_screenshot: bool = False) -> dict[str, Any]:
        if self._session_info is None:
            state = {
                "connected": False,
                "runtime_mode": self.resolved_runtime_mode().value,
                "transport": self.resolved_transport().value,
            }
            self.state = state
            return state

        browser_session = self.browser_session
        previous_state = dict(getattr(self, "state", {}) or {})
        previous_interactive_elements = previous_state.get("interactive_elements")
        connected = bool(getattr(browser_session, "is_cdp_connected", False))
        if (
            not connected
            and bool(getattr(browser_session, _BROWSER_USE_OWNED_LAST_PAGE_CLOSE_ATTRIBUTE, False))
            and self._owned_runtime_process is not None
            and not _process_is_running(self._owned_runtime_process)
        ):
            self.status = ViewportSessionStatus.STOPPED
        next_state: dict[str, Any] = {
            "connected": connected,
            "runtime_mode": self.resolved_runtime_mode().value,
            "transport": self.resolved_transport().value,
            "profile_strategy": self.resolved_profile_strategy().value,
            "headed": self._resolved_headed(),
            "profile": self._resolved_profile(),
            "use_cloud": self._resolved_use_cloud(),
            # The relay endpoint of the owner's Chrome is a capability; never publish it.
            "cdp_url": None if self._resolved_user_chrome() else browser_session.cdp_url,
            **({"user_chrome": dict(self._user_chrome_state)} if self._user_chrome_state is not None else {}),
            "stealth": self._resolved_stealth_config(),
            "recording": self._resolved_recording_config(),
        }

        controller = self.dialog_controller()
        blocking_dialog = controller.blocking_dialog(
            _normalize_optional_text(getattr(browser_session, "agent_focus_target_id", None)),
        ) if controller is not None else None
        if controller is not None:
            next_state["dialogs"] = controller.pending_payload()
        if connected and blocking_dialog is not None:
            # Last line of defence for state reads: a held dialog stalls every page-thread
            # CDP call on its tab, so report the cached identity and the dialog instead.
            next_state.update(
                {
                    "current_url": previous_state.get("current_url"),
                    "current_title": previous_state.get("current_title"),
                    "interactive_elements": int(previous_interactive_elements or 0),
                    "current_target_id": _normalize_optional_text(
                        getattr(browser_session, "agent_focus_target_id", None),
                    ),
                    "dialog_pending": blocking_dialog.dialog_payload(),
                    "state_source": "cached_while_dialog_open",
                }
            )
            connected = False
        if connected:
            try:
                # Identity comes from the browser process (one round trip); numbers come
                # from the DOM probe. Browser-Use's state summary serializes the whole DOM
                # and is only worth its cost when a screenshot is actually requested.
                identity = await self.read_target_identity()
                tabs = await browser_session.get_tabs()
                next_state.update(
                    {
                        "current_url": identity.get("url"),
                        "current_title": identity.get("title"),
                        "interactive_elements": int(previous_interactive_elements or 0),
                        "tab_count": len(tabs),
                        "current_target_id": identity.get("target_id")
                        or getattr(browser_session, "agent_focus_target_id", None),
                    }
                )
                if include_screenshot:
                    summary = await browser_session.get_browser_state_summary(include_screenshot=True)
                    if summary.screenshot:
                        next_state["screenshot"] = summary.screenshot
                    next_state["current_url"] = _normalize_optional_text(summary.url) or next_state["current_url"]
                    next_state["current_title"] = _normalize_optional_text(summary.title) or next_state["current_title"]
                dom_probe = await self._read_dom_probe_safe()
                dom_url = _normalize_optional_text(dom_probe.get("url"))
                dom_title = _normalize_optional_text(dom_probe.get("title"))
                if dom_url:
                    next_state["current_url"] = dom_url
                if dom_title:
                    next_state["current_title"] = dom_title
                for source_key, target_key in (
                    ("viewportWidth", "viewport_width"),
                    ("viewportHeight", "viewport_height"),
                    ("pageWidth", "page_width"),
                    ("pageHeight", "page_height"),
                    ("scrollX", "scroll_x"),
                    ("scrollY", "scroll_y"),
                ):
                    value = _positive_int(dom_probe.get(source_key))
                    if value is not None:
                        next_state[target_key] = value
                if dom_probe.get("devicePixelRatio") is not None:
                    next_state["device_scale_factor"] = dom_probe.get("devicePixelRatio")
                interactive_count = dom_probe.get("interactiveCount")
                if interactive_count is not None:
                    next_state["interactive_elements"] = int(interactive_count or 0)
                elif _is_opaque_like_browser_url(next_state.get("current_url")) and int(next_state.get("interactive_elements") or 0) == 0:
                    snapshot_payload = await self.handle_action(
                        "snapshot",
                        {"interactive": True, "compact": True, "depth": 4, "max_chars": 6000, "refs_mode": "role"},
                    )
                    stats = snapshot_payload.get("stats") if isinstance(snapshot_payload, dict) else None
                    interactive_refs = stats.get("interactive") if isinstance(stats, dict) else None
                    if interactive_refs is None and isinstance(snapshot_payload, dict):
                        refs = snapshot_payload.get("refs")
                        if isinstance(refs, dict):
                            interactive_refs = len(refs)
                    if interactive_refs is not None:
                        next_state["interactive_elements"] = int(interactive_refs or 0)
            except Exception as exc:
                next_state["error"] = str(exc)
        # orphan_tabs records a tab a cancelled tab_new created; it must outlive the refresh.
        for key in ("network_routes", "recordings", "mouse_position", "stealth_init_script_id", "orphan_tabs"):
            if key in previous_state and key not in next_state:
                next_state[key] = previous_state[key]
        self.state = next_state
        self.updated_at = datetime.now(UTC)
        return next_state


    async def execute_browser_use_command(self, command: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        command_name = _normalize_optional_text(command)
        if command_name is None:
            raise ValueError("Browser-Use command is required")
        commands_module = import_browser_use_module("browser_use.skill_cli.commands.browser")
        supported_commands = set(getattr(commands_module, "COMMANDS"))
        if command_name not in supported_commands:
            raise ValueError(
                f"Unsupported Browser-Use command '{command_name}'. Supported commands: {sorted(supported_commands)}"
            )
        result = await getattr(commands_module, "handle")(command_name, self.session_info, dict(params or {}))
        session_cdp_url = self.browser_session.cdp_url
        if session_cdp_url:
            self.session_info.cdp_url = session_cdp_url
        await self.refresh_runtime_state()
        if isinstance(result, dict):
            return result
        return {"result": result}

    async def handle_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        normalized_action = _normalize_optional_text(action)
        if normalized_action is None:
            return {"success": False, "error": "Action is required"}

        if normalized_action == "browser_use_command":
            try:
                result = await self.execute_browser_use_command(
                    str(params.get("command") or ""),
                    params.get("params") if isinstance(params.get("params"), dict) else {},
                )
                return {
                    "success": _browser_use_result_success(result),
                    "result": result,
                    "error": result.get("error") if isinstance(result, dict) else None,
                }
            except Exception as exc:
                return {"success": False, "error": str(exc)}

        if normalized_action in {"get_state", "state"}:
            return await self.get_live_state_result()

        if normalized_action == "list_targets":
            return await self.list_targets_result()

        if normalized_action == "navigate":
            try:
                result = await self.navigate_to_url(str(params.get("url") or ""))
            except Exception as exc:
                return {"success": False, "error": str(exc)}
            return {
                "success": True,
                **result,
            }

        if normalized_action in {"go_back", "back"}:
            result = await self.execute_browser_use_command("back", {})
            return {
                "success": _browser_use_result_success(result),
                **result,
            }

        if normalized_action == "go_forward":
            await self.dispatch_browser_use_event("GoForwardEvent")
            await self.refresh_runtime_state()
            return {"success": True}

        if normalized_action == "reload":
            await self.dispatch_browser_use_event("RefreshEvent")
            await self.refresh_runtime_state()
            return {"success": True}

        if normalized_action == "screenshot":
            from kait_os_main.services.browser.runtime_adapters.browser_use_dialogs import DialogHeldError

            try:
                result = await self.capture_screenshot_artifact(full_page=bool(params.get("full", False)))
            except DialogHeldError as held:
                # Studio's live surface calls this directly: it must learn the dialog, not
                # a bare message, and it must not wait for a capture that cannot finish.
                return {"success": False, "error": str(held), **dict(held.payload)}
            except Exception as exc:
                return {
                    "success": False,
                    "error": str(exc),
                    **({"error_code": exc.error_code} if hasattr(exc, "error_code") else {}),
                    **({"recovery": exc.recovery} if hasattr(exc, "recovery") else {}),
                }
            return {
                "success": True,
                **result,
            }

        commands_module = import_browser_use_module("browser_use.skill_cli.commands.browser")
        if normalized_action in set(getattr(commands_module, "COMMANDS")):
            try:
                result = await self.execute_browser_use_command(normalized_action, dict(params))
                return {
                    "success": _browser_use_result_success(result),
                    **result,
                }
            except Exception as exc:
                return {"success": False, "error": str(exc)}

        return {"success": False, "error": f"Unsupported Browser-Use viewport action: {normalized_action}"}

    async def stream_updates(self) -> AsyncIterator[dict[str, Any]]:
        last_signature: tuple[Any, ...] | None = None
        while self.status not in {ViewportSessionStatus.STOPPED, ViewportSessionStatus.ERROR}:
            state = await self.refresh_runtime_state()
            signature = (
                state.get("connected"),
                state.get("current_url"),
                state.get("current_title"),
                state.get("tab_count"),
                state.get("interactive_elements"),
            )
            if signature != last_signature:
                last_signature = signature
                yield {
                    "type": "browser_state",
                    "data": dict(state),
                    "timestamp": self.updated_at.isoformat(),
                }
            await asyncio.sleep(1.0)
