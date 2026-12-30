from __future__ import annotations

from dataclasses import dataclass
from typing import Any


MIN_MEANINGFUL_BODY_CHARS = 80
MAX_CITATION_EXCERPT_CHARS = 240


@dataclass(frozen=True, slots=True)
class BodyQuality:
    ok: bool
    warnings: tuple[dict[str, Any], ...] = ()
    error: dict[str, Any] | None = None


def build_document_line_map(text: str) -> list[dict[str, int]]:
    """Build a 1-based source-body line map with character offsets.

    Offsets are measured against the unwrapped document body, not against the
    safety wrapper that may be projected to the model.  The end offset is
    exclusive and excludes the trailing newline sequence for that line.
    """

    body = str(text or "")
    if body == "":
        return []
    line_map: list[dict[str, int]] = []
    cursor = 0
    for line_number, line in enumerate(body.splitlines(keepends=True), start=1):
        raw_end = cursor + len(line)
        content_end = raw_end
        if line.endswith("\n"):
            content_end -= 1
            if content_end > cursor and body[content_end - 1 : content_end] == "\r":
                content_end -= 1
        line_map.append({"line_number": line_number, "start": cursor, "end": content_end})
        cursor = raw_end
    return line_map


def citation_ref(ref_id: str, line_start: int, line_end: int | None = None) -> str:
    start = max(1, int(line_start or 1))
    end = max(start, int(line_end or start))
    return f"{ref_id}:L{start}" if end == start else f"{ref_id}:L{start}-L{end}"


def render_citation_ref(ref: str) -> str:
    return f"【{ref}】"


def answer_citation_mode_payload() -> dict[str, Any]:
    return {
        "style": "line_span",
        "ref_format": "{ref_id}:L{line_start}-L{line_end}",
        "render_format": "【{citation_ref}】",
        "claim_policy": "Cite answer claims with the most specific citations[].render_ref line span available.",
    }


def assess_document_body_quality(text: str) -> BodyQuality:
    body = str(text or "")
    stripped = body.strip()
    if not stripped:
        return BodyQuality(
            ok=False,
            error={
                "code": "empty_document_extracted",
                "message": "World provider returned no readable document body.",
                "char_count": len(body),
            },
        )

    warnings: list[dict[str, Any]] = []
    meaningful_chars = len("".join(stripped.split()))
    if meaningful_chars < MIN_MEANINGFUL_BODY_CHARS:
        warnings.append(
            {
                "code": "low_quality_document_body",
                "message": "Extracted document body is very short; verify source coverage before relying on it.",
                "char_count": len(body),
                "meaningful_char_count": meaningful_chars,
                "threshold": MIN_MEANINGFUL_BODY_CHARS,
            }
        )
    return BodyQuality(ok=True, warnings=tuple(warnings))


def line_span_for_char_span(line_map: list[dict[str, int]], start: int, end: int) -> tuple[int, int]:
    if not line_map:
        return (1, 1)
    safe_start = max(0, int(start or 0))
    safe_end = max(safe_start, int(end or safe_start))
    end_lookup = max(safe_start, safe_end - 1)
    return (_line_number_for_offset(line_map, safe_start), _line_number_for_offset(line_map, end_lookup))


def build_citation_span(
    *,
    ref_id: str,
    source_id: str | None = None,
    url: str | None = None,
    title: str | None = None,
    provider: str | None = None,
    retrieved_at: str | None = None,
    kind: str = "document",
    text: str,
    line_map: list[dict[str, int]] | None = None,
    char_start: int = 0,
    char_end: int | None = None,
) -> dict[str, Any]:
    body = str(text or "")
    resolved_line_map = line_map if line_map is not None else build_document_line_map(body)
    safe_start = max(0, int(char_start or 0))
    safe_end = len(body) if char_end is None else min(len(body), max(safe_start, int(char_end)))
    line_start, line_end = line_span_for_char_span(resolved_line_map, safe_start, safe_end)
    ref = citation_ref(ref_id, line_start, line_end)
    span: dict[str, Any] = {
        "citation_id": ref,
        "citation_ref": ref,
        "render_ref": render_citation_ref(ref),
        "owner": "world.citation_span",
        "ref_id": ref_id,
        "source_id": source_id or ref_id,
        "kind": kind,
        "line_start": line_start,
        "line_end": line_end,
        "char_start": safe_start,
        "char_end": safe_end,
        "excerpt": _excerpt(body, safe_start, safe_end),
    }
    if url:
        span["url"] = url
    if title:
        span["title"] = title
    if provider:
        span["provider"] = provider
    if retrieved_at:
        span["retrieved_at"] = retrieved_at
    return span


def build_document_citation(
    *,
    ref_id: str,
    text: str,
    url: str | None = None,
    title: str | None = None,
    provider: str | None = None,
    retrieved_at: str | None = None,
    kind: str = "document",
    source_id: str | None = None,
) -> dict[str, Any]:
    line_map = build_document_line_map(text)
    return build_citation_span(
        ref_id=ref_id,
        source_id=source_id or ref_id,
        url=url,
        title=title,
        provider=provider,
        retrieved_at=retrieved_at,
        kind=kind,
        text=text,
        line_map=line_map,
        char_start=0,
        char_end=len(text or ""),
    )


def find_literal_matches(
    text: str,
    pattern: str,
    *,
    case_sensitive: bool,
    max_matches: int,
    ref_id: str = "world_doc_1",
    source_id: str | None = None,
    url: str | None = None,
    title: str | None = None,
    provider: str | None = None,
    retrieved_at: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    body = str(text or "")
    haystack = body if case_sensitive else body.lower()
    needle = pattern if case_sensitive else pattern.lower()
    line_map = build_document_line_map(body)
    matches: list[dict[str, Any]] = []
    citations: list[dict[str, Any]] = []
    cursor = 0
    while len(matches) < max_matches:
        index = haystack.find(needle, cursor)
        if index < 0:
            break
        end = index + len(pattern)
        citation = build_citation_span(
            ref_id=ref_id,
            source_id=source_id or ref_id,
            url=url,
            title=title,
            provider=provider,
            retrieved_at=retrieved_at,
            kind="match",
            text=body,
            line_map=line_map,
            char_start=index,
            char_end=end,
        )
        matches.append(
            {
                "ref_id": ref_id,
                "line_number": citation["line_start"],
                "line_start": citation["line_start"],
                "line_end": citation["line_end"],
                "start": index,
                "end": end,
                "excerpt": citation["excerpt"],
                "citation_ref": citation["citation_ref"],
                "render_ref": citation["render_ref"],
            }
        )
        citations.append(citation)
        cursor = end if end > index else index + 1
    return matches, citations


def unwrap_world_untrusted_content(content: str) -> str:
    text = str(content or "")
    if not text.startswith("<world_untrusted_content"):
        return text
    first_newline = text.find("\n")
    if first_newline < 0:
        return text
    closing = text.rfind("\n</world_untrusted_content>")
    if closing < 0:
        return text[first_newline + 1 :]
    return text[first_newline + 1 : closing]


def _line_number_for_offset(line_map: list[dict[str, int]], offset: int) -> int:
    if not line_map:
        return 1
    for row in line_map:
        start = int(row["start"])
        end = int(row["end"])
        if start <= offset <= end:
            return int(row["line_number"])
        if start <= offset < end:
            return int(row["line_number"])
    if offset < int(line_map[0]["start"]):
        return int(line_map[0]["line_number"])
    return int(line_map[-1]["line_number"])


def _excerpt(text: str, start: int, end: int) -> str:
    body = str(text or "")
    if not body:
        return ""
    safe_start = max(0, min(len(body), start))
    safe_end = max(safe_start, min(len(body), end))
    if safe_start == safe_end:
        safe_end = min(len(body), safe_start + MAX_CITATION_EXCERPT_CHARS)
    if safe_end - safe_start >= MAX_CITATION_EXCERPT_CHARS:
        # The cited span itself already meets/exceeds the preview budget (e.g. a
        # whole-document or whole-raw_content citation). The excerpt is a bounded
        # PREVIEW, never a second copy of the body — the full content already lives
        # in the tool result's data payload (document.content / results[].raw_content).
        # Returning the whole span here re-emits the full body the model already has.
        # Emit only the head of the span, keeping char_start/char_end offsets intact.
        head_end = min(len(body), safe_start + MAX_CITATION_EXCERPT_CHARS)
        excerpt = body[safe_start:head_end].strip()
        if safe_start > 0:
            excerpt = "…" + excerpt
        if head_end < len(body):
            excerpt = excerpt + "…"
        return excerpt
    radius = max(0, (MAX_CITATION_EXCERPT_CHARS - (safe_end - safe_start)) // 2)
    excerpt_start = max(0, safe_start - radius)
    excerpt_end = min(len(body), safe_end + radius)
    excerpt = body[excerpt_start:excerpt_end].strip()
    if excerpt_start > 0:
        excerpt = "…" + excerpt
    if excerpt_end < len(body):
        excerpt = excerpt + "…"
    return excerpt
