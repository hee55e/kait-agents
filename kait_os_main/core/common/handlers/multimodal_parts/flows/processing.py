import asyncio
import base64
import hashlib
import logging
import mimetypes
from typing import Any

from kait_os_main.core.common.image_media_type import parse_base64_data_url
from kait_os_main.core.common.media_probe import attach_duration_to_part
from kait_os_main.core.common.attachment_parsing_policy import (
    apply_attachment_text_limit,
    extract_url_hint_from_base64,
    extract_url_hint_from_text,
    is_url_hint_candidate,
    should_parse_attachment,
    skip_reason_for_attachment,
)
from kait_os_main.core.common.utils import get_attachment_content, get_attachment_mime_type

from ..core.support import PARSER_AVAILABLE, UniversalFileParser
from ..execution.document_manifest import build_attachment_document_manifest
from ..execution.pdf_pages import build_pdf_document_manifest_from_materialized_parts, materialize_pdf_document_pages
from ..execution.image import prepare_base64_image_for_provider

logger = logging.getLogger(__name__)

_PDF_MIME_TYPE = "application/pdf"
_GEMINI_NATIVE_PDF_NOTE = "[Native PDF forwarded to Gemini without text extraction]"
_GEMINI_NATIVE_FILE_URI_NOTE = "[Native file URI forwarded to Gemini without download]"
_OPENAI_NATIVE_INPUT_FILE_NOTE = "[Native PDF forwarded to OpenAI input_file without local text extraction]"
_OPENAI_PAGE_MATERIALIZER_NOTE = "[Complete PDF materialized for OpenAI as page text/image parts]"
_NATIVE_AUDIO_NOTE = "[Audio forwarded to the model without local transcription]"

# The six audio containers the Responses audio-understanding contract accepts.
# Mirrored here rather than imported: core/common must not depend on a provider
# formatter. The formatter owns the wire contract; ingest only needs to know
# which attachments carry audio bytes at all.
_AUDIO_MEDIA_TYPES_BY_EXTENSION = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".pcm": "audio/pcm",
}

# Mirrors the Responses inline-audio ceiling (prefix + base64 included). A clip
# above it cannot travel inline, but that is a wire limit, not a limit on the
# recording: the Files API path accepts up to 100 MiB and is the primary route.
# A managed attachment over this ceiling is therefore referenced by its runtime
# URL instead of being carried inline, so the bytes are read once at request
# assembly and uploaded rather than held in every turn's context.
_MAX_INLINE_AUDIO_BYTES = 50 * 1024 * 1024


def _clone_structured_payload(value: Any) -> Any:
    """Clone JSON-shaped attachment metadata without generic deepcopy.

    Attachment/document manifests are contract payloads made of dict/list/scalar
    values. Keeping the clone domain-specific makes the ownership boundary clear:
    this module snapshots only structured projection payloads, not arbitrary Python
    object graphs.
    """
    if isinstance(value, dict):
        return {key: _clone_structured_payload(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clone_structured_payload(item) for item in value]
    if isinstance(value, tuple):
        return [_clone_structured_payload(item) for item in value]
    return value


def _extract_attachment_fields(attachment: Any) -> tuple[str, str | None, str | None]:
    if isinstance(attachment, dict):
        return attachment.get("filename", ""), get_attachment_content(attachment), attachment.get("url")
    return (
        getattr(attachment, "filename", ""),
        getattr(attachment, "content_base64", None),
        getattr(attachment, "url", None),
    )


def _build_attachment_result(
    *,
    index: int,
    filename: str,
    url: str | None,
    mime: str | None,
) -> dict[str, Any]:
    return {
        "attachment_index": index,
        "filename": filename or "unknown",
        "url": url,
        "mime": mime or None,
        "status": "error",
        "error": None,
        "parts": [],
        "parsed_text": "",
        "char_count": 0,
        "truncated": False,
        "parser": None,
    }


def _is_resolvable_file_reference_url(url: str | None) -> bool:
    return isinstance(url, str) and url.strip().startswith("/files/")


async def _resolve_file_reference_content_base64(url: str | None) -> str | None:
    if not _is_resolvable_file_reference_url(url):
        return None
    normalized_url = str(url).strip()

    try:
        # Keep Layer 0 multimodal processing independent from service-owned asset
        # package imports.  Importing ``kait_os_main.services.assets.*`` from this
        # core/common path eagerly loads service/router/auth modules during registry
        # discovery and can break ProcessorTypeRegistry manifest loading through a
        # circular schema import.  The parser fallback only needs the managed
        # /files bytes, so use the existing local multimodal /files reader.
        from ..execution.assets import _get_files_url_data

        resolved = await _get_files_url_data(normalized_url)
    except Exception as exc:
        logger.warning("[MultimodalHandler] Failed to resolve %s for parser fallback: %s", normalized_url, exc)
        return None
    if not resolved:
        return None
    payload_bytes, _mime = resolved
    return base64.b64encode(payload_bytes).decode("ascii")


def _resolve_processor_llm_context(processor: Any) -> tuple[str, str]:
    config = getattr(processor, "config", None) or {}
    if not isinstance(config, dict):
        return "", ""

    nested = config.get("llm_provider")
    nested_cfg = nested if isinstance(nested, dict) else {}

    provider = str(config.get("provider") or nested_cfg.get("provider") or "").strip().lower()
    model = str(config.get("model") or nested_cfg.get("model") or "").strip().lower()
    return provider, model


def _is_gemini_llm_processor(processor: Any) -> bool:
    provider, model = _resolve_processor_llm_context(processor)
    if provider in {"google", "gemini"}:
        return True
    return "gemini" in model


def _should_forward_pdf_natively(*, processor: Any, filename: str, mime: str | None) -> bool:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    normalized_mime = str(mime or "").strip().lower()
    is_pdf = normalized_mime == _PDF_MIME_TYPE or ext == "pdf"
    if not is_pdf:
        return False

    return _is_gemini_llm_processor(processor)


def _normalize_inline_file_payload(content_base64: str) -> str:
    parsed_mime, parsed_payload = parse_base64_data_url(content_base64)
    del parsed_mime
    if isinstance(parsed_payload, str) and parsed_payload.strip():
        return parsed_payload.strip()
    return content_base64.strip()


def _extract_pdf_page_count(file_bytes: bytes) -> int | None:
    if not isinstance(file_bytes, (bytes, bytearray)) or not bytes(file_bytes).startswith(b"%PDF-"):
        return None

    try:
        import fitz

        document = fitz.open(stream=file_bytes, filetype="pdf")
    except Exception as exc:
        logger.debug("[MultimodalHandler] PDF page-count probe skipped: %s", exc)
        return None

    try:
        page_count = int(getattr(document, "page_count", 0) or 0)
        return page_count if page_count > 0 else None
    except Exception as exc:
        logger.debug("[MultimodalHandler] PDF page-count read failed: %s", exc)
        return None
    finally:
        try:
            document.close()
        except Exception as exc:
            logger.debug("[MultimodalHandler] PDF page-count document close failed: %s", exc)


def _build_native_pdf_file_part(
    *,
    filename: str,
    mime: str | None,
    content_base64: str,
    page_count: int | None,
) -> dict[str, Any]:
    part: dict[str, Any] = {
        "type": "file",
        "filename": filename,
        "mime_type": str(mime or _PDF_MIME_TYPE),
        "content_base64": _normalize_inline_file_payload(content_base64),
    }
    if page_count is not None:
        part["page_count"] = page_count
    return part


def _is_forwardable_external_file_uri(url: str | None) -> bool:
    if not isinstance(url, str):
        return False
    normalized = url.strip()
    if not normalized or normalized.startswith("data:"):
        return False
    return normalized.startswith(("https://", "http://"))


def _resolve_native_file_uri_mime_type(*, filename: str, mime: str | None, url: str | None) -> str:
    normalized_mime = str(mime or "").strip()
    if normalized_mime:
        return normalized_mime

    for candidate in (filename, url):
        if not isinstance(candidate, str) or not candidate.strip():
            continue
        guessed, _ = mimetypes.guess_type(candidate.strip())
        if guessed:
            return guessed

    return "application/octet-stream"


def _build_native_file_uri_part(
    *,
    filename: str,
    mime: str | None,
    url: str,
) -> dict[str, Any]:
    resolved_url = url.strip()
    part: dict[str, Any] = {
        "type": "file",
        "filename": filename,
        "mime_type": _resolve_native_file_uri_mime_type(filename=filename, mime=mime, url=resolved_url),
        "file_url": resolved_url,
        "reference": resolved_url,
    }
    return part


def _is_openai_llm_processor(processor: Any | None) -> bool:
    if processor is None:
        return False
    provider, _model = _resolve_processor_llm_context(processor)
    return provider == "openai"


def _as_pdf_data_url(content_base64: str, mime: str | None = None) -> str:
    data = str(content_base64 or "").strip()
    if data.startswith("data:"):
        return data
    media_type = str(mime or _PDF_MIME_TYPE).strip() or _PDF_MIME_TYPE
    return f"data:{media_type};base64,{data}"


def _build_openai_native_pdf_file_part(
    *,
    filename: str,
    mime: str | None,
    content_base64: str,
    url: str | None = None,
) -> dict[str, Any]:
    part: dict[str, Any] = {
        "type": "file",
        "filename": filename or "document.pdf",
        "file_name": filename or "document.pdf",
        "mime_type": str(mime or _PDF_MIME_TYPE),
        "file_data": _as_pdf_data_url(content_base64, mime),
        "content_base64": content_base64,
        "provider_native": "openai_input_file",
    }
    if isinstance(url, str) and url:
        part["reference"] = url
        part["file_url"] = url
    return part


def _build_pdf_reference_document_payload(
    *,
    filename: str,
    mime: str | None,
    url: str | None,
    materialization: str,
    max_materialized_pages: int | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "kind": "document",
        "document_type": "pdf",
        "filename": filename or "document.pdf",
        "mime_type": str(mime or _PDF_MIME_TYPE),
        "page_count": 0,
        "pages": [],
        "citation_map": [],
        "visual_status": "jit_available",
        "materialization": materialization,
        "text_extractor": None,
        "total_text_chars": 0,
        "original_file": _build_original_file_payload(
            filename=filename,
            mime=mime or _PDF_MIME_TYPE,
            url=url,
            has_inline_content=False,
        ),
    }
    if max_materialized_pages is not None:
        payload["materialization_policy"] = {
            "max_pages": int(max_materialized_pages),
            "page_selection": "first_pages",
        }
    return payload


def _is_pdf_attachment(*, filename: str, mime: str | None) -> bool:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    normalized_mime = str(mime or "").strip().lower()
    return normalized_mime == _PDF_MIME_TYPE or ext == "pdf"


def _build_original_file_payload(
    *,
    filename: str,
    mime: str | None,
    url: str | None,
    has_inline_content: bool,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "filename": filename or "unknown",
        "mime_type": str(mime or "application/octet-stream"),
        "inline_content_available": bool(has_inline_content),
    }
    if isinstance(url, str) and url:
        payload["url"] = url
        payload["reference"] = url
    return payload


def _attach_original_file_to_document(
    *,
    document: dict[str, Any] | None,
    filename: str,
    mime: str | None,
    url: str | None,
    has_inline_content: bool,
) -> dict[str, Any] | None:
    if not isinstance(document, dict):
        return None
    materialized = _clone_structured_payload(document)
    materialized.setdefault("kind", "document")
    materialized.setdefault("filename", filename or "unknown")
    materialized.setdefault("mime_type", str(mime or materialized.get("mime_type") or "application/octet-stream"))
    materialized["original_file"] = _build_original_file_payload(
        filename=filename,
        mime=mime,
        url=url,
        has_inline_content=has_inline_content,
    )
    return materialized


def _build_native_forwarded_document_payload(
    *,
    filename: str,
    mime: str | None,
    url: str | None,
    page_count: int | None,
    parser_name: str,
    has_inline_content: bool,
) -> dict[str, Any]:
    document: dict[str, Any] = {
        "schema_version": 1,
        "kind": "document",
        "document_type": "pdf" if _is_pdf_attachment(filename=filename, mime=mime) else "file",
        "filename": filename or "unknown",
        "mime_type": str(mime or _PDF_MIME_TYPE),
        "page_count": int(page_count or 0),
        "pages": [],
        "citation_map": [],
        "visual_status": "provider_native",
        "materialization": parser_name,
        "text_extractor": None,
        "total_text_chars": 0,
        "original_file": _build_original_file_payload(
            filename=filename,
            mime=mime,
            url=url,
            has_inline_content=has_inline_content,
        ),
    }
    return document


def _build_compact_attachment_document_manifest(
    *,
    filename: str,
    mime: str | None,
    url: str | None,
    parsed_text: str | None,
    parser: str | None,
    status: str,
    error: str | None = None,
    truncated: bool = False,
    char_count: int | None = None,
    metadata: dict[str, Any] | None = None,
    has_inline_content: bool = False,
) -> dict[str, Any] | None:
    return build_attachment_document_manifest(
        filename=filename,
        mime=mime,
        url=url if isinstance(url, str) and url else None,
        parsed_text=parsed_text,
        parser=parser,
        status=status,
        error=error,
        truncated=truncated,
        char_count=char_count,
        metadata=metadata,
        has_inline_content=has_inline_content,
    )


def _mark_document_parse_failed(
    *,
    result: dict[str, Any],
    message: str,
    parser: str = "UniversalFileParser",
    has_inline_content: bool = False,
) -> dict[str, Any]:
    filename = result["filename"]
    mime = result.get("mime")
    url = result.get("url")
    result["status"] = "failed"
    result["error"] = message
    result["parsed_text"] = ""
    result["char_count"] = 0
    result["parser"] = parser
    document_payload = _build_compact_attachment_document_manifest(
        filename=filename,
        mime=mime,
        url=url if isinstance(url, str) and url else None,
        parsed_text="",
        parser=parser,
        status="failed",
        error=message,
        truncated=False,
        char_count=0,
        metadata=None,
        has_inline_content=has_inline_content,
    )
    if document_payload is not None:
        result["document"] = document_payload
    return result


def _attachment_header(index: int, filename: str, url: str | None = None) -> str:
    url_info = f"\n📍 URL: {url}" if url else ""
    return f"\n\n--- 📎 Attachment {index + 1}: {filename or 'unknown'} ---{url_info}"


def _is_runtime_media_ref_url(url: str | None) -> bool:
    if not isinstance(url, str):
        return False
    normalized = url.strip()
    if not normalized:
        return False
    return normalized.startswith(("data:", "http://", "https://", "/api/v1/", "/files/"))


def _build_inline_image_cache_key(content_base64: str) -> str:
    return hashlib.sha256(content_base64.encode("utf-8")).hexdigest()


async def _materialize_inline_image_data_url(
    *,
    content_base64: str,
    image_semaphore: asyncio.Semaphore | None,
    image_data_url_cache: dict[str, asyncio.Task[str]] | None,
) -> str:
    async def _compute() -> str:
        if image_semaphore is None:
            optimized_payload, optimized_mime = await asyncio.to_thread(
                prepare_base64_image_for_provider,
                content_base64,
                preserve_supported_dimensions=True,
            )
        else:
            async with image_semaphore:
                optimized_payload, optimized_mime = await asyncio.to_thread(
                    prepare_base64_image_for_provider,
                    content_base64,
                    preserve_supported_dimensions=True,
                )
        return f"data:{optimized_mime};base64,{optimized_payload}"

    if image_data_url_cache is None:
        return await _compute()

    cache_key = _build_inline_image_cache_key(content_base64)
    existing_task = image_data_url_cache.get(cache_key)
    if existing_task is not None:
        return await asyncio.shield(existing_task)

    task = asyncio.create_task(_compute())
    cached_task = image_data_url_cache.setdefault(cache_key, task)
    if cached_task is not task:
        task.cancel()
        return await asyncio.shield(cached_task)

    try:
        return await asyncio.shield(task)
    except Exception:
        image_data_url_cache.pop(cache_key, None)
        raise


async def _process_image_attachment(
    *,
    result: dict[str, Any],
    content_base64: str,
    image_semaphore: asyncio.Semaphore | None,
    image_data_url_cache: dict[str, asyncio.Task[str]] | None,
) -> dict[str, Any]:
    filename = result["filename"]
    index = int(result["attachment_index"])
    url = result.get("url")
    parts: list[dict[str, Any]] = [{"type": "text", "text": _attachment_header(index, filename)}]

    try:
        if content_base64:
            data_url = await _materialize_inline_image_data_url(
                content_base64=content_base64,
                image_semaphore=image_semaphore,
                image_data_url_cache=image_data_url_cache,
            )
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": data_url, "detail": "auto", "mime_type": data_url[5:].split(";", 1)[0]},
                }
            )
            if url:
                parts.append({"type": "text", "text": f"\n[Image Source: {url}]"})
        elif _is_runtime_media_ref_url(url):
            # Keep the managed reference durable. Preflight resolves local bytes on
            # a detached message; the Direct formatter owns provider image limits.
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": url, "detail": "auto", "source_url": url},
                    "requires_model_input_resolution": True,
                }
            )
        else:
            raise ValueError("No resolvable image source (missing runtime URL and content_base64)")

        result["status"] = "completed"
        result["parts"] = parts
        result["parser"] = "multimodal_image"
        return result
    except Exception as e:
        logger.error("[MultimodalHandler] Failed to process image %s: %s", filename, e)
        result["error"] = str(e)
        result["parts"] = [{"type": "text", "text": f"[Image processing error: {e}]"}]
        return result


def _audio_extension(filename: str) -> str:
    return "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def _resolve_audio_media_type(mime: str | None, filename: str) -> str | None:
    """Resolve an audio media type from the attachment's own hint or filename.

    An explicit non-audio media type wins over the extension, so a mislabelled
    file is not silently treated as audio. A generic or missing type falls back
    to the extension table.
    """
    normalized = str(mime or "").partition(";")[0].strip().lower()
    if normalized.startswith("audio/"):
        return normalized
    if normalized and normalized != "application/octet-stream":
        return None
    return _AUDIO_MEDIA_TYPES_BY_EXTENSION.get(_audio_extension(filename))


async def _process_audio_attachment(
    *,
    result: dict[str, Any],
    content_base64: str,
    url: str | None,
) -> dict[str, Any]:
    """Forward an audio attachment as an inline audio part, never as text.

    Audio understanding is an input content part (``input_audio``) on the
    Responses wire, so the bytes have to survive ingest unchanged. The formatter
    owns the provider contract from here: media-type resolution, the 50 MiB
    inline limit and the raw-PCM ``format`` object. Ingest only has to hand it
    real bytes.

    A clip above the inline ceiling is not refused: the Files API path accepts up
    to 100 MiB and is the primary route, so a managed attachment is forwarded as
    a reference the request layer reads and uploads. Only a clip with no managed
    reference to read from is skipped, because nothing could resolve it later.

    When no bytes can be read the attachment keeps the previous skip shape, so
    an unresolvable reference stays visible as a skip instead of becoming an
    empty part the model would read as silence.
    """
    filename = result["filename"]
    index = int(result["attachment_index"])
    mime = _resolve_audio_media_type(result.get("mime"), filename)

    payload = _normalize_inline_file_payload(content_base64) if content_base64 else ""
    if not payload:
        resolved = await _resolve_file_reference_content_base64(url)
        payload = _normalize_inline_file_payload(resolved) if resolved else ""
    if not payload or not mime:
        reason = skip_reason_for_attachment(filename, result.get("mime"))
        result["status"] = "skipped"
        result["error"] = reason
        result["skip_reason"] = reason
        result["parsed_text"] = ""
        result["char_count"] = 0
        return result

    if len(f"data:{mime};base64,") + len(payload) > _MAX_INLINE_AUDIO_BYTES:
        reference = url.strip() if isinstance(url, str) and url.strip().startswith("/files/") else None
        if reference:
            audio_part: dict[str, Any] = {
                "type": "audio",
                "audio_url": reference,
                "filename": filename,
                "mime_type": mime,
            }
            attach_duration_to_part(audio_part, url=reference)
            result["status"] = "completed"
            result["parts"] = [
                {"type": "text", "text": _attachment_header(index, filename)},
                audio_part,
            ]
            result["parsed_text"] = _NATIVE_AUDIO_NOTE
            result["char_count"] = len(_NATIVE_AUDIO_NOTE)
            result["parser"] = "multimodal_audio"
            return result
        reason = (
            f"audio attachment exceeds the inline audio limit "
            f"({_MAX_INLINE_AUDIO_BYTES} bytes encoded) and has no managed "
            f"reference to upload from"
        )
        result["status"] = "skipped"
        result["error"] = reason
        result["skip_reason"] = reason
        result["parsed_text"] = ""
        result["char_count"] = 0
        return result

    audio_part: dict[str, Any] = {
        "type": "inline_data",
        "mime_type": mime,
        "data": payload,
        "filename": filename,
    }
    # Duration was measured once at persist time and keyed by the runtime URL;
    # carrying it here is what lets the token counter price the clip by length
    # instead of falling back to the flat per-part cost.
    attach_duration_to_part(audio_part, url=url if isinstance(url, str) and url else None)

    result["status"] = "completed"
    result["parts"] = [
        {"type": "text", "text": _attachment_header(index, filename)},
        audio_part,
    ]
    result["parsed_text"] = _NATIVE_AUDIO_NOTE
    result["char_count"] = len(_NATIVE_AUDIO_NOTE)
    result["parser"] = "multimodal_audio"
    return result


async def _process_document_attachment(
    *,
    result: dict[str, Any],
    content_base64: str,
    persist_attachments: bool,
    custom_settings: dict[str, Any] | None,
    url_hint: str | None,
    semaphore: asyncio.Semaphore,
    per_file_timeout: float,
    processor: Any | None,
) -> dict[str, Any]:
    filename = result["filename"]
    mime = result.get("mime")
    url = result.get("url")

    local_parse_enabled = should_parse_attachment(
        filename=filename,
        mime=mime,
        persist_attachments=persist_attachments,
        custom_settings=custom_settings,
        url_hint=url_hint,
    )

    if (
        content_base64
        and processor is not None
        and _is_pdf_attachment(filename=filename, mime=mime)
        and _is_openai_llm_processor(processor)
    ):
        result["status"] = "completed"
        result["parts"] = [
            _build_openai_native_pdf_file_part(
                filename=filename,
                mime=mime,
                content_base64=content_base64,
                url=url if isinstance(url, str) and url else None,
            )
        ]
        result["parsed_text"] = _OPENAI_NATIVE_INPUT_FILE_NOTE
        result["char_count"] = len(_OPENAI_NATIVE_INPUT_FILE_NOTE)
        result["parser"] = "openai_native_input_file"
        result["document"] = _build_native_forwarded_document_payload(
            filename=filename,
            mime=mime,
            url=url if isinstance(url, str) and url else None,
            page_count=None,
            parser_name="openai_native_input_file",
            has_inline_content=True,
        )
        return result

    if (
        not content_base64
        and processor is not None
        and _is_pdf_attachment(filename=filename, mime=mime)
        and _is_openai_llm_processor(processor)
        and isinstance(url, str)
        and url.startswith("/files/")
    ):
        document_payload = _build_pdf_reference_document_payload(
            filename=filename,
            mime=mime,
            url=url,
            materialization="openai_pdf_page_materializer",
            max_materialized_pages=None,
        )
        document_payload["materialization_policy"] = {"page_selection": "all_pages"}
        try:
            materialized_parts = await materialize_pdf_document_pages(
                document_payload,
                max_pages=None,
            )
            if not materialized_parts:
                raise ValueError("PDF page materialization returned no pages")
        except Exception as exc:
            materialization_error = {
                "code": "openai_pdf_page_materialization_failed",
                "exception_type": exc.__class__.__name__,
                "message": str(exc),
                "fallback": "none_full_document_required",
            }
            logger.warning(
                "[MultimodalHandler] OpenAI PDF page materialization failed for %s; refusing partial input: %s",
                filename,
                exc,
                exc_info=True,
            )
            document_payload["visual_status"] = "materialization_failed"
            document_payload["materialization_error"] = _clone_structured_payload(materialization_error)
            result["materialization_error"] = _clone_structured_payload(materialization_error)
            result.setdefault("warnings", []).append(_clone_structured_payload(materialization_error))
            return _mark_document_parse_failed(
                result=result,
                message=f"Full PDF page materialization failed: {exc}",
                has_inline_content=False,
            )
        if materialized_parts:
            document_payload = build_pdf_document_manifest_from_materialized_parts(document_payload, materialized_parts)
            result["status"] = "completed"
            result["parts"] = materialized_parts
            result["parsed_text"] = _OPENAI_PAGE_MATERIALIZER_NOTE
            result["char_count"] = len(_OPENAI_PAGE_MATERIALIZER_NOTE)
            result["parser"] = "openai_pdf_page_materializer"
            result["document"] = document_payload
            page_count = document_payload.get("page_count")
            if isinstance(page_count, int) and page_count > 0:
                result["page_count"] = page_count
            return result

    if (
        not content_base64
        and
        processor is not None
        and _is_forwardable_external_file_uri(url)
        and _is_gemini_llm_processor(processor)
    ):
        result["status"] = "completed"
        result["parts"] = [
            _build_native_file_uri_part(
                filename=filename,
                mime=mime,
                url=str(url),
            )
        ]
        result["parsed_text"] = _GEMINI_NATIVE_FILE_URI_NOTE
        result["char_count"] = len(_GEMINI_NATIVE_FILE_URI_NOTE)
        result["parser"] = "gemini_native_file_uri"
        result["document"] = _build_native_forwarded_document_payload(
            filename=filename,
            mime=mime,
            url=str(url),
            page_count=None,
            parser_name="gemini_native_file_uri",
            has_inline_content=False,
        )
        return result

    if processor is not None and _should_forward_pdf_natively(processor=processor, filename=filename, mime=mime):
        native_content = content_base64 or await _resolve_file_reference_content_base64(url)
        if not native_content:
            return _mark_document_parse_failed(
                result=result,
                message="No inline or resolvable /files content available for native PDF input",
                has_inline_content=False,
            )
        normalized_payload = _normalize_inline_file_payload(native_content)
        try:
            file_bytes = await asyncio.to_thread(base64.b64decode, normalized_payload)
        except Exception as exc:
            logger.error("[MultimodalHandler] Failed to decode native PDF payload %s: %s", filename, exc)
            result["error"] = str(exc)
            result["parsed_text"] = str(exc)
            result["char_count"] = len(str(exc))
            return result

        page_count = await asyncio.to_thread(_extract_pdf_page_count, file_bytes)
        result["status"] = "completed"
        result["parts"] = [
            _build_native_pdf_file_part(
                filename=filename,
                mime=mime,
                content_base64=normalized_payload,
                page_count=page_count,
            )
        ]
        result["parsed_text"] = _GEMINI_NATIVE_PDF_NOTE
        result["char_count"] = len(_GEMINI_NATIVE_PDF_NOTE)
        result["parser"] = "gemini_native_pdf"
        result["document"] = _build_native_forwarded_document_payload(
            filename=filename,
            mime=mime,
            url=url if isinstance(url, str) and url else None,
            page_count=page_count,
            parser_name="gemini_native_pdf",
            has_inline_content=True,
        )
        if page_count is not None:
            result["page_count"] = page_count
        return result

    if not local_parse_enabled:
        reason = skip_reason_for_attachment(filename, mime, url_hint=url_hint)
        result["status"] = "skipped"
        result["error"] = reason
        result["skip_reason"] = reason
        result["parsed_text"] = ""
        result["char_count"] = 0
        return result

    if not PARSER_AVAILABLE:
        result["error"] = "Parser implementation not available"
        return result

    parser_content_base64 = content_base64
    if not parser_content_base64:
        parser_content_base64 = await _resolve_file_reference_content_base64(url)
    if not parser_content_base64:
        return _mark_document_parse_failed(
            result=result,
            message="No inline or resolvable /files content available for parser fallback",
            has_inline_content=False,
        )

    try:
        async with semaphore:
            file_bytes = await asyncio.to_thread(base64.b64decode, parser_content_base64)
            parser_result = await asyncio.wait_for(
                asyncio.to_thread(UniversalFileParser.parse_result, filename, file_bytes),
                timeout=per_file_timeout,
            )
            parsed_text = parser_result.text
        if not parsed_text:
            return _mark_document_parse_failed(
                result=result,
                message="Parser returned empty text",
                has_inline_content=bool(content_base64),
            )
    except asyncio.TimeoutError as exc:
        timeout_msg = str(exc) or "Parsing timeout"
        return _mark_document_parse_failed(
            result=result,
            message=timeout_msg,
            has_inline_content=bool(content_base64),
        )
    except Exception as exc:
        logger.error("[MultimodalHandler] Parsing failed for %s: %s", filename, exc, exc_info=True)
        return _mark_document_parse_failed(
            result=result,
            message=str(exc),
            has_inline_content=bool(content_base64),
        )

    parser_metadata = parser_result.metadata if isinstance(parser_result.metadata, dict) else {}
    parsed_text, truncated = apply_attachment_text_limit(parsed_text, custom_settings=custom_settings)

    document_payload = _attach_original_file_to_document(
        document=parser_metadata.get("document"),
        filename=filename,
        mime=mime,
        url=url if isinstance(url, str) and url else None,
        has_inline_content=bool(content_base64),
    )
    if document_payload is None:
        document_payload = _build_compact_attachment_document_manifest(
            filename=filename,
            mime=mime,
            url=url if isinstance(url, str) and url else None,
            parsed_text=parsed_text,
            parser=parser_metadata.get("parser") if isinstance(parser_metadata.get("parser"), str) else "UniversalFileParser",
            status="completed",
            truncated=truncated,
            char_count=len(parsed_text),
            metadata=parser_metadata,
            has_inline_content=bool(content_base64),
        )
    if document_payload is not None:
        result["document"] = document_payload
        page_count = document_payload.get("page_count")
        if isinstance(page_count, int) and page_count > 0:
            result["page_count"] = page_count

    full_text = f"{_attachment_header(int(result['attachment_index']), filename, url)}\n{parsed_text}"
    result["status"] = "completed"
    result["parts"] = [{"type": "text", "text": full_text}]
    result["parsed_text"] = parsed_text
    result["char_count"] = len(parsed_text)
    result["truncated"] = truncated
    result["parser"] = "UniversalFileParser"
    return result


async def _parse_single_attachment(
    *,
    index: int,
    attachment: Any,
    persist_attachments: bool,
    custom_settings: dict[str, Any] | None,
    semaphore: asyncio.Semaphore,
    per_file_timeout: float,
    processor: Any | None,
    image_semaphore: asyncio.Semaphore | None,
    image_data_url_cache: dict[str, asyncio.Task[str]] | None,
) -> dict[str, Any]:
    filename, content_base64, url = _extract_attachment_fields(attachment)
    if isinstance(attachment, dict):
        mime = get_attachment_mime_type(attachment, default="")
    else:
        mime = (
            getattr(attachment, "mime_type", None)
            or getattr(attachment, "mime", None)
            or getattr(attachment, "content_type", None)
            or ""
        )
    result = _build_attachment_result(index=index, filename=filename, url=url, mime=mime)
    url_hint = extract_url_hint_from_text(url) if isinstance(url, str) else None
    if not url_hint and is_url_hint_candidate(filename, mime):
        url_hint = extract_url_hint_from_base64(content_base64)

    if not filename:
        result["error"] = "missing filename"
        return result

    normalized_mime = str(mime or "").partition(";")[0].strip().lower()
    is_raster_image = normalized_mime.startswith("image/") and normalized_mime != "image/svg+xml"
    if is_raster_image:
        if not content_base64 and not _is_runtime_media_ref_url(url):
            result["error"] = "missing image source (content_base64 or runtime media URL)"
            return result
        return await _process_image_attachment(
            result=result,
            content_base64=content_base64 or "",
            image_semaphore=image_semaphore,
            image_data_url_cache=image_data_url_cache,
        )

    if _resolve_audio_media_type(mime, filename):
        return await _process_audio_attachment(
            result=result,
            content_base64=content_base64 or "",
            url=url,
        )

    if not content_base64:
        can_resolve_managed_file_reference = _is_resolvable_file_reference_url(url)
        can_forward_provider_native_file = (
            processor is not None
            and _is_forwardable_external_file_uri(url)
            and _is_gemini_llm_processor(processor)
        )
        can_forward_openai_pdf_reference = (
            processor is not None
            and _is_pdf_attachment(filename=filename, mime=mime)
            and _is_openai_llm_processor(processor)
            and can_resolve_managed_file_reference
        )
        if can_resolve_managed_file_reference or can_forward_provider_native_file or can_forward_openai_pdf_reference:
            return await _process_document_attachment(
                result=result,
                content_base64="",
                persist_attachments=persist_attachments,
                custom_settings=custom_settings,
                url_hint=url_hint,
                semaphore=semaphore,
                per_file_timeout=per_file_timeout,
                processor=processor,
            )
        result["error"] = "missing content_base64"
        return result

    return await _process_document_attachment(
        result=result,
        content_base64=content_base64,
        persist_attachments=persist_attachments,
        custom_settings=custom_settings,
        url_hint=url_hint,
        semaphore=semaphore,
        per_file_timeout=per_file_timeout,
        processor=processor,
    )


def _build_parsed_entry(result: dict[str, Any]) -> tuple[dict[str, Any], int, list[dict[str, Any]]]:
    index = int(result.get("attachment_index", -1))
    filename = str(result.get("filename") or "unknown")
    status = str(result.get("status") or "error")
    url = result.get("url")
    parsed_text = result.get("parsed_text") if isinstance(result.get("parsed_text"), str) else ""
    char_count = result.get("char_count") if isinstance(result.get("char_count"), int) else len(parsed_text)
    truncated = bool(result.get("truncated", False))
    parser_name = result.get("parser") if isinstance(result.get("parser"), str) else None
    mime = result.get("mime") if isinstance(result.get("mime"), str) else None
    error = result.get("error") if isinstance(result.get("error"), str) else None
    parts = result.get("parts") if isinstance(result.get("parts"), list) else []
    page_count = result.get("page_count") if isinstance(result.get("page_count"), int) else None
    document = result.get("document") if isinstance(result.get("document"), dict) else None
    warnings = result.get("warnings") if isinstance(result.get("warnings"), list) else []
    materialization_error = result.get("materialization_error") if isinstance(result.get("materialization_error"), dict) else None

    if status == "completed":
        entry = {
            "filename": filename,
            "parsed_text": parsed_text,
            "char_count": char_count,
            "attachment_index": index,
            "status": "completed",
            "url": url,
            "truncated": truncated,
        }
    elif status == "skipped":
        skip_reason = error or (result.get("skip_reason") if isinstance(result.get("skip_reason"), str) else None)
        entry = {
            "filename": filename,
            "parsed_text": "",
            "char_count": 0,
            "attachment_index": index,
            "status": "skipped",
            "url": url,
            "truncated": False,
        }
        if skip_reason:
            entry["skip_reason"] = skip_reason
        parts = []
    elif status == "failed":
        entry = {
            "filename": filename,
            "parsed_text": "",
            "char_count": 0,
            "attachment_index": index,
            "status": "failed",
            "url": url,
            "truncated": False,
        }
        if error:
            entry["error"] = error
        parts = []
    else:
        error_text = error or "[Attachment error]"
        entry = {
            "filename": filename,
            "parsed_text": error_text,
            "char_count": len(error_text),
            "attachment_index": index,
            "status": "error",
            "url": url,
            "truncated": False,
        }
        parts = [{"type": "text", "text": f"{_attachment_header(index, filename, url)}\n{error_text}"}]

    if parser_name:
        entry["parser"] = parser_name
    if mime:
        entry["mime"] = mime
    if page_count is not None:
        entry["page_count"] = page_count
    if document is not None:
        entry["document"] = _clone_structured_payload(document)
        entry["document_manifest"] = _clone_structured_payload(document)
    if warnings:
        entry["warnings"] = _clone_structured_payload(warnings)
    if materialization_error is not None:
        entry["materialization_error"] = _clone_structured_payload(materialization_error)
    if status == "skipped":
        logger.info("[MultimodalHandler] Attachment %s skipped: %s", filename, entry.get("skip_reason") or error or "")
    return entry, index, parts


def _flatten_parts_in_order(parts_by_index: dict[int, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    final_parts: list[dict[str, Any]] = []
    for index in sorted(parts_by_index.keys()):
        parts = parts_by_index.get(index) or []
        final_parts.extend(parts)
    return final_parts


async def build_multimodal_content(
    input_text: Any,
    processor: Any,
    pipeline_state: dict[str, Any],
    context: Any = None,
    executor_config: Any = None,
) -> list[dict[str, Any]]:
    """현재 요청의 멀티모달 콘텐츠를 구성합니다."""
    del context  # kept for compatibility
    logger.debug("[MultimodalHandler] build_multimodal_content called for current request")

    multimodal_content: list[dict[str, Any]] = []
    if isinstance(input_text, list):
        for part in input_text:
            if isinstance(part, dict):
                multimodal_content.append(part)
            elif isinstance(part, str):
                multimodal_content.append({"type": "text", "text": part})
    else:
        text_value = str(input_text) if input_text is not None else ""
        if text_value:
            multimodal_content.append({"type": "text", "text": text_value})

    config = getattr(processor, "config", None) or {}
    if config.get("multimodal") is False:
        return [part for part in multimodal_content if part.get("type") == "text"]

    attachments = pipeline_state.get("attachments") or []
    persist_attachments = bool(getattr(executor_config, "persist_attachments", True)) if executor_config else True
    if attachments:
        logger.info("[MultimodalHandler] Processing %d attachments via process_attachments...", len(attachments))
        attachment_parts, _ = await process_attachments(
            attachments,
            pipeline_state=pipeline_state,
            executor_config=executor_config,
            persist_attachments=persist_attachments,
            processor=processor,
        )
        multimodal_content.extend(attachment_parts)
        if attachment_parts:
            logger.info("Added %d multimodal parts from attachments", len(attachment_parts))

    if not multimodal_content:
        return []
    logger.info("Built multimodal content with %d parts", len(multimodal_content))
    return multimodal_content


async def process_attachments(
    attachments: list[Any],
    pipeline_state: dict[str, Any] | None = None,
    executor_config: Any = None,
    persist_attachments: bool = True,
    processor: Any | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    첨부파일을 UCF 파트와 히스토리 메타데이터로 변환합니다.
    """
    if not attachments or not persist_attachments:
        return [], []

    state = pipeline_state or {}
    per_file_timeout = max(1.0, min(float(state.get("attachment_parse_timeout", 30.0)), 60.0))
    max_concurrency = max(1, int(state.get("attachment_parse_concurrency", 4)))
    semaphore = asyncio.Semaphore(max_concurrency)
    image_data_url_cache: dict[str, asyncio.Task[str]] = {}
    custom_settings = getattr(executor_config, "custom_settings", None) if executor_config else None

    tasks = [
        asyncio.create_task(
            _parse_single_attachment(
                index=index,
                attachment=attachment,
                persist_attachments=persist_attachments,
                custom_settings=custom_settings,
                semaphore=semaphore,
                per_file_timeout=per_file_timeout,
                processor=processor,
                image_semaphore=semaphore,
                image_data_url_cache=image_data_url_cache,
            )
        )
        for index, attachment in enumerate(attachments)
    ]
    if not tasks:
        return [], []

    results = await asyncio.gather(*tasks)
    parsed_for_history: list[dict[str, Any]] = []
    parts_by_index: dict[int, list[dict[str, Any]]] = {}

    for result in results:
        entry, index, parts = _build_parsed_entry(result)
        if str(entry.get("status") or "") != "skipped":
            parsed_for_history.append(entry)
        parts_by_index[index] = parts

    return _flatten_parts_in_order(parts_by_index), parsed_for_history
