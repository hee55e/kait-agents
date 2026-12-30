from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Any, NoReturn

from kait_os_main.contracts.device_platform import DevicePlatform

from .access import ComputerUseAccessEntry
from .errors import (
    ComputerUseContractError,
    ComputerUseErrorCode,
    ComputerUseErrorContract,
)


def _invalid(
    message: str,
    *,
    field_name: str | None = None,
    code: ComputerUseErrorCode = ComputerUseErrorCode.INVALID_INPUT,
) -> NoReturn:
    raise ComputerUseContractError(code, message, field_name=field_name)


def _identifier(value: object, *, field_name: str, maximum: int = 256) -> str:
    if not isinstance(value, str):
        _invalid(f"{field_name} must be a string", field_name=field_name)
    normalized = value.strip()
    if not normalized or normalized != value:
        _invalid(
            f"{field_name} must be non-empty without surrounding whitespace",
            field_name=field_name,
        )
    if len(normalized) > maximum or any(ord(char) < 32 for char in normalized):
        _invalid(f"{field_name} is not a bounded opaque identifier", field_name=field_name)
    return normalized


def _optional_text(value: object, *, field_name: str, maximum: int = 1_024) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        _invalid(f"{field_name} must be a string when provided", field_name=field_name)
    normalized = value.strip()
    if not normalized:
        return None
    if len(normalized) > maximum or "\x00" in normalized:
        _invalid(f"{field_name} exceeds its safe bound", field_name=field_name)
    return normalized


def _optional_pid(value: object, *, field_name: str = "pid") -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        _invalid(f"{field_name} must be a positive integer", field_name=field_name)
    return value


def _flag(value: object, *, field_name: str) -> bool:
    if not isinstance(value, bool):
        _invalid(f"{field_name} must be a boolean", field_name=field_name)
    return value


def _utc(value: datetime, *, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        _invalid(f"{field_name} must be timezone-aware", field_name=field_name)
    return value.astimezone(UTC)


class ComputerUseAction(str, Enum):
    RUN = "run"
    RESET = "reset"
    START = "start"
    STATUS = "status"
    LIST_APPS = "list_apps"
    LIST_WINDOWS = "list_windows"
    LAUNCH = "launch"
    ACTIVATE_WINDOW = "activate_window"
    OBSERVE = "observe"
    SCREEN = "screen"
    CLICK_SCREEN = "click_screen"
    CLICK = "click"
    DOUBLE_CLICK = "double_click"
    RIGHT_CLICK = "right_click"
    TYPE = "type"
    KEYPRESS = "keypress"
    HOTKEY = "hotkey"
    SCROLL = "scroll"
    DRAG = "drag"
    SET_VALUE = "set_value"
    WAIT = "wait"
    CANCEL = "cancel"
    END = "end"
    MOUSE_MOVE = "mouse_move"
    MOUSE_MOVE_RELATIVE = "mouse_move_relative"
    MOUSE_DOWN = "mouse_down"
    MOUSE_UP = "mouse_up"
    MOUSE_HOLD = "mouse_hold"
    KEY_DOWN = "key_down"
    KEY_UP = "key_up"
    HOLD_KEY = "hold_key"
    RELEASE_INPUTS = "release_inputs"
    CURSOR_POSITION = "cursor_position"
    SEQUENCE = "sequence"
    ZOOM = "zoom"
    REQUEST_ACCESS = "request_access"



COMPUTER_USE_PUBLIC_ACTIONS = frozenset(action.value for action in ComputerUseAction)
# Input, observation-bound, mutation, stop and sequence-child sets (and the
# required tier per action) are derived from the single ACTION_TRAITS table in
# ``contracts/computer_use/actions.py``; no hand-written action list lives here.


class ComputerUseRefKind(str, Enum):
    APP = "app"
    WINDOW = "window"
    ELEMENT = "element"
    OBSERVATION = "observation"
    ARTIFACT = "artifact"


class ComputerUseReceiptStatus(str, Enum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    OUTCOME_UNKNOWN = "outcome_unknown"


# The platforms Computer Use can bind, from the shared device vocabulary.
# Whether *this* host has an implementation is decided by host selection
# (services/computer_use/host_platform.py), never by this contract.
COMPUTER_USE_PLATFORMS = frozenset(
    {
        DevicePlatform.WINDOWS,
        DevicePlatform.MACOS,
        DevicePlatform.LINUX,
        DevicePlatform.ANDROID,
        DevicePlatform.IOS,
    }
)
_COMPUTER_USE_PLATFORM_NAMES = ", ".join(sorted(item.value for item in COMPUTER_USE_PLATFORMS))


@dataclass(frozen=True, slots=True)
class ComputerUseHostBinding:
    """One controllable computer and its boot epoch; refs never move across either.

    ``platform`` is required and comes from the selected host implementation;
    the contract names no default operating system.
    """

    host_id: str
    boot_id: str
    platform: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "host_id", _identifier(self.host_id, field_name="host_id"))
        object.__setattr__(self, "boot_id", _identifier(self.boot_id, field_name="boot_id"))
        raw = self.platform.value if isinstance(self.platform, DevicePlatform) else self.platform
        normalized = raw.strip().casefold() if isinstance(raw, str) else ""
        platform = next(
            (item for item in COMPUTER_USE_PLATFORMS if item.value == normalized),
            None,
        )
        if platform is None:
            _invalid(
                f"Computer Use binds only these platforms: {_COMPUTER_USE_PLATFORM_NAMES}",
                field_name="platform",
                code=ComputerUseErrorCode.UNSUPPORTED_PLATFORM,
            )
        object.__setattr__(self, "platform", platform.value)

    @property
    def scope_key(self) -> tuple[str, str]:
        return self.host_id, self.boot_id

    def to_dict(self) -> dict[str, str]:
        return {"host_id": self.host_id, "platform": self.platform}


@dataclass(frozen=True, slots=True)
class ComputerUseSessionRef:
    session_id: str
    user_id: str
    host: ComputerUseHostBinding

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "session_id", _identifier(self.session_id, field_name="session_id")
        )
        object.__setattr__(self, "user_id", _identifier(self.user_id, field_name="user_id"))
        if not isinstance(self.host, ComputerUseHostBinding):
            _invalid("host must be a ComputerUseHostBinding", field_name="host")

    @property
    def scope_key(self) -> tuple[str, str, str, str]:
        return self.user_id, self.session_id, *self.host.scope_key

    def to_dict(self) -> dict[str, Any]:
        return {"session_id": self.session_id, **self.host.to_dict()}


@dataclass(frozen=True, slots=True)
class ComputerUseOpaqueRef:
    """KAIT-issued ref; native PID/HWND/Cua ids remain behind authority state."""

    opaque_id: str
    kind: ComputerUseRefKind
    session_id: str
    host_id: str

    def __post_init__(self) -> None:
        try:
            kind = self.kind if isinstance(self.kind, ComputerUseRefKind) else ComputerUseRefKind(str(self.kind))
        except ValueError:
            _invalid(f"Unknown reference kind: {self.kind!r}", field_name="kind")
        object.__setattr__(self, "opaque_id", _identifier(self.opaque_id, field_name="opaque_id"))
        object.__setattr__(
            self, "session_id", _identifier(self.session_id, field_name="session_id")
        )
        object.__setattr__(self, "host_id", _identifier(self.host_id, field_name="host_id"))
        object.__setattr__(self, "kind", kind)

    def is_in_session(self, session: ComputerUseSessionRef) -> bool:
        return self.session_id == session.session_id and self.host_id == session.host.host_id

    def to_dict(self) -> dict[str, str]:
        return {"ref": self.opaque_id, "kind": self.kind.value}


class ComputerUseElevation(str, Enum):
    """Target privilege relative to an ordinary user process, platform-neutral."""

    NONE = "none"
    ELEVATED = "elevated"
    # Not measured (or not measurable): never treated as ``none``.
    UNKNOWN = "unknown"


def _categories(value: object) -> tuple[str, ...]:
    """Classifier category names as a sorted, de-duplicated tuple.

    Which names exist and what they mean belongs to
    ``contracts/computer_use/categories.py``; an unknown name reaches the
    policy, which treats it as ``deny``.
    """
    if value is None:
        return ()
    if isinstance(value, str) or not isinstance(value, (list, tuple, set, frozenset)):
        _invalid("categories must be an array of names", field_name="categories")
    names: set[str] = set()
    for item in value:
        name = _optional_text(item, field_name="categories", maximum=80)
        if name is None:
            _invalid("categories must not contain blank names", field_name="categories")
        names.add(name)
    if len(names) > 16:
        _invalid("categories exceeds its safe bound", field_name="categories")
    return tuple(sorted(names))


def _elevation(value: object) -> ComputerUseElevation:
    try:
        return value if isinstance(value, ComputerUseElevation) else ComputerUseElevation(str(value))
    except ValueError:
        _invalid(f"Unknown elevation: {value!r}", field_name="elevation")


def _identity_texts(descriptor: Any) -> None:
    object.__setattr__(
        descriptor, "app_id", _optional_text(descriptor.app_id, field_name="app_id", maximum=32_767)
    )
    for name in ("process_name", "display_name"):
        object.__setattr__(descriptor, name, _optional_text(getattr(descriptor, name), field_name=name))
    object.__setattr__(descriptor, "categories", _categories(descriptor.categories))
    object.__setattr__(descriptor, "elevation", _elevation(descriptor.elevation))
    object.__setattr__(descriptor, "pid", _optional_pid(descriptor.pid))


@dataclass(frozen=True, slots=True)
class AppDescriptor:
    """Platform-neutral application identity for policy evaluation.

    ``app_id`` is the platform's stable application identity (Windows image
    path or AUMID, macOS bundle id, Android package), measured by the host.
    ``categories`` are the host classifier's category names
    (``contracts/computer_use/categories.py``; empty: no category).
    ``elevation`` is the running process's privilege (``unknown`` when not
    measured or not running). ``access_granted`` says whether this session
    holds a grant for the app's measured identity (``access_mode=grant``; the
    authority computes it, False when unknown). Facts only one operating
    system has stay in that host implementation.
    """

    ref: ComputerUseOpaqueRef
    app_id: str | None = None
    process_name: str | None = None
    pid: int | None = None
    display_name: str | None = None
    categories: tuple[str, ...] = ()
    elevation: ComputerUseElevation = ComputerUseElevation.UNKNOWN
    access_granted: bool = False

    def __post_init__(self) -> None:
        if self.ref.kind is not ComputerUseRefKind.APP:
            _invalid("App descriptor requires an app ref", field_name="ref")
        _identity_texts(self)
        object.__setattr__(self, "access_granted", _flag(self.access_granted, field_name="access_granted"))


@dataclass(frozen=True, slots=True)
class SurfaceDescriptor:
    """Resolved window/control facts for protected-surface evaluation, platform-neutral.

    ``surface_class`` is an opaque platform string (a Windows window class, an
    AX role, an Android view class); ``is_secure_input`` marks the platform's
    secure input path (secure desktop, consent, logon) and ``is_locked`` a
    locked session. ``categories`` and ``command_surface`` (typed keys here
    can run a command) come from the host classifier; ``access_granted`` is
    whether this session holds a grant for the surface's app (as for
    :class:`AppDescriptor`).
    """

    ref: ComputerUseOpaqueRef
    app_ref: ComputerUseOpaqueRef | None = None
    app_id: str | None = None
    process_name: str | None = None
    pid: int | None = None
    display_name: str | None = None
    categories: tuple[str, ...] = ()
    title: str | None = None
    surface_class: str | None = None
    element_role: str | None = None
    element_name: str | None = None
    elevation: ComputerUseElevation = ComputerUseElevation.UNKNOWN
    is_secure_input: bool = False
    is_locked: bool = False
    is_password_field: bool = False
    command_surface: bool = False
    access_granted: bool = False

    def __post_init__(self) -> None:
        if self.ref.kind not in {ComputerUseRefKind.WINDOW, ComputerUseRefKind.ELEMENT}:
            _invalid("Surface descriptor requires a window or element ref", field_name="ref")
        if self.app_ref is not None:
            if self.app_ref.kind is not ComputerUseRefKind.APP:
                _invalid("app_ref must be an app ref", field_name="app_ref")
            if (
                self.app_ref.session_id != self.ref.session_id
                or self.app_ref.host_id != self.ref.host_id
            ):
                _invalid(
                    "Surface app ref is outside the surface scope",
                    field_name="app_ref",
                    code=ComputerUseErrorCode.SCOPE_MISMATCH,
                )
        _identity_texts(self)
        for name in ("title", "surface_class", "element_role", "element_name"):
            object.__setattr__(self, name, _optional_text(getattr(self, name), field_name=name))
        for name in ("is_secure_input", "is_locked", "is_password_field", "command_surface", "access_granted"):
            object.__setattr__(self, name, _flag(getattr(self, name), field_name=name))


@dataclass(frozen=True, slots=True)
class ComputerUseObservation:
    observation_id: str
    session: ComputerUseSessionRef
    window_ref: ComputerUseOpaqueRef
    captured_at: datetime
    expires_at: datetime
    width: int
    height: int
    surface: SurfaceDescriptor | None = None
    artifact: ComputerUseOpaqueRef | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "observation_id",
            _identifier(self.observation_id, field_name="observation_id", maximum=128),
        )
        if (
            self.window_ref.kind is not ComputerUseRefKind.WINDOW
            or not self.window_ref.is_in_session(self.session)
        ):
            _invalid(
                "Observation window ref is outside its session",
                field_name="window_ref",
                code=ComputerUseErrorCode.SCOPE_MISMATCH,
            )
        captured_at = _utc(self.captured_at, field_name="captured_at")
        expires_at = _utc(self.expires_at, field_name="expires_at")
        if expires_at <= captured_at:
            _invalid("expires_at must follow captured_at", field_name="expires_at")
        for name in ("width", "height"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 32_768:
                _invalid(f"{name} must be an integer in range 1..32768", field_name=name)
        if self.surface is not None:
            if (
                not self.surface.ref.is_in_session(self.session)
                or self.surface.ref.opaque_id != self.window_ref.opaque_id
            ):
                _invalid(
                    "Observation surface does not match its window",
                    field_name="surface",
                    code=ComputerUseErrorCode.SCOPE_MISMATCH,
                )
        if self.artifact is not None and (
            self.artifact.kind is not ComputerUseRefKind.ARTIFACT
            or not self.artifact.is_in_session(self.session)
        ):
            _invalid(
                "Observation artifact is outside its session",
                field_name="artifact",
                code=ComputerUseErrorCode.SCOPE_MISMATCH,
            )
        object.__setattr__(self, "captured_at", captured_at)
        object.__setattr__(self, "expires_at", expires_at)

    def is_current(self, *, at: datetime | None = None) -> bool:
        current = _utc(at or datetime.now(UTC), field_name="at")
        return self.captured_at <= current < self.expires_at

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "observation_id": self.observation_id,
            "window_ref": self.window_ref.opaque_id,
            "captured_at": self.captured_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "width": self.width,
            "height": self.height,
            "artifact": self.artifact.to_dict() if self.artifact else None,
        }
        return {key: value for key, value in payload.items() if value is not None}


@dataclass(frozen=True, slots=True)
class ComputerUseActionRequest:
    """Code orchestration or a closed native request; no raw actuator channel."""

    action: ComputerUseAction
    code: str | None = None
    timeout_ms: int | None = None
    app_ref: str | None = None

    executable_path: str | None = None
    window_ref: str | None = None
    observation_id: str | None = None
    frame_id: str | None = None
    monitor_id: str | None = None
    coordinate_space: str | None = None
    element_ref: str | None = None
    query: str | None = None
    mouse_button: str | None = None
    click_count: int | None = None
    x: int | None = None
    y: int | None = None
    dx: int | None = None
    dy: int | None = None
    from_x: int | None = None
    from_y: int | None = None
    to_x: int | None = None
    to_y: int | None = None
    text: str | None = None
    text_mode: str | None = None
    value: str | None = None
    key: str | None = None
    keys: tuple[str, ...] = ()
    direction: str | None = None
    amount: int | None = None
    scroll_by: str | None = None
    duration_ms: int | None = None
    start_minimized: bool | None = None
    delivery: str | None = None
    modifiers: tuple[str, ...] = ()
    repeat: int | None = None
    path: tuple[dict, ...] = ()
    steps: tuple[ComputerUseActionRequest, ...] = ()
    region: tuple[int, ...] = ()
    # request_access: list_apps entries (never names) and an optional reason.
    apps: tuple[ComputerUseAccessEntry, ...] = ()
    reason: str | None = None

    def __post_init__(self) -> None:
        try:
            action = self.action if isinstance(self.action, ComputerUseAction) else ComputerUseAction(str(self.action))
        except ValueError:
            _invalid(
                f"Unsupported Computer Use action: {self.action!r}",
                field_name="action",
                code=ComputerUseErrorCode.INVALID_ACTION,
            )
        for name in ("keys", "modifiers", "path", "steps", "region", "apps"):
            value = getattr(self, name)
            if not isinstance(value, (list, tuple)):
                _invalid(f"{name} must be an array", field_name=name)
            object.__setattr__(self, name, tuple(value))
        if any(not isinstance(step, ComputerUseActionRequest) for step in self.steps):
            _invalid("steps must contain typed requests", field_name="steps")
        if any(not isinstance(entry, ComputerUseAccessEntry) for entry in self.apps):
            _invalid("apps must contain typed list_apps entries", field_name="apps")
        if any(not isinstance(point, dict) for point in self.path):
            _invalid("path points must be objects", field_name="path")
        keys = self.keys
        object.__setattr__(self, "action", action)
        object.__setattr__(self, "keys", keys)

    def to_dict(self) -> dict[str, Any]:
        payload = {"action": self.action.value}
        for name in self.__dataclass_fields__:
            if name == "action":
                continue
            value = getattr(self, name)
            if name in {"keys", "modifiers", "path", "steps", "region", "apps"}:
                value = ([step.to_dict() for step in value] if name in {"steps", "apps"} else
                         [dict(point) for point in value] if name == "path" else list(value)) if value else None
            if value is not None:
                payload[name] = value
        return payload


@dataclass(frozen=True, slots=True)
class ComputerUseActionReceipt:
    receipt_id: str
    action: ComputerUseAction
    session: ComputerUseSessionRef
    status: ComputerUseReceiptStatus
    accepted_at: datetime
    completed_at: datetime | None = None
    target: ComputerUseOpaqueRef | None = None
    before_observation_id: str | None = None
    after_observation_id: str | None = None
    error: ComputerUseErrorContract | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "receipt_id", _identifier(self.receipt_id, field_name="receipt_id"))
        try:
            action = self.action if isinstance(self.action, ComputerUseAction) else ComputerUseAction(str(self.action))
            status = self.status if isinstance(self.status, ComputerUseReceiptStatus) else ComputerUseReceiptStatus(str(self.status))
        except ValueError:
            _invalid("Receipt contains an unknown action or status")
        accepted = _utc(self.accepted_at, field_name="accepted_at")
        completed = _utc(self.completed_at, field_name="completed_at") if self.completed_at else None
        if completed and completed < accepted:
            _invalid("completed_at must not precede accepted_at", field_name="completed_at")
        if self.target and not self.target.is_in_session(self.session):
            _invalid(
                "Receipt target is outside its session",
                field_name="target",
                code=ComputerUseErrorCode.SCOPE_MISMATCH,
            )
        if status is ComputerUseReceiptStatus.SUCCEEDED and self.error:
            _invalid("Succeeded receipt must not contain an error", field_name="error")
        if status in {ComputerUseReceiptStatus.FAILED, ComputerUseReceiptStatus.OUTCOME_UNKNOWN} and not self.error:
            _invalid("Non-success receipt must contain a normalized error", field_name="error")
        object.__setattr__(self, "action", action)
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "accepted_at", accepted)
        object.__setattr__(self, "completed_at", completed)

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "receipt_id": self.receipt_id,
            "action": self.action.value,
            "status": self.status.value,
            "session": self.session.to_dict(),
            "accepted_at": self.accepted_at.isoformat(),
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "target": self.target.to_dict() if self.target else None,
            "before_observation_id": self.before_observation_id,
            "after_observation_id": self.after_observation_id,
            "error": self.error.to_dict() if self.error else None,
        }
        return {key: value for key, value in payload.items() if value is not None}


ComputerUseReceipt = ComputerUseActionReceipt
