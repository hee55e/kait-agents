from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from kait_os_main.core.common.tool_result_normalizer import project_tool_result_public_payload


WORLD_UNTRUSTED_TAG = "world_untrusted_content"


def utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def engine_payload(engine: Any) -> dict[str, Any] | None:
    if engine is None:
        return None
    if isinstance(engine, dict):
        return {
            "engine_id": engine.get("engine_id"),
            "display_name": engine.get("display_name"),
            "provider": engine.get("provider"),
        }
    return {
        "engine_id": getattr(engine, "engine_id", None),
        "display_name": getattr(engine, "display_name", None),
        "provider": getattr(engine, "provider", None),
    }


def external_content_metadata(
    *,
    kind: str,
    provider: str | None = None,
    untrusted: bool = True,
    wrapped: bool = False,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "untrusted": bool(untrusted),
        "source": "world",
        "kind": kind,
        "wrapped": bool(wrapped),
    }
    if provider:
        metadata["provider"] = provider
    return metadata


def wrap_world_untrusted_content(
    content: str,
    *,
    kind: str,
    provider: str | None = None,
    url: str | None = None,
) -> str:
    attributes = ['source="world"', f'kind="{_escape_attr(kind)}"']
    if provider:
        attributes.append(f'provider="{_escape_attr(provider)}"')
    if url:
        attributes.append(f'url="{_escape_attr(url)}"')
    return f"<{WORLD_UNTRUSTED_TAG} {' '.join(attributes)}>\n{content}\n</{WORLD_UNTRUSTED_TAG}>"


def _escape_attr(value: str) -> str:
    return str(value).replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def world_success(
    action: str,
    data: dict[str, Any],
    *,
    route: str | None = None,
    engine: Any = None,
    sources: list[dict[str, Any]] | None = None,
    citations: list[dict[str, Any]] | None = None,
    refs: list[dict[str, Any]] | None = None,
    warnings: list[dict[str, Any] | str] | None = None,
    external_content: dict[str, Any] | None = None,
    answer_citation_mode: dict[str, Any] | None = None,
    summary: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "success": True,
        "ok": True,
        "action": action,
        "retrieved_at": utc_now_iso(),
        "data": data,
        "sources": list(sources or []),
        "citations": list(citations or []),
        "refs": list(refs or []),
        "warnings": list(warnings or []),
        "summary": summary or f"world {action} succeeded",
    }
    if route:
        result["route"] = route
    compact_engine = engine_payload(engine)
    if compact_engine is not None:
        result["engine"] = compact_engine
    if external_content is not None:
        result["external_content"] = external_content
    if answer_citation_mode is not None:
        result["answer_citation_mode"] = answer_citation_mode
    return result


def world_error(
    action: str,
    code: str,
    message: str,
    *,
    route: str | None = None,
    engine: Any = None,
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "success": False,
        "ok": False,
        "action": action,
        "error_code": code,
        "error": message,
    }
    if route:
        result["route"] = route
    compact_engine = engine_payload(engine)
    if compact_engine is not None:
        result["engine"] = compact_engine
    if detail:
        result["detail"] = detail
    return result


_PUBLIC_ALWAYS_KEYS = {
    "success",
    "ok",
    "action",
    "data",
    "error",
    "summary",
    "warnings",
    "sources",
    "citations",
    "refs",
    "retrieved_at",
    "answer_citation_mode",
}
_PUBLIC_FULL_VIEW_KEYS = {"route", "engine", "external_content"}


def _output_view(options: Any) -> str:
    if not isinstance(options, dict):
        return "summary"
    value = str(options.get("view") or "summary").strip().lower()
    return "full" if value == "full" else "summary"


def _compact_capability_row(row: Any) -> Any:
    if not isinstance(row, dict):
        return row
    projected = dict(row)
    # Candidate/routing internals are diagnostic-plane by default. The summary
    # payload should tell the model what is available/missing, not expose the
    # UTCP dependency ref graph unless options.view=full is requested.
    projected.pop("candidate_engines", None)
    projected.pop("resolved_route", None)
    return projected


def _compact_capabilities_data(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    compact = _compact_capability_row(data)
    paths = compact.get("paths")
    if isinstance(paths, list):
        compact["paths"] = [_compact_capability_row(item) for item in paths]
    slots = compact.get("slots")
    if isinstance(slots, list):
        compact_slots: list[Any] = []
        for slot in slots:
            if isinstance(slot, dict):
                slot_payload = dict(slot)
                slot_payload.pop("candidate_engines", None)
                compact_slots.append(slot_payload)
            else:
                compact_slots.append(slot)
        compact["slots"] = compact_slots
    if isinstance(compact.get("binding_set"), dict):
        compact["binding_set"] = _compact_binding_set_data(compact.get("binding_set"))
    return compact


def _compact_binding_set_data(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    if "binding_sets" in data and isinstance(data.get("binding_sets"), list):
        compact = dict(data)
        compact["binding_sets"] = [_compact_binding_set_data(item) for item in data["binding_sets"]]
        return compact
    compact = dict(data)
    compact.pop("description", None)
    compact.pop("storage_contract", None)
    return compact


def _compact_world_data(action: str, data: Any, *, view: str) -> Any:
    if view == "full":
        return data
    if action in {"open", "run"} and isinstance(data, dict) and isinstance(data.get("document"), dict):
        compact = dict(data)
        document = dict(data["document"])
        document.pop("line_map", None)
        compact["document"] = document
        return compact
    if action in {"capabilities", "resolve"}:
        return _compact_capabilities_data(data)
    if action in {"list_binding_sets", "get_binding_set", "upsert_binding_set"}:
        return _compact_binding_set_data(data)
    if action == "activate_binding_set" and isinstance(data, dict) and isinstance(data.get("binding_set"), dict):
        compact = dict(data)
        compact["binding_set"] = _compact_binding_set_data(data.get("binding_set"))
        return compact
    return data


def _compact_error_details(details: Any, *, view: str) -> Any:
    if not isinstance(details, dict) or view == "full":
        return details
    compact = _compact_capability_row(details)
    compact.pop("route", None)
    compact.pop("reason", None)
    if compact.get("requires_approval") is False:
        compact.pop("requires_approval", None)
    return compact


def _compact_external_content_metadata(metadata: Any, *, view: str) -> Any:
    if not isinstance(metadata, dict):
        return metadata
    if view == "full":
        return metadata
    # Local deterministic actions do not need a repeated "untrusted=false"
    # sidecar in every public response. Keep the marker only when it changes the
    # model's safety handling for external/web content.
    if metadata.get("untrusted") is not True and metadata.get("wrapped") is not True:
        return None
    compact = {
        "untrusted": True,
        "kind": metadata.get("kind"),
    }
    if metadata.get("wrapped") is True:
        compact["wrapped"] = True
    if metadata.get("provider"):
        compact["provider"] = metadata.get("provider")
    return {key: value for key, value in compact.items() if value not in (None, "", [], {})}


def project_world_tool_result_public_payload(result: Any, *, options: Any = None) -> Any:
    """Project World results into the compact model-facing payload.

    World service results intentionally keep route/engine/source provenance, but
    raw/debug aliases and duplicate error owners are normalized through the
    common public payload projector.  Summary view also hides bulky capability
    candidate lists and binding-set descriptions; options.view=full preserves
    those diagnostics for deliberate inspection.
    """

    projected = project_tool_result_public_payload(result)
    if not isinstance(projected, dict):
        return projected

    view = _output_view(options)
    action = str(projected.get("action") or "").strip().lower()
    compact: dict[str, Any] = {}
    success = projected.get("success") is True

    allowed_keys = set(_PUBLIC_ALWAYS_KEYS)
    external = projected.get("external_content") if isinstance(projected.get("external_content"), dict) else {}
    keep_provider_provenance = success and external.get("untrusted") is True
    if view == "full" or keep_provider_provenance:
        # Search/open/image results are evidence-bearing web observations.  Keep
        # their compact route/engine provenance in the default projection while
        # still hiding local deterministic action provenance unless full view is
        # explicitly requested.
        allowed_keys.update(_PUBLIC_FULL_VIEW_KEYS)
    elif "external_content" in projected:
        allowed_keys.add("external_content")

    for key, value in projected.items():
        if key not in allowed_keys:
            continue
        if key == "data":
            compact[key] = _compact_world_data(action, value, view=view)
        elif key == "external_content":
            external = _compact_external_content_metadata(value, view=view)
            if external is not None:
                compact[key] = external
        elif key == "error" and isinstance(value, dict) and isinstance(value.get("details"), dict):
            error_payload = dict(value)
            error_payload["details"] = _compact_error_details(value.get("details"), view=view)
            compact[key] = error_payload
        else:
            compact[key] = value

    if "success" in projected and "success" not in compact:
        compact["success"] = projected["success"]
    if "ok" in projected and "ok" not in compact:
        compact["ok"] = projected["ok"]
    if "action" in projected and "action" not in compact:
        compact["action"] = projected["action"]
    if projected.get("success") is False and "error" not in compact:
        compact["error"] = {"message": "World error"}
    return compact
