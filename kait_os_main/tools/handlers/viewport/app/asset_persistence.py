from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup
import tinycss2

from kait_os_main.services.assets.access_control import assert_asset_owner_access_allowed
from kait_os_main.services.assets.access_signing import (
    PublicAccessTokenInvalidError,
    SignedAccessTokenError,
    verify_public_access_token,
    verify_signed_access_token,
)
from kait_os_main.services.assets.contracts import MAX_ASSET_BYTES, AssetContractError, extension_from_mime_type
from kait_os_main.services.assets.source_resolver import resolve_canonical_url
from kait_os_main.services.system.storage_factory import get_storage_router

logger = logging.getLogger(__name__)

_UI_APP_ASSET_PREFIX = "ui-app/assets"
_MANAGED_PATH_PREFIXES = (
    "/files/",
    "/api/v1/image-search/assets/",
    "/api/v1/video-search/assets/",
    "/api/v1/audio-search/assets/",
)
_ASSET_BEARER_URL_RE = re.compile(
    r"^(?:(?:https?://[^/]+))?(?P<route>/api/v1/assets/(?P<mode>access|public)/(?P<token>[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+))$",
    re.IGNORECASE,
)
_HTML_URL_ATTRIBUTES = (
    "src",
    "poster",
    "href",
    "xlink:href",
    "data-src",
    "data-poster",
)
_SRCSET_ATTRIBUTES = ("srcset", "data-srcset")


def _is_managed_canonical_url(value: str) -> bool:
    return value.startswith(_MANAGED_PATH_PREFIXES)


def _is_platform_delivery_url(value: str) -> bool:
    parsed = urlparse(str(value or "").strip())
    return _ASSET_BEARER_URL_RE.match(parsed.path or str(value or "").strip()) is not None


def _canonical_url_from_platform_delivery_url(value: str) -> str | None:
    parsed = urlparse(str(value or "").strip())
    path = parsed.path or str(value or "").strip()
    match = _ASSET_BEARER_URL_RE.match(path)
    if match is None:
        return None
    token = match.group("token")
    try:
        if match.group("mode").lower() == "access":
            payload = verify_signed_access_token(token)
        else:
            payload = verify_public_access_token(token)
    except (SignedAccessTokenError, PublicAccessTokenInvalidError, AssetContractError):
        return None
    canonical_url = str(payload.get("canonical_url") or "").strip()
    return canonical_url if _is_managed_canonical_url(canonical_url) else None


def _extract_managed_canonical_url(value: str) -> str | None:
    candidate = str(value or "").strip()
    if not candidate or candidate.startswith(("data:", "blob:", "javascript:", "mailto:", "tel:", "#")):
        return None

    delivery_target = _canonical_url_from_platform_delivery_url(candidate)
    if delivery_target:
        return delivery_target

    parsed = urlparse(candidate)
    if parsed.scheme in {"http", "https"}:
        return None
    path = candidate.split("?", 1)[0].split("#", 1)[0]
    if not path.startswith("/"):
        return None
    return path if _is_managed_canonical_url(path) else None


def _collect_css_urls(css_text: str, *, declarations: bool = False) -> set[str]:
    values: set[str] = set()

    def _walk(tokens: list[Any]) -> None:
        for token in tokens:
            token_type = getattr(token, "type", None)
            if token_type == "url" and isinstance(getattr(token, "value", None), str):
                values.add(token.value)
            elif token_type == "function" and str(getattr(token, "lower_name", "")).lower() == "url":
                arguments = getattr(token, "arguments", None)
                if isinstance(arguments, list):
                    serialized = tinycss2.serialize(arguments).strip().strip('"\'')
                    if serialized:
                        values.add(serialized)
            for attribute in ("content", "arguments", "prelude"):
                nested = getattr(token, attribute, None)
                if isinstance(nested, list):
                    _walk(nested)

    try:
        tokens = (
            tinycss2.parse_declaration_list(css_text, skip_comments=False, skip_whitespace=False)
            if declarations
            else tinycss2.parse_stylesheet(css_text, skip_comments=False, skip_whitespace=False)
        )
    except Exception:
        return values
    _walk(tokens)
    return values


def _collect_html_asset_urls(content: str) -> set[str]:
    soup = BeautifulSoup(content, "html.parser")
    urls: set[str] = set()
    for tag in soup.find_all(True):
        for attribute in _HTML_URL_ATTRIBUTES:
            value = tag.get(attribute)
            if isinstance(value, str) and value.strip():
                urls.add(value.strip())
        for attribute in _SRCSET_ATTRIBUTES:
            value = tag.get(attribute)
            if not isinstance(value, str):
                continue
            for candidate in value.split(","):
                source = candidate.strip().split(maxsplit=1)[0] if candidate.strip() else ""
                if source:
                    urls.add(source)
        style_value = tag.get("style")
        if isinstance(style_value, str):
            urls.update(_collect_css_urls(style_value, declarations=True))
    for style_tag in soup.find_all("style"):
        urls.update(_collect_css_urls(style_tag.get_text() or ""))
    return urls


def _rewrite_html_asset_urls(content: str, replacements: dict[str, str]) -> str:
    if not replacements:
        return content
    rewritten = content
    for original in sorted(replacements, key=len, reverse=True):
        rewritten = rewritten.replace(original, replacements[original])
    return rewritten


def _rewrite_svg_asset_urls(content: str, replacements: dict[str, str]) -> str:
    if not replacements:
        return content
    rewritten = content
    for original in sorted(replacements, key=len, reverse=True):
        rewritten = rewritten.replace(original, replacements[original])
    return rewritten


def _files_storage(context: dict[str, Any] | None):
    provider = context.get("files_storage_provider") if isinstance(context, dict) else None
    if callable(provider):
        return provider()
    return get_storage_router(context=context).get_storage("files")


async def _persist_canonical_asset(
    *,
    canonical_url: str,
    context: dict[str, Any] | None,
) -> str:
    resolved = await resolve_canonical_url(
        canonical_url,
        context=context,
        max_bytes=MAX_ASSET_BYTES,
    )
    assert_asset_owner_access_allowed(
        canonical_url=canonical_url,
        asset_metadata=resolved.metadata,
        context=context,
    )
    digest = resolved.content_hash.removeprefix("sha256:") or hashlib.sha256(resolved.payload_bytes).hexdigest()
    extension = Path(resolved.filename).suffix.lower()
    if not extension:
        extension = extension_from_mime_type(resolved.mime_type, asset_kind=resolved.asset_kind)
    file_key = f"{_UI_APP_ASSET_PREFIX}/{digest}{extension}"
    storage = _files_storage(context)
    if not await storage.exists(file_key):
        await storage.write_bytes(file_key, resolved.payload_bytes)
    return f"/files/{file_key}"


def _asset_issue(candidate: str, content: str, reason: str) -> dict[str, Any]:
    # Never expose a capability URL, arbitrary path, query, or exception text.
    issue: dict[str, Any] = {"reason": reason}
    path = urlparse(candidate).path
    if re.fullmatch(r"/api/v1/(?:image|video|audio)-search/assets/[0-9a-fA-F-]{1,64}", path):
        issue["reference"] = path
    index = content.find(candidate)
    if index >= 0:
        issue["line"] = content.count("\n", 0, index) + 1
    return issue


async def persist_ui_app_asset_dependencies(
    content: str,
    *,
    artifact_type: str,
    context: dict[str, Any] | None = None,
) -> tuple[str, list[str], list[dict[str, Any]]]:
    """Promote managed media references before a UI App version becomes durable.

    Stable /files/ui-app/assets/<sha256> references are stored in the app source.
    Provider/public/signed delivery URLs are projections and are never the durable
    dependency identity of a newly saved version.
    """

    if not isinstance(content, str) or not content:
        return content, [], []
    normalized_type = str(artifact_type or "html").strip().lower()
    if normalized_type not in {"html", "react", "svg"}:
        return content, [], []

    if normalized_type == "html":
        candidates = _collect_html_asset_urls(content)
    else:
        candidates = set(re.findall(r"(?:https?://[^\"'\s)]+|/[^\"'\s)]+)", content))

    replacements: dict[str, str] = {}
    dependencies: set[str] = set()
    unresolved: list[dict[str, Any]] = []
    for candidate in sorted(candidates):
        canonical_url = _extract_managed_canonical_url(candidate)
        if canonical_url is None:
            if _is_platform_delivery_url(candidate):
                unresolved.append(_asset_issue(candidate, content, "delivery_link_unusable"))
            continue
        if canonical_url.startswith(f"/files/{_UI_APP_ASSET_PREFIX}/"):
            dependencies.add(canonical_url)
            continue
        try:
            stable_url = await _persist_canonical_asset(
                canonical_url=canonical_url,
                context=context,
            )
            replacements[candidate] = stable_url
            dependencies.add(stable_url)
        except Exception as exc:
            # Both the asset resolver and downstream media stores can report HTTP status.
            reason = {404: "not_found", 403: "access_denied"}.get(getattr(exc, "status_code", None), "promotion_failed")
            if _is_platform_delivery_url(candidate) or not canonical_url.startswith("/files/"):
                unresolved.append(_asset_issue(candidate, content, reason))
            logger.warning("UI App managed asset promotion unavailable (%s, %s)", reason, type(exc).__name__)

    if unresolved:
        return content, sorted(dependencies), unresolved
    if normalized_type == "html":
        rewritten = _rewrite_html_asset_urls(content, replacements)
    else:
        rewritten = _rewrite_svg_asset_urls(content, replacements)
    return rewritten, sorted(dependencies), []




async def persist_ui_app_style_dependencies(
    styles: str,
    *,
    context: dict[str, Any] | None = None,
) -> tuple[str, list[str], list[dict[str, Any]]]:
    """Promote managed url() references from the separate UI App styles field."""

    if not isinstance(styles, str) or not styles:
        return styles, [], []
    prefix = "<style>"
    suffix = "</style>"
    rewritten, dependencies, unresolved = await persist_ui_app_asset_dependencies(
        f"{prefix}{styles}{suffix}",
        artifact_type="html",
        context=context,
    )
    if rewritten.startswith(prefix) and rewritten.endswith(suffix):
        rewritten = rewritten[len(prefix) : -len(suffix)]
    else:
        start = rewritten.find(prefix)
        end = rewritten.rfind(suffix)
        if start >= 0 and end > start:
            rewritten = rewritten[start + len(prefix) : end]
    return rewritten, dependencies, unresolved


__all__ = ["persist_ui_app_asset_dependencies", "persist_ui_app_style_dependencies"]
