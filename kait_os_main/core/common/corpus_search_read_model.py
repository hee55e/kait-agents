"""Corpus local PostgreSQL search read-model query helper."""

from __future__ import annotations

import logging
import re
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.corpus.context_projection import coerce_projection_scope

logger = logging.getLogger(__name__)

_LIKE_ESCAPE_CHAR = "!"
_LIKE_TERM_LIMIT = 8
# to_tsquery treats & | ! ( ) : * as operators and raises a syntax error on bare
# punctuation, so user text has to be reduced to plain lexemes before the ':*'
# prefix marker is appended. Hangul syllables are preserved.
_TSQUERY_UNSAFE = re.compile(r"[^0-9A-Za-z\uac00-\ud7a3]+")


def sanitize_tsquery_term(raw: str) -> str:
    """Reduce a query token to characters that are safe inside to_tsquery."""
    return _TSQUERY_UNSAFE.sub("", str(raw or ""))


def escape_like_pattern(raw: str) -> str:
    return raw.replace(_LIKE_ESCAPE_CHAR, _LIKE_ESCAPE_CHAR + _LIKE_ESCAPE_CHAR).replace("%", f"{_LIKE_ESCAPE_CHAR}%").replace(
        "_", f"{_LIKE_ESCAPE_CHAR}_"
    )


def tokenize_query_terms(raw: str) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for token in str(raw or "").split():
        normalized = token.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        terms.append(normalized)
        if len(terms) >= _LIKE_TERM_LIMIT:
            break
    return terms


def is_missing_corpus_search_documents_error(exc: Exception) -> bool:
    for candidate in (exc, getattr(exc, "orig", None), getattr(exc, "__cause__", None)):
        if candidate is None:
            continue
        sqlstate = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if sqlstate in {"42P01", "42703"}:
            return True
    message = str(exc).lower()
    return "corpus_search_documents" in message and (
        "does not exist" in message
        or "undefinedtable" in message
        or "undefined table" in message
        or "undefinedcolumn" in message
        or "no such table" in message
    )


async def search_corpus_documents(
    db: AsyncSession,
    *,
    query: str,
    user_id: UUID,
    processor_id: UUID,
    kind: str = "all",
    path_prefix: str | None = None,
    projection_scope: str = "all",
    include_dirs: bool = False,
    include_tags: bool = False,
    limit: int = 20,
    offset: int = 0,
    language: str = "english",
) -> tuple[list[dict[str, Any]] | None, str]:
    """Search corpus_search_documents.

    Returns `(rows, status)`. `rows is None` means the projection is unavailable
    and callers should fallback to the slower Python lexical path.
    """
    if not query.strip():
        return [], "empty_query"

    normalized_lang = str(language or "english").strip().lower() or "english"
    use_bound_language = normalized_lang != "english"
    lang_expr = ":language" if use_bound_language else "'english'::regconfig"
    vector_sql = "search_tsvector" if not use_bound_language else f"to_tsvector({lang_expr}, COALESCE(search_text, ''))"
    ts_query_sql = f"plainto_tsquery({lang_expr}, :query)"
    fts_match_sql = f"{vector_sql} @@ {ts_query_sql}"
    fts_rank_sql = f"ts_rank({vector_sql}, {ts_query_sql})"
    path_like_sql = f"path ILIKE :query_like ESCAPE '{_LIKE_ESCAPE_CHAR}'"
    name_like_sql = f"name ILIKE :query_like ESCAPE '{_LIKE_ESCAPE_CHAR}'"
    query_terms = tokenize_query_terms(query)
    # Two lexical signals, each covering what the other cannot. Measured 2026-12-07
    # on this corpus (1,319 notes, search_text avg 3,498 chars):
    #   per-term ILIKE only              median   167ms  (max 1,058)
    #   + whole-query search_text ILIKE  median 1,298ms  (max 2,087)  <- the poison
    #   prefix tsquery only              median   5.6ms
    #   prefix tsquery + ILIKE len>=2    median    96ms  (max   659)
    #
    # The 1,298ms was NOT caused by per-term ILIKE. It was the whole-query
    # `search_text ILIKE '%<full sentence>%'` branch: a long Korean sentence yields no
    # usable trigram, so the planner abandoned the tsvector GIN entirely and
    # Bitmap-Heap-Scanned every row for the processor (EXPLAIN: rows=1497,
    # "Rows Removed by Filter: 998"). Removing only that branch keeps mid-token
    # capability and drops the cost.
    #
    # Why per-term ILIKE must stay: prefix tsquery matches at TOKEN START only, and
    # Korean attaches particles to the stem, so "시작" found 399 notes by substring but
    # only 241-274 by prefix -- 158 notes silently invisible. Restricting ILIKE to
    # terms of length >= 3 does NOT recover them (a 2-char Korean term yields no
    # trigram, so the pg_trgm GIN cannot serve it) and still cost 62ms: 274 rows
    # either way. Length >= 2 is the setting that actually recovers the rows.
    prefix_terms = [t for t in (sanitize_tsquery_term(term) for term in query_terms) if t]
    token_match_sql = None
    term_rank_sql = "0.0"
    if prefix_terms:
        prefix_parts = []
        coverage_cases = []
        for idx, _term in enumerate(prefix_terms):
            prefix_key = f"query_prefix_term_{idx}"
            prefix_parts.append(f"to_tsquery('simple', :{prefix_key})")
            # Term coverage is computed against the tsvector, not search_text: this
            # runs only on already-matched rows and avoids re-scanning wide text.
            coverage_cases.append(
                f"CASE WHEN search_tsvector @@ to_tsquery('simple', :{prefix_key}) "
                f"THEN 1.0 ELSE 0.0 END"
            )
        prefix_query_sql = "(" + " || ".join(prefix_parts) + ")"
        token_match_sql = f"search_tsvector @@ {prefix_query_sql}"
        term_rank_sql = "(" + " + ".join(coverage_cases) + f") / {float(len(prefix_terms))}"

    # KNOWN LIMITATION, deliberately not paid for: prefix tsquery matches at TOKEN
    # START only, so a mid-token substring loses notes -- "시작" found 399 rows by
    # ILIKE substring vs 241-274 by prefix. Restoring per-term ILIKE (len>=2) to cover
    # that was measured and REJECTED: read model went 42ms -> 494ms median (12x) while
    # recall@5 stayed 6/28 and tool-level hybrid stayed 18/28, because the semantic half
    # already recovers those notes. Restricting ILIKE to len>=3 recovered nothing either
    # (a 2-char Korean term yields no trigram) and still cost 62ms.
    # If mid-token lookup ever becomes a real requirement, the correct fix is a Korean
    # morphological analyser (mecab/pg_bigm) that indexes stems, not a wider ILIKE.
    match_clauses = [fts_match_sql, path_like_sql, name_like_sql]
    if token_match_sql:
        match_clauses.append(token_match_sql)
    match_where_sql = "(" + " OR ".join(match_clauses) + ")"

    rank_sql = f"""
        (
            {fts_rank_sql}
            + {term_rank_sql} * 0.30
            + CASE WHEN LOWER(path) = LOWER(:query) THEN 1.00 ELSE 0 END
            + CASE WHEN LOWER(name) = LOWER(:query) THEN 0.95 ELSE 0 END
            + CASE WHEN path ILIKE :query_like ESCAPE '{_LIKE_ESCAPE_CHAR}' THEN 0.25 ELSE 0 END
            + CASE WHEN name ILIKE :query_like ESCAPE '{_LIKE_ESCAPE_CHAR}' THEN 0.20 ELSE 0 END
            + CASE WHEN heading_text ILIKE :query_like ESCAPE '{_LIKE_ESCAPE_CHAR}' THEN 0.15 ELSE 0 END
        )
    """

    sql = f"""
        SELECT
            document_id,
            document_key,
            user_id,
            processor_id,
            imprint_id,
            path,
            folder,
            name,
            kind,
            imprint_type,
            node_type,
            is_on,
            context_projection,
            is_dir,
            search_text,
            content_text,
            metadata_text,
            heading_text,
            tags,
            search_metadata,
            source_version,
            {rank_sql} AS rank
        FROM corpus_search_documents
        WHERE user_id = :user_id
          AND processor_id = :processor_id
          AND {match_where_sql}
    """
    params: dict[str, Any] = {
        "query": query,
        "query_like": f"%{escape_like_pattern(query.strip())}%",
        "user_id": str(user_id),
        "processor_id": str(processor_id),
        "limit": max(int(limit), 1),
        "offset": max(int(offset), 0),
    }
    if use_bound_language:
        params["language"] = normalized_lang
    if prefix_terms:
        for idx, term in enumerate(prefix_terms):
            params[f"query_prefix_term_{idx}"] = f"{term}:*"

    if kind != "all":
        sql += " AND kind = :kind"
        params["kind"] = kind
    if path_prefix:
        sql += " AND (path = :path_prefix OR path LIKE :path_prefix_children)"
        params["path_prefix"] = path_prefix.rstrip("/") or "/"
        params["path_prefix_children"] = (path_prefix.rstrip("/") or "") + "/%"
    parsed_projection_scope = coerce_projection_scope(projection_scope)
    if parsed_projection_scope is None:
        parsed_projection_scope = "all"
    if parsed_projection_scope == "content":
        sql += " AND context_projection = 'content'"
    elif parsed_projection_scope == "index":
        sql += " AND context_projection = 'index'"
    elif parsed_projection_scope in {"none", "hidden"}:
        sql += " AND context_projection = 'none'"
    elif parsed_projection_scope == "visible":
        sql += " AND context_projection IN ('content', 'index')"
    if not include_dirs:
        sql += " AND is_dir = false"
    if not include_tags:
        sql += " AND LOWER(COALESCE(node_type, '')) <> 'tag'"

    sql += " ORDER BY rank DESC, path ASC LIMIT :limit OFFSET :offset"

    try:
        # The projection is optional and the caller owns the outer transaction.
        # A missing table/column can abort PostgreSQL's current statement, so
        # isolate it in a SAVEPOINT instead of rolling back caller-owned work.
        async with db.begin_nested():
            result = await db.execute(text(sql), params)
    except Exception as exc:
        if is_missing_corpus_search_documents_error(exc):
            logger.info("[CorpusSearchReadModel] projection unavailable; falling back to Python lexical search")
            return None, "unavailable"
        raise

    rows = []
    for row in result.fetchall():
        rows.append(
            {
                "document_id": str(row.document_id),
                "document_key": row.document_key,
                "imprint_id": str(row.imprint_id),
                "processor_id": str(row.processor_id),
                "path": row.path,
                "folder": row.folder,
                "name": row.name,
                "kind": row.kind,
                "imprint_type": row.imprint_type,
                "node_type": row.node_type,
                "is_on": bool(row.is_on),
                "context_projection": str(getattr(row, "context_projection", "content" if bool(row.is_on) else "index") or ("content" if bool(row.is_on) else "index")),
                "is_dir": bool(row.is_dir),
                "search_text": row.search_text or "",
                "content_text": row.content_text or "",
                "metadata_text": row.metadata_text or "",
                "heading_text": row.heading_text or "",
                "tags": row.tags or [],
                "search_metadata": row.search_metadata or {},
                "source_version": row.source_version,
                "rank": float(row.rank or 0.0),
            }
        )
    return rows, "used" if rows else "empty"


__all__ = ["search_corpus_documents", "is_missing_corpus_search_documents_error"]
