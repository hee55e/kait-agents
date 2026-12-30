"""Neutral Computer Use policy: measured identity + per-call config -> decision.

No operating-system string lives here. The host platform measures an app or
window and names its categories (Windows: ``windows_classifier.py``); what a
category means - mandatory refusal, the configurable tiers, the tier each
action and each input event needs - is owned by
``contracts/computer_use/categories.py``. This module decides:

* secure/locked input, a mandatory category (secure surface, Windows Security,
  password manager, agent control), an unmeasured identity and an elevated or
  unmeasured-privilege target are refused in every access mode, whatever the
  settings (``protected_surface`` / ``protected_surface_unresolved``);
* in ``access_mode=grant`` (the default; also without a snapshot) a target
  whose app this session was not granted is refused before its tier is judged
  (``policy_denied``, ``cause=app_not_granted``); the authority computes the
  grant fact (``access_granted`` on the descriptor). Listing apps and stops
  need no grant; ``open`` waives it and nothing else;
* the target's tier (the lowest tier of its categories under this call's
  ``COMPUTER_USE_CONFIG`` snapshot; keyboard input into a command surface also
  takes the terminal tier) must cover the tier the action needs, sequence
  children one by one (``policy_denied``, ``cause=app_tier``); a launch whose
  command line runs more than a plain executable needs the terminal tier at
  ``full`` (``assert_launch_command_allowed``);
* input into a secure (password) field follows ``allow_sensitive_field_input``;
  a secure field is only a platform fact (the backend's report or a
  secure-text role, ``contracts/computer_use/sensitive_fields.py``), never a
  label or a title;
* keys pressed together (``contracts/computer_use/keys.py``): the host names
  the chord's kind (``key_chords``, ``HostPlatform.classify_key_chord``); an
  ordinary chord passes, a system combination on the host's closed list only
  with ``allow_system_key_combos``, a protected chord and the secure attention
  sequence never (``policy_denied``, ``cause=system_key_combo`` /
  ``protected_key_chord``). Keys held across calls are judged again by the
  visible input compiler with the same rule.

``config`` is the call's snapshot; ``None`` grants nothing configurable.
Per-action allow/ask/deny stays ``dangerous_actions`` at the shared Tool Gate.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, NoReturn

from kait_os_main.contracts.computer_use import (
    ACTION_TRAITS,
    COMPUTER_USE_OBSERVATION_REQUIRED_ACTIONS,
    AppDescriptor,
    ComputerUseAction,
    ComputerUseActionRequest,
    ComputerUseContractError,
    ComputerUseElevation,
    ComputerUseErrorCode,
    ComputerUseObservation,
    ComputerUseOpaqueRef,
    ComputerUsePolicyError,
    ComputerUseRefKind,
    ComputerUseSessionRef,
    SurfaceDescriptor,
)
from kait_os_main.contracts.computer_use.access import normalize_access_mode
from kait_os_main.contracts.computer_use.categories import (
    CATEGORY_TIER_FIELDS,
    UNRESOLVED_APP_CATEGORY,
    ComputerUseAppCategory,
    ComputerUseTierGrant,
    category_tier,
    category_tier_field,
    mandatory_category,
    request_uses_keyboard,
    required_tier_for_request,
    tier_allows,
    tier_grant,
)
from kait_os_main.contracts.computer_use.keys import (
    ComputerUseKeyChord,
    ComputerUseKeyChordKind,
    key_chord_allowed,
    request_key_chords,
)
from kait_os_main.contracts.computer_use.sensitive_fields import is_secure_text_field
# Request validation (branch fields, sequence children, bounds) has one owner in
# contracts so the config-layer Tool Gate never imports this services module.
from kait_os_main.contracts.computer_use.validation import (
    DEFAULT_COMPUTER_USE_INPUT_LIMITS,
    ComputerUseInputLimits,
    validate_request,
    validate_windows_computer_use_request,
)

if TYPE_CHECKING:
    from kait_os_main.services.system.config_provider import ComputerUseConnectorConfig

# The host's chord classifier (``HostPlatform.classify_key_chord``).
KeyChordClassifier = Callable[[Iterable[str]], ComputerUseKeyChord]


@dataclass(frozen=True, slots=True)
class WindowsComputerUsePolicy:
    """Fixed policy knobs; no allow/deny switches and no protected-name tables.

    Protected apps and surfaces are measured categories (host classifier) and
    their meaning is the neutral contract's. What the owner may set per call
    (category tiers, ``allow_sensitive_field_input``) comes from the call's
    ``COMPUTER_USE_CONFIG`` snapshot passed as ``config``. Secure fields are a
    platform fact (``contracts/computer_use/sensitive_fields.py``), not a
    table of words here.
    """

    deny_unknown_surface: bool = True


DEFAULT_WINDOWS_COMPUTER_USE_POLICY = WindowsComputerUsePolicy()

def _invalid(
    message: str,
    *,
    field_name: str | None = None,
    code: ComputerUseErrorCode = ComputerUseErrorCode.INVALID_INPUT,
    details: Mapping[str, Any] | None = None,
) -> NoReturn:
    raise ComputerUseContractError(
        code, message, field_name=field_name, details=dict(details or {})
    )

def _denied(
    code: ComputerUseErrorCode,
    message: str,
    *,
    hint: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> NoReturn:
    raise ComputerUsePolicyError(code, message, hint=hint, details=dict(details or {}))


def sensitive_field_input_allowed(config: ComputerUseConnectorConfig | None) -> bool:
    """Only this call's policy snapshot can allow input into a secure field
    (``allow_sensitive_field_input``); no snapshot, no."""

    return config is not None and config.allow_sensitive_field_input is True


def configured_category_tiers(
    config: ComputerUseConnectorConfig | None,
) -> Mapping[str, object] | None:
    """The category tier fields of this call's snapshot (None: no snapshot)."""
    if config is None:
        return None
    return {field: getattr(config, field, None) for field in CATEGORY_TIER_FIELDS}


def surface_tier_grant(
    surface: SurfaceDescriptor,
    config: ComputerUseConnectorConfig | None,
) -> ComputerUseTierGrant:
    """What one measured surface allows under this call's snapshot."""
    return tier_grant(
        surface.categories,
        configured_category_tiers(config),
        command_surface=surface.command_surface,
    )


def is_credential_like_surface(
    surface: SurfaceDescriptor,
    policy: WindowsComputerUsePolicy = DEFAULT_WINDOWS_COMPUTER_USE_POLICY,
) -> bool:
    """A secure (password) field by the platform's own fact; the element's
    name never decides (it is shown to the model, not trusted here)."""
    return is_secure_text_field(reported=surface.is_password_field, role=surface.element_role)


def system_key_combos_allowed(config: ComputerUseConnectorConfig | None) -> bool:
    """Only this call's snapshot can open the host's closed list of system key
    combinations (``allow_system_key_combos``); no snapshot, no."""

    return config is not None and config.allow_system_key_combos is True


def request_key_chord_kinds(
    request: ComputerUseActionRequest,
    key_chords: KeyChordClassifier | None,
) -> frozenset[ComputerUseKeyChordKind]:
    """The kinds of every chord one request presses (sequence children too).

    Without the host's classifier every chord counts as ``protected``.
    """
    items = request.steps if request.action is ComputerUseAction.SEQUENCE else (request,)
    return frozenset(
        key_chords(names).kind if key_chords is not None else ComputerUseKeyChordKind.PROTECTED
        for item in items
        for names in request_key_chords(item)
    )


def assert_request_key_chords_allowed(
    request: ComputerUseActionRequest,
    config: ComputerUseConnectorConfig | None,
    key_chords: KeyChordClassifier | None,
) -> None:
    """Refuse a request whose keys pressed together may not be sent.

    The host classifies (``HostPlatform.classify_key_chord``); this decides:
    ordinary chords pass, a system combination only when this call's snapshot
    allows them, protected chords and the secure attention sequence never.
    """
    chords = request_key_chords(request)
    if not chords:
        return
    if key_chords is None:
        _denied(
            ComputerUseErrorCode.POLICY_DENIED,
            "Key chords cannot be classified on this host, so no key input is sent.",
            details={"cause": "key_chord_unclassified"},
        )
    allowed = system_key_combos_allowed(config)
    for names in chords:
        chord = key_chords(names)
        if key_chord_allowed(chord.kind, allowed):
            continue
        if chord.kind is ComputerUseKeyChordKind.SYSTEM_COMBO:
            _denied(
                ComputerUseErrorCode.POLICY_DENIED,
                f"'{chord.label}' is a system key combination the owner has not allowed. Nothing was sent.",
                hint="The owner decides this with the Computer Use connector setting allow_system_key_combos.",
                details={"cause": "system_key_combo", "matched_rule": chord.label},
            )
        _denied(
            ComputerUseErrorCode.POLICY_DENIED,
            f"'{chord.label}' is never sent by Computer Use. Nothing was sent.",
            details={"cause": "protected_key_chord", "matched_rule": chord.label},
        )


def _refuse_identity(
    categories: Iterable[str],
    elevation: ComputerUseElevation,
    *,
    running: bool,
) -> None:
    """Refusals no setting relaxes: mandatory, unmeasured, elevated."""
    categories = tuple(categories)
    mandatory = mandatory_category(categories)
    if mandatory is not None:
        _denied(
            ComputerUseErrorCode.PROTECTED_SURFACE,
            "The target is protected from Computer Use.",
            details={"matched_rule": mandatory},
        )
    if UNRESOLVED_APP_CATEGORY in categories:
        _denied(
            ComputerUseErrorCode.PROTECTED_SURFACE_UNRESOLVED,
            "The target's identity could not be measured, so it is not controllable.",
            hint="Refresh list_windows; a window whose app cannot be measured stays unavailable.",
            details={"cause": "identity_unmeasured"},
        )
    if not running:
        return
    if elevation is ComputerUseElevation.ELEVATED:
        _denied(
            ComputerUseErrorCode.PROTECTED_SURFACE,
            "The target runs with administrator rights or UI access; Computer Use does not read or control it.",
            details={"matched_rule": "target_elevated"},
        )
    if elevation is not ComputerUseElevation.NONE:
        _denied(
            ComputerUseErrorCode.PROTECTED_SURFACE_UNRESOLVED,
            "The target's privilege could not be measured, so it is not controllable.",
            details={"cause": "target_elevation_unknown"},
        )


def _require_access(granted: bool, config: ComputerUseConnectorConfig | None) -> None:
    """Grant mode: only an app granted to this session. Open mode: any app."""
    if granted or normalize_access_mode(getattr(config, "access_mode", None)) == "open":
        return
    _denied(
        ComputerUseErrorCode.POLICY_DENIED,
        "This app has not been granted to this Computer Use session. Nothing was done.",
        hint=(
            "Call request_access with the app's entry from list_apps; the owner approves it. "
            "Windows of apps that are not granted are not listed."
        ),
        details={"cause": "app_not_granted"},
    )


def _require_tier(
    categories: Iterable[str],
    config: ComputerUseConnectorConfig | None,
    *,
    required: str,
    keyboard: bool,
    command_surface: bool,
) -> None:
    if required == "none":
        return
    grant = tier_grant(categories, configured_category_tiers(config), command_surface=command_surface)
    granted, category = grant.for_input(keyboard=keyboard)
    if tier_allows(granted, required):
        return
    field = category_tier_field(category)
    _denied(
        ComputerUseErrorCode.POLICY_DENIED,
        f"This target allows Computer Use up to '{granted}'; this action needs '{required}'. Nothing was sent.",
        hint=(
            f"The owner decides this with the Computer Use connector setting {field}."
            if field
            else None
        ),
        details={
            "cause": "app_tier",
            "category": category or "uncategorized",
            "tier": granted,
            "required_tier": required,
        },
    )


def assert_windows_computer_use_app_allowed(
    app: AppDescriptor | None,
    policy: WindowsComputerUsePolicy,
    *,
    session: ComputerUseSessionRef | None = None,
    expected_ref: str | None = None,
    config: ComputerUseConnectorConfig | None = None,
    required_tier: str = "read",
    require_grant: bool = True,
) -> None:
    """Refuse an app that is protected, unmeasured, elevated, not granted
    (grant mode) or below ``required_tier``.

    Listing uses ``read`` and ``require_grant=False``: an app whose tier is
    ``deny`` is not offered, an app not granted yet is (it is what
    ``request_access`` proposes). Installed-but-not-running applications have
    no process yet: their privilege is measured once a window of the launched
    process is bound.
    """

    if app is None:
        _denied(
            ComputerUseErrorCode.PROTECTED_SURFACE_UNRESOLVED,
            "Application identity could not be resolved",
        )
    if session and not app.ref.is_in_session(session):
        _denied(ComputerUseErrorCode.SCOPE_MISMATCH, "App ref is outside the session")
    if expected_ref and app.ref.opaque_id != expected_ref:
        _denied(ComputerUseErrorCode.SCOPE_MISMATCH, "Resolved app does not match app_ref")
    _refuse_identity(app.categories, app.elevation, running=app.pid is not None)
    if require_grant and required_tier != "none":
        _require_access(app.access_granted, config)
    _require_tier(
        app.categories, config, required=required_tier, keyboard=False, command_surface=False,
    )


def assert_launch_command_allowed(
    config: ComputerUseConnectorConfig | None,
    *,
    command_bearing: bool,
) -> None:
    """A launch that runs a command line beyond a plain executable (arguments,
    a script, a shortcut) is judged like typing that command into a terminal:
    the terminal tier must be ``full``, whatever the app's own tier."""
    if not command_bearing:
        return
    terminal = ComputerUseAppCategory.TERMINAL.value
    granted = category_tier(terminal, configured_category_tiers(config))
    if tier_allows(granted, "full"):
        return
    _denied(
        ComputerUseErrorCode.POLICY_DENIED,
        (
            "Launching this entry runs a command line beyond a plain program, which is judged like "
            f"typing into a terminal: the terminal tier allows '{granted}', this needs 'full'. "
            "Nothing was launched."
        ),
        hint="The owner decides this with the Computer Use connector setting terminal_tier.",
        details={"cause": "app_tier", "category": terminal, "tier": granted, "required_tier": "full"},
    )


def assert_windows_computer_use_surface_allowed(
    surface: SurfaceDescriptor | None,
    policy: WindowsComputerUsePolicy,
    *,
    session: ComputerUseSessionRef | None = None,
    expected_ref: str | None = None,
    config: ComputerUseConnectorConfig | None = None,
    required_tier: str = "read",
    keyboard: bool = False,
) -> None:
    """Refuse protected surfaces; ``config`` is this call's policy snapshot.

    ``required_tier``/``keyboard`` describe the action (default: reading it).
    Without a snapshot (``None``) nothing the owner could grant is granted,
    and grant mode applies. A required tier of ``none`` (a release) needs no
    grant and no tier.
    """

    if surface is None:
        _denied(
            ComputerUseErrorCode.PROTECTED_SURFACE_UNRESOLVED,
            "Window or element identity could not be resolved",
        )
    if session and not surface.ref.is_in_session(session):
        _denied(ComputerUseErrorCode.SCOPE_MISMATCH, "Surface ref is outside the session")
    if expected_ref and surface.ref.opaque_id != expected_ref:
        _denied(ComputerUseErrorCode.SCOPE_MISMATCH, "Resolved surface does not match the ref")
    if surface.is_secure_input or surface.is_locked:
        _denied(
            ComputerUseErrorCode.PROTECTED_SURFACE,
            "Secure and locked desktop surfaces are protected",
        )
    if policy.deny_unknown_surface and (surface.pid is None or not surface.process_name):
        _denied(
            ComputerUseErrorCode.PROTECTED_SURFACE_UNRESOLVED,
            "Window process identity is required",
        )
    _refuse_identity(surface.categories, surface.elevation, running=True)
    if is_credential_like_surface(surface, policy) and not sensitive_field_input_allowed(config):
        _denied(
            ComputerUseErrorCode.PROTECTED_SURFACE,
            "The target is a protected surface",
            details={"matched_rule": "credential_element"},
        )
    if required_tier != "none":
        _require_access(surface.access_granted, config)
    _require_tier(
        surface.categories,
        config,
        required=required_tier,
        keyboard=keyboard,
        command_surface=surface.command_surface,
    )


_SURFACE_ACTIONS = frozenset(
    {
        ComputerUseAction.ACTIVATE_WINDOW,
        ComputerUseAction.OBSERVE,
        ComputerUseAction.CURSOR_POSITION,
        ComputerUseAction.MOUSE_UP,
        ComputerUseAction.KEY_UP,
        ComputerUseAction.RELEASE_INPUTS,
        *COMPUTER_USE_OBSERVATION_REQUIRED_ACTIONS,
    }
)


def assert_windows_computer_use_action_allowed(
    request: ComputerUseActionRequest,
    policy: WindowsComputerUsePolicy,
    *,
    config: ComputerUseConnectorConfig | None = None,
    session: ComputerUseSessionRef | None = None,
    app: AppDescriptor | None = None,
    window: ComputerUseOpaqueRef | None = None,
    observation: ComputerUseObservation | None = None,
    surface: SurfaceDescriptor | None = None,
    limits: ComputerUseInputLimits = DEFAULT_COMPUTER_USE_INPUT_LIMITS,
    now: datetime | None = None,
    key_chords: KeyChordClassifier | None = None,
) -> None:
    """Validate one request against target authority, protection and tiers.

    There are no per-action switches here (the shared Tool Gate owns
    allow/ask/deny through ``dangerous_actions``); ``config`` is this call's
    ``COMPUTER_USE_CONFIG`` snapshot, ``None`` when the call carried none.
    ``key_chords`` is the host's chord classifier; without it a request that
    presses keys is refused.
    """

    validate_windows_computer_use_request(request, limits=limits)
    if request.action in {
        ComputerUseAction.LIST_WINDOWS, ComputerUseAction.LAUNCH,
    } and request.app_ref:
        assert_windows_computer_use_app_allowed(
            app,
            policy,
            session=session,
            expected_ref=request.app_ref,
            config=config,
            required_tier=ACTION_TRAITS[request.action].required_tier,
        )
    if request.action in _SURFACE_ACTIONS:
        if session is None or window is None:
            _denied(
                ComputerUseErrorCode.PROTECTED_SURFACE_UNRESOLVED,
                "Session and window refs must be resolved",
            )
        if window.kind is not ComputerUseRefKind.WINDOW or not window.is_in_session(session):
            _denied(ComputerUseErrorCode.SCOPE_MISMATCH, "Window ref is outside the session")
        if request.window_ref is not None and window.opaque_id != request.window_ref:
            _denied(ComputerUseErrorCode.SCOPE_MISMATCH, "Resolved window does not match window_ref")
    if request.action in COMPUTER_USE_OBSERVATION_REQUIRED_ACTIONS:
        if observation is None or session is None:
            _denied(
                ComputerUseErrorCode.STALE_OBSERVATION,
                "Current observation authority is required",
            )
        current = now or datetime.now(UTC)
        age_ms = (current.astimezone(UTC) - observation.captured_at).total_seconds() * 1_000
        if (
            observation.session.scope_key != session.scope_key
            or (
                request.observation_id is not None
                and observation.observation_id != request.observation_id
            )
            or (
                request.window_ref is not None
                and observation.window_ref.opaque_id != request.window_ref
            )
            or not observation.is_current(at=current)
            or age_ms > limits.max_snapshot_age_ms
        ):
            _denied(ComputerUseErrorCode.STALE_OBSERVATION, "Observation is stale or mismatched")
        for name in ("x", "from_x", "to_x"):
            value = getattr(request, name)
            if value is not None and value >= observation.width:
                _invalid(f"{name} lies outside the observation", field_name=name)
        for name in ("y", "from_y", "to_y"):
            value = getattr(request, name)
            if value is not None and value >= observation.height:
                _invalid(f"{name} lies outside the observation", field_name=name)
    if request.action in _SURFACE_ACTIONS:
        expected = request.element_ref or request.window_ref
        # A sequence is judged child by child below; its own row is only the
        # static ceiling of ACTION_TRAITS.
        required = (
            "none" if request.action is ComputerUseAction.SEQUENCE
            else required_tier_for_request(request)
        )
        assert_windows_computer_use_surface_allowed(
            surface or (observation.surface if observation else None),
            policy,
            session=session,
            expected_ref=expected,
            config=config,
            required_tier=required,
            keyboard=request_uses_keyboard(request),
        )

    if request.action in COMPUTER_USE_OBSERVATION_REQUIRED_ACTIONS and observation is not None:
        for point in request.path:
            if point["x"] >= observation.width or point["y"] >= observation.height:
                _invalid("path point lies outside the observation", field_name="path")
        if request.region and (request.region[2] > observation.width or request.region[3] > observation.height):
            _invalid("region lies outside the observation", field_name="region")
    # Keys pressed together; a sequence has none of its own (children below).
    assert_request_key_chords_allowed(request, config, key_chords)
    if request.action is ComputerUseAction.SEQUENCE:
        # Entire batch is checked before Parent dispatches the first event.
        for step in request.steps:
            assert_windows_computer_use_action_allowed(
                step, policy, config=config, session=session, app=app, window=window,
                observation=observation, surface=surface, limits=limits, now=now,
                key_chords=key_chords,
            )

__all__ = [
    "DEFAULT_COMPUTER_USE_INPUT_LIMITS",
    "DEFAULT_WINDOWS_COMPUTER_USE_POLICY",
    "ComputerUseInputLimits",
    "KeyChordClassifier",
    "WindowsComputerUsePolicy",
    "assert_launch_command_allowed",
    "assert_request_key_chords_allowed",
    "assert_windows_computer_use_action_allowed",
    "assert_windows_computer_use_app_allowed",
    "assert_windows_computer_use_surface_allowed",
    "configured_category_tiers",
    "is_credential_like_surface",
    "request_key_chord_kinds",
    "sensitive_field_input_allowed",
    "surface_tier_grant",
    "system_key_combos_allowed",
    "validate_request",
    "validate_windows_computer_use_request",
]
