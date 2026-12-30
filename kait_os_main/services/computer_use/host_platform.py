"""Single host-platform selection point for KAIT Computer Use.

The desktop authority obtains these host facts and host-bound runtimes (input
desktop guard, live process-instance check, window frame and capture, visible
input runtime, control indicator) from one :class:`HostPlatform` instead of
importing those Win32 functions directly. Bind-time process identity and image
path lookups still go through ``observation_projection`` outside this seam;
they move behind it in slice F.

The host also measures and classifies apps and windows
(``classify_window``/``classify_app``/``classify_executable``: categories,
command surface, elevation, secure input, measured app id and window class)
and reports a controller process's privilege (``controller_privilege``). One
discovery pass (a listing, or a launch with its polling) may share a
``new_measurement_cache()`` so each process instance and executable file is
measured once per pass; a preflight never passes one. These
are facts only; allow/deny is the neutral policy's (``policy.py`` with
``contracts/computer_use/categories.py``). The Windows facts come from
``windows_classifier.py``, never from the Cua driver's JSON. The host also
names the kind of every key chord (``classify_key_chord``: normal, a system
combination on its closed list, protected, or the secure attention sequence;
``contracts/computer_use/keys.py``), and resolves the neutral modifiers
``primary``/``meta``; Windows: ``windows_keys.py``.

Only capabilities that exist today are declared here; there are no stub
implementations for hosts that KAIT cannot control yet. An unsupported host
gets ``None`` from :func:`select_host_platform`, and the authority refuses
``start`` with ``unsupported_platform``. The selected implementation also
names the neutral platform (``device_platform``) of the authority's host
binding; without an implementation there is no host binding at all.

:class:`WindowsHostPlatform` resolves every implementation from its owning
module at call time, so module-level replacements (test monkeypatches, module
refresh) keep applying exactly as they did before this seam existed. The
Windows implementation modules keep their own fail-closed ``win32``
assertions; this module is the only place that chooses an implementation from
the platform name.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Iterable, Protocol

from kait_os_main.contracts.device_platform import DevicePlatform

from . import indicator as _indicator
from . import observation_capture as _observation_capture
from . import session_state as _session_state
from . import windows_classifier as _windows_classifier
from . import windows_desktop_guard as _windows_desktop_guard
from . import windows_keys as _windows_keys

if TYPE_CHECKING:
    from kait_os_main.contracts.computer_use.keys import ComputerUseKeyChord

    from .runtime_adapters import NormalizedRuntimeResult
    from .runtime_adapters.visible_input import VisibleInputRuntime
    from .session_state import AppBinding, CoordinateFrame, MeasuredIdentity, WindowBinding

# ``controller_privilege`` answers.
CONTROLLER_ORDINARY = "ordinary"
CONTROLLER_ELEVATED = "elevated"
CONTROLLER_UNKNOWN = "unknown"


class HostPlatform(Protocol):
    """Host facts and host-bound runtimes the Computer Use authority consumes."""

    # Interpreter platform name (``sys.platform``) this implementation runs on.
    platform: str
    # The neutral platform the authority's host binding carries.
    device_platform: ClassVar[DevicePlatform]

    def assert_default_input_desktop(self) -> None:
        """Fail closed unless the ordinary interactive input desktop is active."""

    def assert_live_process_instance(self, pid: int, expected: str | None) -> str:
        """Reject a missing or reused process; return the current instance identity."""

    def measure_window_frame(self, window: WindowBinding) -> CoordinateFrame:
        """Measure the exact physical frame of one bound window."""

    def measure_owned_foreground(self, window: WindowBinding, *, previous_owner: int | None = None) -> tuple[int | None, int | None]:
        """Read same-process native owner/related foreground facts; no input."""

    def related_window_visible(self, window: WindowBinding, related: int, *, previous_owner: int | None = None) -> bool:
        """Read visibility while the same exact native relation survives."""

    def capture_window(
        self,
        window: WindowBinding,
        *,
        accessibility_status: str,
    ) -> NormalizedRuntimeResult:
        """Capture pixels of exactly one already-authorized window."""

    def untitled_windows(self, *, pid: int | None, window_id: int | None,
                         excluded: set[int], cache: Any = None) -> list[WindowBinding]:
        """Supplement driver discovery with measured, captionless visible roots only."""

    def screen_snapshot(self):
        """Measured physical display topology and all visible native surfaces."""

    def screen_watch(self):
        """Start a revision watch; caller MUST close it (screen service owns TTL)."""

    def capture_screen_pixels(self, bounds):
        """Private raw display pixels; only screen_surface may mask/encode them."""

    def screen_window_from_point(self, x: int, y: int):
        """Measure WindowFromPoint/root, process-instance and package identity."""

    def new_visible_input_runtime(self) -> VisibleInputRuntime:
        """Create one visible input runtime for one admitted session."""

    def new_indicator(self, *, on_escape: Callable[[], None], **kwargs: Any) -> Any:
        """Create the visible, physically cancellable control indicator."""

    def new_measurement_cache(self) -> Any:
        """An opaque cache for one discovery pass (see ``classify_*``)."""

    def classify_window(self, window: WindowBinding, *, cache: Any = None) -> MeasuredIdentity:
        """Measure one bound top-level window now; never raises.

        What cannot be measured is reported as such (``unresolved``, unknown
        elevation, no window class), never guessed. ``cache`` (one discovery
        pass) spares re-measuring a process instance or executable file; the
        window's own facts are always read now.
        """

    def classify_app(self, app: AppBinding, *, thorough: bool = True, cache: Any = None) -> MeasuredIdentity:
        """Measure one discovered application (running or catalog); never raises."""

    def classify_executable(self, path: str, *, cache: Any = None) -> MeasuredIdentity:
        """Measure one executable file that is not running yet; never raises."""

    def controller_privilege(self, pid: int | None) -> str:
        """``ordinary``, ``elevated`` (admin integrity or UI access) or ``unknown``."""

    def classify_key_chord(self, keys: Iterable[str]) -> ComputerUseKeyChord:
        """The kind of one chord of key names pressed together (``+`` splits a
        name); a complete chord, so the platform's own "key alone" rules apply.
        Never raises; whether the kind may be sent is the neutral policy's."""

    def capability_summary(self) -> dict[str, object]:
        """What this host's Computer Use can do, for ``status`` (truthful, small)."""


class WindowsHostPlatform:
    """Windows host facts, delegated to the existing Win32 owner modules."""

    device_platform: ClassVar[DevicePlatform] = DevicePlatform.WINDOWS

    def __init__(self, *, platform_name: str = "win32") -> None:
        self.platform = str(platform_name)

    def assert_default_input_desktop(self) -> None:
        _windows_desktop_guard.assert_default_input_desktop(
            platform_name=self.platform,
        )

    def assert_live_process_instance(self, pid: int, expected: str | None) -> str:
        return _session_state.assert_live_windows_process_instance(pid, expected)

    def measure_window_frame(self, window: WindowBinding) -> CoordinateFrame:
        return _observation_capture.measure_window_frame(window)

    def measure_owned_foreground(self, window: WindowBinding, *, previous_owner: int | None = None) -> tuple[int | None, int | None]:
        return _observation_capture.measure_owned_foreground(window, previous_owner=previous_owner)

    def related_window_visible(self, window: WindowBinding, related: int, *, previous_owner: int | None = None) -> bool:
        return _observation_capture.related_window_visible(window, related, previous_owner=previous_owner)

    def capture_window(
        self,
        window: WindowBinding,
        *,
        accessibility_status: str,
    ) -> NormalizedRuntimeResult:
        return _observation_capture.capture_authorized_window(
            window,
            accessibility_status=accessibility_status,
        )

    def untitled_windows(self, *, pid: int | None, window_id: int | None,
                         excluded: set[int], cache: Any = None) -> list[WindowBinding]:
        from . import windows_screen
        return windows_screen.untitled_windows(self, pid=pid, window_id=window_id,
                                               excluded=excluded, cache=cache)

    def screen_snapshot(self):
        from . import windows_screen
        return windows_screen.snapshot(self)

    def screen_watch(self):
        from . import windows_screen
        return windows_screen.WindowsScreenWatch()

    def capture_screen_pixels(self, bounds):
        from . import windows_screen
        return windows_screen.capture_pixels(self, bounds)

    def screen_window_from_point(self, x: int, y: int):
        from . import windows_screen
        return windows_screen.window_from_point(self, x, y)

    def new_visible_input_runtime(self) -> VisibleInputRuntime:
        # Imported on use, as before: the actuator stack loads only when a
        # session actually needs visible input.
        from .runtime_adapters import visible_input

        return visible_input.VisibleInputRuntime()

    def new_indicator(self, *, on_escape: Callable[[], None], **kwargs: Any) -> Any:
        return _indicator.WindowsComputerUseIndicator(on_escape=on_escape, **kwargs)

    # Classification. The probe is looked up at call time (tests replace
    # ``windows_classifier.default_probe``); a probe that cannot even be
    # created leaves every fact unmeasured, which the policy refuses.

    @staticmethod
    def _probe() -> Any | None:
        try:
            return _windows_classifier.default_probe()
        except Exception:
            return None

    @staticmethod
    def _cache(cache: Any) -> Any:
        # Only the classifier's own cache type is used; anything else is none.
        return cache if isinstance(cache, _windows_classifier.MeasurementCache) else None

    def new_measurement_cache(self) -> Any:
        return _windows_classifier.MeasurementCache()

    def classify_window(self, window: WindowBinding, *, cache: Any = None) -> MeasuredIdentity:
        probe = self._probe()
        if probe is None:
            return _unmeasured()
        try:
            return _windows_classifier.classify_window(
                window.window_id, window.pid, probe, cache=self._cache(cache),
            )
        except Exception:
            return _unmeasured()

    def classify_app(self, app: AppBinding, *, thorough: bool = True, cache: Any = None) -> MeasuredIdentity:
        probe = self._probe()
        if probe is None:
            return _unmeasured()
        try:
            return _windows_classifier.classify_app(app, probe, thorough=thorough, cache=self._cache(cache))
        except Exception:
            return _unmeasured()

    def classify_executable(self, path: str, *, cache: Any = None) -> MeasuredIdentity:
        probe = self._probe()
        if probe is None:
            return _unmeasured()
        try:
            return _windows_classifier.classify_executable(path, probe, cache=self._cache(cache))
        except Exception:
            return _unmeasured()

    def controller_privilege(self, pid: int | None) -> str:
        probe = self._probe()
        if probe is None:
            return CONTROLLER_UNKNOWN
        try:
            return _windows_classifier.controller_privilege(pid, probe)
        except Exception:
            return CONTROLLER_UNKNOWN

    def classify_key_chord(self, keys: Iterable[str]) -> ComputerUseKeyChord:
        return _windows_keys.classify_key_names(keys)

    def capability_summary(self) -> dict[str, object]:
        # Real filtered display observations/point resolution now join native
        # window control. Input still goes through the same guarded actuator.
        return {
            "platform": self.device_platform.value,
            "subjects": ["window", "display"],
            "deliveries": ["visible", "background"],
            "access_modes": ["grant", "open"],
            "display_scope": True,
        }


def _unmeasured() -> MeasuredIdentity:
    from kait_os_main.contracts.computer_use.categories import UNRESOLVED_APP_CATEGORY

    return _session_state.MeasuredIdentity(categories=frozenset({UNRESOLVED_APP_CATEGORY}))


def select_host_platform(platform_name: str = sys.platform) -> HostPlatform | None:
    """Return the host implementation for ``platform_name``; never raise."""

    if platform_name == "win32":
        return WindowsHostPlatform(platform_name="win32")
    return None


__all__ = [
    "CONTROLLER_ELEVATED",
    "CONTROLLER_ORDINARY",
    "CONTROLLER_UNKNOWN",
    "HostPlatform",
    "WindowsHostPlatform",
    "select_host_platform",
]
