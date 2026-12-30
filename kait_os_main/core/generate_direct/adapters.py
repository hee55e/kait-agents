"""Generate dependency wire adapters, not settings/default/credential owners.

Adapters translate canonical provider options and already validated sources to
existing UTCP contracts. New dependency shapes extend this boundary rather than
the task/policy orchestration service. No dynamic plugin installer is needed.
"""
from __future__ import annotations
import re

def configuration_option_constraints(route: object, options: dict[str, object]) -> dict[str, dict[str, object]]:
    """Existing dependency-owned constraints, without credentials or I/O."""
    if getattr(route, "target_ref", None) == "openai_generate_image":
        from kait_os_main.tools.handlers.openai_images.handler import image_api_option_constraints, oauth_image_option_constraints
        if str(options.get("auth_mode") or options.get("auth_method") or "").strip().lower() in {"oauth", "device_code"}:
            return oauth_image_option_constraints(options)
        return image_api_option_constraints(options, edit=getattr(route, "from_modality", None) == "IMAGE")
    return {}


def configuration_option_errors(route: object, options: dict[str, object], fields: set[str]) -> dict[str, str]:
    """Explain every rejected field without changing executable options/admission."""
    if getattr(route, "target_ref", None) != "openai_generate_image" or str(options.get("auth_mode") or options.get("auth_method") or "").strip().lower() not in {"oauth", "device_code"}:
        return {}
    from kait_os_main.tools.handlers.openai_images.handler import oauth_image_option_error
    suffix = ". This is local configuration validation, not an upstream model/account rejection; no provider request was sent."
    remaining, pending, explanations = dict(options), set(fields), {}
    # The native owner returns one error. Consume each diagnostic on a COPY so
    # one invalid option cannot hide other fields (or duplicate schema errors).
    while pending:
        try:
            error = oauth_image_option_error(remaining)
        except (TypeError, ValueError):
            break  # Already-invalid shapes still get a safe explanation below.
        if not error or error["field"] not in remaining:
            break
        field = error["field"]
        if field in pending:
            explanations[field] = error["message"] + suffix
            pending.remove(field)
        remaining.pop(field)
    for field in pending:
        explanations[field] = "Invalid option for KAIT's current Codex OAuth image configuration. Use the documented type, range and allowed values" + suffix
    return explanations


def map_generate_dependency_args(route: object, value: object) -> dict[str, object]:
    params = dict(value)
    prompt = str(params.get("prompt") or "").strip()
    sources = params.get("sources") or []
    source_value = None
    if sources:
        first = sources[0]
        if isinstance(first, dict):
            source_value = first.get("value") or first.get("url")
        elif isinstance(first, str):
            source_value = first
    target_ref = str(getattr(route, "target_ref", ""))
    if target_ref in {"bfl_flux2_flex_generate_image", "fal_nano_banana_2_generate_image", "nanobanana"}:
        return {**dict(params.get("options") or {}), "prompt": prompt}
    if target_ref == "openai_generate_image":
        mapped_payload = dict(params.get("options") or {})
        if sources:
            mapped_payload["images"] = [dict(source) for source in sources]
        mapped_payload["prompt"] = prompt
        return mapped_payload

    if target_ref == "doublezero_gpt_image_2":
        mapped_options = dict(params.get("options") or {})
        if sources:
            mapped_options["images"] = [dict(source) for source in sources]
        return {"prompt": prompt, "options": mapped_options}
    if target_ref == "xai_imagine_image":
        mapped_options = dict(params.get("options") or {})
        if sources:
            mapped_options["images"] = [dict(source) for source in sources]
        return {"prompt": prompt, "options": mapped_options}
    if target_ref == "google_generate_image":
        mapped_options = dict(params.get("options") or {})
        for key in ("model", "number_of_images", "aspect_ratio", "image_size", "person_generation"):
            if key in params:
                mapped_options.setdefault(key, params[key])
        return {"prompt": prompt, "options": mapped_options}
    if target_ref == "google_lyria_generate_music":
        mapped_options = dict(params.get("options") or {})
        image_sources: list[dict[str, object]] = []
        for source in sources:
            if isinstance(source, dict):
                image_sources.append(dict(source))
            elif isinstance(source, str) and source.strip():
                image_sources.append({"value": source.strip()})
        if image_sources:
            mapped_options.setdefault("images", image_sources)
        for key in ("model", "duration_seconds", "lyrics", "instruments", "response_mime_type"):
            if key in params:
                mapped_options.setdefault(key, params[key])
        return {"prompt": prompt, "options": mapped_options}
    if target_ref == "elevenlabs_generate_music":
        mapped_options = dict(params.get("options") or {})
        return {"prompt": prompt, "options": mapped_options}
    if target_ref == "elevenlabs_tts_generate":
        mapped_options = dict(params.get("options") or {})
        return {"prompt": prompt, "options": mapped_options}
    if target_ref == "bfl_flux2_flex_edit_image":
        return {**dict(params.get("options") or {}), "prompt": prompt, "input_image": source_value}
    if target_ref == "veo_generate_video":
        mapped_options = dict(params.get("options") or {})
        if source_value:
            first_source = sources[0] if sources and isinstance(sources[0], dict) else {"value": source_value}
            mapped_options.setdefault("image", dict(first_source))
        return {"prompt": prompt, "options": mapped_options}
    if target_ref == "xai_imagine_video":
        mapped_options = dict(params.get("options") or {})
        requested_mode = str(mapped_options.get("mode") or "auto").strip().lower().replace("_", "-")
        if requested_mode == "auto":
            mapped_options.pop("mode", None)
        has_reference_audio = bool(mapped_options.get("reference_audios"))
        use_reference_images = bool(sources) and (
            len(sources) > 1
            or requested_mode == "reference-to-video"
            or has_reference_audio
        )
        if use_reference_images:
            if mapped_options.get("image") not in (None, ""):
                raise ValueError("xAI reference-to-video cannot combine sources with options.image")
            if mapped_options.get("reference_images") not in (None, "", []):
                raise ValueError("xAI reference images must come from either Generate sources or options.reference_images, not both")
            mapped_options["reference_images"] = [dict(source) for source in sources]
            mapped_options.setdefault("mode", "reference-to-video")
        elif source_value:
            if mapped_options.get("reference_images") not in (None, "", []):
                raise ValueError("xAI image-to-video cannot combine sources with options.reference_images")
            first_source = sources[0] if sources and isinstance(sources[0], dict) else {"value": source_value}
            mapped_options.setdefault("image", dict(first_source))
            mapped_options.setdefault("mode", "image-to-video")
        elif has_reference_audio:
            mapped_options.setdefault("mode", "reference-to-video")
        else:
            mapped_options.setdefault("mode", "text-to-video")
        return {"prompt": prompt, "options": mapped_options}
    if target_ref in {"sora_generate_video", "kling_text_to_video"}:
        return {**dict(params.get("options") or {}), "prompt": prompt}
    if target_ref == "kling_image_to_video":
        return {**dict(params.get("options") or {}), "image_url": source_value, "prompt": prompt}
    if target_ref == "byteplus_modelark_wait_video_task":
        mapped = dict(params.get("options") or {})
        mapped["prompt"] = prompt
        if source_value:
            mapped["first_frame_image_url"] = source_value
        return mapped
    if target_ref.startswith("xbrush_submit_"):
        mapped_options = dict(params.get("options") or {})
        model = mapped_options.pop("model", None)
        explicit_provider_request_id = mapped_options.pop("provider_request_id", None)
        explicit_provider_params = mapped_options.pop("provider_params", None)
        explicit_provider_params = (
            dict(explicit_provider_params) if isinstance(explicit_provider_params, dict) else {}
        )
        operation = str((getattr(route, "metadata", {}) or {}).get("operation") or "").strip()
        if operation == "video_upscale":
            if sources:
                raise ValueError(
                    "XBRUSH video upscale accepts only options.provider_request_id; generic media sources are not allowed"
                )
            if any(key in explicit_provider_params for key in ("requestId", "request_id")) or any(
                key in mapped_options for key in ("requestId", "request_id")
            ):
                raise ValueError(
                    "XBRUSH video upscale request ID must be provided only as options.provider_request_id"
                )
            provider_request_id = str(explicit_provider_request_id or "").strip()
            if not re.fullmatch(r"[0-9a-fA-F]{32}", provider_request_id):
                raise ValueError(
                    "options.provider_request_id must be the 32-character hexadecimal ID of a completed XBRUSH video request"
                )
            explicit_provider_params["requestId"] = provider_request_id
        provider_params = {
            key: value
            for key, value in mapped_options.items()
            if key not in {"folder", "folderId", "catalog_ttl_seconds", "max_transport_attempts", "request_timeout_seconds"}
        }
        # Raw provider_params is the XBRUSH escape hatch and therefore wins
        # over top-level convenience aliases that map to the same provider key.
        provider_params.update(explicit_provider_params)
        if prompt:
            provider_params.setdefault("prompt", prompt)
        source_values = [
            str(source.get("value") or source.get("url") or "").strip()
            for source in sources
            if isinstance(source, dict) and str(source.get("value") or source.get("url") or "").strip()
        ]
        if source_values:
            if operation in {"image_edit", "image_upscale", "image_background_remove", "video_generate"}:
                provider_params.setdefault("imageUrl", source_values[0])
            if operation == "image_edit" and len(source_values) > 1:
                provider_params.setdefault("referenceImageUrls", source_values[1:])
        mapped: dict[str, object] = {"provider_params": provider_params}
        if model not in (None, ""):
            mapped["model"] = model
        for key in ("folder", "folderId", "catalog_ttl_seconds", "max_transport_attempts", "request_timeout_seconds"):
            if key in mapped_options and mapped_options[key] not in (None, ""):
                mapped[key] = mapped_options[key]
        return mapped
    if target_ref == "wan_video_editing":
        return {**dict(params.get("options") or {}), "video_url": source_value, "prompt": prompt}
    if target_ref == "kling_tts":
        options = dict(params.get("options") or {})
        return {**options, "text": prompt}
    if target_ref == "openai_transcribe_audio":
        if len(sources) != 1 or not isinstance(sources[0], dict):
            raise ValueError("Transcription requires one managed audio source")
        # Check before async input preparation can copy a local file or persist
        # a data URL. Ownership is checked again when reading the actual bytes.
        from kait_os_main.tools.handlers.openai_speech.transcription import validate_audio_source
        validate_audio_source(sources[0])
        return {**dict(params.get("options") or {}), "source": dict(sources[0])}
    if target_ref == "openai_tts_generate":
        return {**dict(params.get("options") or {}), "prompt": prompt}
    if target_ref == "google_tts_generate":
        mapped_options = dict(params.get("options") or {})
        return {"prompt": prompt, "options": mapped_options}
    if target_ref == "kling_text_to_audio":
        options = dict(params.get("options") or {})
        return {**options, "prompt": prompt}
    return {**dict(params.get("options") or {}), "prompt": prompt, "source": source_value}

