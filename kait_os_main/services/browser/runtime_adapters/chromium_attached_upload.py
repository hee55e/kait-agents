"""Owner for the visible (Desktop) upload family: contract C1 request and result.

The Electron main process does the CDP work for the visible runtime, so this module
builds the one request shape ``aiBrowser.upload`` accepts and reads its answer:

    params  {files, via?: 'input'|'file_chooser'|'drop', target?, point?, frame?,
             coordinate_space?, basis_frame_id?, timeout_ms?}
    result  {success, upload_via, method, files?, error_code?, side_effect_started?,
             recovery?}

``via`` is left out when it is ``input`` so an older Desktop build keeps taking the
exact-token path it always took. For the two new routes the answer must carry
``upload_via``; a Desktop that does not send it is a Desktop that ignored ``via``,
and saying ``browser_desktop_update_required`` is the only honest reading of a
result whose route we cannot name.
"""
from __future__ import annotations

from collections.abc import Mapping

UPLOAD_VIA_INPUT = "input"
UPLOAD_VIA_FILE_CHOOSER = "file_chooser"
UPLOAD_VIA_DROP = "drop"

#: What a click/key/type result carries when Desktop intercepted a chooser (C2).
FILE_CHOOSER_RESULT_KEY = "file_chooser"

#: Pointer-basis keys a caller may set on a coordinate action; Desktop reads either spelling.
_COORDINATE_SPACE_KEYS = ("coordinate_space", "coordinateSpace")
_BASIS_FRAME_KEYS = ("basis_frame_id", "basisFrameId")


def _declared_text(params: Mapping[str, object] | None, keys: tuple[str, ...]) -> str | None:
    if not isinstance(params, Mapping):
        return None
    for key in keys:
        value = params.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def pointer_basis_params(params: Mapping[str, object] | None) -> dict[str, object]:
    """The coordinate basis the caller declared, in the shape Desktop reads.

    A coordinate click forwards the caller's own ``coordinate_space``/``basis_frame_id``
    and only defaults the space, because Desktop maps a screenshot pixel and a DOM-client
    pixel to different places. An ``x,y`` drop aims at the same kind of point, so
    relabelling it ``dom_client`` would drop the files where the caller never pointed -
    and a drop zone that happens to sit there would verify, making it a silent success.
    """
    basis: dict[str, object] = {
        "coordinate_space": _declared_text(params, _COORDINATE_SPACE_KEYS) or "dom_client",
    }
    basis_frame_id = _declared_text(params, _BASIS_FRAME_KEYS)
    if basis_frame_id is not None:
        basis["basis_frame_id"] = basis_frame_id
    return basis


def build_input_upload_params(
    *,
    files: list[str],
    target: Mapping[str, object],
    control: Mapping[str, object] | None,
    frame_params: Mapping[str, object],
) -> dict[str, object]:
    """Fill a file input directly. Nothing is clicked, so nothing can be submitted."""
    resolved_target = dict(target)
    control_token = control.get("element_token") if isinstance(control, Mapping) else None
    if isinstance(control_token, str) and control_token and control_token != target.get("element_token"):
        # A label or wrapper was named; the files go to the input it owns.
        resolved_target["element_token"] = control_token
        selector = control.get("selector")
        if isinstance(selector, str) and selector:
            resolved_target["selector"] = selector
    return {"files": list(files), "target": resolved_target, **dict(frame_params)}


def build_file_chooser_upload_params(
    *,
    files: list[str],
    target: Mapping[str, object],
    x: int,
    y: int,
    frame_params: Mapping[str, object],
    timeout_ms: int | None,
) -> dict[str, object]:
    """Click that control with chooser interception armed, then fill the chooser's input."""
    params: dict[str, object] = {
        "files": list(files),
        "via": UPLOAD_VIA_FILE_CHOOSER,
        "target": dict(target),
        "point": {"x": int(x), "y": int(y)},
        # KAIT aimed this point itself, in DOM-client pixels; the caller's own space
        # describes the caller's x,y and says nothing about an aimed click.
        "coordinate_space": "dom_client",
        **dict(frame_params),
    }
    if timeout_ms is not None:
        params["timeout_ms"] = int(timeout_ms)
    return params


def build_drop_upload_params(
    *,
    files: list[str],
    x: int,
    y: int,
    timeout_ms: int | None,
    pointer_params: Mapping[str, object] | None,
) -> dict[str, object]:
    """Drop the files at the caller's point, in the coordinate space the caller named.

    ``pointer_params`` is the request's own params (``None`` only when the caller
    declared no basis at all). It has no default on purpose: a call site that forgets
    it would go back to re-labelling every point ``dom_client``.
    """
    params: dict[str, object] = {
        "files": list(files),
        "via": UPLOAD_VIA_DROP,
        "point": {"x": int(x), "y": int(y)},
        **pointer_basis_params(pointer_params),
    }
    if timeout_ms is not None:
        params["timeout_ms"] = int(timeout_ms)
    return params


def project_upload_result(result: Mapping[str, object] | None, *, via: str) -> dict[str, object]:
    """Read Desktop's answer, refusing to guess when it did not say which route ran."""
    projected = dict(result) if isinstance(result, Mapping) else {}
    if via == UPLOAD_VIA_INPUT:
        projected.setdefault("upload_via", UPLOAD_VIA_INPUT)
        return projected
    reported = projected.get("upload_via")
    if isinstance(reported, str) and reported:
        return projected
    return {
        "success": False,
        "error_code": "browser_desktop_update_required",
        "side_effect_started": False,
        "requested_via": via,
        "recovery": {
            "safe_retry": False,
            "hint": (
                "This KAIT Desktop build does not know the file chooser and drop upload routes, "
                "so nothing was attempted. Restart KAIT Desktop after updating it, or upload to the "
                "page's file input with ref/selector."
            ),
        },
        "error": "KAIT Desktop answered an upload route it does not implement",
    }


def file_chooser_annotations(result: Mapping[str, object] | None) -> dict[str, object]:
    """Contract C2 pass-through: name the input, never click the control again."""
    chooser = result.get(FILE_CHOOSER_RESULT_KEY) if isinstance(result, Mapping) else None
    if not isinstance(chooser, Mapping) or chooser.get("opened") is not True:
        return {}
    target = chooser.get("target")
    token = target.get("element_token") if isinstance(target, Mapping) else None
    if chooser.get("kind") == "file_system_access":
        hint = (
            "This page opened a File System Access picker, which carries no input element; "
            "the page received an AbortError. Drop the files instead: upload with x,y."
        )
    elif isinstance(token, str) and token:
        hint = (
            f"A file chooser opened. Send it files with upload target={{'element_token': '{token}'}} "
            "and sources - do not click again."
        )
    else:
        hint = "A file chooser opened but its input could not be identified; snapshot again and upload to the file input."
    return {FILE_CHOOSER_RESULT_KEY: dict(chooser), "file_chooser_hint": hint}


def apply_file_chooser_annotations(result: dict[str, object]) -> dict[str, object]:
    """Merge C2 annotations into a click/double_click/key/type/raw result in place."""
    annotations = file_chooser_annotations(result)
    if not annotations:
        return result
    hint = annotations.pop("file_chooser_hint", None)
    result.update(annotations)
    if isinstance(hint, str):
        existing = result.get("hint")
        result["hint"] = f"{existing} {hint}" if isinstance(existing, str) else hint
    return result
