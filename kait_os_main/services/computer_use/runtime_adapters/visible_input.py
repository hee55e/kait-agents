"""Checked RGX input under a session-owned target guard and release supervisor.

RGX 2.1.3 supplies scan codes, INPUT builders and SendInput. KAIT owns
selection, ordered composition and accounting; no app names occur here.

Before the first event of a plan every compiled event is checked against the
target's tier (``assert_operation_tiers``) and every key Down against the key
chord rule with what the session already holds (``assert_operation_key_chords``,
classification by ``windows_keys``, decision by the neutral
``key_chord_allowed``). Every key Down also needs the keyboard focus inside the
target (``guard.check_keyboard_focus``), and, unless this call's snapshot
allows sensitive-field input, the focused window must not be a password edit
control. The emitter itself refuses a Windows key Down unless it comes through
``windows_key_down`` for an admitted chord.
"""
from __future__ import annotations

import asyncio
import importlib.metadata
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping, ParamSpec, Sequence, TypeVar

from kait_os_main.contracts.computer_use import ComputerUseActionRequest
from kait_os_main.contracts.computer_use.categories import (
    ComputerUseTierGrant,
    input_event_required_tier,
    input_event_uses_keyboard,
    request_uses_keyboard,
    required_tier_for_request,
    tier_allows,
)
from kait_os_main.contracts.computer_use.keys import ComputerUseKeyChordKind, key_chord_allowed
from ..session_state import ObservationBinding, WindowBinding
from ..windows_keys import (
    WINDOWS_KEY_SCAN_CODES,
    classify_scan_codes,
    emitter_key_name,
    is_modifier_scan_code,
)
from .visible_input_contracts import (
    CursorPosition, Down, GuardFactory, InputEmitter, InputGuard, InputKey,
    InputKind, InputOperation, InputResult, InputState, InputSupervisor,
    Move, RelativeMove, RestoreResult, StepResult, Up, Wait, Wheel,
)

P = ParamSpec("P")
T = TypeVar("T")
StepValue = str | int | float | bool | None | list["StepValue"] | dict[str, "StepValue"]


def _required(value: T | None) -> T:
    if value is None:
        raise VisibleInputError("missing_visible_action_field")
    return value


def _default(value: T | None, default: T) -> T:
    return default if value is None else value


def _path(points: Sequence[Mapping[str, StepValue]]) -> list[tuple[int, int, int]]:
    result: list[tuple[int, int, int]] = []
    for point in points:
        x, y, t = point.get("x"), point.get("y"), point.get("t_ms")
        if (isinstance(x, bool) or not isinstance(x, int)
                or isinstance(y, bool) or not isinstance(y, int)
                or isinstance(t, bool) or not isinstance(t, int)):
            raise VisibleInputError("invalid_visible_path_point")
        result.append((x, y, t))
    return result

VERSION = "2.1.3.1"
BUTTONS = {"left": (2, 4, 0, 1), "right": (8, 16, 0, 2),
           "middle": (32, 64, 0, 4), "x1": (128, 256, 1, 5), "x2": (128, 256, 2, 6)}
ALIASES = {"control": "ctrl", "control_l": "ctrlleft", "control_r": "ctrlright",
           "shift_l": "shiftleft", "shift_r": "shiftright", "alt_l": "altleft",
           "alt_r": "altright", "return": "enter", "escape": "esc", "prior": "pageup",
           "next": "pagedown", "back": "backspace", "del": "delete", "spacebar": "space",
           "lctrl": "ctrlleft", "rctrl": "ctrlright", "lshift": "shiftleft", "rshift": "shiftright",
           "lalt": "altleft", "ralt": "altright",
           "period": ".", "greater": ".", "comma": ",", "less": ",",
           "slash": "/", "question": "/", "backslash": "\\",
           "semicolon": ";", "colon": ";", "apostrophe": "'", "quotedbl": "'",
           "bracketleft": "[", "braceleft": "[", "bracketright": "]", "braceright": "]",
           "minus": "-", "underscore": "-", "equal": "=", "plus": "=",
           "grave": "`", "asciitilde": "`",
           **{f"{prefix}_{digit}": f"num{digit}" for prefix in ("kp", "numpad") for digit in range(10)},
           **{f"{prefix}_{name}": name for prefix in ("kp", "numpad")
              for name in ("add", "subtract", "multiply", "divide", "decimal")},
           "kp_enter": "numpadenter", "numpad_enter": "numpadenter"}


class VisibleInputError(RuntimeError):
    def __init__(self, cause: str, *, state: str = "not_dispatched") -> None:
        super().__init__(cause)
        self.cause, self.dispatch_state = cause, state


_BUTTON_NAMES = {spec[3]: name for name, spec in BUTTONS.items()}


def assert_request_tiers(
    steps: Sequence[ComputerUseActionRequest],
    tier: ComputerUseTierGrant,
) -> None:
    """Each step's action tier (ACTION_TRAITS, raised for modifiers/buttons)."""
    for step in steps:
        required = required_tier_for_request(step)
        granted, _category = tier.for_input(keyboard=request_uses_keyboard(step))
        if not tier_allows(granted, required):
            raise VisibleInputError(f"app_tier_insufficient:{required}")


def assert_operation_tiers(
    operations: Sequence[InputOperation],
    held: Iterable[tuple[InputKind, int]],
    tier: ComputerUseTierGrant,
) -> None:
    """Refuse the whole plan before any input if one event exceeds ``tier``.

    ``held`` is what the session already holds (earlier calls included), so a
    click tier can neither press while something is held nor move or wheel
    while a button or key is down (a drag or a chord built from primitives).
    Keyboard events use the keyboard tier (a command surface's terminal tier);
    pointer events the pointer tier. An operation kind this function does not
    know requires ``full``.
    """
    holding = set(held)
    for op in operations:
        keys = any(kind != "mouse" for kind, _ in holding)
        buttons = any(kind == "mouse" for kind, _ in holding)
        if isinstance(op, Down):
            keyboard = input_event_uses_keyboard(op.kind)
            required = input_event_required_tier(
                "down", device=op.kind, button=_BUTTON_NAMES.get(op.code) if op.kind == "mouse" else None,
                holding_keys=keys, holding_buttons=buttons,
            )
        elif isinstance(op, Up):
            keyboard, required = False, input_event_required_tier("up")
        elif isinstance(op, RelativeMove):
            keyboard, required = False, "full"
        elif isinstance(op, Move):
            keyboard, required = False, input_event_required_tier(
                "move", holding_keys=keys, holding_buttons=buttons)
        elif isinstance(op, Wheel):
            keyboard, required = False, input_event_required_tier(
                "wheel", holding_keys=keys, holding_buttons=buttons)
        elif isinstance(op, Wait):
            keyboard, required = False, input_event_required_tier("wait")
        else:
            keyboard, required = False, "full"
        granted, _category = tier.for_input(keyboard=keyboard)
        if not tier_allows(granted, required):
            raise VisibleInputError(f"app_tier_insufficient:{required}")
        if isinstance(op, Down):
            holding.add((op.kind, op.code))
        elif isinstance(op, Up):
            holding.discard((op.kind, op.code))


def assert_operation_key_chords(
    operations: Sequence[InputOperation],
    held: Iterable[tuple[InputKind, int]],
    *,
    allow_system_key_combos: bool,
    vk_of: Callable[[int], int] | None = None,
) -> frozenset[int]:
    """Judge every key Down of the plan before any input is sent.

    Each key Down is classified with every key held right after it, the
    session's earlier calls included (``key_down`` Alt, then ``keypress`` Tab
    is Alt+Tab), and decided by the neutral rule: ordinary chords pass, the
    host's closed list only with ``allow_system_key_combos``, protected chords
    and the secure attention sequence never. The Windows key acts when it is
    released with nothing else pressed (Start): a plan that does that, or that
    ends with the Windows key still held (a later call could), is refused, and
    so is text typed while it is held. Returns the positions of the Windows-key
    Downs the plan may send (the only ones the emitter accepts).
    """
    holding = {code for kind, code in held if kind == "key"}
    # A plan never ends with the Windows key held, so one held before this plan
    # does not occur; it is not guessed to be alone.
    accompanied = bool(holding & WINDOWS_KEY_SCAN_CODES)
    admitted: set[int] = set()
    for position, op in enumerate(operations):
        if isinstance(op, Down) and op.kind == "unicode":
            if holding & WINDOWS_KEY_SCAN_CODES:
                raise VisibleInputError("protected_key_chord")
        elif isinstance(op, Down) and op.kind == "key":
            chord = classify_scan_codes(holding | {op.code}, vk_of=vk_of)
            if not key_chord_allowed(chord.kind, allow_system_key_combos):
                raise VisibleInputError(
                    "system_key_combo_not_allowed"
                    if chord.kind is ComputerUseKeyChordKind.SYSTEM_COMBO
                    else "protected_key_chord"
                )
            windows_held = bool(holding & WINDOWS_KEY_SCAN_CODES)
            if op.code in WINDOWS_KEY_SCAN_CODES:
                admitted.add(position)
                if not windows_held:
                    accompanied = False
            elif windows_held and not is_modifier_scan_code(op.code):
                accompanied = True
            holding.add(op.code)
        elif isinstance(op, Up) and op.kind == "key":
            holding.discard(op.code)
            if (
                op.code in WINDOWS_KEY_SCAN_CODES
                and not holding & WINDOWS_KEY_SCAN_CODES
                and not accompanied
            ):
                raise VisibleInputError("protected_key_chord")
    if holding & WINDOWS_KEY_SCAN_CODES:
        raise VisibleInputError("protected_key_chord")
    return frozenset(admitted)


@dataclass
class HeldInput:
    token: str
    kind: InputKind
    code: int
    flags: int
    mouse_data: int
    deadline: float


class RgxEmitter:
    """The sole normal SendInput boundary; high-level ACK-discarding APIs unused."""
    def __init__(self) -> None:
        if importlib.metadata.version("pydirectinput-rgx") != VERSION:
            raise VisibleInputError("visible_input_dependency_version_mismatch")
        import pydirectinput as rgx
        self.rgx = rgx

    def key_codes(self, name: str) -> tuple[int, ...]:
        # Keysyms identify physical keys; shifted punctuation still needs an
        # explicit Shift modifier, and keypad keys retain distinct scan codes.
        # The neutral primary/meta and every Windows-key spelling resolve
        # through the Windows key owner. Whether a chord may be sent is
        # decided before the plan runs (assert_operation_key_chords), and a
        # Windows-key Down only leaves through windows_key_down().
        name = emitter_key_name(name)
        name = ALIASES.get(name, name)
        raw = self.rgx.KEYBOARD_MAPPING.get(name)
        if raw is None:
            raise VisibleInputError("unsupported_key:" + name)
        # Upstream sequences (e.g. Pause) represent physical scan sequences.
        codes = (raw,) if isinstance(raw, int) else tuple(raw)
        if any(code > 0xFFFF for code in codes):
            raise VisibleInputError("shifted_character_requires_explicit_modifier")
        return codes

    def key_vk(self, code: int) -> int:
        return int(self.rgx._MapVirtualKeyW(code, 3))

    def text_key_chords(self, text: str, window_id: int) -> tuple[tuple[int, ...], ...]:
        """Plan literal text for the target layout; never dispatch or fall back.

        Raw-input applications can ignore VK_PACKET. This explicit alternative
        reuses the checked scan-code/release path and does not touch clipboard.
        Unrepresentable characters reject the whole plan before any input.
        """
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetKeyboardLayout.argtypes = [wintypes.DWORD]
        user32.GetKeyboardLayout.restype = wintypes.HANDLE
        user32.VkKeyScanExW.argtypes = [wintypes.WCHAR, wintypes.HANDLE]
        user32.VkKeyScanExW.restype = ctypes.c_short
        user32.MapVirtualKeyExW.argtypes = [wintypes.UINT, wintypes.UINT, wintypes.HANDLE]
        user32.MapVirtualKeyExW.restype = wintypes.UINT
        thread = user32.GetWindowThreadProcessId(window_id, None)
        if not thread:
            raise VisibleInputError("physical_text_target_missing")
        layout = user32.GetKeyboardLayout(thread)
        caps = bool(user32.GetKeyState(0x14) & 1)
        chords = []
        for char in text:
            if ord(char) < 32 or ord(char) > 0xFFFF:
                raise VisibleInputError("text_not_representable_in_target_layout")
            mapping = user32.VkKeyScanExW(char, layout)
            if mapping == -1 or ((mapping >> 8) & ~7):
                raise VisibleInputError("text_not_representable_in_target_layout")
            vk, modifiers = mapping & 255, (mapping >> 8) & 7
            if caps and char.isalpha() and not modifiers & 6:
                modifiers ^= 1
            codes = []
            for bit, modifier_vk in ((1, 0xA0), (2, 0xA2), (4, 0xA4)):
                if modifiers & bit:
                    codes.append(int(user32.MapVirtualKeyExW(modifier_vk, 4, layout)))
            codes.append(int(user32.MapVirtualKeyExW(vk, 4, layout)))
            if not all(codes) or any(code in WINDOWS_KEY_SCAN_CODES for code in codes):
                raise VisibleInputError("text_not_representable_in_target_layout")
            chords.append(tuple(codes))
        return tuple(chords)

    def key(self, code: int, flags: int, *, release: bool = False) -> int:
        if not release:
            if code in WINDOWS_KEY_SCAN_CODES:
                # Defense in depth, no policy here: a Windows-key Down only
                # goes out through windows_key_down() for an admitted chord.
                raise VisibleInputError("protected_key")
            self.rgx._failSafeCheck()
        return int(self.rgx._send_input(self.rgx._create_keyboard_input(wScan=code, dwFlags=flags)))

    def windows_key_down(self, code: int, flags: int) -> int:
        """The Windows-key Down of a chord the runtime admitted before the plan
        ran (the host's closed list, allowed by the owner). Nothing else."""
        if code not in WINDOWS_KEY_SCAN_CODES:
            raise VisibleInputError("protected_key")
        self.rgx._failSafeCheck()
        return int(self.rgx._send_input(self.rgx._create_keyboard_input(wScan=code, dwFlags=flags)))

    def mouse(self, flags: int, data: int = 0, *, release: bool = False) -> int:
        if not release:
            self.rgx._failSafeCheck()
        return int(self.rgx._send_input(self.rgx._create_mouse_input(mouseData=data, dwFlags=flags)))

    def move(self, x: int, y: int) -> int:
        self.rgx._failSafeCheck()
        nx, ny = self.rgx._to_windows_coordinates(x, y, virtual=True)
        return int(self.rgx._send_input(self.rgx._create_mouse_input(dx=nx, dy=ny, dwFlags=0xC001)))

    def move_relative(self, dx: int, dy: int) -> int:
        """Relative mouse counts for pointer-lock apps; never absolute pixels."""
        self.rgx._failSafeCheck()
        return int(self.rgx._send_input(self.rgx._create_mouse_input(dx=dx, dy=dy, dwFlags=0x0001)))


class VisibleInputRuntime:
    """One instance per admitted ComputerUseSession, never a global desktop API."""
    def __init__(self, *, emitter: InputEmitter | None = None, supervisor: InputSupervisor | None = None,
                 guard_factory: GuardFactory | None = None) -> None:
        self.emitter = emitter or RgxEmitter()
        if supervisor is None:
            from ..input_release_supervisor import ReleaseSupervisor
            supervisor = ReleaseSupervisor()
        if guard_factory is None:
            from ..visible_input_guard import VisibleInputGuard
            guard_factory = VisibleInputGuard
        self.supervisor = supervisor
        self.guard_factory = guard_factory
        self.guard: InputGuard | None = None
        self.window_identity: tuple[int, int, str | None] | None = None
        self._coordinate_transform: tuple[object, ...] | None = None
        self.held: dict[tuple[InputKind, int], HeldInput] = {}
        self.inserted = 0
        self.possible = False
        self.deadline = 0.0
        self.hold_ttl = 120.0
        self._hold_monitor: asyncio.Task[None] | None = None
        self.hold_failure: str | None = None
        self._release_pending = False
        self._guard_cleanup_error: str | None = None
        # This call's sensitive-field decision (set by execute; closed until then).
        self._refuse_secure_field = True

    def state(self) -> InputState:
        state: InputState = {"held_count": len(self.held), "held": [
            {"kind": h.kind, "code": h.code, "lease_remaining_ms": max(0, int((h.deadline-time.monotonic())*1000))}
            for h in self.held.values()],
            "cleanup_pending": self._release_pending or self._guard_cleanup_error is not None}
        if self._guard_cleanup_error is not None:
            state["cleanup_error"] = self._guard_cleanup_error
        return state

    def _close_guard(self) -> bool:
        if self.held:
            return False
        if self.guard is not None:
            try:
                self.guard.close()
            except Exception as exc:
                # Keep the exact guard so failed hook/DPI cleanup can be retried.
                self._guard_cleanup_error = f"{type(exc).__name__}: {exc}"[:120]
                return False
        self.guard = None
        self._guard_cleanup_error = None
        return True

    def _check(self, point: tuple[int, int] | None = None) -> None:
        if time.monotonic() > self.deadline:
            raise VisibleInputError("sequence_deadline_exceeded")
        if any(h.deadline <= time.monotonic() for h in self.held.values()):
            raise VisibleInputError("held_input_lease_expired")
        proof = getattr(self,'_before_event',None)
        if proof is not None:
            proof()  # Request-scoped intent, then the ordinary final native fence.
        _required(self.guard).step(point=point)

    def _checked(self, inserted: int) -> None:
        if inserted == 1:
            self.inserted += 1
            return
        self.possible = inserted != 0
        raise VisibleInputError("send_input_incomplete", state="unknown" if self.possible else "not_dispatched")

    def _emit(self, function: Callable[P, int], *args: P.args, **kwargs: P.kwargs) -> None:
        self.possible = True
        self._checked(function(*args, **kwargs))
        self.possible = False

    def _down(self, kind: InputKind, code: int, flags: int, data: int = 0, *,
              windows_key: bool = False) -> None:
        self._check()
        ident = (kind, code)
        if ident in self.held:
            raise VisibleInputError("duplicate_down")
        if kind != "mouse":
            # Keys (and text) go to the foreground thread's keyboard focus,
            # which must be inside the target, checked before every key Down;
            # a focused password edit too unless sensitive input is allowed.
            if self._refuse_secure_field:
                _required(self.guard).check_keyboard_focus(refuse_secure_field=True)
            else:
                _required(self.guard).check_keyboard_focus()
        vk = code if kind == "mouse" else self.emitter.key_vk(code)
        if kind != "unicode" and vk and _required(self.guard).key_is_down(vk):
            raise VisibleInputError("preexisting_physical_input")
        ttl = self.hold_ttl
        up_flags = flags | 2 if kind != "mouse" else flags
        down_flags = {4: 2, 16: 8, 64: 32, 256: 128}[flags] if kind == "mouse" else flags
        token = self.supervisor.arm(kind=kind, code=0 if kind == "mouse" else code,
                                    flags=down_flags, mouse_data=data, ttl_seconds=ttl)
        self.held[ident] = HeldInput(token, kind, code, up_flags, data, time.monotonic()+ttl)
        self._check(_required(self.guard).cursor() if kind == "mouse" else None)
        # Ledger is armed before the down. Any exception is possibly inserted.
        self.possible = True
        if kind == "mouse":
            down_flags = {4: 2, 16: 8, 64: 32, 256: 128}[flags]
            count = self.emitter.mouse(down_flags, data)
        elif windows_key:
            count = self.emitter.windows_key_down(code, flags)
        else:
            count = self.emitter.key(code, flags)
        self._checked(count)
        self.possible = False

    def _up(self, kind: InputKind, code: int) -> None:
        held = self.held.get((kind, code))
        if held is None:
            return  # Idempotent release; never touch another actor's input.
        # No focus/hit-test requirement for release, but never cross secure desktop.
        from ..windows_desktop_guard import assert_default_input_desktop
        if isinstance(self.emitter, RgxEmitter):
            assert_default_input_desktop()
        if kind == "mouse":
            self._emit(self.emitter.mouse, held.flags, held.mouse_data, release=True)
        else:
            self._emit(self.emitter.key, code, held.flags, release=True)
        self.supervisor.disarm(held.token)
        del self.held[(kind, code)]

    def _stop_hold_monitor(self) -> None:
        task, self._hold_monitor = self._hold_monitor, None
        if task is not None:
            try:
                current = asyncio.current_task()
            except RuntimeError:
                current = None
            if task is not current:
                task.cancel()

    async def _watch_held_inputs(self) -> None:
        try:
            while self.held:
                await asyncio.sleep(0.025)
                self._check()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            self.hold_failure = str(exc)
            self.release_all()

    def release_all(self) -> bool:
        self._stop_hold_monitor()
        try:
            complete = bool(self.supervisor.release_all())
        except Exception:
            complete = False
        self._release_pending = not complete
        if complete:
            self.held.clear()
        guard_closed = self._close_guard() if not self.held else False
        return complete and guard_closed

    def release_mouse(self, button: str = "left") -> bool:
        """Release one session-held mouse button; never another actor's input."""
        self._up("mouse", BUTTONS[button][3])
        return self.close_guard_if_idle()

    def release_key(self, name: str) -> bool:
        """Release every scan code of one session-held key, last code first."""
        for code in reversed(self.emitter.key_codes(name)):
            self._up("key", code)
        return self.close_guard_if_idle()

    def supervisor_identity(self) -> dict | None:
        """Start the release supervisor before any Down and return its process
        identity (None: a supervisor with no process of its own, a test
        double). Raises when the supervisor cannot start (do not dispatch)."""
        identify = getattr(self.supervisor, "process_identity", None)
        return identify() if callable(identify) else None

    def close_guard_if_idle(self) -> bool:
        """Close the input guard once nothing is held (retries a failed close)."""
        if self.held or self.guard is None:
            return True
        return self._close_guard()

    def close(self) -> bool:
        self.release_all()
        try:
            closed = bool(self.supervisor.close())
        except Exception:
            closed = False
        if closed:
            # A successful supervisor close ACK also proves release, including
            # a retry after the supervisor has already ended.
            self.held.clear()
        self._release_pending = not closed
        guard_closed = self._close_guard() if not self.held else False
        return closed and guard_closed

    def _key(self, name: str) -> list[InputKey]:
        return [("key", c, 8 | (1 if c >= 0xE000 else 0), 0) for c in self.emitter.key_codes(name)]

    def compile(self, requests: Sequence[ComputerUseActionRequest | Mapping[str, StepValue]], *, window_id: int | None = None) -> list[InputOperation]:
        """Prevalidate a whole sequence before any native input is issued."""
        operations: list[InputOperation] = []
        simulated = set(self.held)
        def add(operation: InputOperation) -> None:
            operations.append(operation)
            if len(operations) > 100000:
                raise VisibleInputError("input_event_budget_exceeded")
        def down(index: int, k: InputKey) -> None:
            ident = (k[0], k[1])
            if ident in simulated:
                raise VisibleInputError("duplicate_down")
            # Chords built across calls (secure attention, system keys) are
            # judged on the finished plan: assert_operation_key_chords.
            simulated.add(ident)
            add(Down(index, *k))
        def up(index: int, k: InputKey) -> None:
            simulated.discard((k[0], k[1]))
            add(Up(index, k[0], k[1]))
        for index, request in enumerate(requests):
            if isinstance(request, ComputerUseActionRequest):
                r = request
            else:
                from ..policy import validate_request
                action_name = request.get("action")
                if not isinstance(action_name, str):
                    raise VisibleInputError("missing_visible_action")
                r = validate_request(action_name, {k: v for k, v in request.items() if k != "action"})
            action = r.action.value
            if r.delivery == "background":
                raise VisibleInputError("background_step_in_visible_sequence")
            if action == "scroll" and r.scroll_by == "page":
                raise VisibleInputError("visible_wheel_uses_line_ticks_use_exact_uia_for_pages")
            scoped: list[InputKey] = []
            for modifier in r.modifiers:
                for k in self._key(modifier):
                    if (k[0], k[1]) not in simulated:
                        down(index, k); scoped.append(k)
            if action in {"mouse_move", "mouse_down", "mouse_hold", "click", "double_click", "right_click", "scroll", "type"} and r.x is not None:
                add(Move(index, r.x, _required(r.y)))
            if action in {"mouse_down", "mouse_up", "mouse_hold", "click", "double_click", "right_click", "drag"}:
                button = "right" if action == "right_click" else _default(r.mouse_button, "left")
                if button not in BUTTONS:
                    raise VisibleInputError("unsupported_mouse_button")
                _, upflag, data, vk = BUTTONS[button]
                k = ("mouse", vk, upflag, data)
                if action == "drag":
                    path = _path(r.path) or [(_required(r.from_x), _required(r.from_y), 0),
                        (_required(r.to_x), _required(r.to_y), _default(r.duration_ms, 500))]
                    add(Move(index, path[0][0], path[0][1]))
                    down(index, k)
                    for a, b in zip(path, path[1:]):
                        duration = b[2] - a[2]
                        count = max(1, min(1000, (duration+15)//16))
                        for n in range(1, count+1):
                            add(Wait(index, duration/count/1000, (a[2] + duration*n/count)/1000))
                            add(Move(index, round(a[0]+(b[0]-a[0])*n/count), round(a[1]+(b[1]-a[1])*n/count)))
                    up(index, k)
                elif action == "mouse_up":
                    up(index, k)
                elif action == "mouse_down":
                    down(index, k)
                else:
                    count = 2 if action == "double_click" else _default(r.click_count, 1)
                    for click_index in range(count):
                        down(index, k)
                        add(Wait(index, _default(r.duration_ms, 40)/1000 if action == "mouse_hold" else 0.035))
                        up(index, k)
                        # Inter-click spacing only. A post-final wait can see
                        # a successfully closed modal and misreport all five
                        # completed double-click events as partial dispatch.
                        if click_index + 1 < count: add(Wait(index, 0.045))
            elif action in {"key_down", "key_up", "hold_key", "keypress", "hotkey"}:
                names = r.keys or _default(r.key, "").split("+")
                keys = [k for name in names for k in self._key(name)]
                for _ in range(_default(r.repeat, 1)):
                    if action == "key_up":
                        for k in reversed(keys): up(index, k)
                    elif action == "key_down":
                        for k in keys: down(index, k)
                    else:
                        added: list[InputKey] = []
                        for k in keys:
                            if (k[0], k[1]) not in simulated: down(index, k); added.append(k)
                        add(Wait(index, _default(r.duration_ms, 35)/1000 if action == "hold_key" else 0.035))
                        for k in reversed(added): up(index, k)
            elif action == "scroll":
                direction, amount = _required(r.direction), _default(r.amount, 1)
                add(Wheel(index, 0x1000 if direction in {"left", "right"} else 0x800,
                          amount * 120 * (-1 if direction in {"down", "left"} else 1)))
            elif action == "type":
                if r.x is not None:
                    # Moving the pointer does not focus an edit control. This
                    # includes fresh element targets converted by the authority.
                    k = ("mouse", 1, 4, 0)
                    down(index, k)
                    add(Wait(index, 0.035))
                    up(index, k)
                if r.text_mode == "physical":
                    if any(kind == "key" for kind, _ in simulated):
                        raise VisibleInputError("physical_text_requires_released_keys")
                    for chord in self.emitter.text_key_chords(_required(r.text), _required(window_id)):
                        keys = [("key", code, 8 | (1 if code >= 0xE000 else 0), 0) for code in chord]
                        for k in keys:
                            down(index, k)
                        add(Wait(index, 0.01))
                        for k in reversed(keys):
                            up(index, k)
                else:
                    # VK_PACKET with U+000A is not an Enter key: modern
                    # editors can acknowledge insertion yet silently drop it.
                    # Normalize line endings once, then use the same supervised
                    # scan-code path as an explicit Enter. Other UTF-16 units
                    # (including surrogate pairs) retain literal Unicode input.
                    text = _required(r.text).replace("\r\n", "\n").replace("\r", "\n")
                    encoded = text.encode("utf-16-le")
                    for n in range(0, len(encoded), 2):
                        code = int.from_bytes(encoded[n:n+2], "little")
                        if code == 10:
                            for k in self._key("enter"):
                                down(index, k); up(index, k)
                        else:
                            k = ("unicode", code, 4, 0)
                            down(index, k); up(index, k)
            elif action == "wait":
                add(Wait(index, _default(r.duration_ms, 1000)/1000))
            elif action == "release_inputs":
                for kind, code in list(simulated): add(Up(index, kind, code))
                simulated.clear()
            elif action == "mouse_move_relative":
                add(RelativeMove(index, _required(r.dx), _required(r.dy)))
            elif action == "mouse_move":
                path = _path(r.path)
                for n, point in enumerate(path):
                    if n: add(Wait(index, (point[2]-path[n-1][2])/1000, point[2]/1000))
                    add(Move(index, point[0], point[1], starts_path_clock=n == 0))
                if r.duration_ms: add(Wait(index, r.duration_ms/1000))
            elif action != "cursor_position":
                raise VisibleInputError("unsupported_visible_action:" + action)
            for k in reversed(scoped): up(index, k)
        if sum(op.seconds for op in operations if isinstance(op, Wait)) > 300:
            raise VisibleInputError("sequence_duration_exceeded")
        return operations

    async def restore_minimized(self, window: WindowBinding,
                                cancelled: Callable[[], bool]) -> RestoreResult:
        """Explicit activation preparation, with one async native request only.

        No emitter or screenshot is used. Keep partial hook cleanup on this
        session's existing guard owner; no detached native restore worker.
        """
        restore_state = "not_dispatched"
        restore_guard = None
        ok = False
        cause = "window_restore_pending"
        try:
            if not self.release_all():
                raise VisibleInputError("input_release_pending")
            restore_guard = self.guard_factory(window, None, cancelled)
            self.guard = restore_guard
            self.guard.enter_restore()
            deadline = time.monotonic() + 2.0
            while True:
                if self.guard.finish_restore():
                    ok = True
                    break
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(0.025)
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                raise
            cause = getattr(exc, "cause", str(exc))
        finally:
            if restore_guard is not None:
                restore_state = restore_guard.restore_state
                self._close_guard()
        state = self.state()
        if state.get("cleanup_pending"):
            ok, cause = False, "input_cleanup_pending"
        result: RestoreResult = {
            "ok": ok, "restore_state": restore_state,
            "dispatch_state": ("unknown" if restore_state == "pending" else
                ("complete" if ok else "partial") if restore_state == "complete" else "not_dispatched"),
            "input_state": state,
        }
        if not ok:
            result["cause"] = cause
        return result

    async def activate(self, window: WindowBinding, observation: ObservationBinding,
                       cancelled: Callable[[], bool]) -> InputResult:
        """Explicit exact-window selection with checked caption fallback; never replay."""
        dispatch_complete = False
        activation_guard = None
        self.inserted, self.possible = 0, False
        self._stop_hold_monitor()
        try:
            if not self.release_all():
                raise VisibleInputError("input_release_pending")
            self.deadline = time.monotonic() + 5
            self.hold_ttl = 5
            self.guard = self.guard_factory(window, observation, cancelled)
            activation_guard = self.guard
            point = self.guard.enter_activation()
            while self.guard.activation_pending():
                if time.monotonic() > self.deadline:
                    raise VisibleInputError("activation_deadline_exceeded")
                self.guard.check_activation_pending()
                await asyncio.sleep(0.01)
            if time.monotonic() > self.deadline:
                raise VisibleInputError("activation_deadline_exceeded")
            if point is not None:
                self._check(point)
                self._emit(self.emitter.move, *point)
                self._check(point)
                self._down("mouse", 1, 4)
                try:
                    await asyncio.sleep(0.035)
                finally:
                    self._up("mouse", 1)
                dispatch_complete = True
            verified = self.guard.finish_activation()
            dispatch_complete = True
            result: InputResult = {
                "ok": verified, "dispatch_state": "complete", "input_state": self.state(),
                "effect_state": "unverified", "sequence_results": [],
                "foreground_verified": verified, "inserted_events": self.inserted,
                "activation_method": activation_guard.activation_method,
                "activation_stage": activation_guard.activation_stage,
            }
            if not verified:
                result["cause"] = "window_selection_did_not_activate_target"
        except BaseException as exc:
            possible = self.possible or (activation_guard is not None and activation_guard.activation_attempted)
            method = activation_guard.activation_method if activation_guard is not None else "none"
            stage = activation_guard.activation_stage if activation_guard is not None else "not_started"
            released = self.release_all()
            if isinstance(exc, asyncio.CancelledError):
                raise
            result = {"ok": False, "dispatch_state": "complete" if dispatch_complete else (
                        "unknown" if possible else ("partial" if self.inserted else "not_dispatched")),
                    "input_state": {**self.state(), "release_complete": released},
                    "effect_state": "unverified", "sequence_results": [], "inserted_events": self.inserted,
                    "foreground_verified": False, "activation_method": method, "activation_stage": stage,
                    "cause": getattr(exc, "cause", str(exc))}
        finally:
            if self.guard is not None and not self.held:
                self._close_guard()
        result["input_state"] = {**result["input_state"], **self.state()}
        if result["input_state"].get("cleanup_pending"):
            result["ok"] = False
            result.setdefault("cause", "input_cleanup_pending")
        return result

    async def execute(self, request: ComputerUseActionRequest, window: WindowBinding, observation: ObservationBinding,
                      cancelled: Callable[[], bool], *, tier: ComputerUseTierGrant | None = None,
                      system_key_combos: bool | None = None,
                      sensitive_field_input: bool | None = None,
                      before_event: Callable[[], None] | None = None) -> InputResult:
        """Dispatch one admitted request. ``tier`` is the target's grant from the
        authority; every compiled event is checked against it before the first
        one is sent (None only for callers outside the authority's admission).
        ``system_key_combos`` is this call's ``allow_system_key_combos``; only a
        real True opens the host's closed list, and every key Down is judged
        with the keys the session already holds. ``sensitive_field_input`` is
        this call's ``allow_sensitive_field_input``; anything but a real True
        makes every key Down refuse a focused password edit control."""
        self._refuse_secure_field = sensitive_field_input is not True
        self._before_event = before_event
        self.inserted, self.possible = 0, False
        self._stop_hold_monitor()
        steps = list(request.steps) if request.action.value == "sequence" else [request]
        results: list[StepResult] = []
        completed_index = -1
        try:
            if self._release_pending or self._guard_cleanup_error is not None:
                if not self.release_all():
                    raise VisibleInputError("input_cleanup_pending")
            operations = self.compile(steps, window_id=window.window_id)
            if tier is not None:
                assert_request_tiers(steps, tier)
                assert_operation_tiers(operations, self.held, tier)
            windows_key_downs = assert_operation_key_chords(
                operations, self.held,
                allow_system_key_combos=system_key_combos is True,
                vk_of=self.emitter.key_vk,
            )
            self.deadline = time.monotonic() + 300
            self.hold_ttl = min(300.0, max(120.0,
                sum(op.seconds for op in operations if isinstance(op, Wait)) + 2.0))
            if self.hold_failure is not None:
                cause, self.hold_failure = self.hold_failure, None
                raise VisibleInputError("held_input_interrupted:" + cause)
            identity = (window.pid, window.window_id, window.process_instance_id)
            transform = tuple(observation.coordinate_frame.get(key) for key in (
                "origin_x", "origin_y", "scale_x", "scale_y", "width", "height"))
            if self.guard is not None and self.held and transform != self._coordinate_transform:
                raise VisibleInputError("held_input_coordinate_frame_changed")
            if self.guard is not None and identity != self.window_identity:
                if self.held:
                    raise VisibleInputError("held_input_target_change")
                if not self._close_guard():
                    raise VisibleInputError("input_cleanup_pending")
            if self.guard is None:
                self.guard = self.guard_factory(window, observation, cancelled)
                self.guard.enter()
                self.window_identity = identity
                self._coordinate_transform = transform
            last_yield = 0
            path_started_at: float | None = None
            for operation_index, op in enumerate(operations):
                index = op.index
                if index != completed_index:
                    path_started_at = None
                if isinstance(op, Wait) and op.path_offset_seconds is not None and path_started_at is None:
                    # Drag's first timed wait follows its positioning move and owned Down.
                    path_started_at = time.monotonic()
                # Literal typing has no Wait operations. Give cancellation and
                # owner keepalive callbacks a bounded turn between input pairs.
                if operation_index - last_yield >= 32 and not isinstance(op, Up):
                    await asyncio.sleep(0)
                    last_yield = operation_index
                if index != completed_index:
                    if completed_index >= 0: results.append({"index": completed_index, "dispatch_state": "complete"})
                    completed_index = index
                terminal_key_release = (
                    isinstance(op, Wait)
                    and request.action.value in {"keypress", "hotkey"}
                    and all(isinstance(rest, Up) for rest in operations[operation_index + 1:])
                )
                def check_wait_target():
                    try:
                        self._check()
                    except Exception as exc:
                        # Enter/Escape may close a dialog on key-down. Only
                        # owned key releases remain; do not label the dispatched
                        # gesture partial because its default dwell lost HWND.
                        if (terminal_key_release and getattr(exc, "cause", "")
                                in {"target missing, hidden, or minimized", "target window is minimized",
                                    "target_window_destroyed"}):
                            return False
                        raise
                    return True
                if not isinstance(op, Up) and not terminal_key_release:
                    self._check()
                if isinstance(op, Wait):
                    until = (time.monotonic() + op.seconds if op.path_offset_seconds is None
                             else _required(path_started_at) + op.path_offset_seconds)
                    # Check after the final wake too, before reporting completion.
                    while check_wait_target():
                        remaining = until - time.monotonic()
                        if remaining <= 0:
                            break
                        await asyncio.sleep(min(0.025, remaining))
                elif isinstance(op, RelativeMove):
                    # Pointer-lock normally confines the cursor. Preserve the
                    # same exact foreground/capture/interference guard and
                    # require the current pointer to belong to the target.
                    self._check(self.guard.cursor())
                    self._emit(self.emitter.move_relative, op.dx, op.dy)
                elif isinstance(op, Move):
                    point = self.guard.screen_point(op.x, op.y)
                    self._check(point)
                    if op.starts_path_clock:
                        path_started_at = time.monotonic()
                    self._emit(self.emitter.move, *point)
                elif isinstance(op, Down):
                    # Button-down at current position must still hit the target.
                    if op.kind == "mouse": self._check(self.guard.cursor())
                    self._down(op.kind, op.code, op.flags, op.data,
                               windows_key=operation_index in windows_key_downs)
                elif isinstance(op, Up):
                    self._up(op.kind, op.code)
                elif isinstance(op, Wheel):
                    self._check(self.guard.cursor())
                    self._emit(self.emitter.mouse, op.flags, op.data)
            if completed_index >= 0: results.append({"index": completed_index, "dispatch_state": "complete"})
            # A successful closing gesture can destroy the target. Do not turn
            # already completed dispatch into partial input for a cursor read.
            cursor_data: CursorPosition = {}
            try:
                cursor = self.guard.cursor()
                cursor_data = {"screen_x": cursor[0], "screen_y": cursor[1],
                    "x": round((cursor[0] - observation.coordinate_frame.get("origin_x", 0)) / observation.coordinate_frame.get("scale_x", 1)),
                    "y": round((cursor[1] - observation.coordinate_frame.get("origin_y", 0)) / observation.coordinate_frame.get("scale_y", 1)),
                    "frame_id": observation.coordinate_frame.get("frame_id")}
            except Exception:
                if request.action.value == "cursor_position":
                    raise
            result: InputResult = {"ok": True, "dispatch_state": "complete", "input_state": self.state(),
                    "effect_state": "unverified", "sequence_results": results,
                    "cursor_position": cursor_data,
                    "inserted_events": self.inserted}
        except BaseException as exc:
            was_possible = self.possible
            released = self.release_all()
            if isinstance(exc, asyncio.CancelledError):
                raise
            result = {"ok": False, "dispatch_state": "unknown" if was_possible else ("partial" if self.inserted else "not_dispatched"),
                    "cause": getattr(exc, "cause", str(exc) or type(exc).__name__),
                    "input_state": {**self.state(), "release_complete": released}, "effect_state": "unverified",
                    "sequence_results": results, "failed_step": max(0, completed_index), "inserted_events": self.inserted}
        finally:
            self._before_event = None
            if self.guard is not None and not self.held:
                self._close_guard()
            elif self.guard is not None and self.held:
                self._hold_monitor = asyncio.create_task(self._watch_held_inputs())
        result["input_state"] = {**result["input_state"], **self.state()}
        if result["input_state"].get("cleanup_pending"):
            result["ok"] = False
            result.setdefault("cause", "input_cleanup_pending")
        return result
