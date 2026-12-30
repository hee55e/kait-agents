"""Thin evidence schema shared by World web results and Corpus records.

The goal is comparability, not an ontology. Every evidence row carries the same
five slots — source, claim, span, date, entities — plus a stable source entity
key, so a web observation and a stored corpus note can be joined on the same
key without either side knowing the other's shape:

    source_key  "source:web:<domain>#<digest>"  |  "source:corpus:<path>"
    entity_key  "entity:<normalized term>"

Everything here is deterministic and cheap: no model call, no network. Entity
keys come from the query terms actually present in the evidence text, from
capitalized Latin tokens in the title, and from numeric/percent tokens — that
is enough to group evidence by subject across world and corpus, and it never
invents an entity that is not literally in the text.
"""
from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Iterable
from urllib.parse import urlsplit, urlunsplit

MAX_ENTITIES_PER_ROW = 8
CLAIM_EXCERPT_CHARS = 200
# A dated source older than this is reported as stale unless the caller sets
# options.max_age_days. 365 keeps "last year's page" out of "current" by default.
DEFAULT_MAX_AGE_DAYS = 365
MAX_MAX_AGE_DAYS = 3650

_TOKEN = re.compile(r"[0-9A-Za-z가-힣][0-9A-Za-z가-힣.%+-]*")
_PERCENT_OR_NUMBER = re.compile(r"^\d+(?:[.,]\d+)?%?$")
_NUMBER_IN_TEXT = re.compile(r"\d+(?:[.,]\d+)?%?")
# Korean particles glue to the noun (한국은행이 vs 한국은행). Stripping the common
# suffixes is what makes the same subject join across a web snippet and a note.
# Longest first so 으로 is not eaten as 로.
_KO_PARTICLES = (
    "에서는", "으로는", "에서", "으로", "까지", "부터", "에게", "한테", "보다", "처럼",
    "하고", "이나", "라도", "은", "는", "이", "가", "을", "를", "의", "에", "로", "와", "과", "도", "만",
)


def _strip_ko_particle(token: str) -> str:
    for suffix in _KO_PARTICLES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 2:
            return token[: -len(suffix)]
    return token


def normalize_url(url: str) -> str:
    """Stable URL identity: lowercase host, no fragment, no tracking params."""
    raw = str(url or "").strip()
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return raw.lower()
    host = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"
    query = "&".join(
        segment
        for segment in parsed.query.split("&")
        if segment and not segment.lower().startswith("utm_")
    )
    return urlunsplit((parsed.scheme.lower(), host, path, query, ""))


def _url_host(url: str) -> str:
    try:
        return urlsplit(url).netloc.lower()
    except ValueError:
        return ""


def source_entity_key(*, url: str | None = None, path: str | None = None, domain: str | None = None) -> str:
    """Stable source identity usable on both sides of a world/corpus join."""
    if path and not url:
        return f"source:corpus:{(path or '').strip().lstrip('/')}"
    normalized = normalize_url(url or "")
    if not normalized:
        return ""
    host = domain or _url_host(normalized)
    # Provider URLs can carry lone surrogates from broken decoding; a digest
    # must still be produced rather than raising mid-normalization.
    digest = hashlib.sha1(normalized.encode("utf-8", "surrogatepass")).hexdigest()[:10]
    return f"source:web:{host}#{digest}"


def entity_key(term: str) -> str:
    normalized = re.sub(r"\s+", " ", str(term or "").strip().lower())
    normalized = normalized.strip(".,;:()[]{}'\"")
    if len(normalized) < 2:
        return ""
    return f"entity:{normalized}"


def extract_entities(text: str, *, query: str | None = None, limit: int = MAX_ENTITIES_PER_ROW) -> list[str]:
    """Deterministic entity keys: query terms present in text, title capitals, numbers."""
    body = str(text or "")
    lowered = body.lower()
    keys: list[str] = []

    def add(term: str) -> None:
        key = entity_key(term)
        if key and key not in keys and len(keys) < limit:
            keys.append(key)

    for term in _TOKEN.findall(str(query or "")):
        if len(term) >= 2 and term.lower() in lowered:
            add(term)
    for match in _NUMBER_IN_TEXT.findall(body):
        add(match)
    for token in _TOKEN.findall(body):
        if len(keys) >= limit:
            break
        stripped = _strip_ko_particle(token)
        if _PERCENT_OR_NUMBER.match(stripped):
            add(stripped)
        elif token[:1].isupper() and token[1:].islower() and len(token) >= 3:
            add(token)
        elif len(stripped) >= 2 and any("가" <= ch <= "힣" for ch in stripped):
            add(stripped)
    return keys


def _claim_excerpt(text: str) -> str:
    collapsed = re.sub(r"\s+", " ", str(text or "")).strip()
    return collapsed[:CLAIM_EXCERPT_CHARS]


def parse_datetime(value: object) -> datetime | None:
    """Parse the date shapes providers actually return.

    Tavily news uses RFC 2822 ("Thu, 26 Nov 2026 00:00:00 GMT"); Exa/Serper use
    ISO 8601 or YYYY-MM-DD; Korean pages sometimes print YYYY년 M월 D일. Anything
    else stays unparsed rather than guessed.
    """
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    parsed: datetime | None = None
    candidate = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        parsed = None
    if parsed is None:
        try:
            parsed = parsedate_to_datetime(raw)
        except (TypeError, ValueError, IndexError):
            parsed = None
    if parsed is None:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y년 %m월 %d일"):
            try:
                parsed = datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def date_slot(
    published_at: object,
    *,
    retrieved_at: str | None,
    now: datetime | None,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
) -> dict[str, Any]:
    """The date slot with its verdict: age in days and a stale flag.

    Undated stays undated: stale is None, not False, so a caller can tell
    "known fresh" from "no date to judge".
    """
    parsed = parse_datetime(published_at)
    age_days: int | None = None
    stale: bool | None = None
    if parsed is not None and now is not None:
        age_days = max(0, (now - parsed).days)
        stale = age_days > max_age_days
    return {
        "published_at": published_at if isinstance(published_at, str) and published_at.strip() else None,
        "retrieved_at": retrieved_at,
        "published_age_days": age_days,
        "stale": stale,
    }


def freshness_summary(rows: Iterable[dict[str, Any]], *, max_age_days: int = DEFAULT_MAX_AGE_DAYS) -> dict[str, Any]:
    """One verdict over the evidence rows: fresh, mixed, stale or unknown."""
    ages: list[int] = []
    stale_count = 0
    dated_count = 0
    total = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        total += 1
        date = row.get("date") if isinstance(row.get("date"), dict) else {}
        age = date.get("published_age_days")
        if isinstance(age, int):
            dated_count += 1
            ages.append(age)
            if date.get("stale") is True:
                stale_count += 1
    if dated_count == 0:
        verdict = "unknown"
    elif stale_count == 0:
        verdict = "fresh"
    elif stale_count == dated_count:
        verdict = "stale"
    else:
        verdict = "mixed"
    return {
        "verdict": verdict,
        "max_age_days": max_age_days,
        "dated_count": dated_count,
        "undated_count": total - dated_count,
        "stale_count": stale_count,
        "oldest_age_days": max(ages) if ages else None,
        "newest_age_days": min(ages) if ages else None,
    }


def coverage_summary(
    evidence_rows: Iterable[dict[str, Any]],
    *,
    query: str | None = None,
    result_count: int | None = None,
) -> dict[str, Any]:
    """Whether the evidence set is enough to answer from, or thin.

    Thin means: fewer than 2 independent domains, fewer than 3 results, or less
    than half of the query terms appearing in the evidence at all.
    """
    rows = [row for row in evidence_rows if isinstance(row, dict)]
    domains: set[str] = set()
    entity_keys: set[str] = set()
    for row in rows:
        source_key = str(row.get("source_key") or "")
        if source_key.startswith("source:web:"):
            host = source_key[len("source:web:"):].split("#", 1)[0]
            if host:
                domains.add(host)
        entity_keys.update(str(key) for key in (row.get("entities") or []) if key)
    query_terms = [term for term in _TOKEN.findall(str(query or "")) if len(term) >= 2]
    matched = [term for term in query_terms if entity_key(term) in entity_keys]
    coverage = round(len(matched) / len(query_terms), 2) if query_terms else None
    count = result_count if isinstance(result_count, int) else len(rows)
    thin = count < 3 or len(domains) < 2 or (coverage is not None and coverage < 0.5)
    return {
        "verdict": "thin" if thin else "ok",
        "result_count": count,
        "unique_domain_count": len(domains),
        "query_term_count": len(query_terms),
        "query_terms_matched": len(matched),
        "query_coverage": coverage,
    }


def search_evidence_rows(
    results: Iterable[dict[str, Any]],
    *,
    query: str | None = None,
    retrieved_at: str | None = None,
    now: datetime | None = None,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
) -> list[dict[str, Any]]:
    """Evidence rows for World search results (one per kept result)."""
    rows: list[dict[str, Any]] = []
    for result in results:
        if not isinstance(result, dict):
            continue
        url = str(result.get("url") or "")
        snippet = str(result.get("snippet") or "")
        title = str(result.get("title") or "")
        evidence_id = f"world:{result.get('ref_id') or len(rows) + 1}"
        span: dict[str, Any] | None = None
        if result.get("citation_ref"):
            span = {
                "citation_ref": result.get("citation_ref"),
                "render_ref": result.get("render_ref"),
            }
        rows.append(
            {
                "evidence_id": evidence_id,
                "source_key": source_entity_key(url=url, domain=str(result.get("domain") or "") or None),
                "ref_id": result.get("ref_id"),
                "claim": {"kind": "snippet", "excerpt": _claim_excerpt(snippet), "char_count": len(snippet)},
                "span": span,
                "date": date_slot(
                    result.get("published_at"),
                    retrieved_at=retrieved_at,
                    now=now,
                    max_age_days=max_age_days,
                ),
                "entities": extract_entities(f"{title}\n{snippet}", query=query),
                "citable": bool(span),
            }
        )
    return rows


def passage_evidence_rows(
    passages: Iterable[dict[str, Any]],
    *,
    query: str | None = None,
    url: str | None = None,
    retrieved_at: str | None = None,
) -> list[dict[str, Any]]:
    """Evidence rows for World passages (one per returned passage span)."""
    rows: list[dict[str, Any]] = []
    for passage in passages:
        if not isinstance(passage, dict):
            continue
        text = str(passage.get("text") or "")
        rows.append(
            {
                "evidence_id": f"world:{passage.get('citation_ref') or passage.get('ref_id')}",
                "source_key": source_entity_key(url=url) if url else "",
                "ref_id": passage.get("ref_id"),
                "claim": {"kind": "passage", "excerpt": _claim_excerpt(text), "char_count": len(text)},
                "span": {
                    "citation_ref": passage.get("citation_ref"),
                    "render_ref": passage.get("render_ref"),
                    "line_start": passage.get("line_start"),
                    "line_end": passage.get("line_end"),
                },
                "date": {"published_at": None, "retrieved_at": retrieved_at, "published_age_days": None, "stale": None},
                "entities": extract_entities(text, query=query),
                "citable": bool(passage.get("citation_ref")),
            }
        )
    return rows


def corpus_evidence_row(record: dict[str, Any]) -> dict[str, Any] | None:
    """Map a Corpus search record onto the same thin evidence schema."""
    if not isinstance(record, dict):
        return None
    path = str(record.get("path") or "")
    if not path:
        return None
    contract = record.get("asset_contract") if isinstance(record.get("asset_contract"), dict) else {}
    references = contract.get("source_references") if isinstance(contract.get("source_references"), list) else []
    url = next(
        (
            str(ref.get("locator"))
            for ref in references
            if isinstance(ref, dict) and ref.get("type") == "url" and ref.get("locator")
        ),
        None,
    )
    name = str(record.get("name") or "")
    snippet = str(record.get("snippet") or "")
    tags = [str(tag) for tag in (record.get("tags") or []) if str(tag).strip()]
    return {
        "evidence_id": f"corpus:{path}",
        "source_key": source_entity_key(url=url, path=path),
        "ref_id": path,
        "claim": {"kind": "corpus_note", "excerpt": _claim_excerpt(snippet), "char_count": len(snippet)},
        "span": None,
        "date": {"published_at": contract.get("verified_at"), "retrieved_at": None, "published_age_days": None, "stale": None},
        "entities": extract_entities(f"{name}\n{snippet}\n{' '.join(tags)}"),
        "citable": True,
    }


def shared_evidence_keys(
    left: Iterable[dict[str, Any]],
    right: Iterable[dict[str, Any]],
) -> dict[str, list[str]]:
    """Keys on which two evidence sets can be joined (source and entity)."""
    def collect(rows: Iterable[dict[str, Any]], field: str) -> set[str]:
        found: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            if field == "source_key":
                if row.get("source_key"):
                    found.add(str(row["source_key"]))
            else:
                found.update(str(key) for key in (row.get("entities") or []) if key)
        return found

    return {
        "source_keys": sorted(collect(left, "source_key") & collect(right, "source_key")),
        "entity_keys": sorted(collect(left, "entities") & collect(right, "entities")),
    }
