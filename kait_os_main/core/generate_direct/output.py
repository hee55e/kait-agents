from __future__ import annotations

import mimetypes
from urllib.parse import urlparse

from kait_os_main.core.common.tool_result_normalizer import project_tool_result_public_payload

_FALSE_STRINGS = {"0", "false", "no", "off"}
_TRUE_STRINGS = {"1", "true", "yes", "on"}
_ALLOWED_DETAIL = {"low", "auto", "high"}
_DEFAULT_FILE_MIME_BY_MODALITY = {
    "AUDIO": "audio/mpeg",
    "TTS": "audio/mpeg",
    "VIDEO": "video/mp4",
}


def _first_url_from_sequence(items: object, *, modality: str | None = None) -> str | None:
    if not isinstance(items, list | tuple):
        return None
    for item in items:
        nested = _first_url(item, modality=modality)
        if nested:
            return nested
    return None


def _first_url(payload: object, *, modality: str | None = None) -> str | None:
    normalized_modality = str(modality or "").strip().upper()
    if isinstance(payload, str) and payload.strip():
        return payload.strip()
    if isinstance(payload, dict):
        if normalized_modality == "VIDEO":
            preferred_keys = ("video_url", "url", "file_url", "canonical_url", "result")
            sequence_keys = ("video_urls", "videos", "outputs", "artifacts", "studio_segments")
        elif normalized_modality in {"AUDIO", "TTS"}:
            preferred_keys = ("audio_url", "url", "file_url", "canonical_url", "result")
            sequence_keys = ("audio_urls", "audios", "outputs", "artifacts", "studio_segments")
        else:
            preferred_keys = ("image_url", "url", "file_url", "canonical_url", "result")
            sequence_keys = ("image_urls", "images", "outputs", "artifacts", "studio_segments")
        for key in preferred_keys:
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, dict):
                nested = _first_url(value, modality=normalized_modality)
                if nested:
                    return nested
        data = payload.get("data")
        if isinstance(data, dict):
            nested = _first_url(data, modality=normalized_modality)
            if nested:
                return nested
        if isinstance(data, list | tuple):
            nested = _first_url_from_sequence(data, modality=normalized_modality)
            if nested:
                return nested
        for key in sequence_keys:
            nested = _first_url_from_sequence(payload.get(key), modality=normalized_modality)
            if nested:
                return nested
    return None


def _first_mime_from_sequence(items: object) -> str | None:
    if not isinstance(items, list | tuple):
        return None
    for item in items:
        nested = _first_mime(item)
        if nested:
            return nested
    return None


def _first_mime(payload: object) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in ("mime_type", "mime", "content_type", "response_mime_type"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.split(";", 1)[0].strip().lower()
    metadata = payload.get("metadata")
    if isinstance(metadata, dict):
        nested = _first_mime(metadata)
        if nested:
            return nested
    data = payload.get("data")
    if isinstance(data, dict):
        nested = _first_mime(data)
        if nested:
            return nested
    if isinstance(data, list | tuple):
        nested = _first_mime_from_sequence(data)
        if nested:
            return nested
    for key in ("outputs", "artifacts", "assets", "studio_segments", "images", "videos", "audios"):
        nested = _first_mime_from_sequence(payload.get(key))
        if nested:
            return nested
    return None


def _coerce_bool(value: object, *, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float) and not isinstance(value, bool):
        if value == 0:
            return False
        if value == 1:
            return True
        return default
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _FALSE_STRINGS:
            return False
        if normalized in _TRUE_STRINGS:
            return True
    return default


def _output_options(options: object) -> dict[str, object]:
    if not isinstance(options, dict):
        return {}
    value = options.get("output")
    return dict(value) if isinstance(value, dict) else {}


def generate_multimodal_output_enabled(options: object) -> bool:
    """Return whether GENERATE should expose derived UCF segments.

    The canonical public contract is options.output.multimodal=false for an
    explicit URL-only response. A root options.multimodal=false alias is accepted
    only as compatibility repair; the canonical owner remains options.output.
    """

    output_options = _output_options(options)
    if "multimodal" in output_options:
        return _coerce_bool(output_options.get("multimodal"), default=True)
    if isinstance(options, dict) and "multimodal" in options:
        return _coerce_bool(options.get("multimodal"), default=True)
    return True


def generate_output_detail(options: object) -> str:
    output_options = _output_options(options)
    detail = str(output_options.get("detail") or "auto").strip().lower()
    return detail if detail in _ALLOWED_DETAIL else "auto"


def _guess_mime_type_from_url(url: str) -> str | None:
    try:
        path = urlparse(url).path
    except Exception:
        path = url
    mime_type = mimetypes.guess_type(path)[0]
    if isinstance(mime_type, str) and mime_type.strip():
        return mime_type.split(";", 1)[0].strip().lower()
    return None


def _primary_output_url(primary_output: dict[str, object], *, modality: str) -> str | None:
    if modality == "IMAGE":
        preferred_keys = ("image_url", "url", "file_url", "canonical_url")
    elif modality == "VIDEO":
        preferred_keys = ("video_url", "url", "file_url", "canonical_url")
    elif modality in {"AUDIO", "TTS"}:
        preferred_keys = ("audio_url", "url", "file_url", "canonical_url")
    else:
        preferred_keys = ("image_url", "video_url", "audio_url", "url", "file_url", "canonical_url")
    for key in preferred_keys:
        value = primary_output.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _modality_from_primary_output(primary_output: dict[str, object]) -> str:
    modality = str(primary_output.get("modality") or "").strip().upper()
    if modality:
        return modality
    if primary_output.get("image_url"):
        return "IMAGE"
    if primary_output.get("video_url"):
        return "VIDEO"
    if primary_output.get("audio_url"):
        return "AUDIO"
    return ""


def _file_mime_for_primary_output(
    primary_output: dict[str, object],
    *,
    modality: str,
    url: str,
    mime_type: str | None = None,
) -> str:
    for candidate in (
        mime_type,
        _first_mime(primary_output),
        _guess_mime_type_from_url(url),
        _DEFAULT_FILE_MIME_BY_MODALITY.get(modality),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.split(";", 1)[0].strip().lower()
    return "application/octet-stream"


def build_generate_output_segments(
    primary_output: object,
    *,
    detail: str = "auto",
    mime_type: str | None = None,
) -> list[dict[str, object]]:
    """Derive model-viewable UCF segments from canonical primary_output.

    This is a projection only: primary_output remains the canonical generated
    asset URL owner, and this helper never persists or copies the asset.
    """

    if not isinstance(primary_output, dict):
        return []
    modality = _modality_from_primary_output(primary_output)
    url = _primary_output_url(primary_output, modality=modality)
    if not url:
        return []

    normalized_detail = str(detail or "auto").strip().lower()
    if normalized_detail not in _ALLOWED_DETAIL:
        normalized_detail = "auto"

    if modality == "IMAGE" and _file_mime_for_primary_output(primary_output, modality=modality, url=url, mime_type=mime_type) == "image/svg+xml":
        # SVG is a vector document, not a supported raster vision input. Keep
        # canonical IMAGE URL, but never inject XML or advertise it as pixels.
        return [{"type": "file", "file_url": url, "mime_type": "image/svg+xml"}]
    if modality == "IMAGE":
        return [
            {
                "type": "image_url",
                "image_url": {
                    "url": url,
                    "detail": normalized_detail,
                },
            }
        ]

    return [
        {
            "type": "file",
            "file_url": url,
            "mime_type": _file_mime_for_primary_output(
                primary_output,
                modality=modality,
                url=url,
                mime_type=mime_type,
            ),
        }
    ]


_GENERATE_UCF_SEGMENT_TYPES = {"image_url", "file", "image", "audio", "video"}


def _copy_generate_ucf_segments(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    segments: list[dict[str, object]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        segment_type = str(item.get("type") or "").strip()
        if segment_type not in _GENERATE_UCF_SEGMENT_TYPES:
            continue
        segments.append(dict(item))
    return segments


def _generate_segment_dedupe_key(segment: dict[str, object]) -> tuple[str, str, str, str]:
    segment_type = str(segment.get("type") or "").strip()
    url = ""
    image_url = segment.get("image_url")
    detail = ""
    if isinstance(image_url, dict):
        url = str(image_url.get("url") or "").strip()
        detail = str(image_url.get("detail") or "").strip()
    for key in ("file_url", "audio_url", "video_url", "url"):
        if url:
            break
        value = segment.get(key)
        if isinstance(value, str) and value.strip():
            url = value.strip()
    return (segment_type, url, str(segment.get("mime_type") or "").strip(), detail)


_SAFE_GENERATE_CREDENTIAL_STRING_MAX = 256


def _safe_generate_projection_string(value: object) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    return text[:_SAFE_GENERATE_CREDENTIAL_STRING_MAX]


def _safe_generate_projection_string_list(value: object) -> list[str]:
    if not isinstance(value, list | tuple):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = _safe_generate_projection_string(item)
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _safe_generate_credential_env_key(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    default_env_key = _safe_generate_projection_string(value.get("default_env_key"))
    env_key_ref = _safe_generate_projection_string(value.get("env_key_ref")) or default_env_key
    if not default_env_key or not env_key_ref:
        return None
    return {
        "default_env_key": default_env_key,
        "env_key_ref": env_key_ref,
        "overridden": bool(value.get("overridden")),
        "present": bool(value.get("present")),
    }


def _safe_generate_credential_requirement(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    env_keys = [
        item
        for item in (_safe_generate_credential_env_key(raw) for raw in list(value.get("env_keys") or []))
        if item is not None
    ]
    if not env_keys:
        return None
    return {
        "mode": _safe_generate_projection_string(value.get("mode")),
        "source": _safe_generate_projection_string(value.get("source")),
        "satisfied": bool(value.get("satisfied")),
        "env_keys": env_keys,
        "missing_env_keys": _safe_generate_projection_string_list(value.get("missing_env_keys")),
    }


def _safe_generate_credential_readiness(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    requirements = [
        item
        for item in (_safe_generate_credential_requirement(raw) for raw in list(value.get("requirements") or []))
        if item is not None
    ]
    refs: dict[str, str] = {}
    raw_refs = value.get("engine_env_key_refs")
    if isinstance(raw_refs, dict):
        for raw_key, raw_ref in raw_refs.items():
            key = _safe_generate_projection_string(raw_key)
            ref = _safe_generate_projection_string(raw_ref)
            if key and ref:
                refs[key] = ref
    return {
        **{key: safe for key in ("provider", "selected_source", "validation_status", "oauth_profile_status")
           if (safe := _safe_generate_projection_string(value.get(key)))},
        **({"runtime_validation_required": value["runtime_validation_required"]}
           if isinstance(value.get("runtime_validation_required"), bool) else {}),
        "required": bool(value.get("required")),
        "satisfied": bool(value.get("satisfied")),
        "status": _safe_generate_projection_string(value.get("status")),
        "requirements": requirements,
        "missing_env_keys": _safe_generate_projection_string_list(value.get("missing_env_keys")),
        "engine_env_key_refs": refs,
    }


def _restore_safe_generate_credential_readiness(projected: object, raw: object) -> object:
    """Restore Generate-owned credential readiness metadata after generic redaction.

    The common public projector intentionally redacts any key containing
    ``credential``.  Generate credential readiness contains env-key names and
    key-to-key aliases only, never secret values, so this owner projector restores
    a strict allowlisted shape without weakening the generic sanitizer.
    """

    if isinstance(projected, dict) and isinstance(raw, dict):
        restored = dict(projected)
        for key, raw_value in raw.items():
            if key == "credential_readiness":
                safe = _safe_generate_credential_readiness(raw_value)
                if safe is not None:
                    restored[key] = safe
                    # The outer generic projector correctly redacts credential-*.
                    # Publish the same strict non-secret contract under a safe
                    # semantic name; never weaken global key redaction.
                    restored["auth_readiness"] = safe
                continue
            if key in restored:
                restored[key] = _restore_safe_generate_credential_readiness(restored[key], raw_value)
        return restored
    if isinstance(projected, list) and isinstance(raw, list):
        restored_items: list[object] = []
        for index, projected_item in enumerate(projected):
            raw_item = raw[index] if index < len(raw) else None
            restored_items.append(_restore_safe_generate_credential_readiness(projected_item, raw_item))
        return restored_items
    return projected


def _dedupe_generate_ucf_segments(segments: list[dict[str, object]]) -> list[dict[str, object]]:
    deduped: list[dict[str, object]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for segment in segments:
        key = _generate_segment_dedupe_key(segment)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(segment)
    return deduped


def _pop_generate_output_segments(payload: dict[str, object], *, options: object = None) -> list[dict[str, object]]:
    raw_segments = payload.pop("segments", None)
    if not generate_multimodal_output_enabled(options):
        return []
    segments = _copy_generate_ucf_segments(raw_segments)
    if segments:
        return segments
    return build_generate_output_segments(
        payload.get("primary_output"),
        detail=generate_output_detail(options),
    )


def _lift_generate_task_segments(task: object, *, options: object = None) -> tuple[object, list[dict[str, object]]]:
    if not isinstance(task, dict):
        return task, []
    projected_task = dict(task)
    result_payload = projected_task.get("result_payload")
    if not isinstance(result_payload, dict):
        return projected_task, []
    projected_result_payload = dict(result_payload)
    segments = _pop_generate_output_segments(projected_result_payload, options=options)
    projected_task["result_payload"] = projected_result_payload
    return projected_task, segments


def project_generate_tool_result_public_payload(result: dict[str, object], *, options: object = None) -> dict[str, object]:
    """Expose derived GENERATE media parts on the public UCF lift surface.

    ``primary_output`` stays inside ``data``/``result_payload`` as the canonical
    generated URL owner.  Derived ``segments`` are moved to the top-level tool
    result because the common tool-result materializer only lifts top-level
    embedded content keys into model-visible UCF parts.  Nested segment copies
    are removed to avoid JSON-only duplicate media payloads.
    """

    if not isinstance(result, dict):
        return result

    normalized_result = project_tool_result_public_payload(result)
    normalized_result = _restore_safe_generate_credential_readiness(normalized_result, result)
    if not isinstance(normalized_result, dict):
        return normalized_result

    projected = dict(normalized_result)
    lifted_segments: list[dict[str, object]] = []
    lifted_segments.extend(_pop_generate_output_segments(projected, options=options))

    data = projected.get("data")
    if isinstance(data, dict):
        projected_data = dict(data)
        action = str(projected.get("action") or "").strip().lower()
        if action == "run":
            lifted_segments.extend(_pop_generate_output_segments(projected_data, options=options))

        run_items = projected_data.get("items")
        if isinstance(run_items, list):
            projected_items: list[object] = []
            for item in run_items:
                if not isinstance(item, dict):
                    projected_items.append(item)
                    continue
                projected_item = dict(item)
                item_data = projected_item.get("data")
                if isinstance(item_data, dict):
                    projected_item_data = dict(item_data)
                    lifted_segments.extend(_pop_generate_output_segments(projected_item_data, options=options))
                    projected_item["data"] = projected_item_data
                projected_items.append(projected_item)
            projected_data["items"] = projected_items

        task, task_segments = _lift_generate_task_segments(projected_data.get("task"), options=options)
        if isinstance(task, dict):
            projected_data["task"] = task
            lifted_segments.extend(task_segments)

        tasks = projected_data.get("tasks")
        if isinstance(tasks, list):
            projected_tasks: list[object] = []
            for item in tasks:
                projected_task, task_segments = _lift_generate_task_segments(item, options=options)
                projected_tasks.append(projected_task)
                lifted_segments.extend(task_segments)
            projected_data["tasks"] = projected_tasks

        projected["data"] = projected_data

    lifted_segments = _dedupe_generate_ucf_segments(lifted_segments)
    if lifted_segments and generate_multimodal_output_enabled(options):
        projected["segments"] = lifted_segments
    return projected


def project_generate_output_payload(
    payload: dict[str, object],
    *,
    options: object = None,
    include_multimodal: bool | None = None,
) -> dict[str, object]:
    """Return a public payload with the derived GENERATE multimodal projection.

    The input payload is not mutated. When multimodal is disabled, any stale
    projection is removed and primary_output is left intact.
    """

    projected = dict(payload)
    enabled = generate_multimodal_output_enabled(options) if include_multimodal is None else bool(include_multimodal)
    if not enabled:
        projected.pop("segments", None)
        return projected

    segments = build_generate_output_segments(
        projected.get("primary_output"),
        detail=generate_output_detail(options),
    )
    if segments:
        projected["segments"] = segments
    else:
        projected.pop("segments", None)
    return projected


def generate_output_segments_from_payload(
    payload: object,
    *,
    options: object = None,
    include_multimodal: bool | None = None,
) -> list[dict[str, object]]:
    if not isinstance(payload, dict):
        return []
    projected = project_generate_output_payload(
        payload,
        options=options,
        include_multimodal=include_multimodal,
    )
    segments = projected.get("segments")
    return [dict(item) for item in segments] if isinstance(segments, list) else []


def transcript_output(value: object) -> dict[str, object] | None:
    """Project only transcript data, never an arbitrary provider response."""
    if not isinstance(value, dict) or not isinstance(value.get("text"), str):
        return None
    output: dict[str, object] = {"modality": "TEXT", "text": value["text"]}
    languages = value.get("languages")
    if isinstance(languages, list):
        output["languages"] = [{"code": entry["code"]} for entry in languages
                               if isinstance(entry, dict) and isinstance(entry.get("code"), str)]
    return output


def has_generate_output(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("modality") == "TEXT":
        return isinstance(value.get("text"), str)  # An empty transcript is valid silence.
    return _primary_output_url(value, modality=_modality_from_primary_output(value)) is not None


def normalize_generate_output(
    *,
    descriptor: object,
    result: object,
    include_multimodal: bool = True,
    detail: str = "auto",
) -> dict[str, object]:
    modality = str(getattr(descriptor, "output_modality", "")).upper()
    if modality == "TEXT":
        data = result.get("data", result) if isinstance(result, dict) else None
        return {"primary_output": transcript_output(data)}
    url = _first_url(result, modality=modality)
    metadata = dict(getattr(descriptor, "metadata", {}) or {})
    output_mime_type = _first_mime(result) or _first_mime(metadata)
    if modality in {"TTS", "AUDIO"}:
        audio_kind = str(metadata.get("audio_kind") or ("tts" if modality == "TTS" else "audio"))
        primary_output = {"modality": modality, "audio_url": url, "metadata": {"audio_kind": audio_kind}}
        if output_mime_type and output_mime_type.startswith("audio/"):
            primary_output["mime_type"] = output_mime_type
    elif modality == "VIDEO":
        primary_output = {"modality": modality, "video_url": url}
    else:
        primary_output = {"modality": "IMAGE", "image_url": url}

    if modality == "IMAGE" and output_mime_type in {"image/gif", "image/svg+xml"}:
        primary_output["mime_type"] = output_mime_type
    normalized = {"primary_output": primary_output}
    if isinstance(result, dict):
        data = result.get('data') if isinstance(result.get('data'), dict) else result
        if modality == "IMAGE" and output_mime_type in {"image/gif", "image/svg+xml"}:
            for key in ("output_format", "usage", "svg_usage"):
                if key in data and isinstance(data[key], (str, dict)):
                    normalized[key] = dict(data[key]) if isinstance(data[key], dict) else data[key]
        size_report = data.get('output_size')
        if modality == 'IMAGE' and isinstance(size_report, dict):
            normalized['output_size'] = dict(size_report)
        notices: list[object] = []
        for source in (result, data) if data is not result else (result,):
            raw_notices = source.get('warnings')
            if not isinstance(raw_notices, (list, tuple)):
                continue
            for item in raw_notices:
                if isinstance(item, str) and item.strip():
                    notice = item
                elif isinstance(item, dict):
                    notice = dict(item)
                else:
                    continue
                if notice not in notices:
                    notices.append(notice)
        if notices:
            normalized['warnings'] = notices
    if include_multimodal:
        segments = build_generate_output_segments(
            primary_output,
            detail=detail,
            mime_type=output_mime_type,
        )
        if segments:
            normalized["segments"] = segments
    return normalized
