"""Structural injection seams and compiled-event/result contracts for visible input.

No runtime input or admission lives here. The compiler and checked dispatcher
share this closed event vocabulary; test doubles need no concrete inheritance.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal, NotRequired, Protocol, TypedDict

from ..session_state import ObservationBinding, WindowBinding

InputKind = Literal["key", "mouse", "unicode"]
InputKey = tuple[InputKind, int, int, int]


class InputEmitter(Protocol):
    def key_codes(self, name: str) -> tuple[int, ...]: ...
    def key_vk(self, code: int) -> int: ...
    def text_key_chords(self, text: str, window_id: int) -> tuple[tuple[int, ...], ...]: ...
    def key(self, code: int, flags: int, *, release: bool = False) -> int: ...
    def mouse(self, flags: int, data: int = 0, *, release: bool = False) -> int: ...
    def move(self, x: int, y: int) -> int: ...
    def move_relative(self, dx: int, dy: int) -> int: ...


class InputSupervisor(Protocol):
    def arm(self, kind: str, code: int, flags: int, mouse_data: int = 0,
            *, ttl_seconds: float = 120) -> str: ...
    def disarm(self, token: str) -> None: ...
    def release_all(self) -> bool: ...
    def close(self) -> bool: ...


class InputGuard(Protocol):
    restore_state: str
    activation_attempted: bool
    activation_method: str
    activation_stage: str
    def enter_restore(self) -> None: ...
    def finish_restore(self) -> bool: ...
    def enter(self) -> None: ...
    def enter_activation(self) -> tuple[int, int] | None: ...
    def activation_pending(self) -> bool: ...
    def check_activation_pending(self) -> None: ...
    def finish_activation(self) -> bool: ...
    def step(self, point: tuple[int, int] | None = None) -> None: ...
    def cursor(self) -> tuple[int, int]: ...
    def screen_point(self, x: int, y: int) -> tuple[int, int]: ...
    def key_is_down(self, vk: int) -> bool: ...
    def check_keyboard_focus(self, *, refuse_secure_field: bool = False) -> None: ...
    def close(self) -> None: ...


GuardFactory = Callable[[WindowBinding, ObservationBinding | None, Callable[[], bool]], InputGuard]


@dataclass(frozen=True, slots=True)
class Move:
    index: int
    x: int
    y: int
    starts_path_clock: bool = False


@dataclass(frozen=True, slots=True)
class RelativeMove:
    index: int
    dx: int
    dy: int


@dataclass(frozen=True, slots=True)
class Down:
    index: int
    kind: InputKind
    code: int
    flags: int
    data: int


@dataclass(frozen=True, slots=True)
class Up:
    index: int
    kind: InputKind
    code: int


@dataclass(frozen=True, slots=True)
class Wait:
    index: int
    seconds: float
    # Relative seconds still count against the request's total wait budget.
    path_offset_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class Wheel:
    index: int
    flags: int
    data: int


InputOperation = Move | RelativeMove | Down | Up | Wait | Wheel


class HeldState(TypedDict):
    kind: InputKind
    code: int
    lease_remaining_ms: int


class InputState(TypedDict):
    held_count: int
    held: list[HeldState]
    release_complete: NotRequired[bool]
    cleanup_pending: NotRequired[bool]
    cleanup_error: NotRequired[str]


class StepResult(TypedDict):
    index: int
    dispatch_state: Literal["complete"]


class CursorPosition(TypedDict, total=False):
    screen_x: int
    screen_y: int
    x: int
    y: int
    frame_id: str | None


class InputResult(TypedDict):
    ok: bool
    dispatch_state: Literal["complete", "unknown", "partial", "not_dispatched"]
    input_state: InputState
    effect_state: Literal["unverified"]
    sequence_results: list[StepResult]
    inserted_events: int
    cursor_position: NotRequired[CursorPosition]
    foreground_verified: NotRequired[bool]
    activation_method: NotRequired[str]
    activation_stage: NotRequired[str]
    cause: NotRequired[str]
    failed_step: NotRequired[int]


class RestoreResult(TypedDict):
    ok: bool
    dispatch_state: Literal["complete", "unknown", "partial", "not_dispatched"]
    restore_state: str
    input_state: InputState
    cause: NotRequired[str]
