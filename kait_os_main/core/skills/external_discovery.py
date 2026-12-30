"""Public GitHub-only external Skill discovery: bounded, metadata-only.

This module is the single place where KAIT sends a model-chosen string to a
third party, so its contract is stated here rather than only in the caller.

Contract
--------
``discover_external(query, *, limit=3)`` returns a list of candidate
dictionaries. Each entry carries only:

* ``repo`` / ``inspect_input`` — the ``owner/repo`` identifier that
  ``skill_manage`` ``inspect`` accepts as its ``input``;
* ``repo_url`` — the official GitHub page for that repository, constructed
  locally from the validated identifier (never taken from remote fields);
* ``metrics`` — integer/boolean counts only (stars, forks, size, push recency,
  archived);
* ``skill_md_present`` — whether the repository tree contains a ``SKILL.md``;
* ``example`` — at most one sanitized, demo-hinted repository image path plus
  its ``github.com`` blob URL, for an owner-clicked preview of the deliverable.
  The path is a candidate, not a verified README embed: this module never reads
  README text, and a banner/logo/badge never qualifies.

What is never sent
------------------
No token, cookie, OAuth credential, API key, environment value, conversation
text, file content, session identifier, owner identifier, or private search
phrase. The only user-derived bytes are a validated lowercase topic slug
(``[a-z0-9]+([-_][a-z0-9]+)*``, <= 40 chars, <= 5 segments, no token-shaped
segment); plain spaces and ASCII case are normalized into that slug, and
anything else is rejected rather than repaired. The destination is the fixed
constant ``https://api.github.com``; ``trust_env=False`` keeps proxy
environment variables from re-targeting it and the pinned public-address
transport refuses private/loopback/metadata answers.

Caller wiring
-------------
The parent ``skill_search`` handler owns the decision. It must call this module
only when the caller explicitly passes ``source="external"``; the default
``library`` path never reaches it, and no library-empty or failure fallback may
silently escalate to public egress. This module has no import-time side effects
and no self-registration, so an unmodified parent cannot reach it accidentally.

What is never returned
----------------------
No README/description/topic/license text, no instructions, no scripts, no file
bodies, no remote-supplied URLs, no raw error text. Remote strings that do
survive (repository identifier, one image path) are re-validated against strict
patterns before they are placed in a URL or a result.

Limits and failure handling
---------------------------
One search request plus at most one tree request per accepted candidate, so at
most ``1 + limit`` requests (``limit`` <= 5). No retries, no pagination, no
recursion. Per-response byte caps, per-phase timeouts, and one overall deadline.
Failures raise :class:`ExternalDiscoveryError` (a ``ValueError``) with a fixed
``error_code``; tree enrichment failures degrade to ``skill_md_present=None``
and ``example=None`` instead of failing the search.

Not implemented here
--------------------
No install, download, clone, archive extraction, server, or git operation. This
module performs discovery only; acquisition stays behind the separate
inspect -> approve -> install chain owned by ``core/skills/management.py``.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

from kait_os_main.core.common.network_url_safety import PublicNetworkAsyncHTTPTransport

_SOURCE = "github_public_api"
_API_ORIGIN = "https://api.github.com"
_SEARCH_URL = f"{_API_ORIGIN}/search/repositories"
_TREE_URL = _API_ORIGIN + "/repos/{full_name}/git/trees/{branch}"

_DEFAULT_LIMIT = 3
_MAX_LIMIT = 5
_MAX_QUERY_CHARS = 40
_MAX_QUERY_SEGMENTS = 5
_MAX_SEGMENT_CHARS = 31
_MAX_IMAGE_PATH_CHARS = 200
_MAX_IMAGE_DEPTH = 4

_SEARCH_RESPONSE_MAX_BYTES = 512 * 1024
_TREE_RESPONSE_MAX_BYTES = 1024 * 1024
_TOTAL_DEADLINE_SECONDS = 20.0
_TIMEOUT = httpx.Timeout(connect=5.0, read=8.0, write=5.0, pool=5.0)
_USER_AGENT = "KAIT-Skill-Discovery/1"

_QUERY_PATTERN = re.compile(r"^[a-z0-9]+(?:[-_][a-z0-9]+)*$")
_SEGMENT_SPLIT = re.compile(r"[-_]")
_FULL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,38}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
_BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
_IMAGE_PATH_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")
# A demo/result image is only claimed when the path itself says so. A banner,
# logo, or badge is not a deliverable example, so no hint means no example.
_DEMO_HINTS = ("demo", "example", "preview", "screenshot", "sample", "showcase", "result", "output")
_DEMO_SEGMENTS = frozenset(
    {
        "demo",
        "demos",
        "example",
        "examples",
        "preview",
        "previews",
        "screenshot",
        "screenshots",
        "showcase",
    }
)

ERROR_QUERY_INVALID = "external_discovery_query_invalid"
ERROR_LIMIT_INVALID = "external_discovery_limit_invalid"
ERROR_UNAVAILABLE = "external_discovery_unavailable"
ERROR_RATE_LIMITED = "external_discovery_rate_limited"
ERROR_RESPONSE_INVALID = "external_discovery_response_invalid"


class ExternalDiscoveryError(ValueError):
    """Fixed-code, model-safe failure.

    ``str(exc)`` is fixed text: it never echoes remote content, request URLs,
    or provider exception text. Callers may forward ``error_code`` verbatim.
    """

    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        super().__init__(message)


def _new_transport() -> httpx.AsyncBaseTransport:
    """Return the fixed public-address-pinned transport.

    Tests replace this hook only; the public function signature never changes.
    """
    return PublicNetworkAsyncHTTPTransport()


def _validate_query(query: object) -> str:
    """Normalize a topic to a slug, then validate the slug strictly.

    Only whitespace-to-hyphen and ASCII lowercasing are normalized, so a caller
    may pass a plain topic word. Everything else is rejected rather than
    repaired: non-ASCII text (private phrasing), punctuation, paths, emails, and
    token-shaped runs never become wire bytes.
    """
    if not isinstance(query, str):
        raise ExternalDiscoveryError(
            ERROR_QUERY_INVALID,
            "External Skill search requires a short public English topic slug.",
        )
    value = "-".join(query.split()).lower()
    if not 1 <= len(value) <= _MAX_QUERY_CHARS or not _QUERY_PATTERN.fullmatch(value):
        raise ExternalDiscoveryError(
            ERROR_QUERY_INVALID,
            "External Skill search requires a short public English topic slug.",
        )
    segments = [segment for segment in _SEGMENT_SPLIT.split(value) if segment]
    if not 1 <= len(segments) <= _MAX_QUERY_SEGMENTS:
        raise ExternalDiscoveryError(
            ERROR_QUERY_INVALID,
            "External Skill search requires a short public English topic slug.",
        )
    # A long unbroken alphanumeric run is token-shaped, not a topic word.
    if any(len(segment) > _MAX_SEGMENT_CHARS for segment in segments):
        raise ExternalDiscoveryError(
            ERROR_QUERY_INVALID,
            "External Skill search requires a short public English topic slug.",
        )
    return value


def _validate_limit(limit: object) -> int:
    if type(limit) is not int or not 1 <= limit <= _MAX_LIMIT:
        raise ExternalDiscoveryError(
            ERROR_LIMIT_INVALID,
            f"External Skill search limit must be an integer from 1 to {_MAX_LIMIT}.",
        )
    return limit


def _search_params(slug: str, limit: int) -> dict[str, str]:
    return {
        "q": f"{slug} skill in:name,description,topics",
        "sort": "stars",
        "order": "desc",
        "per_page": str(limit),
        "page": "1",
    }


async def _get_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, str],
    max_bytes: int,
) -> Any:
    payload = bytearray()
    try:
        async with client.stream("GET", url, params=params) as response:
            if response.is_redirect or 300 <= response.status_code < 400:
                raise ExternalDiscoveryError(
                    ERROR_UNAVAILABLE,
                    "The public GitHub API returned a redirect; redirects are not followed.",
                )
            if response.status_code in (403, 429):
                raise ExternalDiscoveryError(
                    ERROR_RATE_LIMITED,
                    "The public GitHub API rate limit was reached; retry later.",
                )
            if response.status_code != 200:
                raise ExternalDiscoveryError(
                    ERROR_UNAVAILABLE,
                    "The public GitHub API request failed.",
                )
            async for chunk in response.aiter_bytes():
                payload.extend(chunk)
                if len(payload) > max_bytes:
                    raise ExternalDiscoveryError(
                        ERROR_RESPONSE_INVALID,
                        "The public GitHub API response exceeded the size limit.",
                    )
    except ExternalDiscoveryError:
        raise
    except (httpx.HTTPError, OSError, TimeoutError) as exc:
        raise ExternalDiscoveryError(
            ERROR_UNAVAILABLE,
            "The public GitHub API could not be reached.",
        ) from exc
    try:
        return json.loads(bytes(payload).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ExternalDiscoveryError(
            ERROR_RESPONSE_INVALID,
            "The public GitHub API returned an unreadable response.",
        ) from exc


def _count(value: object) -> int | None:
    if type(value) is int and value >= 0:
        return value
    return None


def _days_since(value: object) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return max(0, int((datetime.now(timezone.utc) - parsed).total_seconds() // 86400))


def _candidate(item: object) -> tuple[dict[str, Any], str | None] | None:
    """Project one search hit into public metadata, or drop it."""
    if not isinstance(item, dict):
        return None
    full_name = item.get("full_name")
    if not isinstance(full_name, str):
        return None
    full_name = full_name.strip()
    if not _FULL_NAME_PATTERN.fullmatch(full_name) or ".." in full_name:
        return None
    branch: str | None = None
    raw_branch = item.get("default_branch")
    if isinstance(raw_branch, str):
        candidate_branch = raw_branch.strip()
        if _BRANCH_PATTERN.fullmatch(candidate_branch) and ".." not in candidate_branch:
            branch = candidate_branch
    public = {
        "source": _SOURCE,
        "repo": full_name,
        "inspect_input": full_name,
        "repo_url": f"https://github.com/{full_name}",
        "metrics": {
            "stars": _count(item.get("stargazers_count")),
            "forks": _count(item.get("forks_count")),
            "size_kb": _count(item.get("size")),
            "pushed_days_ago": _days_since(item.get("pushed_at")),
            "archived": item.get("archived") is True,
        },
        "skill_md_present": None,
        "example": None,
    }
    return public, branch


def _image_path(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    path = value.strip()
    if not 1 <= len(path) <= _MAX_IMAGE_PATH_CHARS:
        return None
    if not _IMAGE_PATH_PATTERN.fullmatch(path) or ".." in path or "//" in path:
        return None
    if not path.lower().endswith(_IMAGE_SUFFIXES):
        return None
    if path.count("/") + 1 > _MAX_IMAGE_DEPTH:
        return None
    return path


def _pick_example_image(entries: list[object]) -> str | None:
    """Choose one demo-looking image path, deterministically.

    Only hint-matched paths qualify: the returned value is a candidate asset
    path, never a claim that the repository's README embeds it.
    """
    ranked: list[tuple[int, str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "blob":
            continue
        path = _image_path(entry.get("path"))
        if path is None:
            continue
        lowered = path.lower()
        name = lowered.rsplit("/", 1)[-1]
        segments = set(lowered.split("/")[:-1])
        if not (any(hint in name for hint in _DEMO_HINTS) or segments & _DEMO_SEGMENTS):
            continue
        # Rank case-insensitively, but keep the repository's exact spelling:
        # a lowercased path would point at a file that does not exist.
        ranked.append((path.count("/"), lowered, path))
    if not ranked:
        return None
    ranked.sort()
    return ranked[0][2]


async def _enrich(
    client: httpx.AsyncClient,
    candidate: dict[str, Any],
    branch: str | None,
) -> None:
    """Best-effort tree facts; never fails the surrounding search."""
    if branch is None:
        return
    url = _TREE_URL.format(full_name=candidate["repo"], branch=quote(branch, safe="/"))
    try:
        payload = await _get_json(
            client,
            url,
            params={"recursive": "1"},
            max_bytes=_TREE_RESPONSE_MAX_BYTES,
        )
    except ExternalDiscoveryError:
        return
    entries = payload.get("tree") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return
    candidate["skill_md_present"] = any(
        isinstance(entry, dict)
        and entry.get("type") == "blob"
        and isinstance(entry.get("path"), str)
        and entry["path"].rsplit("/", 1)[-1].lower() == "skill.md"
        for entry in entries
    )
    image = _pick_example_image(entries)
    if image is not None:
        candidate["example"] = {
            "kind": "repo_image_candidate",
            "path": image,
            "url": (
                f"https://github.com/{candidate['repo']}/blob/"
                f"{quote(branch, safe='/')}/{quote(image, safe='/')}"
            ),
        }


async def discover_external(query: str, *, limit: int = _DEFAULT_LIMIT) -> list[dict]:
    """Search public GitHub for Skill candidates and return metadata only.

    Raises :class:`ExternalDiscoveryError` with a fixed ``error_code`` on any
    invalid input or upstream failure. Never installs, downloads, or executes.
    """
    slug = _validate_query(query)
    bounded_limit = _validate_limit(limit)
    headers = {"User-Agent": _USER_AGENT, "Accept": "application/vnd.github+json"}
    results: list[dict] = []
    try:
        async with asyncio.timeout(_TOTAL_DEADLINE_SECONDS):
            async with httpx.AsyncClient(
                transport=_new_transport(),
                timeout=_TIMEOUT,
                follow_redirects=False,
                trust_env=False,
                headers=headers,
            ) as client:
                payload = await _get_json(
                    client,
                    _SEARCH_URL,
                    params=_search_params(slug, bounded_limit),
                    max_bytes=_SEARCH_RESPONSE_MAX_BYTES,
                )
                items = payload.get("items") if isinstance(payload, dict) else None
                if not isinstance(items, list):
                    raise ExternalDiscoveryError(
                        ERROR_RESPONSE_INVALID,
                        "The public GitHub API returned an unreadable response.",
                    )
                for item in items[:_MAX_LIMIT]:
                    built = _candidate(item)
                    if built is None:
                        continue
                    public, branch = built
                    await _enrich(client, public, branch)
                    results.append(public)
                    if len(results) >= bounded_limit:
                        break
    except ExternalDiscoveryError:
        raise
    except TimeoutError as exc:
        raise ExternalDiscoveryError(
            ERROR_UNAVAILABLE,
            "The public GitHub API did not answer within the discovery deadline.",
        ) from exc
    return results


__all__ = ["ExternalDiscoveryError", "discover_external"]
