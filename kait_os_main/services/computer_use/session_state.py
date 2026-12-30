"""In-memory authority state for one host-bound Windows Computer Use session."""

from __future__ import annotations

import ctypes
import hashlib
import hmac
import json
import secrets
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Mapping, Protocol, TypedDict

from kait_os_main.contracts.computer_use.models import ComputerUseElevation

if TYPE_CHECKING:
    from .runtime_adapters.base import ComputerUseRuntimeAdapter
    from .runtime_adapters.visible_input import VisibleInputRuntime


class CoordinateFrame(TypedDict, total=False):
    """Capture geometry/provenance, with frame_id added by observation projection.

    Empty legacy frames convey no transform proof; admission remains the guard's
    responsibility. Capture and projection may supply different optional fields.
    """
    origin_x: int
    origin_y: int
    width: int
    height: int
    scale_x: float
    scale_y: float
    unit: Literal["physical_screen_px"]
    bounds_source: str
    window_ref: str
    pid: int
    window_id: int
    process_instance_id: str | None
    window_instance_id: str | None
    window_bounds: dict[str, int]
    capture_rect: list[int]
    crop: list[int]
    frame_id: str


class SessionIndicator(Protocol):
    @property
    def is_active(self) -> bool: ...
    def start(self) -> bool: ...
    def stop(self) -> bool: ...


# Ref hashing accepts nested JSON identities, not arbitrary Python objects.
IdentityValue = str | int | float | bool | None | Mapping[str, "IdentityValue"]


class ProcessIdentityError(RuntimeError):
    """A Windows process cannot be bound to a trusted creation identity."""


def resolve_windows_process_instance_id(
    pid: int,
    *,
    platform_name: str = sys.platform,
) -> str:
    """Return a PID-reuse-safe identity from the kernel's process creation FILETIME."""

    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ProcessIdentityError("Process identity requires a positive PID")
    if platform_name != "win32":
        raise ProcessIdentityError("Trusted Windows process identity is unavailable")
    from ctypes import wintypes

    class FileTime(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    file_time_pointer = ctypes.POINTER(FileTime)
    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        file_time_pointer,
        file_time_pointer,
        file_time_pointer,
        file_time_pointer,
    ]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        raise ProcessIdentityError("Windows process creation identity is inaccessible")
    creation = FileTime()
    exit_time = FileTime()
    kernel_time = FileTime()
    user_time = FileTime()
    try:
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel_time),
            ctypes.byref(user_time),
        ):
            raise ProcessIdentityError("Windows process creation identity is unavailable")
    finally:
        kernel32.CloseHandle(handle)
    ticks = (int(creation.high) << 32) | int(creation.low)
    if ticks <= 0:
        raise ProcessIdentityError("Windows process creation identity is invalid")
    return f"filetime:{ticks:016x}"


def resolve_windows_process_image_path(
    pid: int,
    *,
    platform_name: str = sys.platform,
) -> str:
    """Return the kernel-resolved executable path for a live Windows process."""

    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ProcessIdentityError("Process image identity requires a positive PID")
    if platform_name != "win32":
        raise ProcessIdentityError("Trusted Windows process image identity is unavailable")
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        raise ProcessIdentityError("Windows process image identity is inaccessible")
    capacity = wintypes.DWORD(32_768)
    buffer = ctypes.create_unicode_buffer(capacity.value)
    try:
        if not kernel32.QueryFullProcessImageNameW(
            handle,
            0,
            buffer,
            ctypes.byref(capacity),
        ):
            raise ProcessIdentityError("Windows process image identity is unavailable")
    finally:
        kernel32.CloseHandle(handle)
    resolved = buffer.value.strip()
    if not resolved:
        raise ProcessIdentityError("Windows process image identity is invalid")
    return resolved


def assert_live_windows_process_instance(pid: int, expected: str | None) -> str:
    """Resolve current creation identity and reject a missing or reused process."""

    if not expected:
        raise ProcessIdentityError("Target has no trusted process creation identity")
    current = resolve_windows_process_instance_id(pid)
    if not hmac.compare_digest(current, expected):
        raise ProcessIdentityError("Target PID now refers to a different process instance")
    return current


def _opaque_ref(prefix: str, secret: bytes, identity: Mapping[str, IdentityValue]) -> str:
    payload = json.dumps(
        identity,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    digest = hmac.new(secret, payload, hashlib.sha256).hexdigest()[:24]
    return f"{prefix}_{digest}"


@dataclass(frozen=True)
class MeasuredIdentity:
    """What the host platform itself measured about one app or window.

    Never driver-reported. ``categories`` are the neutral category names of
    ``contracts/computer_use/categories.py`` (empty: no category);
    ``command_surface`` marks a window where typed keys can run a command;
    ``elevation`` is the target's privilege (unknown when it could not be
    measured); ``secure_input`` marks the OS's own secure input path;
    ``app_id`` is the measured stable identity (image path or AUMID);
    ``surface_class`` the measured window class (None for an app or when it
    could not be read); ``hosted_pids`` the other processes whose app the
    measured window hosts and whose facts were measured with it (an
    ``ApplicationFrameHost`` frame's CoreWindow process, part of the decision
    key); ``grant_keys`` the host-normalized stable identities a grant is
    keyed by (image path and/or package identity; empty: nothing can be
    granted); ``image_path`` the measured executable path (None for a
    package-only identity); ``launch_arguments`` whether launching the app's
    catalog entry runs a command line beyond a plain executable (judged like
    typing into a terminal); ``facts`` a small record of what was measured,
    read by the decision audit (``decision_audit.target_summary``: bounded,
    the image path reduced to its file name and a digest, never the caption).
    """

    categories: frozenset[str] = frozenset()
    command_surface: bool = False
    elevation: ComputerUseElevation = ComputerUseElevation.UNKNOWN
    secure_input: bool = False
    app_id: str | None = None
    surface_class: str | None = None
    hosted_pids: frozenset[int] = frozenset()
    grant_keys: frozenset[str] = frozenset()
    image_path: str | None = None
    launch_arguments: bool = False
    # Audit record only: never part of equality (two measurements of the same
    # target are equal when every decision fact is). Read by decision_audit.
    facts: tuple[tuple[str, str], ...] = field(default=(), compare=False)

    def decision_key(self) -> tuple[object, ...]:
        """The measured facts a policy decision depends on (not the audit record)."""
        return (
            self.categories,
            self.command_surface,
            self.elevation,
            self.secure_input,
            self.app_id,
            self.surface_class,
            self.hosted_pids,
            self.grant_keys,
            self.image_path,
            self.launch_arguments,
        )


@dataclass(frozen=True)
class AppGrant:
    """One app the owner granted to a session (``access_mode=grant``).

    ``keys`` are the measured identity's ``grant_keys``; the rest is what the
    owner approved, for status and audit. A grant counts only for the AI
    instance that asked and the session's lease generation; ``policy_basis``
    is the policy snapshot it was approved under (a narrower one drops it).
    """

    keys: frozenset[str]
    display_name: str
    image_path: str | None
    category: str
    tier: str
    has_launch_args: bool
    ai_instance_id: str | None
    owner_generation: int
    granted_at: float
    policy_basis: Mapping[str, object]
    config_digest: str | None = None


@dataclass(frozen=True)
class AppBinding:
    app_ref: str
    name: str
    process_name: str
    pid: int
    running: bool
    active: bool
    launch_identity: dict[str, str] | None
    discovery_generation: int = 0
    process_instance_id: str | None = None
    # Set by the host platform after discovery; None means not measured.
    identity: MeasuredIdentity | None = None
    # A packaged app hosted by another process is scoped to this exact frame.
    # pid/process_instance_id remain the HWND owner's, never the hosted PID.
    frame_window_id: int | None = None
    # An uncatalogued executable proposal is bound to the bytes reviewed and
    # the proposing AI until request_access remeasures it. Never a grant itself.
    reviewed_executable_digest: str | None = None
    proposal_ai_instance_id: str | None = None


@dataclass(frozen=True)
class WindowBinding:
    window_ref: str
    app_ref: str | None
    pid: int
    window_id: int
    app_name: str
    process_name: str
    title: str
    bounds: dict[str, int]
    minimized: bool
    is_on_screen: bool
    discovery_generation: int = 0
    process_instance_id: str | None = None
    window_instance_id: str | None = None
    # Measured by the host platform at bind and at every preflight, never
    # taken from the driver. None means not measured: no input.
    window_class: str | None = None
    identity: MeasuredIdentity | None = None

    # Set by exact host preflight only. The Cua capture path repeats its
    # caption-dependent lookup and cannot observe a native-only root.
    native_capture_only: bool = False

    def target_identity(self) -> dict[str, IdentityValue]:
        return {
            "pid": self.pid,
            "window_id": self.window_id,
            "discovery_generation": self.discovery_generation,
            "process_instance_id": self.process_instance_id,
            "window_instance_id": self.window_instance_id,
            "bounds": dict(self.bounds),
            "minimized": self.minimized,
        }


@dataclass(frozen=True)
class ElementBinding:
    element_ref: str
    element_index: int | None
    element_token: str | None
    role: str
    label: str
    value: str | None
    frame: dict[str, int]
    # The platform reports a secure (password) field here
    # (``contracts/computer_use/sensitive_fields.is_secure_text_field``);
    # input follows ``allow_sensitive_field_input``. Never set from a label.
    secure_field: bool = False


@dataclass
class ObservationBinding:
    observation_id: str
    window_ref: str
    driver_snapshot_id: str | None
    created_monotonic: float
    captured_at_utc: datetime
    expires_at_utc: datetime
    screenshot_width: int
    screenshot_height: int
    screenshot_digest: str = ""
    coordinate_frame: CoordinateFrame = field(default_factory=dict)
    capture_path: str | None = None
    asset_ref: str | None = None
    elements: dict[str, ElementBinding] = field(default_factory=dict)

    def age_seconds(self) -> float:
        return max(0.0, time.monotonic() - self.created_monotonic)


@dataclass
class ComputerUseSession:
    user_id: str
    kait_session_id: str
    public_session_id: str
    driver_session_id: str
    adapter: ComputerUseRuntimeAdapter
    indicator: SessionIndicator

    visible_input: VisibleInputRuntime | None = None
    # Persistent code heap belongs to this exact session/AI/generation only.
    code_runtime: Any = None
    screen_surface: Any = None

    owner_id: str = ""
    owner_boot_id: str = ""
    owner_generation: int = 0
    # The host computer this session holds (host lease) and, for the busy
    # summary another session of the same user sees, which AI started it when.
    host_id: str | None = None
    ai_instance_id: str | None = None
    started_at: float = field(default_factory=time.time)
    # The release supervisor's process identity once it runs (published in
    # the ownership record before any Down, for crash recovery).
    supervisor_identity: dict[str, object] | None = None
    # Exact authority process, durably published before native activation.
    # Recovery cannot discard a live authority's pending synchronous worker.
    native_activation_owner_identity: dict[str, object] | None = None
    # Grants (access_mode=grant), keyed by one of their grant keys, and the
    # access mode of the last admitted call (status reports it).
    grants: dict[str, AppGrant] = field(default_factory=dict)
    access_mode: str | None = None
    secret: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    started_monotonic: float = field(default_factory=time.monotonic)
    active: bool = True
    cancelled: bool = False
    cancel_reason: str | None = None
    cleanup_complete: bool | None = None
    generation: int = 0
    driver_session_touched_monotonic: float = field(default_factory=time.monotonic)
    # Idle end: set from the per-call policy snapshot (``start`` and every
    # admitted non-stop action). None only for sessions built outside ``_start``.
    idle_timeout_seconds: int | None = None
    last_activity_monotonic: float = field(default_factory=time.monotonic)
    # This call's COMPUTER_USE_CONFIG snapshot (ComputerUseConnectorConfig):
    # the authority sets it for one admitted call under the user lock and
    # clears it when the call returns. Every policy decision in that call reads
    # it; outside a call it is None and nothing configurable is granted.
    call_policy: Any = None
    # The calling AI instance of that call (grants belong to the AI that asked).
    call_ai_instance_id: str | None = None
    app_discovery_generation: int = 0
    window_discovery_generation: int = 0
    apps: dict[str, AppBinding] = field(default_factory=dict)
    windows: dict[str, WindowBinding] = field(default_factory=dict)
    active_window_ref: str | None = None
    observations: dict[str, ObservationBinding] = field(default_factory=dict)
    latest_observation_by_window: dict[str, str] = field(default_factory=dict)
    seen_driver_snapshot_ids: set[str] = field(default_factory=set)
    # Managed image ids this session registered as session_scoped internal cache.
    # Declared session-scoped, so the session that created them must reclaim them;
    # nothing re-reads these files (persisted history keeps a placeholder, never the
    # asset URL), so leaving them behind only accumulated ~494MB of dead pixels.
    observation_asset_ids: set[str] = field(default_factory=set)

    def touch_driver_session(self) -> None:
        self.driver_session_touched_monotonic = time.monotonic()

    def touch_activity(self) -> None:
        self.last_activity_monotonic = time.monotonic()

    def idle_seconds(self) -> float:
        return max(0.0, time.monotonic() - self.last_activity_monotonic)

    def holds_grant(self, identity: MeasuredIdentity | None) -> bool:
        """Whether this call's AI holds a grant for a measured identity."""
        if identity is None or not identity.grant_keys:
            return False
        return any(
            grant.owner_generation == self.owner_generation
            and grant.ai_instance_id == self.call_ai_instance_id
            and bool(grant.keys & identity.grant_keys)
            for grant in self.grants.values()
        )

    def issue_app_ref(
        self,
        *,
        name: str,
        pid: int,
        discovery_generation: int | None = None,
        process_instance_id: str | None = None,
        launch_identity: dict[str, str] | None = None,
        frame_window_id: int | None = None,
        reviewed_executable_digest: str | None = None,
        proposal_ai_instance_id: str | None = None,
    ) -> str:
        return _opaque_ref(
            "app",
            self.secret,
            {
                "name": name,
                "pid": pid,
                "discovery_generation": (
                    self.app_discovery_generation
                    if discovery_generation is None
                    else discovery_generation
                ),
                "process_instance_id": process_instance_id,
                "launch_identity": launch_identity,
                **({"frame_window_id": frame_window_id} if frame_window_id is not None else {}),
                **({"reviewed_executable_digest": reviewed_executable_digest,
                    "proposal_ai_instance_id": proposal_ai_instance_id}
                   if reviewed_executable_digest is not None else {}),
            },
        )

    def issue_window_ref(
        self,
        *,
        pid: int,
        window_id: int,
        discovery_generation: int | None = None,
        process_instance_id: str | None = None,
        window_instance_id: str | None = None,
    ) -> str:
        return _opaque_ref(
            "win",
            self.secret,
            {
                "pid": pid,
                "window_id": window_id,
                "discovery_generation": (
                    self.window_discovery_generation
                    if discovery_generation is None
                    else discovery_generation
                ),
                "process_instance_id": process_instance_id,
                "window_instance_id": window_instance_id,
            },
        )

    def issue_element_ref(
        self,
        *,
        observation_id: str,
        element_index: int | None,
        element_token: str | None,
    ) -> str:
        return _opaque_ref(
            "el",
            self.secret,
            {
                "observation_id": observation_id,
                "element_index": element_index,
                "element_token": element_token,
            },
        )

    def invalidate_observations(self) -> None:
        self.observations.clear()
        self.latest_observation_by_window.clear()

    def replace_apps(
        self,
        apps: list[AppBinding],
        *,
        discovery_generation: int,
    ) -> None:
        """Atomically replace app discovery and revoke refs derived from its predecessor."""

        self.app_discovery_generation = discovery_generation
        self.window_discovery_generation += 1
        self.apps = {app.app_ref: app for app in apps}
        self.windows.clear()
        self.active_window_ref = None
        self.invalidate_observations()

    def replace_windows(
        self,
        windows: list[WindowBinding],
        *,
        discovery_generation: int,
    ) -> None:
        """Atomically replace window discovery and invalidate snapshot-scoped state."""

        self.window_discovery_generation = discovery_generation
        self.windows = {window.window_ref: window for window in windows}
        if self.active_window_ref not in self.windows:
            self.active_window_ref = windows[0].window_ref if len(windows) == 1 else None
        self.invalidate_observations()

    def cancel(self, reason: str) -> None:
        self.cancelled = True
        self.cancel_reason = reason
        self.active = False
        self.generation += 1
        self.invalidate_observations()


__all__ = [
    "AppBinding",
    "AppGrant",
    "ComputerUseSession",
    "CoordinateFrame",
    "ElementBinding",
    "MeasuredIdentity",
    "ObservationBinding",
    "ProcessIdentityError",
    "WindowBinding",
    "assert_live_windows_process_instance",
    "resolve_windows_process_image_path",
    "resolve_windows_process_instance_id",
]
