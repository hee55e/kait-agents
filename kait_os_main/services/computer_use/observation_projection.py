"""Privacy-bounded projection from Cua results into KAIT opaque references."""

from __future__ import annotations

import base64
import binascii
import hashlib
import math
import ntpath
import os
import re
import struct
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from kait_os_main.contracts.computer_use.sensitive_fields import (
    is_secure_text_field,
    mentions_credential,
)

from .runtime_adapters import ComputerUseRuntimeError, NormalizedRuntimeResult
from .session_state import (
    AppBinding,
    ComputerUseSession,
    ElementBinding,
    ObservationBinding,
    ProcessIdentityError,
    WindowBinding,
    resolve_windows_process_image_path,
    resolve_windows_process_instance_id,
)

# Secure fields and the redaction hint have one owner:
# ``contracts/computer_use/sensitive_fields.py``.
_SNAPSHOT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_SUPPORTED_SCREENSHOT_MIME_TYPES = frozenset({"image/png"})
MAX_SCREENSHOT_BASE64_CHARS = 48 * 1024 * 1024
MAX_SCREENSHOT_DECODED_BYTES = 32 * 1024 * 1024
MAX_SCREENSHOT_DIMENSION = 16_384
MAX_SCREENSHOT_PIXELS = 100_000_000


def _text(value: Any, *, maximum: int) -> str:
    if not isinstance(value, str):
        return ""
    value = value.replace("\x00", "").strip()
    return value if len(value) <= maximum else value[:maximum]


def _positive_int(value: Any, *, default: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    normalized = int(value)
    return normalized if normalized > 0 else default


def _instance_identity(raw: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = raw.get(key)
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (str, int, float)):
            normalized = str(value).strip()
            if normalized and len(normalized) <= 256:
                return f"{key}:{normalized}"
    return None


def bind_apps(session: ComputerUseSession, result: NormalizedRuntimeResult) -> list[dict[str, Any]]:
    raw_apps = result.structured_content.get("apps")
    if not isinstance(raw_apps, list):
        raw_apps = []
    raw_processes = result.structured_content.get("processes")
    if not isinstance(raw_processes, list):
        raw_processes = []
    processes = {
        int(item["pid"]): item
        for item in raw_processes
        if isinstance(item, dict)
        and isinstance(item.get("pid"), int)
        and not isinstance(item.get("pid"), bool)
        and item["pid"] > 0
    }

    discovery_generation = session.app_discovery_generation + 1
    bindings: list[AppBinding] = []
    public_apps: list[dict[str, Any]] = []
    for raw in raw_apps[:1000]:
        if not isinstance(raw, dict):
            continue
        pid = _positive_int(raw.get("pid"))
        name = _text(raw.get("name"), maximum=300)
        if not name:
            continue
        launch_identity, launch_executable, launch_process_name, stale_target = _launch_details(raw)
        if stale_target or (not pid and launch_identity is None):
            continue
        process = processes.get(pid, {}) if pid else {}
        process_instance_id: str | None = None
        process_name = _text(process.get("name"), maximum=300) or launch_process_name
        if pid:
            try:
                process_instance_id = resolve_windows_process_instance_id(pid)
                if launch_executable and not _same_windows_path(
                    resolve_windows_process_image_path(pid),
                    launch_executable,
                ):
                    continue
            except ProcessIdentityError:
                continue
        app_ref = session.issue_app_ref(
            name=name,
            pid=pid,
            discovery_generation=discovery_generation,
            process_instance_id=process_instance_id,
            launch_identity=launch_identity,
        )
        binding = AppBinding(
            app_ref=app_ref,
            name=name,
            process_name=process_name,
            pid=pid,
            running=bool(pid and raw.get("running")),
            active=bool(pid and raw.get("active")),
            launch_identity=launch_identity,
            discovery_generation=discovery_generation,
            process_instance_id=process_instance_id,
        )
        bindings.append(binding)
        public_apps.append(
            {
                "app_ref": app_ref,
                "name": name,
                "running": binding.running,
                "active": binding.active,
                "launchable": launch_identity is not None,
            },
        )
    session.replace_apps(bindings, discovery_generation=discovery_generation)
    return public_apps


def _same_windows_path(left: str, right: str) -> bool:
    def normalize(value: str) -> str:
        return ntpath.normcase(ntpath.normpath(os.path.expandvars(value.strip().strip('"'))))

    return normalize(left) == normalize(right)


def _launch_details(
    raw: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None, str, bool]:
    aumid = _text(raw.get("aumid"), maximum=32_767)
    if aumid:
        return {"aumid": aumid}, None, "", False

    kind = _text(raw.get("kind"), maximum=80).casefold()
    if kind == "uwp":
        # Native Store entries contain a Shell AppsFolder token, not a file
        # path. Validate the original strings: display-text normalization must
        # never repair whitespace, NULs, arguments or a different package.
        path, family = raw.get("launch_path"), raw.get("bundle_id")
        match = re.fullmatch(
            r"shell:appsFolder\\([A-Za-z0-9._-]+)!([A-Za-z0-9._-]+)",
            path, re.ASCII | re.IGNORECASE,
        ) if isinstance(path, str) and len(path) <= 32_767 else None
        if (match is None or not isinstance(family, str)
                or family.casefold() != match.group(1).casefold()):
            return None, None, "", True
        return {"aumid": f"{match.group(1)}!{match.group(2)}"}, None, "", False

    bundle_id = _text(raw.get("bundle_id"), maximum=32_767)
    launch_path = _text(raw.get("launch_path"), maximum=32_767)
    if kind == "desktop":
        # ``list_apps`` owns this catalog identity.  Its documented
        # ``launch_path`` is a full Windows command line and may legitimately
        # contain shortcut arguments, so treating it as a filesystem path
        # discards otherwise targetable installed applications.
        catalog_launch = launch_path or bundle_id
        if not catalog_launch:
            return None, None, "", False
        executable = catalog_executable_path(catalog_launch)
        if executable is None and bundle_id:
            expanded_bundle = os.path.expandvars(bundle_id)
            if os.path.isfile(expanded_bundle):
                executable = expanded_bundle
        process_hint = executable or _windows_command_executable_hint(catalog_launch)
        return (
            {"launch_path": catalog_launch},
            executable,
            ntpath.basename(process_hint) if process_hint else "",
            False,
        )

    for key, value in (("launch_path", launch_path), ("bundle_id", bundle_id)):
        if value:
            return {key: value}, None, ntpath.basename(value), False
    return None, None, "", False


def _windows_command_executable_hint(command_line: str) -> str | None:
    """Extract the executable token from a trusted catalog command line."""

    expanded = os.path.expandvars(str(command_line or "")).strip()
    if not expanded:
        return None
    if expanded.startswith('"'):
        closing = expanded.find('"', 1)
        if closing > 1:
            return expanded[1:closing]
    match = re.match(r"(?is)^(.+?\.exe)(?:\s|$)", expanded)
    if match:
        return match.group(1).strip().strip('"')
    return expanded if not any(char.isspace() for char in expanded) else None


def catalog_executable_path(command_line: str) -> str | None:
    """The existing executable a catalog command line starts (else None)."""
    hint = _windows_command_executable_hint(command_line)
    if not hint:
        return None
    expanded = os.path.expandvars(hint)
    return expanded if os.path.isfile(expanded) else None


def catalog_launch_has_arguments(command_line: str) -> bool:
    """Whether a catalog command line runs more than one plain ``.exe``.

    Arguments after the executable, a quoted executable without its closing
    quote, or a target that is not an ``.exe`` (a script, a shortcut, a
    document) all count: launching it runs a command, which the authority
    judges like typing into a terminal. An empty command line has none.
    """
    expanded = os.path.expandvars(str(command_line or "")).strip()
    if not expanded:
        return False
    if expanded.startswith('"'):
        closing = expanded.find('"', 1)
        if closing <= 1:
            return True
        executable, rest = expanded[1:closing], expanded[closing + 1:]
    else:
        match = re.match(r"(?is)^(.+?\.exe)(?:\s|$)", expanded)
        if match is None:
            return True
        executable, rest = match.group(1), expanded[match.end():]
    return bool(rest.strip()) or not executable.strip().casefold().endswith(".exe")


def bind_windows(
    session: ComputerUseSession,
    result: NormalizedRuntimeResult,
    *,
    diagnostics: dict[str, Any] | None = None,
) -> tuple[list[WindowBinding], list[dict[str, Any]]]:
    raw_windows = result.structured_content.get("windows")
    if diagnostics is not None:
        diagnostics.update(raw_container_is_list=isinstance(raw_windows, list),
                           raw_target_rows=0, binding_dispositions={}, row_shapes=[],
                           examined_rows=0, malformed_identity_rows=0, non_target_rows=0)
    if not isinstance(raw_windows, list):
        raw_windows = []
    if diagnostics is not None:
        diagnostics["rows_truncated"] = len(raw_windows) > 2000

    bindings: list[WindowBinding] = []
    public_windows: list[dict[str, Any]] = []
    discovery_generation = session.window_discovery_generation + 1
    for raw in raw_windows[:2000]:
        if diagnostics is not None:
            diagnostics["examined_rows"] += 1
        if not isinstance(raw, dict):
            if diagnostics is not None:
                diagnostics["malformed_identity_rows"] += 1
            continue
        pid = _positive_int(raw.get("pid"))
        window_id = _positive_int(raw.get("window_id"))
        tracked = (diagnostics is not None and pid == diagnostics["expected_pid"]
                   and window_id == diagnostics["expected_window_id"])
        if diagnostics is not None:
            diagnostics["raw_target_rows"] += int(tracked)
            diagnostics["malformed_identity_rows"] += int(not pid or not window_id)
            diagnostics["non_target_rows"] += int(bool(pid and window_id and not tracked))
            # Retain closed field shapes, never arbitrary keys/values, titles,
            # app names, paths, process identities or exception messages.
            def shape(value):
                return next((name for kind, name in ((type(None), "null"), (bool, "bool"),
                    (int, "int"), (float, "float"), (str, "str"), (dict, "object"),
                    (list, "array")) if type(value) is kind), "other")
            if len(diagnostics["row_shapes"]) < 2:
                row_shape = {key: shape(raw[key]) if key in raw else "missing"
                             for key in ("pid", "window_id", "bounds", "app_name")}
                if isinstance(raw.get("bounds"), dict):
                    row_shape["bounds_fields"] = {
                        key: shape(raw["bounds"][key]) if key in raw["bounds"] else "missing"
                        for key in ("x", "y", "width", "height")}
                diagnostics["row_shapes"].append(row_shape)
        def disposition(reason):
            if tracked:
                counts = diagnostics["binding_dispositions"]
                counts[reason] = counts.get(reason, 0) + 1
        bounds = _bounds(raw.get("bounds"))
        app_name = _text(raw.get("app_name"), maximum=300)
        if not pid or not window_id or bounds is None or not app_name:
            disposition("invalid_bounds" if bounds is None else "empty_app_name")
            continue
        app = next((candidate for candidate in session.apps.values() if candidate.pid == pid), None)
        try:
            process_instance_id = resolve_windows_process_instance_id(pid)
        except ProcessIdentityError:
            disposition("process_unavailable")
            continue
        if app is not None and app.process_instance_id != process_instance_id:
            disposition("process_mismatch")
            continue
        if app is None:
            try:
                process_image_path = resolve_windows_process_image_path(pid)
            except ProcessIdentityError:
                disposition("image_unavailable")
                continue
            process_name = ntpath.basename(process_image_path)
            app_ref = session.issue_app_ref(
                name=app_name,
                pid=pid,
                discovery_generation=session.app_discovery_generation,
                process_instance_id=process_instance_id,
                launch_identity={"launch_path": process_image_path},
            )
            app = AppBinding(
                app_ref=app_ref,
                name=app_name,
                process_name=process_name,
                pid=pid,
                running=True,
                active=bool(raw.get("active")),
                launch_identity={"launch_path": process_image_path},
                discovery_generation=session.app_discovery_generation,
                process_instance_id=process_instance_id,
            )
            session.apps[app_ref] = app
        window_instance_id = _instance_identity(
            raw,
            "window_instance_id",
            "window_creation_time",
            "creation_time",
        )
        window_ref = session.issue_window_ref(
            pid=pid,
            window_id=window_id,
            discovery_generation=discovery_generation,
            process_instance_id=process_instance_id,
            window_instance_id=window_instance_id,
        )
        binding = WindowBinding(
            window_ref=window_ref,
            app_ref=app.app_ref if app else None,
            pid=pid,
            window_id=window_id,
            app_name=app_name,
            process_name=app.process_name if app else "",
            title=_text(raw.get("title"), maximum=500),
            bounds=bounds,
            minimized=bool(raw.get("minimized")),
            is_on_screen=bool(raw.get("is_on_screen", True)),
            discovery_generation=discovery_generation,
            process_instance_id=process_instance_id,
            window_instance_id=window_instance_id,
            # Window class, integrity and secure/locked state are never taken
            # from the driver: the host platform measures them (window_class,
            # identity) before any policy decision. Unmeasured means refused.
        )
        disposition("bound")
        bindings.append(binding)
        public_windows.append(
            {
                "window_ref": window_ref,
                "app_ref": binding.app_ref,
                "app_name": binding.app_name,
                "title": binding.title,
                "bounds": dict(binding.bounds),
                "minimized": binding.minimized,
                "is_on_screen": binding.is_on_screen,
            },
        )
    session.replace_windows(bindings, discovery_generation=discovery_generation)
    return bindings, public_windows


def _bounds(raw: Any) -> dict[str, int] | None:
    if not isinstance(raw, dict):
        return None
    values: dict[str, int] = {}
    for key in ("x", "y", "width", "height"):
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        values[key] = int(value)
    if values["width"] <= 0 or values["height"] <= 0:
        return None
    return values


def bind_observation(
    session: ComputerUseSession,
    window: WindowBinding,
    result: NormalizedRuntimeResult,
    *,
    ttl_seconds: float = 120.0,
    screenshot_asset: dict[str, str] | None = None,
    validate_only: bool = False,
) -> tuple[ObservationBinding, dict[str, Any], list[dict[str, Any]]]:
    """Validate a complete Cua snapshot before replacing any session state.

    ``validate_only=True`` runs the same admission checks but mints no element
    refs and rewrites no tree. The caller uses it as a trial pass before
    storing pixels and then binds the same snapshot for real; that trial used
    to spend one HMAC per element plus the whole tree rewrite on results it
    discarded (measured ~53ms at 800 elements, ~120ms at 2000).
    """

    if not result.ok:
        raise ComputerUseRuntimeError("Cannot bind an unsuccessful window observation")
    if not isinstance(ttl_seconds, (int, float)) or isinstance(ttl_seconds, bool):
        raise ComputerUseRuntimeError("Observation TTL must be a positive finite number")
    if not math.isfinite(float(ttl_seconds)) or ttl_seconds <= 0:
        raise ComputerUseRuntimeError("Observation TTL must be a positive finite number")
    if session.windows.get(window.window_ref) != window:
        raise ComputerUseRuntimeError("Observation target is not current in the session catalog")

    structured = result.structured_content
    observation_id = f"obs_{uuid4().hex}"
    width = _positive_int(structured.get("screenshot_width"))
    height = _positive_int(structured.get("screenshot_height"))
    _validate_dimensions(width, height)
    snapshot_id = structured.get("snapshot_id")
    if structured.get("elements"):
        if not isinstance(snapshot_id, str) or not _SNAPSHOT_ID_PATTERN.fullmatch(snapshot_id):
            raise ComputerUseRuntimeError("Window observation is missing a valid snapshot_id")
        if snapshot_id in session.seen_driver_snapshot_ids:
            raise ComputerUseRuntimeError("Window observation snapshot_id was already consumed")
        if len(session.seen_driver_snapshot_ids) >= 4096:
            raise ComputerUseRuntimeError("Window observation snapshot identity budget is exhausted")
    else:
        # Pixel-only observations never mint fake Cua element/token authority.
        snapshot_id = None
    _validate_snapshot_target(structured, window)
    screenshot_mime, screenshot_data, screenshot_digest = _validated_screenshot(
        result,
        width,
        height,
    )

    raw_elements = structured.get("elements")
    if not isinstance(raw_elements, list):
        raise ComputerUseRuntimeError("Window observation elements must be an array")
    element_count = structured.get("element_count")
    if (
        isinstance(element_count, bool)
        or not isinstance(element_count, int)
        or element_count < 0
        or element_count != len(raw_elements)
    ):
        raise ComputerUseRuntimeError("Window observation element_count does not match elements")

    elements: dict[str, ElementBinding] = {}
    public_elements: list[dict[str, Any]] = []
    if not validate_only:
        # _bind_element never raises: it projects or skips a malformed row. The
        # trial pass therefore gains nothing from walking the rows, and walking
        # them cost one HMAC and one credential regex scan per element.
        for raw in raw_elements[:5000]:
            projected = _bind_element(session, observation_id, raw)
            if projected is None:
                continue
            element, public = projected
            elements[element.element_ref] = element
            public_elements.append(public)

    accessibility_status = structured.get("accessibility_status") or ("available" if raw_elements else "empty")
    if accessibility_status not in {"available", "empty", "unavailable", "timeout"}:
        raise ComputerUseRuntimeError("Invalid accessibility status")
    if raw_elements and accessibility_status != "available":
        raise ComputerUseRuntimeError("Unavailable accessibility cannot carry elements")
    frame = _coordinate_frame(structured, window, width, height)
    if validate_only:
        return None, {}, []
    captured_at = datetime.now(UTC)
    frame["frame_id"] = observation_id
    observation = ObservationBinding(
        observation_id=observation_id,
        window_ref=window.window_ref,
        driver_snapshot_id=snapshot_id if elements else None,
        created_monotonic=time.monotonic(),
        captured_at_utc=captured_at,
        expires_at_utc=captured_at + timedelta(seconds=ttl_seconds),
        screenshot_width=width,
        screenshot_height=height,
        screenshot_digest=screenshot_digest,
        elements=elements,
        coordinate_frame=frame,
        capture_path=(screenshot_asset or {}).get("capture_path"),
        asset_ref=(screenshot_asset or {}).get("asset_ref"),
    )
    session.observations.clear()
    session.latest_observation_by_window.clear()
    if snapshot_id is not None and elements:
        session.seen_driver_snapshot_ids.add(snapshot_id)
    session.observations[observation_id] = observation
    session.latest_observation_by_window[window.window_ref] = observation_id
    session.pending_foreground = None

    tree, tree_redacted = _redacted_tree_with_flag(structured.get("tree_markdown"), maximum=120_000)
    # The backend's tree advertises its own internal ids (``id=view_1012``),
    # but the only refs authority accepts are the ones issued here (``el_...``).
    # Measured live: overlap was zero, so following the tree exactly raised
    # stale_observation every time and element input looked broken. Rewrite each
    # advertised id to the issued ref that the tree's own ``[index]`` names.
    tree = _retarget_tree_refs(tree, elements)
    tree = _retarget_tree_actions(tree)
    raw_tree = structured.get("tree_markdown")
    public = {
        "observation_id": observation_id,
        "window_ref": window.window_ref,
        "captured_at": observation.captured_at_utc.isoformat(),
        "expires_at": observation.expires_at_utc.isoformat(),
        "screenshot": {
            "width": width, "height": height, "digest": screenshot_digest,
            "coordinate_frame": dict(frame), **(screenshot_asset or {}),
        },
        "accessibility": {"status": accessibility_status},
        "coordinate_frame": dict(frame),
        "tree_markdown": tree,
        "tree_truncated": isinstance(raw_tree, str) and len(raw_tree) > 120_000,
        "tree_redacted": tree_redacted,
        "elements": public_elements,
        "element_count": len(public_elements),
    }
    segments = _content_segments(screenshot_mime, screenshot_data)
    if screenshot_asset:
        # Keep validated pixels model-facing; asset URLs remain UI/storage references.
        segments[0].update({
            "asset_ref": screenshot_asset["asset_ref"], "capture_path": screenshot_asset["capture_path"],
            "coordinate_frame": dict(frame), "basis_frame_id": observation_id,
        })
    return observation, public, segments


def _coordinate_frame(structured: dict[str, object], window: WindowBinding, width: int, height: int) -> dict[str, object]:
    raw = structured.get("coordinate_frame")
    if raw is None:
        # Pure legacy image projection may lack capture geometry. Do not invent
        # input authority from mismatching dimensions; native input fails closed
        # on this empty frame. Production observation supplies measured geometry.
        if (width, height) != (window.bounds["width"], window.bounds["height"]):
            return {}
        raw = {"origin_x": window.bounds["x"], "origin_y": window.bounds["y"],
               "width": width, "height": height, "scale_x": 1.0, "scale_y": 1.0}
    if not isinstance(raw, dict):
        raise ComputerUseRuntimeError("Screenshot coordinate frame is invalid")
    for key in ("origin_x", "origin_y", "width", "height", "scale_x", "scale_y"):
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ComputerUseRuntimeError("Screenshot coordinate frame must contain finite measurements")
    if (raw["width"], raw["height"]) != (width, height) or raw["scale_x"] <= 0 or raw["scale_y"] <= 0:
        raise ComputerUseRuntimeError("Screenshot coordinate frame dimensions or scale disagree")
    for key, expected in (("window_ref", window.window_ref), ("pid", window.pid), ("window_id", window.window_id),
                          ("process_instance_id", window.process_instance_id)):
        if key in raw and raw[key] != expected:
            raise ComputerUseRuntimeError("Screenshot coordinate frame target identity mismatch")
    return dict(raw)


def _validate_dimensions(width: int, height: int) -> None:
    if not width or not height:
        raise ComputerUseRuntimeError("Window observation screenshot dimensions must be positive")
    if width > MAX_SCREENSHOT_DIMENSION or height > MAX_SCREENSHOT_DIMENSION:
        raise ComputerUseRuntimeError("Window observation screenshot dimensions exceed the limit")
    if width * height > MAX_SCREENSHOT_PIXELS:
        raise ComputerUseRuntimeError("Window observation screenshot pixel count exceeds the limit")


def _validate_snapshot_target(
    structured: dict[str, Any],
    window: WindowBinding,
) -> None:
    pid = _positive_int(structured.get("pid"))
    window_id = _positive_int(structured.get("window_id"))
    if not pid or not window_id:
        raise ComputerUseRuntimeError("Window observation is missing target identity")
    if pid != window.pid or window_id != window.window_id:
        raise ComputerUseRuntimeError("Window observation target identity does not match its window")


def _validated_screenshot(
    result: NormalizedRuntimeResult,
    width: int,
    height: int,
) -> tuple[str, str, str]:
    structured_mime = result.structured_content.get("screenshot_mime_type")
    if structured_mime not in _SUPPORTED_SCREENSHOT_MIME_TYPES:
        raise ComputerUseRuntimeError("Window observation screenshot MIME type is unsupported")
    images = [block for block in result.content if block.kind == "image"]
    if len(images) != 1:
        raise ComputerUseRuntimeError("Window observation must contain exactly one screenshot image")
    image = images[0]
    if image.mime_type != structured_mime or not isinstance(image.data, str):
        raise ComputerUseRuntimeError("Window observation image does not match its structured MIME")
    if not image.data or len(image.data) > MAX_SCREENSHOT_BASE64_CHARS:
        raise ComputerUseRuntimeError("Window observation screenshot base64 exceeds the limit")
    try:
        decoded = base64.b64decode(image.data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ComputerUseRuntimeError("Window observation screenshot base64 is invalid") from exc
    if not decoded or len(decoded) > MAX_SCREENSHOT_DECODED_BYTES:
        raise ComputerUseRuntimeError("Window observation decoded screenshot exceeds the limit")
    if (
        len(decoded) < 24
        or decoded[:8] != b"\x89PNG\r\n\x1a\n"
        or decoded[12:16] != b"IHDR"
    ):
        raise ComputerUseRuntimeError("Window observation image is not a valid PNG header")
    png_width, png_height = struct.unpack(">II", decoded[16:24])
    if (png_width, png_height) != (width, height):
        raise ComputerUseRuntimeError("Window observation image dimensions do not match metadata")
    return structured_mime, image.data, hashlib.sha256(decoded).hexdigest()


def _bind_element(
    session: ComputerUseSession,
    observation_id: str,
    raw: Any,
) -> tuple[ElementBinding, dict[str, Any]] | None:
    if not isinstance(raw, dict):
        return None
    raw_index = raw.get("element_index")
    element_index = int(raw_index) if isinstance(raw_index, int) and not isinstance(raw_index, bool) else None
    element_token = _text(raw.get("element_token"), maximum=512) or None
    if element_index is None and element_token is None:
        return None
    frame = _element_frame(raw.get("frame"))
    role = _text(raw.get("role"), maximum=120)
    label = _text(raw.get("label"), maximum=1000)
    value = _text(raw.get("value"), maximum=2000) or None
    # The decision fact: the backend's own report or a secure-text role. The
    # label never makes a secure field; it only hides the value (redaction).
    secure_field = is_secure_text_field(
        reported=raw.get("is_password_field") or raw.get("is_password"),
        role=role,
    )
    redacted = secure_field or mentions_credential(label) or mentions_credential(role)
    element_ref = session.issue_element_ref(
        observation_id=observation_id,
        element_index=element_index,
        element_token=element_token,
    )
    binding = ElementBinding(
        element_ref=element_ref,
        element_index=element_index,
        element_token=element_token,
        role=role,
        label=label,
        value=value,
        frame=frame,
        secure_field=secure_field,
    )
    public = {
        "element_ref": element_ref,
        "role": role,
        "label": label,
        "value": None if redacted else value,
        "frame": frame,
        # Input here follows allow_sensitive_field_input.
        "protected": secure_field,
    }
    return binding, {key: val for key, val in public.items() if val is not None}


def _element_frame(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    result: dict[str, int] = {}
    for source, target in (("x", "x"), ("y", "y"), ("w", "width"), ("h", "height")):
        value = raw.get(source)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            result[target] = int(value)
    return result


def _content_segments(mime_type: str, data: str) -> list[dict[str, Any]]:
    return [
        {
            "type": "image_url",
            "image_url": {
                "url": f"data:{mime_type};base64,{data}",
                "detail": "auto",
            },
        },
    ]


def _retarget_tree_refs(tree: str, elements: dict[str, ElementBinding]) -> str:
    """Point a backend tree's advertised ids at the refs authority accepts.

    A tree line carries the element's index in brackets and the backend's own
    id: ``- [6] Edit "address" [value="x" id=view_1012 actions=[set_value]]``.
    Only the issued ``el_...`` ref is usable, so replace the advertised id with
    it. A line whose index has no binding is left untouched rather than guessed.
    """
    if not tree or not elements:
        return tree
    by_index = {
        element.element_index: element.element_ref
        for element in elements.values()
        if element.element_index is not None
    }
    if not by_index:
        return tree
    pattern = re.compile(r"\[(\d+)\]")
    rewritten: list[str] = []
    for line in tree.splitlines():
        match = pattern.search(line)
        ref = by_index.get(int(match.group(1))) if match else None
        if ref is not None and "id=" in line:
            line = re.sub(r"id=[^\s\]]+", f"id={ref}", line, count=1)
        rewritten.append(line)
    return "\n".join(rewritten)


# The backend tree advertises its own UIA pattern names (``actions=[invoke,expand]``).
# None of them are KAIT action names: measured live, following ``toggle`` and
# ``select`` raised ``dangerous_actions.unknown_action`` and the element looked
# broken even though ``click`` performs exactly that pattern. Translate each
# advertised pattern to the KAIT action that actually runs it, and drop the rest,
# so the tree only promises what this surface can do.
_DRIVER_PATTERN_TO_ACTION = {
    "set_value": "set_value",
    "scroll": "scroll",
    "text": "type",
    "invoke": "click",
    "expand": "click",
    "collapse": "click",
    "select": "click",
    "toggle": "click",
    "check": "click",
    "uncheck": "click",
}

_ACTIONS_SEGMENT = re.compile(r"actions=\[([^\]]*)\]")


def _retarget_tree_actions(tree: str) -> str:
    """Rewrite advertised backend patterns to the KAIT actions that run them."""
    if not tree:
        return tree

    def _replace(match: re.Match[str]) -> str:
        names: list[str] = []
        for raw in match.group(1).split(","):
            action = _DRIVER_PATTERN_TO_ACTION.get(raw.strip().casefold())
            if action and action not in names:
                names.append(action)
        return f"actions=[{','.join(names)}]" if names else ""

    return "\n".join(
        _ACTIONS_SEGMENT.sub(_replace, line).rstrip() for line in tree.splitlines()
    )


def _redacted_tree(raw: Any, *, maximum: int) -> str:
    return _redacted_tree_with_flag(raw, maximum=maximum)[0]


def _redacted_tree_with_flag(raw: Any, *, maximum: int) -> tuple[str, bool]:
    """Redact credential-naming tree lines and report whether any matched.

    The flag comes from the same per-line scan that performs the redaction;
    recomputing it afterwards meant scanning the whole tree a second time.
    """
    if not isinstance(raw, str):
        return "", False
    redacted_lines: list[str] = []
    redacted = False
    for line in raw.splitlines():
        if mentions_credential(line):
            redacted = True
            indentation = line[: len(line) - len(line.lstrip())]
            redacted_lines.append(f"{indentation}[protected credential element redacted]")
        else:
            redacted_lines.append(line)
    return _text("\n".join(redacted_lines), maximum=maximum), redacted


__all__ = [
    "MAX_SCREENSHOT_BASE64_CHARS",
    "MAX_SCREENSHOT_DECODED_BYTES",
    "bind_apps",
    "bind_observation",
    "bind_windows",
]
