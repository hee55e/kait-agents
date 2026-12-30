from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse, urlunparse
from uuid import UUID

from kait_os_main.core.common.attachment_parsing_policy import (
    apply_attachment_text_limit,
    resolve_parser_key,
    should_parse_attachment,
    should_parse_text_url,
    skip_reason_for_attachment,
)
from kait_os_main.core.common.handlers.multimodal_parts.execution.pdf_pages import (
    render_pdf_page_pngs,
    select_pdf_pages,
)
from kait_os_main.core.common.handlers.multimodal_parts.execution.video import MAX_VIDEO_INPUT_BYTES
from kait_os_main.core.execution.executor_config_access import get_executor_config_value
from kait_os_main.utils.text_truncation import truncate_text_middle

try:
    from kait_os_main.core.config import Config
    from kait_os_main.modules.content_processing.parsers import UniversalFileParser
    from kait_os_main.modules.content_processing.parsers.base import ParserResult

    PARSER_AVAILABLE = True
except Exception:  # pragma: no cover - optional parser dependency boundary
    Config = None  # type: ignore[assignment]
    UniversalFileParser = None  # type: ignore[assignment]
    ParserResult = Any  # type: ignore[misc,assignment]
    PARSER_AVAILABLE = False

from .analyze import ensure_decodable_image_asset, render_gif_perception_sheet, render_reference_sheet
from .contracts import (
    ASSET_KIND_AUDIO,
    ASSET_KIND_FILE,
    ASSET_KIND_IMAGE,
    ASSET_KIND_VIDEO,
    INTERNAL_SOURCE_KIND_LOCAL_PATH,
    SOURCE_KIND_ATTACHMENT_URL,
    SOURCE_KIND_DATA_URL,
    SOURCE_KIND_FILES_URL,
    SOURCE_KIND_HTTP_URL,
    SOURCE_KIND_PROFILE_UPLOAD_URL,
    SOURCE_KIND_RUNTIME_ASSET_URL,
    SOURCE_KIND_WORKSPACE_PATH,
    AssetContractError,
    ResolvedAssetSource,
    canonical_sha256,
    infer_asset_kind,
    infer_asset_source_kind,
    normalize_mime_type,
    normalize_public_url_path,
    normalize_relative_files_key,
)
from .ingest import persist_resolved_asset_to_files, preflight_asset_persistence
from .source_resolver import resolve_source

_PERCEIVABLE_ASSET_KINDS = {ASSET_KIND_IMAGE, ASSET_KIND_AUDIO, ASSET_KIND_VIDEO}
_ALLOWED_TARGET_TYPES = {"auto", *_PERCEIVABLE_ASSET_KINDS}
_ALLOWED_DETAIL = {"low", "auto", "high"}
_DEFAULT_MAX_BYTES = 15 * 1024 * 1024
_DEFAULT_MAX_TOTAL_BYTES = 30 * 1024 * 1024
_MAX_SOURCES = 20
_SOURCE_FIELDS = frozenset({"kind", "value"})
_FAILURE_SOURCE_VALUE_MAX_CHARS = 500
_PARSE_DIRECT_URL_KINDS = {"http_url"}
_PARSEABLE_YOUTUBE_FILENAME = "link.yturl"

_PDF_MIME_TYPE = "application/pdf"
_PDF_RENDER_DPI_BY_DETAIL = {"low": 96, "auto": 144, "high": 192}
_MAX_PDF_PAGES_PER_PERCEIVE = 12
# Explicit `pages` selections may ask for more than the default first-page window.
_MAX_SELECTED_PDF_PAGES_PER_PERCEIVE = 20
_PDF_PAGE_SPEC_PART_RE = re.compile(r"^\s*(\d+)\s*(?:-\s*(\d+)\s*)?$")

_PERSISTENCE_REQUIRED_SOURCE_KINDS = {
    SOURCE_KIND_WORKSPACE_PATH,
    INTERNAL_SOURCE_KIND_LOCAL_PATH,
    SOURCE_KIND_DATA_URL,
    SOURCE_KIND_HTTP_URL,
}


def _auto_source_declares_perceivable_media(*, source_kind: str, source_value: str) -> bool:
    if source_kind not in _PERSISTENCE_REQUIRED_SOURCE_KINDS:
        return False

    mime_type: str | None = None
    source_hint = source_value
    if source_kind == SOURCE_KIND_DATA_URL:
        header = source_value.partition(",")[0]
        media_type = header[5:].split(";", 1)[0].strip().lower() if header.lower().startswith("data:") else ""
        mime_type = media_type if "/" in media_type else None
        source_hint = None
    elif source_kind == SOURCE_KIND_HTTP_URL:
        source_hint = urlparse(source_value).path

    return infer_asset_kind(mime_type=mime_type, source_hint=source_hint) in _PERCEIVABLE_ASSET_KINDS


@dataclass(frozen=True)
class _ParsingScope:
    persist_attachments: bool
    custom_settings: dict[str, Any]
    source: str


def _is_http_url(value: Any) -> bool:
    parsed = urlparse(str(value or "").strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _is_youtube_url(value: Any) -> bool:
    parsed = urlparse(str(value or "").strip())
    host = (parsed.netloc or "").lower()
    return host in {"youtu.be", "www.youtu.be"} or host.endswith("youtube.com")


def _coerce_uuid(value: Any) -> UUID | Any | None:
    if value in (None, ""):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except Exception:
        return value


def _custom_settings_from_config(executor_config: Any) -> dict[str, Any] | None:
    custom_settings = get_executor_config_value(executor_config, "custom_settings")
    return custom_settings if isinstance(custom_settings, dict) else None


async def _resolve_parsing_scope(context: dict[str, Any] | None) -> _ParsingScope | None:
    """Resolve KAIT Studio attachment parsing settings for perceive without exposing them in public args."""
    if not isinstance(context, dict):
        return None

    executor_config = None
    source = ""
    for key in ("executor_config", "_executor_config", "user_config"):
        if context.get(key) is not None:
            executor_config = context.get(key)
            source = f"context.{key}"
            break

    custom_settings = _custom_settings_from_config(executor_config) if executor_config is not None else None
    if custom_settings is None and isinstance(context.get("custom_settings"), dict):
        custom_settings = dict(context["custom_settings"])
        source = "context.custom_settings"

    if executor_config is None and custom_settings is None:
        db = context.get("db")
        user_id = _coerce_uuid(context.get("user_id") or context.get("owner_user_id") or context.get("account_id"))
        if db is not None and user_id is not None:
            try:
                from kait_os_main.crud.user import get_user_config

                executor_config = await get_user_config(db, user_id)
                custom_settings = _custom_settings_from_config(executor_config)
                source = "user_executor_config"
            except Exception:
                executor_config = None
                custom_settings = None

    if custom_settings is None:
        return None

    persist_value = get_executor_config_value(executor_config, "persist_attachments") if executor_config is not None else None
    persist_attachments = persist_value if isinstance(persist_value, bool) else True
    return _ParsingScope(
        persist_attachments=bool(persist_attachments),
        custom_settings=dict(custom_settings),
        source=source or "context",
    )


def _normalize_target_type(raw_value: Any) -> str:
    normalized = str(raw_value or "auto").strip().lower()
    if normalized not in _ALLOWED_TARGET_TYPES:
        raise AssetContractError(
            f"Unsupported target_type: {raw_value}",
            error_code="invalid_target_type",
            detail={"target_type": raw_value},
        )
    return normalized


def _normalize_detail(raw_value: Any) -> str:
    normalized = str(raw_value or "auto").strip().lower()
    if normalized not in _ALLOWED_DETAIL:
        raise AssetContractError(
            f"Unsupported detail: {raw_value}",
            error_code="invalid_detail",
            detail={"detail": raw_value},
        )
    return normalized


def _coerce_max_bytes(raw_value: Any, *, field_name: str, default: int) -> int:
    if raw_value in (None, ""):
        return default
    try:
        value = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise AssetContractError(
            f"{field_name} must be an integer",
            error_code="invalid_limit",
            detail={field_name: raw_value},
        ) from exc
    if value < 1024:
        raise AssetContractError(
            f"{field_name} must be at least 1024",
            error_code="invalid_limit",
            detail={field_name: raw_value},
        )
    return value


def _summarize_failure_source_value(*, source_kind: Any, source_value: Any) -> str | None:
    raw = str(source_value or "").strip()
    if not raw:
        return None
    normalized_kind = str(source_kind or "").strip().lower()
    if normalized_kind == "data_url" or raw.lower().startswith("data:"):
        header, _sep, _payload = raw.partition(",")
        mime_type = header[5:].split(";", 1)[0] if header.lower().startswith("data:") else ""
        digest = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]
        return f"data:{mime_type or 'application/octet-stream'};length={len(raw)};sha256={digest}"

    parsed_url = urlparse(raw)
    if parsed_url.scheme.lower() in {"http", "https"} and parsed_url.hostname:
        hostname = parsed_url.hostname
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        try:
            port = parsed_url.port
        except ValueError:
            port = None
        netloc = f"{hostname}:{port}" if port is not None else hostname
        sanitized = urlunparse((parsed_url.scheme.lower(), netloc, parsed_url.path or "/", "", "", ""))
        return truncate_text_middle(sanitized, max_chars=_FAILURE_SOURCE_VALUE_MAX_CHARS)
    if len(raw) <= _FAILURE_SOURCE_VALUE_MAX_CHARS:
        return raw
    return truncate_text_middle(raw, max_chars=_FAILURE_SOURCE_VALUE_MAX_CHARS)


def _failure_source_payload(source: Any) -> dict[str, Any] | None:
    if not isinstance(source, dict):
        return None
    payload: dict[str, Any] = {}
    source_kind = str(source.get("kind") or "").strip()
    if source_kind:
        payload["kind"] = source_kind
    value = _summarize_failure_source_value(source_kind=source_kind, source_value=source.get("value"))
    if value is not None:
        payload["value"] = value
    return payload or None


def _append_failure_source(failure: dict[str, Any], source: Any) -> dict[str, Any]:
    public_source = _failure_source_payload(source)
    if public_source is not None:
        failure["source"] = public_source
    return failure


def _build_segment(*, resolved: ResolvedAssetSource, url: str, detail: str) -> dict[str, Any]:
    if resolved.asset_kind == ASSET_KIND_IMAGE:
        return {
            "type": "image_url",
            "image_url": {
                "url": url,
                "detail": detail,
            },
        }

    return {
        "type": "file",
        "file_url": url,
        "mime_type": resolved.mime_type,
    }


def _build_text_segment(
    *,
    text: str,
    filename: str,
    mime_type: str,
    source_index: int,
    parser: str | None,
    truncated: bool,
    source_url: str | None = None,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "source_index": source_index,
        "filename": filename,
        "mime_type": mime_type,
    }
    if parser:
        metadata["parser"] = parser
    if source_url:
        metadata["source_url"] = source_url
    if truncated:
        metadata["truncated"] = True
    return {
        "type": "text",
        "text": text,
        "metadata": metadata,
    }


def _parser_name_from_result(result: Any) -> str | None:
    metadata = getattr(result, "metadata", None)
    if isinstance(metadata, dict):
        parser = metadata.get("parser") or metadata.get("engine") or metadata.get("source")
        if parser:
            return str(parser)
    return None


def _parse_timeout_seconds() -> float:
    try:
        value = float(getattr(Config, "ATTACHMENT_PARSING_TIMEOUT", 30) or 30) if Config is not None else 30.0
    except Exception:
        value = 30.0
    return max(0.001, value)


def _parsed_text_hard_cap_chars() -> int:
    try:
        value = int(getattr(Config, "MAX_PARSED_TEXT_LENGTH", 100000) or 100000) if Config is not None else 100000
    except Exception:
        value = 100000
    return value if value > 0 else 100000


async def _parse_bytes_for_perceive(
    *,
    filename: str,
    payload_bytes: bytes,
    mime_type: str,
    source_index: int,
    parsing_scope: _ParsingScope,
    source_url: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not PARSER_AVAILABLE or UniversalFileParser is None:
        raise AssetContractError(
            "Attachment parser is not available for perceive",
            error_code="parser_unavailable",
        )

    result = await asyncio.wait_for(
        asyncio.to_thread(UniversalFileParser.parse_result, filename, payload_bytes),
        timeout=_parse_timeout_seconds(),
    )
    parsed_text = str(getattr(result, "text", "") or "")
    if not parsed_text.strip():
        raise AssetContractError(
            "No text could be parsed from source",
            error_code="parse_empty",
            detail={"filename": filename, "mime_type": mime_type},
        )
    original_parsed_text_chars = len(parsed_text)
    parsed_text, settings_truncated = apply_attachment_text_limit(
        parsed_text,
        custom_settings=parsing_scope.custom_settings,
    )
    hard_cap = _parsed_text_hard_cap_chars()
    hard_cap_truncated = len(parsed_text) > hard_cap
    if hard_cap_truncated:
        parsed_text = truncate_text_middle(parsed_text, max_chars=hard_cap)
    truncated = settings_truncated or hard_cap_truncated
    parser_name = _parser_name_from_result(result)
    result_metadata = getattr(result, "metadata", None)
    if source_url is None and isinstance(result_metadata, dict):
        candidate_source = str(result_metadata.get("source") or "").strip()
        if _is_http_url(candidate_source):
            source_url = candidate_source
    segment = _build_text_segment(
        text=parsed_text,
        filename=filename,
        mime_type=mime_type,
        source_index=source_index,
        parser=parser_name,
        truncated=truncated,
        source_url=source_url,
    )
    parsed_asset = {
        "asset_kind": ASSET_KIND_FILE,
        "reference_kind": "parsed_text",
        "mime_type": mime_type,
        "filename": filename,
        "byte_size": len(payload_bytes),
        "content_hash": f"sha256:{hashlib.sha256(payload_bytes).hexdigest()}",
        "parsed_text_chars": len(parsed_text),
    }
    if parser_name:
        parsed_asset["parser"] = parser_name
    if source_url:
        parsed_asset["source_url"] = source_url
    if truncated:
        parsed_asset["truncated"] = True
        parsed_asset["original_parsed_text_chars"] = original_parsed_text_chars
    return segment, parsed_asset


async def _parse_direct_youtube_url_for_perceive(
    *,
    source_value: str,
    source_index: int,
    parsing_scope: _ParsingScope,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    if not _is_http_url(source_value) or not _is_youtube_url(source_value):
        return None
    if not should_parse_text_url(
        persist_attachments=parsing_scope.persist_attachments,
        custom_settings=parsing_scope.custom_settings,
        url_hint=source_value,
    ):
        raise AssetContractError(
            "parsing skipped by settings (YouTube Link)",
            error_code="parse_skipped_by_settings",
            detail={"parser_key": "youtube", "source": parsing_scope.source},
        )
    return await _parse_bytes_for_perceive(
        filename=_PARSEABLE_YOUTUBE_FILENAME,
        payload_bytes=source_value.encode("utf-8"),
        mime_type="text/uri-list",
        source_index=source_index,
        parsing_scope=parsing_scope,
    )


async def _parse_resolved_file_for_perceive(
    *,
    resolved: ResolvedAssetSource,
    source_kind: str,
    source_value: str,
    source_index: int,
    parsing_scope: _ParsingScope | None,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    if parsing_scope is None or resolved.asset_kind != ASSET_KIND_FILE:
        return None

    url_hint = source_value if _is_http_url(source_value) else (
        resolved.resolved_source if _is_http_url(resolved.resolved_source) else None
    )
    normalized_mime = str(resolved.mime_type or "").strip().lower()
    if (
        source_kind in _PARSE_DIRECT_URL_KINDS
        and url_hint
        and not _is_youtube_url(url_hint)
        and normalized_mime in {"text/html", "application/xhtml+xml"}
    ):
        if not should_parse_text_url(
            persist_attachments=parsing_scope.persist_attachments,
            custom_settings=parsing_scope.custom_settings,
            url_hint=url_hint,
        ):
            raise AssetContractError(
                "parsing skipped by settings (Inline URL)",
                error_code="parse_skipped_by_settings",
                detail={"parser_key": "url", "source": parsing_scope.source, "mime_type": resolved.mime_type},
            )
        html_filename = str(resolved.filename or "asset").strip() or "asset"
        if not html_filename.lower().endswith((".html", ".htm", ".xhtml")):
            html_filename += ".xhtml" if normalized_mime == "application/xhtml+xml" else ".html"
        return await _parse_bytes_for_perceive(
            filename=html_filename,
            payload_bytes=resolved.payload_bytes,
            mime_type=resolved.mime_type or "text/html",
            source_index=source_index,
            parsing_scope=parsing_scope,
            source_url=url_hint,
        )

    if not should_parse_attachment(
        filename=resolved.filename or None,
        mime=resolved.mime_type or None,
        persist_attachments=parsing_scope.persist_attachments,
        custom_settings=parsing_scope.custom_settings,
        url_hint=url_hint,
    ):
        parser_key = resolve_parser_key(resolved.filename or None, resolved.mime_type or None, url_hint=url_hint)
        raise AssetContractError(
            skip_reason_for_attachment(resolved.filename or None, resolved.mime_type or None, url_hint=url_hint),
            error_code="parse_skipped_by_settings",
            detail={
                "parser_key": parser_key,
                "source": parsing_scope.source,
                "filename": resolved.filename,
                "mime_type": resolved.mime_type,
            },
        )

    return await _parse_bytes_for_perceive(
        filename=resolved.filename or "asset.bin",
        payload_bytes=resolved.payload_bytes,
        mime_type=resolved.mime_type or "application/octet-stream",
        source_index=source_index,
        parsing_scope=parsing_scope,
    )


def _invalid_pages_error(message: str, *, pages: Any) -> AssetContractError:
    return AssetContractError(
        message,
        error_code="invalid_pages",
        detail={
            "pages": pages,
            "expected": "1-based pages such as \"3\", \"1-5\" or \"1-3,8\" (or a list of integers)",
            "max_pages": _MAX_SELECTED_PDF_PAGES_PER_PERCEIVE,
        },
    )


def _parse_pdf_page_spec(pages: Any) -> list[int] | None:
    """Parse ``pages`` ("3", "1-5", "1-3,8" or a list of ints) into ordered unique 1-based pages."""
    if pages is None or pages == "" or pages == []:
        return None
    parts = pages if isinstance(pages, list) else str(pages).split(",")
    selected: list[int] = []
    for part in parts:
        if isinstance(part, bool):
            raise _invalid_pages_error("pages entries must be page numbers or ranges", pages=pages)
        if isinstance(part, int):
            start = end = part
        else:
            match = _PDF_PAGE_SPEC_PART_RE.fullmatch(str(part))
            if match is None:
                raise _invalid_pages_error(f"Invalid page selection: {part!r}", pages=pages)
            start = int(match.group(1))
            end = int(match.group(2) or match.group(1))
        if start < 1 or end < start:
            raise _invalid_pages_error(f"Invalid page range: {part!r}", pages=pages)
        for page_number in range(start, end + 1):
            if page_number in selected:
                continue
            selected.append(page_number)
            if len(selected) > _MAX_SELECTED_PDF_PAGES_PER_PERCEIVE:
                raise _invalid_pages_error(
                    f"pages selects more than {_MAX_SELECTED_PDF_PAGES_PER_PERCEIVE} pages; split the request",
                    pages=pages,
                )
    return selected


def _is_pdf_asset(resolved: ResolvedAssetSource) -> bool:
    return str(resolved.mime_type or "").strip().lower() == _PDF_MIME_TYPE or str(
        resolved.filename or ""
    ).strip().lower().endswith(".pdf")


def _render_pdf_page_images_sync(
    *,
    resolved: ResolvedAssetSource,
    detail: str,
    pages: list[int] | None = None,
) -> tuple[list[tuple[int, bytes, int, int]], int]:
    try:
        import fitz  # PyMuPDF
    except Exception as exc:  # pragma: no cover - required production dependency boundary
        raise AssetContractError(
            "PDF image rendering is unavailable for perceive",
            error_code="pdf_renderer_unavailable",
            status_code=503,
        ) from exc

    try:
        document = fitz.open(stream=resolved.payload_bytes, filetype="pdf")
    except Exception as exc:
        raise AssetContractError(
            "PDF could not be opened for image perception",
            error_code="pdf_decode_failed",
            detail={"filename": resolved.filename, "mime_type": resolved.mime_type},
        ) from exc

    try:
        page_count = int(getattr(document, "page_count", 0) or 0)
    finally:
        document.close()
    if page_count <= 0:
        raise AssetContractError(
            "PDF contains no renderable pages",
            error_code="pdf_empty",
            detail={"filename": resolved.filename},
        )
    if pages is not None:
        out_of_range = [page_number for page_number in pages if page_number > page_count]
        if out_of_range:
            raise AssetContractError(
                f"Requested PDF pages are out of range (the PDF has {page_count} pages)",
                error_code="pdf_pages_out_of_range",
                detail={"filename": resolved.filename, "page_count": page_count, "out_of_range_pages": out_of_range},
            )
    selected_pages = select_pdf_pages(
        page_count,
        pages,
        max_pages=_MAX_SELECTED_PDF_PAGES_PER_PERCEIVE if pages is not None else _MAX_PDF_PAGES_PER_PERCEIVE,
    )
    try:
        return (
            render_pdf_page_pngs(
                resolved.payload_bytes,
                page_numbers=selected_pages,
                dpi=_PDF_RENDER_DPI_BY_DETAIL[detail],
            ),
            page_count,
        )
    except Exception as exc:
        raise AssetContractError(
            "PDF pages could not be rendered for image perception",
            error_code="pdf_render_failed",
            detail={"filename": resolved.filename},
        ) from exc


async def _perceive_pdf_as_page_images(
    *,
    resolved: ResolvedAssetSource,
    detail: str,
    context: dict[str, Any] | None,
    pages: list[int] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    await preflight_asset_persistence(
        workspace_dir="perceived_multimodal",
        context=context,
    )
    rendered_pages, page_count = await asyncio.to_thread(
        _render_pdf_page_images_sync,
        resolved=resolved,
        detail=detail,
        pages=pages,
    )

    stem = str(resolved.filename or "document.pdf").rsplit(".", 1)[0] or "document"
    source_digest = resolved.content_hash.removeprefix("sha256:")[:16] or hashlib.sha256(
        resolved.payload_bytes
    ).hexdigest()[:16]
    segments: list[dict[str, Any]] = []
    assets: list[dict[str, Any]] = []
    for page_number, png_bytes, width, height in rendered_pages:
        filename = f"{stem}-{source_digest}-page-{page_number:04d}.png"
        page_asset = ResolvedAssetSource(
            source_kind=resolved.source_kind,
            source_value=resolved.source_value,
            asset_kind=ASSET_KIND_IMAGE,
            reference_kind="pdf_page_image",
            payload_bytes=png_bytes,
            mime_type="image/png",
            filename=filename,
            byte_size=len(png_bytes),
            content_hash=f"sha256:{hashlib.sha256(png_bytes).hexdigest()}",
            metadata={
                "source_filename": resolved.filename,
                "source_mime_type": resolved.mime_type,
                "page_number": page_number,
                "page_count": page_count,
                "width": width,
                "height": height,
                "dpi": _PDF_RENDER_DPI_BY_DETAIL[detail],
            },
        )
        persisted = await persist_resolved_asset_to_files(
            page_asset,
            workspace_dir="perceived_multimodal",
            overwrite=False,
            context=context,
            preferred_filename=filename,
            collision_mode="reuse_or_hash_suffix",
        )
        if not persisted.canonical_url:
            raise AssetContractError(
                "Rendered PDF page could not be materialized into a canonical URL",
                error_code="persist_failed",
                detail={"page_number": page_number, "filename": filename},
            )
        segment = _build_segment(resolved=persisted, url=persisted.canonical_url, detail=detail)
        segment["metadata"] = dict(page_asset.metadata)
        asset_payload = persisted.asset_payload()
        asset_payload.update(page_asset.metadata)
        assets.append(asset_payload)
        segments.append(segment)

    # Only the default first-page window truncates; an explicit selection is complete by definition.
    if pages is None and page_count > len(rendered_pages):
        for asset in assets:
            asset["truncated"] = True
            asset["materialized_page_count"] = len(rendered_pages)
    return segments, assets


def _unsupported_perception_detail(
    *,
    resolved: ResolvedAssetSource,
    requested_target_type: str,
) -> dict[str, Any]:
    return {
        "asset_kind": resolved.asset_kind,
        "mime_type": resolved.mime_type,
        "filename": resolved.filename,
        "requested_target_type": requested_target_type,
        "supported_asset_kinds": sorted(_PERCEIVABLE_ASSET_KINDS),
    }


def _unsupported_perception_message(*, resolved: ResolvedAssetSource, requested_target_type: str) -> str:
    return (
        "Unsupported file type for perceive: "
        f"asset_kind={resolved.asset_kind or 'unknown'}, "
        f"mime_type={resolved.mime_type or 'unknown'}, "
        f"filename={resolved.filename or 'unknown'}, "
        f"requested_target_type={requested_target_type}. "
        "Perceive supports image, audio, and video sources only."
    )


def _coerce_perceived_asset_kind(*, resolved: ResolvedAssetSource, requested_target_type: str) -> str:
    inferred = str(resolved.asset_kind or "").strip().lower()
    if requested_target_type == "auto":
        if inferred in _PERCEIVABLE_ASSET_KINDS:
            return inferred
        raise AssetContractError(
            _unsupported_perception_message(
                resolved=resolved,
                requested_target_type=requested_target_type,
            ),
            error_code="unsupported_asset_kind",
            detail=_unsupported_perception_detail(
                resolved=resolved,
                requested_target_type=requested_target_type,
            ),
        )

    if inferred not in _PERCEIVABLE_ASSET_KINDS:
        raise AssetContractError(
            _unsupported_perception_message(
                resolved=resolved,
                requested_target_type=requested_target_type,
            ),
            error_code="unsupported_asset_kind",
            detail=_unsupported_perception_detail(
                resolved=resolved,
                requested_target_type=requested_target_type,
            ),
        )
    if inferred != requested_target_type:
        raise AssetContractError(
            f"Requested target_type '{requested_target_type}' does not match resolved asset kind '{inferred}'.",
            error_code="unsupported_asset_kind",
            detail=_unsupported_perception_detail(
                resolved=resolved,
                requested_target_type=requested_target_type,
            ),
        )
    return requested_target_type


def _validate_video_window(window: dict[str, Any]) -> None:
    def invalid(hint: str) -> AssetContractError:
        return AssetContractError(hint, error_code="invalid_video_window")

    if not isinstance(window, dict) or set(window) - {"mode", "start_seconds", "end_seconds", "fps", "crop"}:
        raise invalid("Use mode, start_seconds, end_seconds, fps or crop in video_window.")
    mode = window.get("mode", "both")
    if mode not in ("metadata", "frames", "audio", "both"):
        raise invalid("Use mode metadata, frames, audio or both.")
    if mode == "metadata" and len(window) != 1:
        raise invalid("Metadata has no time range or frames.")
    if mode == "audio" and ("fps" in window or "crop" in window):
        raise invalid("Audio-only reads do not accept frame options.")
    for key in ("start_seconds", "end_seconds", "fps"):
        value = window.get(key, 0)
        if type(value) not in (float, int) or not 0 <= value < 1e9:
            raise invalid(f"{key} must be a finite, non-negative number.")
    if not 0 < window.get("fps", 2) <= 60:
        raise invalid("Use 0 < fps <= 60.")
    if "end_seconds" in window and window["end_seconds"] <= window.get("start_seconds", 0):
        raise invalid("end_seconds must follow start_seconds.")
    if "crop" in window:
        crop = window["crop"]
        if not isinstance(crop, dict) or set(crop) != {"x", "y", "width", "height"} or any(
            type(v) is not int or v < (0 if k in ("x", "y") else 1) for k, v in crop.items()
        ):
            raise invalid("Use a source-pixel crop with x, y, width and height.")


def _video_selection(window: dict[str, Any], info: dict[str, Any], detail: str) -> dict[str, Any]:
    mode = window.get("mode", "both")
    if mode == "metadata":
        return {}
    start = window.get("start_seconds", 0)
    end = min(window.get("end_seconds", start + 6), info["duration_seconds"])
    if end <= start or end - start > 30:
        raise AssetContractError("Choose up to 30 seconds inside the video.", error_code="invalid_video_window")
    request: dict[str, Any] = {"start_seconds": start, "end_seconds": end, "modalities": []}
    if mode != "audio":
        fps = window.get("fps", 2)
        if (end - start) * fps > 24 + 1e-8:
            raise AssetContractError("Choose a shorter window or lower fps (24 frames max).", error_code="invalid_video_window")
        frames = {"fps": fps}
        w, h = info["width"], info["height"]
        crop = window.get("crop")
        if crop:
            if crop["x"] + crop["width"] > w or crop["y"] + crop["height"] > h:
                raise AssetContractError("Crop exceeds source dimensions.", error_code="invalid_video_window")
            frames["crop"] = dict(crop)
            w, h = crop["width"], crop["height"]
        scale = min(1, {"low": 384, "auto": 768, "high": 1280}[detail] / max(w, h))
        frames["size"] = {"width": max(1, round(w * scale)), "height": max(1, round(h * scale))}
        request["frames"] = frames
        request["modalities"].append("frames")
    if mode != "frames" and info["has_audio"]:
        request["modalities"].append("audio")
    if not request["modalities"]:
        raise AssetContractError("This video has no audio track.", error_code="no_audio_track")
    return request


async def resolve_video_selection(ref: str, *, context: dict[str, Any], max_bytes: int) -> bytes | None:
    """Reopen managed video bytes only. An old selection never authorizes an external fetch."""
    from .access_control import assert_asset_owner_access_allowed

    if ref.startswith("/files/"):
        key = normalize_relative_files_key(ref[7:])
        if ref != f"/files/{key}" or any(ch in ref for ch in "\\:?#%\x00"):
            return None
        if key.split("/", 1)[0].casefold() == "attachments":
            from kait_os_main.core.common.handlers.attachment import OwnedAttachmentTooLargeError, read_owned_attachment

            try:
                return await asyncio.to_thread(
                    read_owned_attachment, ref, user_id=context.get("user_id"), max_bytes=max_bytes, report_oversize=True
                )
            except OwnedAttachmentTooLargeError as exc:
                hint = (
                    "Use a smaller video file."
                    if exc.byte_size > MAX_VIDEO_INPUT_BYTES
                    else "Check the requested and connector byte limits or use a smaller original; a shorter window reads the same file."
                )
                raise AssetContractError(
                    f"Video attachment is {exc.byte_size} bytes; limit is {max_bytes} bytes. {hint}",
                    error_code="asset_too_large",
                    detail={"byte_size": exc.byte_size, "max_bytes": max_bytes},
                    status_code=413,
                ) from exc
    elif not ref.startswith("/api/v1/video-search/assets/"):
        return None
    kind = infer_asset_source_kind(ref)
    if kind not in (SOURCE_KIND_FILES_URL, SOURCE_KIND_RUNTIME_ASSET_URL):
        return None
    resolved = await resolve_source(source_kind=kind, source_value=ref, context=context, max_bytes=max_bytes)
    assert_asset_owner_access_allowed(canonical_url=ref, asset_metadata=resolved.metadata, context=context)
    return resolved.payload_bytes if resolved.asset_kind == ASSET_KIND_VIDEO else None


async def _video_window_result(
    resolved: ResolvedAssetSource, window: dict[str, Any], detail: str, context: dict[str, Any] | None
) -> dict[str, Any]:
    from kait_os_main.core.common.handlers.multimodal_parts.execution.video import VideoReadError, video_metadata

    from .access_control import assert_asset_owner_access_allowed

    assert_asset_owner_access_allowed(
        canonical_url=resolved.canonical_url or "", asset_metadata=resolved.metadata, context=context
    )
    try:
        info = await asyncio.to_thread(video_metadata, resolved.payload_bytes)
    except VideoReadError as exc:
        raise AssetContractError(str(exc), error_code="unreadable_video") from exc
    request = _video_selection(window, info, detail)
    if request and not resolved.canonical_url:
        resolved = await persist_resolved_asset_to_files(
            resolved, workspace_dir="perceived_multimodal", context=context, collision_mode="reuse_or_hash_suffix"
        )
    description = (
        f"Video: {info['duration_seconds']:.6f}s, {info['width']}x{info['height']}, "
        f"{info['source_fps']:.6g} fps; audio track: {'yes' if info['has_audio'] else 'no'}. "
    )
    parts: list[dict[str, Any]] = [{
        "type": "text", "text": description + ("Requested samples follow if available." if request else "Metadata only; no frames or audio.")
    }]
    if request:
        url = resolved.canonical_url
        if not url or not url.startswith(("/files/", "/api/v1/")):
            raise AssetContractError("Video needs a managed source.", error_code="unavailable_video")
        # History contains a replayable selection, not generated frame files or data URLs.
        part = _build_segment(resolved=resolved, url=url, detail=detail)
        part["video_window"] = {
            "request": request, "digest": canonical_sha256(resolved.payload_bytes), "detail": detail,
            "byte_size": len(resolved.payload_bytes),
        }
        parts.append(part)
    return {"segments": parts, "assets": [{**resolved.asset_payload(), "video_metadata": info, "video_window": request}]}


async def _perceive_reference_sheet(
    sources: list[dict[str, Any]], detail: str, context: dict[str, Any] | None,
    max_bytes: int, max_total: int, timeout: float | None,
) -> dict[str, Any]:
    """Only requests explicitly selected by the caller; never an automatic search side effect."""
    import httpx
    from kait_os_main.services.system.config_provider import load_assets_config

    if timeout is not None and (type(timeout) not in (float, int) or not 0 < timeout <= 180):
        raise AssetContractError('Use 0 < download_timeout_seconds <= 180', error_code='invalid_timeout')
    policy = await load_assets_config(context)
    if not policy.enabled or not policy.allow_media_perception:
        raise AssetContractError('Image perception disabled', error_code='perception_disabled')
    await preflight_asset_persistence(workspace_dir='perceived_multimodal', context=context)
    per_image = min(max_bytes, policy.max_bytes_per_source, 8 * 1024 * 1024)
    remaining = min(max_total, policy.max_total_bytes, 24 * 1024 * 1024)
    deadline = min(8.0, float(timeout) if timeout is not None else 8.0)
    failures: dict[int, str] = {}

    async def read(index: int, budget: int) -> tuple[bytes | None, int]:
        if budget < 1:
            failures[index] = 'asset_too_large'
            return None, 0
        try:
            async with asyncio.timeout(deadline):
                resolved = await resolve_source(
                    source_kind=SOURCE_KIND_HTTP_URL, source_value=sources[index]['value'], context=context,
                    max_bytes=budget, download_timeout_seconds=deadline,
                )
            if resolved.asset_kind != ASSET_KIND_IMAGE:
                failures[index] = 'not_an_image'
                return None, len(resolved.payload_bytes)
            return resolved.payload_bytes, len(resolved.payload_bytes)
        except AssetContractError as exc:
            failures[index] = exc.error_code
        except httpx.HTTPStatusError as exc:
            failures[index] = f'http_{exc.response.status_code}'
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, OSError, ValueError) as exc:
            # Error strings may contain query credentials. Report the affected slot instead.
            failures[index] = type(exc).__name__
        return None, 0

    inputs: list[bytes | None] = []
    for start in range(0, len(sources), 3):
        batch = range(start, min(start + 3, len(sources)))
        share = min(per_image, remaining // len(batch))
        blobs = await asyncio.gather(*(read(i, share) for i in batch))
        inputs.extend(payload for payload, _ in blobs)
        remaining -= sum(size for _, size in blobs)
    png, cells = await asyncio.to_thread(render_reference_sheet, inputs)
    for i, cell in enumerate(cells):
        if cell.get('unavailable'):
            failures.setdefault(i, cell.pop('error_code', 'unreadable_image'))
    rejected = [{'index': i, 'error_code': failures[i], 'error': 'Image unavailable'} for i in sorted(failures)]
    if len(rejected) == len(inputs):
        raise AssetContractError('No usable stills', error_code='perception_failed', detail={'failures': rejected})
    if len(png) > remaining:
        raise AssetContractError('Contact sheet exceeds remaining byte budget', error_code='asset_too_large')
    digest = canonical_sha256(png)
    sheet = ResolvedAssetSource(
        source_kind=SOURCE_KIND_HTTP_URL, source_value='[reference sheet]', asset_kind=ASSET_KIND_IMAGE,
        reference_kind='contact_sheet', payload_bytes=png, mime_type='image/png',
        filename=f'references-{digest[7:31]}.png', byte_size=len(png), content_hash=digest,
    )
    saved = await persist_resolved_asset_to_files(
        sheet, workspace_dir='perceived_multimodal', context=context, collision_mode='reuse_or_hash_suffix',
    )
    if not saved.canonical_url:
        raise AssetContractError('Contact sheet was not saved', error_code='persist_failed')
    result = {'segments': [_build_segment(resolved=saved, url=saved.canonical_url, detail=detail)],
              'assets': [{**saved.asset_payload(), 'contact_sheet': cells}]}
    if rejected:
        result.update(partial_success=True, failures=rejected)
    return result


async def perceive_asset_sources(
    *,
    sources: list[dict[str, Any]],
    target_type: str = "auto",
    detail: str = "auto",
    context: dict[str, Any] | None = None,
    max_bytes_per_source: int | None = None,
    max_total_bytes: int | None = None,
    download_timeout_seconds: float | None = None,
    pages: Any = None,
    video_window: dict[str, Any] | None = None,
    contact_sheet: bool = False,
) -> dict[str, Any]:
    if not isinstance(sources, list) or not sources:
        raise AssetContractError("sources must be a non-empty array", error_code="invalid_sources")
    if len(sources) > _MAX_SOURCES:
        raise AssetContractError(
            f"sources may contain at most {_MAX_SOURCES} items",
            error_code="invalid_sources",
            detail={"max_items": _MAX_SOURCES},
        )

    normalized_target_type = _normalize_target_type(target_type)
    normalized_detail = _normalize_detail(detail)
    if contact_sheet is not False:
        if (contact_sheet is not True or not 2 <= len(sources) <= 9 or normalized_target_type not in ('auto', 'image')
                or pages is not None or video_window is not None
                or any(not isinstance(s, dict) or set(s) != _SOURCE_FIELDS or s['kind'] != SOURCE_KIND_HTTP_URL
                       or not isinstance(s['value'], str) or not _is_http_url(s['value'])
                       or infer_asset_source_kind(s['value']) != SOURCE_KIND_HTTP_URL
                       or urlparse(s['value']).username is not None for s in sources)):
            raise AssetContractError('Use 2-9 public HTTP(S) images only', error_code='invalid_contact_sheet')
        return await _perceive_reference_sheet(
            sources, normalized_detail, context,
            _coerce_max_bytes(max_bytes_per_source, field_name='max_bytes_per_source', default=_DEFAULT_MAX_BYTES),
            _coerce_max_bytes(max_total_bytes, field_name='max_total_bytes', default=_DEFAULT_MAX_TOTAL_BYTES),
            download_timeout_seconds,
        )
    source_default, total_default = _DEFAULT_MAX_BYTES, _DEFAULT_MAX_TOTAL_BYTES
    if video_window is not None:
        if len(sources) != 1 or normalized_target_type not in ("auto", ASSET_KIND_VIDEO) or pages is not None:
            raise AssetContractError("video_window requires one video and no pages.", error_code="invalid_video_window")
        _validate_video_window(video_window)
        normalized_target_type = ASSET_KIND_VIDEO
        # A short window still reads one full original, not just its samples.
        source_default = total_default = MAX_VIDEO_INPUT_BYTES
    selected_pdf_pages = _parse_pdf_page_spec(pages)
    if selected_pdf_pages is not None and normalized_target_type != ASSET_KIND_IMAGE:
        raise _invalid_pages_error("pages selects PDF page images; use target_type=image", pages=pages)
    max_bytes = _coerce_max_bytes(max_bytes_per_source, field_name="max_bytes_per_source", default=source_default)
    max_total = _coerce_max_bytes(max_total_bytes, field_name="max_total_bytes", default=total_default)
    if video_window is not None:
        # The connector preflight only checks explicit arguments. Omission must
        # not grant a larger read than the active connector allows.
        from kait_os_main.services.system.config_provider import load_assets_config

        policy = await load_assets_config(context)
        max_bytes = min(max_bytes, policy.max_bytes_per_source, MAX_VIDEO_INPUT_BYTES)
        max_total = min(max_total, policy.max_total_bytes)

    segments: list[dict[str, Any]] = []
    assets: list[dict[str, Any]] = []
    total_loaded_bytes = 0
    failures: list[dict[str, Any]] = []

    parsing_scope = await _resolve_parsing_scope(context)

    for index, source in enumerate(sources):
        if not isinstance(source, dict):
            failures.append(
                {
                    "index": index,
                    "error": "source must be an object",
                    "error_code": "invalid_source",
                    "detail": {"index": index},
                    "status_code": 400,
                }
            )
            continue

        try:
            unexpected = sorted(str(key) for key in source.keys() if str(key) not in _SOURCE_FIELDS)
            if unexpected:
                raise AssetContractError(
                    "source only accepts kind and value",
                    error_code="invalid_source",
                    detail={
                        "index": index,
                        "unexpected_fields": unexpected,
                        "allowed_fields": sorted(_SOURCE_FIELDS),
                    },
                )

            source_kind = str(source.get("kind") or "").strip()
            source_value = str(source.get("value") or "").strip()
            if not source_kind or not source_value:
                raise AssetContractError(
                    "source.kind and source.value are required",
                    error_code="invalid_source",
                    detail={"index": index},
                )

            if parsing_scope is not None and normalized_target_type == "auto" and source_kind in _PARSE_DIRECT_URL_KINDS:
                direct_parsed = await _parse_direct_youtube_url_for_perceive(
                    source_value=source_value,
                    source_index=index,
                    parsing_scope=parsing_scope,
                )
                if direct_parsed is not None:
                    segment, parsed_asset = direct_parsed
                    byte_size = int(parsed_asset.get("byte_size") or 0)
                    if total_loaded_bytes + byte_size > max_total:
                        raise AssetContractError(
                            f"Total perceived bytes exceeded max_total_bytes ({max_total})",
                            error_code="asset_too_large",
                            detail={"max_total_bytes": max_total},
                        )
                    segments.append(segment)
                    assets.append(parsed_asset)
                    total_loaded_bytes += byte_size
                    continue

            owned_video = None
            if video_window is not None and source_kind in (SOURCE_KIND_ATTACHMENT_URL, SOURCE_KIND_FILES_URL):
                path = normalize_public_url_path(source_value)
                key = normalize_relative_files_key(path.removeprefix("/files/"))
                if key.split("/", 1)[0].casefold() == "attachments":
                    scope = context or {}
                    owner = scope.get("user_id") or scope.get("owner_user_id") or scope.get("account_id")
                    payload = await resolve_video_selection(
                        path, context={"user_id": owner}, max_bytes=min(max_bytes, max_total)
                    )
                    if not payload:
                        raise AssetContractError(
                            "Video attachment not accessible.", error_code="asset_owner_forbidden", status_code=403
                        )
                    filename = key.rsplit("/", 1)[-1]
                    mime = normalize_mime_type(None, fallback_source=filename)
                    owned_video = ResolvedAssetSource(
                        source_kind=SOURCE_KIND_ATTACHMENT_URL, source_value=path,
                        asset_kind=infer_asset_kind(mime_type=mime, source_hint=filename), reference_kind="attachment",
                        payload_bytes=payload, mime_type=mime, filename=filename, byte_size=len(payload),
                        content_hash=canonical_sha256(payload), canonical_url=path,
                    )
            persistence_preflight_required = source_kind in _PERSISTENCE_REQUIRED_SOURCE_KINDS and (
                normalized_target_type != "auto"
                or _auto_source_declares_perceivable_media(
                    source_kind=source_kind,
                    source_value=source_value,
                )
            )
            if persistence_preflight_required:
                await preflight_asset_persistence(
                    workspace_dir="perceived_multimodal",
                    context=context,
                )

            remaining_total_bytes = max_total - total_loaded_bytes
            if remaining_total_bytes <= 0:
                raise AssetContractError(
                    f"Total perceived bytes exceeded max_total_bytes ({max_total})",
                    error_code="asset_too_large",
                    detail={"max_total_bytes": max_total},
                )
            resolved = owned_video or await resolve_source(
                source_kind=source_kind,
                source_value=source_value,
                context=context,
                max_bytes=min(max_bytes, remaining_total_bytes),
                download_timeout_seconds=download_timeout_seconds,
            )
            if total_loaded_bytes + resolved.byte_size > max_total:
                raise AssetContractError(
                    f"Total perceived bytes exceeded max_total_bytes ({max_total})",
                    error_code="asset_too_large",
                    detail={"max_total_bytes": max_total},
                )

            if normalized_target_type == ASSET_KIND_IMAGE and _is_pdf_asset(resolved):
                pdf_segments, pdf_assets = await _perceive_pdf_as_page_images(
                    resolved=resolved,
                    detail=normalized_detail,
                    context=context,
                    pages=selected_pdf_pages,
                )
                segments.extend(pdf_segments)
                assets.extend(pdf_assets)
                total_loaded_bytes += resolved.byte_size
                continue

            parsed_file = await _parse_resolved_file_for_perceive(
                resolved=resolved,
                source_kind=source_kind,
                source_value=source_value,
                source_index=index,
                parsing_scope=parsing_scope if normalized_target_type == "auto" else None,
            )
            if parsed_file is not None:
                segment, parsed_asset = parsed_file
                segments.append(segment)
                assets.append(parsed_asset)
                total_loaded_bytes += resolved.byte_size
                continue

            perceived_kind = _coerce_perceived_asset_kind(
                resolved=resolved,
                requested_target_type=normalized_target_type,
            )
            if perceived_kind == ASSET_KIND_VIDEO and video_window is not None:
                return await _video_window_result(resolved, video_window, normalized_detail, context)
            if perceived_kind == ASSET_KIND_IMAGE:
                if source_kind == SOURCE_KIND_PROFILE_UPLOAD_URL and resolved.mime_type == "image/svg+xml":
                    raise AssetContractError(
                        "Public profile SVG is not available as model image input; use a PNG or JPEG.",
                        error_code="unsupported_profile_svg_perception",
                    )
                ensure_decodable_image_asset(resolved)

            perception_asset = resolved
            animation = None
            if perceived_kind == ASSET_KIND_IMAGE and resolved.payload_bytes.startswith((b"GIF87a", b"GIF89a")):
                rendered = await asyncio.to_thread(
                    render_gif_perception_sheet, resolved.payload_bytes, sample_limit={"low": 3, "auto": 6, "high": 9}[normalized_detail]
                )
                if rendered is not None:
                    png, animation = rendered
                    if total_loaded_bytes + resolved.byte_size + len(png) > max_total:
                        raise AssetContractError("GIF frame sheet exceeds remaining perception byte budget", error_code="asset_too_large")
                    digest = hashlib.sha256(png).hexdigest()
                    perception_asset = ResolvedAssetSource(
                        source_kind=resolved.source_kind, source_value=resolved.source_value,
                        asset_kind=ASSET_KIND_IMAGE, reference_kind="gif_frame_sheet",
                        payload_bytes=png, mime_type="image/png", filename=f"gif-frames-{digest[:24]}.png",
                        byte_size=len(png), content_hash=f"sha256:{digest}",
                    )
                    await preflight_asset_persistence(workspace_dir="perceived_multimodal", context=context)
            if not perception_asset.canonical_url:
                perception_asset = await persist_resolved_asset_to_files(
                    perception_asset,
                    workspace_dir="perceived_multimodal",
                    overwrite=False,
                    context=context,
                    collision_mode="reuse_or_hash_suffix",
                )
            if not perception_asset.canonical_url:
                raise AssetContractError(
                    "Perceived asset could not be materialized into a canonical URL",
                    error_code="persist_failed",
                )

            perception_asset.asset_kind = perceived_kind
            segments.append(
                _build_segment(
                    resolved=perception_asset,
                    url=perception_asset.canonical_url,
                    detail=normalized_detail,
                )
            )
            asset_payload = perception_asset.asset_payload()
            if animation is not None:
                asset_payload["animation"] = animation
                asset_payload["source_filename"] = resolved.filename
                total_loaded_bytes += perception_asset.byte_size
            assets.append(asset_payload)
            total_loaded_bytes += resolved.byte_size
        except AssetContractError as exc:
            failures.append(
                _append_failure_source(
                    {
                        "index": index,
                        "error": str(exc),
                        "error_code": exc.error_code,
                        "detail": dict(exc.detail or {}),
                        "status_code": exc.status_code,
                    },
                    source,
                )
            )
        except Exception as exc:
            failures.append(
                _append_failure_source(
                    {
                        "index": index,
                        "error": str(exc),
                        "error_code": "perception_source_failed",
                        "detail": {"exception_type": type(exc).__name__},
                        "status_code": 500,
                    },
                    source,
                )
            )

    if not segments:
        reasons = [item["error"] for item in failures]
        message = "No source could be perceived"
        if reasons:
            message = f"{message}. First failure: {reasons[0]}"
        raise AssetContractError(
            message,
            error_code="perception_failed",
            detail={"failures": failures},
        )

    result: dict[str, Any] = {
        "segments": segments,
        "assets": assets,
    }
    if failures:
        result["partial_success"] = True
        result["failures"] = failures
    return result


__all__ = ["perceive_asset_sources"]
