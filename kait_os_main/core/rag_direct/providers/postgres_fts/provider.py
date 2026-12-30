"""
PostgreSQL Full-Text Search (FTS) Provider for RAG Direct.

외부 임베딩 모델 없이 PostgreSQL의 FTS/trigram 기능을 사용하여
turn-level session_turn_search_documents read-model을 우선 검색하고,
projection table이 없거나 아직 결과가 없으면 legacy chat_messages FTS로
안전하게 후퇴합니다.

Data Sovereignty: 모든 데이터가 DB 내부에서 처리됨
"""

import json
import logging
import time
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.observability import record_performance_budget_probe
from kait_os_main.core.common.session_turn_search_projection import (
    SESSION_TURN_SEARCH_PROJECTION_CHAR_LIMITS,
)

from ...base import (
    BaseRAGProvider,
    ChunkingConfig,
    RAGChunk,
    RAGDocument,
    RAGMode,
    RAGResult,
    RAGStore,
)

logger = logging.getLogger(__name__)


def _query_needs_case_folding(query: str) -> bool:
    """Whether a substring match on this query must be case-insensitive.

    ``lower()`` only rewrites ASCII letters, so a query built entirely from
    non-ASCII characters (Korean, CJK, digits, punctuation) selects the same rows
    under ``LIKE`` and ``ILIKE``. Measured on ``session_turn_search_documents``
    (17k rows, 17KB mean ``search_text``): every Korean-only probe returned an
    identical result set, and every ASCII-bearing probe diverged. ``ILIKE`` pays
    for folding the whole candidate text on each trigram recheck, so the operator
    is chosen from the query instead of being fixed.
    """
    return any(char.isascii() and char.isalpha() for char in str(query or ""))


class _SearchSessionHistoryResults(list):
    """Internal provider->handler seam carrying exact pagination state."""

    def __init__(self, rows: list[dict[str, Any]] | None = None, *, has_more: bool = False) -> None:
        super().__init__(rows or [])
        self.has_more = has_more


class PostgresFTSProvider(BaseRAGProvider):
    """
    PostgreSQL Full-Text Search Provider.

    chat_messages 테이블의 content(JSONB)를 FTS로 검색합니다.
    외부 API 호출 없이 DB 내부에서 모든 처리가 완료됩니다.

    Security: 모든 쿼리에 user_id 필터가 필수로 적용됩니다.
    """

    HISTORY_SCOPE_AUTO = "auto"
    HISTORY_SCOPE_BODY_ONLY = "body_only"
    HISTORY_SCOPE_TOOLS_ONLY = "tools_only"
    _VALID_HISTORY_SCOPES = {HISTORY_SCOPE_AUTO, HISTORY_SCOPE_BODY_ONLY, HISTORY_SCOPE_TOOLS_ONLY}
    _LIKE_ESCAPE_CHAR = "!"
    _LIKE_TERM_LIMIT = 8
    # pg_trgm can only serve a LIKE/ILIKE pattern that contains at least one
    # trigram, so patterns shorter than this degrade to a sequential scan no
    # matter which statement shape issues them.
    _TRIGRAM_MIN_PATTERN_CHARS = 3
    _FTS_TEXT_MAX_CHARS = 32000
    _BODY_FTS_TEXT_SQL = "COALESCE(extract_text_from_ucf(content), '')"
    _TOOL_AWARE_FTS_TEXT_SQL = """
        concat_ws(
            ' ',
            COALESCE(extract_text_from_ucf(content), ''),
            COALESCE(tool_call_id, ''),
            COALESCE(tool_calls::text, ''),
            COALESCE((message_metadata->'cognitive_segments')::text, ''),
            COALESCE((message_metadata->'response_metadata'->'cognitive_segments')::text, '')
        )
    """.strip()
    _BODY_FTS_TEXT_SQL_TRUNCATED = (
        f"LEFT(COALESCE(extract_text_from_ucf(content), ''), {_FTS_TEXT_MAX_CHARS})"
    )
    _TOOL_AWARE_FTS_TEXT_SQL_TRUNCATED = (
        "LEFT((" + _TOOL_AWARE_FTS_TEXT_SQL + f"), {_FTS_TEXT_MAX_CHARS})"
    )
    _TOOL_RELATED_PREDICATE_SQL = """
        (
            LOWER(COALESCE(sender_type, '')) IN ('tool', 'function')
            OR tool_call_id IS NOT NULL
            OR (
                tool_calls IS NOT NULL
                AND (
                    (jsonb_typeof(tool_calls) = 'array' AND jsonb_array_length(tool_calls) > 0)
                    OR (jsonb_typeof(tool_calls) = 'object' AND tool_calls != '{}'::jsonb)
                )
            )
            OR (
                message_metadata IS NOT NULL
                AND (
                    (
                        message_metadata ? 'cognitive_segments'
                        AND jsonb_typeof(message_metadata->'cognitive_segments') = 'array'
                        AND jsonb_path_exists(
                            message_metadata->'cognitive_segments',
                            '$[*] ? (@.type == "tool_call" || @.type == "tool_output" || @.type == "tool_result" || @.type == "native_tool_call" || @.type == "native_tool_result")'
                        )
                    )
                    OR (
                        message_metadata ? 'response_metadata'
                        AND jsonb_typeof(message_metadata->'response_metadata') = 'object'
                        AND (
                            (
                                message_metadata->'response_metadata' ? 'cognitive_segments'
                                AND jsonb_typeof(message_metadata->'response_metadata'->'cognitive_segments') = 'array'
                                AND jsonb_path_exists(
                                    message_metadata->'response_metadata'->'cognitive_segments',
                                    '$[*] ? (@.type == "tool_call" || @.type == "tool_output" || @.type == "tool_result" || @.type == "native_tool_call" || @.type == "native_tool_result")'
                                )
                            )
                        )
                    )
                )
            )
        )
    """.strip()

    @staticmethod
    def _content_to_text(content: Any) -> str:
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            text_parts: list[str] = []
            for item in content:
                if isinstance(item, dict):
                    text_value = item.get("text")
                    if isinstance(text_value, str) and text_value:
                        text_parts.append(text_value)
                elif isinstance(item, str):
                    text_parts.append(item)
            return "\n".join(text_parts)
        if isinstance(content, dict):
            text_value = content.get("text")
            if isinstance(text_value, str):
                return text_value
            nested = content.get("content")
            if nested is None:
                nested = content.get("parts")
            if nested is not None:
                return PostgresFTSProvider._content_to_text(nested)
            return ""
        if isinstance(content, (bytes, bytearray, memoryview)):
            return bytes(content).decode("utf-8", errors="replace")
        if isinstance(content, (int, float, bool)):
            return json.dumps(content, ensure_ascii=False)
        return ""

    def __init__(self, db: AsyncSession, **kwargs):
        """
        Args:
            db: SQLAlchemy AsyncSession
            **kwargs: 추가 설정
        """
        # BaseRAGProvider는 api_key를 요구하지만, FTS는 필요없음
        super().__init__(api_key="not_required", **kwargs)
        self.db = db
        self.default_language = kwargs.get("language", "english")
        self.max_results = kwargs.get("max_results", 10)
        # Real SQLAlchemy AsyncSession exposes sync_session. Unit-test fakes that
        # inspect legacy SQL keep exercising the chat_messages path unless they
        # explicitly opt into turn-search documents.
        self.use_turn_search_documents = bool(
            kwargs.get("use_turn_search_documents", hasattr(db, "sync_session"))
        )

    @classmethod
    def normalize_history_scope(cls, scope: str | None) -> str:
        normalized = (scope or cls.HISTORY_SCOPE_AUTO).strip().lower()
        if normalized not in cls._VALID_HISTORY_SCOPES:
            return cls.HISTORY_SCOPE_AUTO
        return normalized

    @staticmethod
    def normalize_sender_type(sender_type: str | None) -> str | None:
        if sender_type is None:
            return None
        normalized = sender_type.strip().lower()
        if not normalized:
            return None
        return normalized

    @staticmethod
    def build_sender_type_filter(sender_type: str | None) -> tuple[str, ...]:
        normalized = PostgresFTSProvider.normalize_sender_type(sender_type)
        if not normalized:
            return tuple()
        if normalized in {"assistant", "ai"}:
            # Legacy rows may persist either value.
            return ("ai", "assistant")
        if normalized in {"tool", "function"}:
            return ("tool", "function")
        return (normalized,)

    @staticmethod
    def apply_sender_type_filter_sql(
        *,
        sql: str,
        params: dict[str, Any],
        sender_type: str | None,
    ) -> tuple[str, dict[str, Any]]:
        normalized = PostgresFTSProvider.normalize_sender_type(sender_type)
        if not normalized:
            return sql, params

        def _apply_exact_or_prefix(values: tuple[str, ...], base_key: str) -> tuple[str, dict[str, Any]]:
            clauses: list[str] = []
            local_params = dict(params)
            for idx, value in enumerate(values):
                eq_key = f"{base_key}_{idx}"
                prefix_key = f"{base_key}_{idx}_prefix"
                clauses.append(f"LOWER(sender_type) = :{eq_key}")
                clauses.append(f"LOWER(sender_type) LIKE :{prefix_key} ESCAPE '{PostgresFTSProvider._LIKE_ESCAPE_CHAR}'")
                local_params[eq_key] = value
                local_params[prefix_key] = f"{value}:%"
            return sql + " AND (" + " OR ".join(clauses) + ")", local_params

        if normalized in {"assistant", "ai"}:
            return _apply_exact_or_prefix(("ai", "assistant", "bot", "model"), "sender_type_ai")

        if normalized in {"tool", "function"}:
            return _apply_exact_or_prefix(("tool", "function"), "sender_type_tool")

        params["sender_type"] = normalized
        return sql + " AND LOWER(sender_type) = :sender_type", params

    @staticmethod
    def escape_like_pattern(raw: str) -> str:
        escape_char = PostgresFTSProvider._LIKE_ESCAPE_CHAR
        return raw.replace(escape_char, escape_char + escape_char).replace("%", f"{escape_char}%").replace(
            "_", f"{escape_char}_"
        )

    @classmethod
    def tokenize_query_terms(cls, raw: str) -> list[str]:
        terms: list[str] = []
        seen: set[str] = set()
        for token in str(raw or "").split():
            normalized = token.strip()
            if not normalized:
                continue
            if normalized in seen:
                continue
            seen.add(normalized)
            terms.append(normalized)
            if len(terms) >= cls._LIKE_TERM_LIMIT:
                break
        return terms

    @staticmethod
    def _coerce_timestamptz_bound(value: Any) -> Any:
        """Normalize session-search date filters for asyncpg timestamptz binds.

        SQLAlchemy/asyncpg binds `CAST(:value AS timestamp)` as an offset-naive
        timestamp parameter, which rejects aware datetimes. The session history
        tables store timezone-aware timestamps, so date filters are bound as UTC
        timestamptz values instead of relying on driver-local coercion.
        """
        from datetime import UTC, date, datetime
        from datetime import time as datetime_time

        if value in (None, ""):
            return None
        if isinstance(value, datetime):
            return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
        if isinstance(value, date):
            return datetime.combine(value, datetime_time.min, tzinfo=UTC)
        if isinstance(value, str):
            candidate = value.strip()
            if not candidate:
                return None
            if candidate.endswith("Z"):
                candidate = candidate[:-1] + "+00:00"
            try:
                parsed = datetime.fromisoformat(candidate)
            except ValueError:
                try:
                    return datetime.combine(date.fromisoformat(candidate), datetime_time.min, tzinfo=UTC)
                except ValueError:
                    return value
            return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        return value

    @property
    def provider_name(self) -> str:
        return "postgres_fts"

    @property
    def mode(self) -> RAGMode:
        return RAGMode.MANUAL

    @property
    def supports_metadata_filter(self) -> bool:
        return True

    async def search_session_history(
        self,
        query: str,
        user_id: str | UUID,
        ai_instance_id: str | UUID | None = None,
        session_id: str | UUID | None = None,
        sender_type: str | None = None,
        scope: str | None = HISTORY_SCOPE_AUTO,
        start_date: str | None = None,
        end_date: str | None = None,
        sort_by: str = "relevance",
        top_k: int = 10,
        offset: int = 0,
        language: str | None = None,
    ) -> list[dict[str, Any]]:
        """
        세션 히스토리에서 키워드 검색을 수행합니다.

        PostgreSQL FTS를 사용하여 chat_messages 테이블을 검색합니다.
        scope에 따라 본문 전용 또는 도구 메타데이터 포함 벡터를 사용합니다.

        Args:
            query: 검색 키워드
            user_id: 사용자 ID (필수 - 보안 필터)
            ai_instance_id: AI 인스턴스 ID (선택적 필터)
            session_id: 세션 ID (선택적 필터)
            sender_type: 발화자 필터 ('user', 'ai', 'tool', 'system'; legacy aliases accepted)
            scope: 검색 범위 ('auto' | 'body_only' | 'tools_only')
            start_date: 검색 시작 날짜 (ISO 형식)
            end_date: 검색 종료 날짜 (ISO 형식)
            sort_by: 정렬 기준 ('relevance', 'newest', 'oldest')
            top_k: 반환할 최대 결과 수
            language: FTS 언어 설정 (기본: english)

        Returns:
            검색 결과 리스트 (score 순 정렬)
        """
        if not query or not query.strip():
            logger.warning("Empty query provided to search_session_history")
            return []

        search_started_at = time.perf_counter()
        search_surface = "turn_documents" if self.use_turn_search_documents else "legacy_chat_messages"
        search_result_count = 0
        search_has_more = False
        search_diagnostics: dict[str, Any] = {
            "search_query_strategy": "turn_pending" if self.use_turn_search_documents else "legacy_combined",
            "search_projection_probe_outcome": "not_run",
            "search_db_query_count": 0,
            "search_turn_query_count": 0,
            "search_turn_fts_query_count": 0,
            "search_turn_fuzzy_query_count": 0,
            "search_turn_combined_query_count": 0,
            "search_turn_expression_retry_count": 0,
            "search_projection_probe_count": 0,
            "search_legacy_query_count": 0,
            "search_turn_fts_ms": 0.0,
            "search_turn_fuzzy_ms": 0.0,
            "search_turn_combined_ms": 0.0,
            "search_projection_probe_ms": 0.0,
            "search_legacy_query_ms": 0.0,
        }

        lang = language or self.default_language
        normalized_lang = str(lang).strip().lower() if isinstance(lang, str) else str(lang).strip().lower()
        use_bound_language = normalized_lang != "english"
        lang_expr = ":language" if use_bound_language else "'english'::regconfig"
        normalized_scope = self.normalize_history_scope(scope)
        normalized_sender_type = self.normalize_sender_type(sender_type)
        limit = max(int(top_k), 0)
        if limit == 0:
            return _SearchSessionHistoryResults([], has_more=False)
        overfetch_limit = limit + 1
        fts_text_sql = (
            self._BODY_FTS_TEXT_SQL_TRUNCATED
            if normalized_scope == self.HISTORY_SCOPE_BODY_ONLY
            else self._TOOL_AWARE_FTS_TEXT_SQL_TRUNCATED
        )
        # SQL 쿼리 구성
        fts_match_sql = f"to_tsvector({lang_expr}, {fts_text_sql}) @@ plainto_tsquery({lang_expr}, :query)"
        raw_like_sql = f"LOWER({fts_text_sql}) LIKE LOWER(:query_like) ESCAPE '{self._LIKE_ESCAPE_CHAR}'"
        query_terms = self.tokenize_query_terms(query)
        token_like_sql: str | None = None
        if len(query_terms) >= 2:
            token_clauses = []
            for idx, _term in enumerate(query_terms):
                token_key = f"query_like_term_{idx}"
                token_clauses.append(f"LOWER({fts_text_sql}) LIKE LOWER(:{token_key}) ESCAPE '{self._LIKE_ESCAPE_CHAR}'")
            token_like_sql = "(" + " AND ".join(token_clauses) + ")"

        base_sql = """
            SELECT
                message_id,
                session_id,
                ai_instance_id,
                sender_type,
                message_order,
                content,
                timestamp,
                message_metadata,
                {tool_related} AS is_tool_related,
                ts_rank(
                    to_tsvector({lang_expr}, {fts_text}),
                    plainto_tsquery({lang_expr}, :query)
                ) AS rank
            FROM chat_messages
            WHERE user_id = :user_id
        """

        async def _run_search_query(
            effective_limit: int,
            *,
            include_fuzzy_terms: bool,
            order_by: str,
        ) -> list[dict[str, Any]]:
            match_clauses = [fts_match_sql]
            if include_fuzzy_terms:
                match_clauses.append(raw_like_sql)
                if token_like_sql:
                    match_clauses.append(token_like_sql)

            match_where_sql = "(" + " OR ".join(match_clauses) + ")"
            sql = f"""
                {base_sql.format(tool_related=self._TOOL_RELATED_PREDICATE_SQL, fts_text=fts_text_sql, lang_expr=lang_expr)}
                  AND {match_where_sql}
            """
            params: dict[str, Any] = {
                "query": query,
                "user_id": str(user_id),
            }
            if use_bound_language:
                params["language"] = normalized_lang

            if include_fuzzy_terms:
                escaped_like_query = self.escape_like_pattern(query.strip())
                params["query_like"] = f"%{escaped_like_query}%"
                if len(query_terms) >= 2:
                    for idx, term in enumerate(query_terms):
                        params[f"query_like_term_{idx}"] = f"%{self.escape_like_pattern(term)}%"

            if ai_instance_id:
                sql += " AND ai_instance_id = :ai_instance_id"
                params["ai_instance_id"] = str(ai_instance_id)

            if session_id:
                sql += " AND session_id = :session_id"
                params["session_id"] = str(session_id)

            sql, params = self.apply_sender_type_filter_sql(
                sql=sql,
                params=params,
                sender_type=normalized_sender_type,
            )

            if normalized_scope == self.HISTORY_SCOPE_TOOLS_ONLY:
                sql += f" AND ({self._TOOL_RELATED_PREDICATE_SQL})"
            elif normalized_scope == self.HISTORY_SCOPE_BODY_ONLY:
                sql += (
                    " AND NOT ("
                    "LOWER(COALESCE(sender_type, '')) = 'tool' "
                    f"OR LOWER(COALESCE(sender_type, '')) LIKE 'tool:%' ESCAPE '{self._LIKE_ESCAPE_CHAR}' "
                    "OR LOWER(COALESCE(sender_type, '')) = 'function' "
                    f"OR LOWER(COALESCE(sender_type, '')) LIKE 'function:%' ESCAPE '{self._LIKE_ESCAPE_CHAR}'"
                    ")"
                )

            if start_date:
                sql += " AND timestamp >= CAST(:start_date AS timestamptz)"
                params["start_date"] = self._coerce_timestamptz_bound(start_date)

            if end_date:
                sql += " AND timestamp < CAST(:end_date AS timestamptz) + interval '1 day'"
                params["end_date"] = self._coerce_timestamptz_bound(end_date)

            if order_by == "newest":
                sql += " ORDER BY timestamp DESC"
            elif order_by == "oldest":
                sql += " ORDER BY timestamp ASC"
            else:
                sql += " ORDER BY rank DESC, timestamp DESC"

            sql += " LIMIT :limit OFFSET :offset"
            params["limit"] = effective_limit
            params["offset"] = max(int(offset), 0)

            query_started_at = time.perf_counter()
            try:
                result = await self.db.execute(text(sql), params)
                rows = result.fetchall()
            finally:
                query_duration_ms = (time.perf_counter() - query_started_at) * 1000
                search_diagnostics["search_db_query_count"] += 1
                search_diagnostics["search_legacy_query_count"] += 1
                search_diagnostics["search_legacy_query_ms"] = round(
                    float(search_diagnostics["search_legacy_query_ms"]) + query_duration_ms,
                    3,
                )

            search_results = []
            for row in rows:
                search_results.append(
                    {
                        "message_id": str(row.message_id),
                        "session_id": str(row.session_id),
                        "ai_instance_id": str(row.ai_instance_id),
                        "sender_type": row.sender_type,
                        "message_order": int(row.message_order) if getattr(row, "message_order", None) is not None else None,
                        "content": row.content,
                        "timestamp": row.timestamp.isoformat() if row.timestamp else None,
                        "metadata": row.message_metadata or {},
                        "is_tool_related": bool(getattr(row, "is_tool_related", False)),
                        "score": float(row.rank),
                    }
                )
            return search_results

        try:
            turn_results: _SearchSessionHistoryResults | None = None
            if self.use_turn_search_documents:
                turn_results = await self._search_turn_documents(
                    query=query,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    session_id=session_id,
                    sender_type=normalized_sender_type,
                    scope=normalized_scope,
                    start_date=start_date,
                    end_date=end_date,
                    sort_by=sort_by,
                    limit=limit,
                    overfetch_limit=overfetch_limit,
                    offset=max(int(offset), 0),
                    lang_expr=lang_expr,
                    use_bound_language=use_bound_language,
                    normalized_lang=normalized_lang,
                    query_terms=query_terms,
                    diagnostics=search_diagnostics,
                )

            if turn_results is not None and turn_results:
                # The turn-level read model is the primary indexed search surface.
                # Do not immediately run the legacy chat_messages FTS path after a
                # successful indexed hit: that reintroduces the full-table scan
                # cost/timeout risk the projection is meant to avoid.
                trimmed_results = turn_results
            else:
                projection_has_rows = False
                if turn_results is not None and self.use_turn_search_documents and session_id is None:
                    probe_started_at = time.perf_counter()
                    try:
                        projection_has_rows = await self._turn_documents_projection_has_rows(
                            user_id=user_id,
                            ai_instance_id=ai_instance_id,
                            session_id=session_id,
                            sender_type=normalized_sender_type,
                            scope=normalized_scope,
                            start_date=start_date,
                            end_date=end_date,
                        )
                    finally:
                        probe_duration_ms = (time.perf_counter() - probe_started_at) * 1000
                        search_diagnostics["search_db_query_count"] += 1
                        search_diagnostics["search_projection_probe_count"] += 1
                        search_diagnostics["search_projection_probe_ms"] = round(
                            float(search_diagnostics["search_projection_probe_ms"]) + probe_duration_ms,
                            3,
                        )
                    search_diagnostics["search_projection_probe_outcome"] = (
                        "has_rows" if projection_has_rows else "empty_or_unavailable"
                    )

                if projection_has_rows:
                    # Broad current_ai/all searches must not fall through to a full
                    # chat_messages scan just because a populated turn-search read
                    # model found no query hit.  The legacy path remains available
                    # for current-session searches and for unavailable/empty
                    # projections, preserving fresh-row and bootstrap behavior while
                    # keeping broad search on the indexed read model.
                    trimmed_results = turn_results
                elif session_id is not None and self._session_row_match_enabled():
                    # The original-text pass below matches this session completely,
                    # so the truncated legacy scan would only add a second, weaker
                    # read of the same rows. Leave the result empty here and let
                    # that pass answer.
                    trimmed_results = _SearchSessionHistoryResults([], has_more=False)
                else:
                    search_surface = "legacy_chat_messages"
                    search_diagnostics["search_query_strategy"] = "legacy_combined"
                    search_results = await _run_search_query(
                        overfetch_limit,
                        include_fuzzy_terms=True,
                        order_by=sort_by,
                    )
                    has_more = len(search_results) > limit
                    trimmed_results = _SearchSessionHistoryResults(search_results[:limit], has_more=has_more)

            # Session-scope vector recall, additive only.
            #
            # PostgreSQL FTS/trigram matches surface tokens; a Korean question
            # that shares no token with a stored turn cannot reach it. The vector
            # layer exists to fill exactly that gap, so it runs only when the
            # lexical surface underfills the requested page, and it can only
            # APPEND rows the lexical pass did not return. Existing rows keep
            # their order and score, which is why this cannot regress a lexical
            # hit — it can only add recall.
            #
            # It is skipped entirely when the page is already full, so the common
            # case pays nothing and no chroma collection is opened.
            if (
                session_id is None
                and len(trimmed_results) < limit
                and self._session_vector_recall_enabled()
            ):
                try:
                    from kait_os_main.core.common.session_turn_search_embedding import (
                        search_session_turn_embeddings,
                    )

                    vector_started_at = time.perf_counter()
                    vector_docs = await search_session_turn_embeddings(
                        query,
                        user_id=user_id,
                        ai_instance_id=ai_instance_id,
                        session_id=None,
                        top_k=limit,
                    )
                    search_diagnostics["search_turn_vector_recall_count"] = len(vector_docs)
                    search_diagnostics["search_turn_vector_recall_ms"] = round(
                        (time.perf_counter() - vector_started_at) * 1000.0, 3
                    )
                    if vector_docs:
                        seen_message_ids = {
                            str(item.get("message_id"))
                            for item in trimmed_results
                            if item.get("message_id") not in (None, "")
                        }
                        appended = 0
                        merged_results = list(trimmed_results)
                        for candidate in vector_docs:
                            message_id = str(candidate.get("message_id") or "")
                            if message_id and message_id in seen_message_ids:
                                continue
                            if message_id:
                                seen_message_ids.add(message_id)
                            merged_results.append(candidate)
                            appended += 1
                        if appended:
                            search_diagnostics["search_turn_vector_recall_appended"] = appended
                            trimmed_results = _SearchSessionHistoryResults(
                                merged_results[:limit],
                                has_more=bool(getattr(trimmed_results, "has_more", False)),
                            )
                except Exception as vector_exc:  # noqa: BLE001 - lexical result stands
                    logger.warning("[PostgresFTS] session vector recall skipped: %s", vector_exc)

            # Session-scope original-text match, additive only.
            #
            # The turn-document read model stores a bounded copy of a turn, so a
            # term in the omitted middle of a long turn is invisible to it. One
            # session's rows are small enough to match completely, so a
            # session-scoped search matches chat_messages directly and appends
            # only the messages the document surface did not already cover.
            # Existing rows keep their order and score.
            row_match_ran = False
            if session_id is not None and self._session_row_match_enabled():
                try:
                    row_match_docs = await self._search_session_rows(
                        query=query,
                        user_id=user_id,
                        session_id=session_id,
                        ai_instance_id=ai_instance_id,
                        sender_type=normalized_sender_type,
                        scope=normalized_scope,
                        start_date=start_date,
                        end_date=end_date,
                        sort_by=sort_by,
                        limit=limit,
                        lang_expr=lang_expr,
                        use_bound_language=use_bound_language,
                        normalized_lang=normalized_lang,
                        diagnostics=search_diagnostics,
                    )
                    row_match_ran = True
                    if row_match_docs:
                        covered_ids: set[str] = set()
                        for item in trimmed_results:
                            item_metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
                            source_ids = item_metadata.get("source_message_ids")
                            if isinstance(source_ids, list):
                                covered_ids.update(str(value) for value in source_ids if value not in (None, ""))
                            item_message_id = item.get("message_id")
                            if item_message_id not in (None, ""):
                                covered_ids.add(str(item_message_id))
                        appended_rows = 0
                        merged_rows = list(trimmed_results)
                        for candidate in row_match_docs:
                            candidate_id = str(candidate.get("message_id") or "")
                            if candidate_id and candidate_id in covered_ids:
                                continue
                            if candidate_id:
                                covered_ids.add(candidate_id)
                            merged_rows.append(candidate)
                            appended_rows += 1
                        if appended_rows:
                            search_diagnostics["search_row_match_appended"] = appended_rows
                            if sort_by == "newest":
                                merged_rows.sort(
                                    key=lambda item: self._parse_search_timestamp(item.get("timestamp")),
                                    reverse=True,
                                )
                            elif sort_by == "oldest":
                                merged_rows.sort(
                                    key=lambda item: self._parse_search_timestamp(item.get("timestamp")),
                                )
                            trimmed_results = _SearchSessionHistoryResults(
                                merged_rows[:limit],
                                has_more=bool(getattr(trimmed_results, "has_more", False) or len(merged_rows) > limit),
                            )
                except Exception as row_exc:  # noqa: BLE001 - document result stands
                    logger.warning("[PostgresFTS] session original-text match skipped: %s", row_exc)

            # Preserve which query surface actually answered the request.  The
            # handler uses this to disclose bounded read-model recall without
            # guessing from result rows (including the broad no-hit case).
            trimmed_results.search_surface = search_surface
            trimmed_results.projection_bounded = search_surface == "turn_documents"
            if row_match_ran:
                # The original-text pass matches the whole session, so the union
                # of it with any lexical surface is complete for this session —
                # whichever surface happened to answer first.
                trimmed_results.search_completeness = {
                    "status": "bounded_projection_with_original_text",
                    "exhaustive": True,
                    "char_limits": dict(SESSION_TURN_SEARCH_PROJECTION_CHAR_LIMITS),
                    "match_surface": "original_text",
                    "durable_authority": "canonical_turn_transcript/chat_messages",
                }
            elif search_surface == "turn_documents":
                trimmed_results.search_completeness = {
                    "status": "bounded_projection",
                    "exhaustive": False,
                    "char_limits": dict(SESSION_TURN_SEARCH_PROJECTION_CHAR_LIMITS),
                    "durable_authority": "canonical_turn_transcript/chat_messages",
                }
            else:
                trimmed_results.search_completeness = {
                    "status": "bounded_legacy_rows",
                    "exhaustive": False,
                    "char_limits": {"per_message_search_text": self._FTS_TEXT_MAX_CHARS},
                    "durable_authority": "canonical_turn_transcript/chat_messages",
                }

            search_result_count = len(trimmed_results)
            search_has_more = bool(getattr(trimmed_results, "has_more", False))
            logger.info(
                "[PostgresFTS] Found %d results (scope=%s, has_more=%s)",
                search_result_count,
                normalized_scope,
                search_has_more,
            )
            return trimmed_results
        except Exception as e:
            logger.error("[PostgresFTS] Search failed: exc_type=%s", type(e).__name__)
            raise
        finally:
            record_performance_budget_probe(
                logger,
                budget_name="session_search",
                duration_ms=(time.perf_counter() - search_started_at) * 1000,
                extra_fields={
                    "search_surface": search_surface,
                    "search_scope": normalized_scope,
                    "search_sort_by": sort_by,
                    "search_has_session_filter": bool(session_id),
                    "search_has_ai_filter": bool(ai_instance_id),
                    "search_has_date_filter": bool(start_date or end_date),
                    "search_result_count": search_result_count,
                    "search_has_more": search_has_more,
                    **search_diagnostics,
                },
            )

    @staticmethod
    def _session_vector_recall_enabled() -> bool:
        """Whether the session vector layer may supplement lexical recall.

        Separate from the indexing switch: a deployment can write vectors without
        reading them yet, and can read them without paying to write. Default on,
        because a recall layer nobody reads is dead weight, and the arm is
        additive so it cannot remove a lexical hit.
        """
        try:
            from kait_os_main.core.config import Config

            return bool(getattr(Config, "SESSION_TURN_SEARCH_EMBEDDING_SEARCH_ENABLED", True))
        except Exception:  # noqa: BLE001
            return True

    @staticmethod
    def _parse_search_timestamp(value: Any) -> Any:
        from datetime import UTC, datetime

        if isinstance(value, datetime):
            return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
        if isinstance(value, str):
            candidate = value.strip()
            if not candidate:
                return datetime.min.replace(tzinfo=UTC)
            if candidate.endswith("Z"):
                candidate = candidate[:-1] + "+00:00"
            try:
                parsed = datetime.fromisoformat(candidate)
                return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
            except ValueError:
                return datetime.min.replace(tzinfo=UTC)
        return datetime.min.replace(tzinfo=UTC)

    @classmethod
    def _merge_turn_and_legacy_results(
        cls,
        *,
        turn_results: _SearchSessionHistoryResults,
        legacy_results: _SearchSessionHistoryResults,
        sort_by: str,
        limit: int,
    ) -> _SearchSessionHistoryResults:
        covered_message_ids: set[str] = set()
        for result in turn_results:
            metadata = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
            source_ids = metadata.get("source_message_ids")
            if isinstance(source_ids, list):
                covered_message_ids.update(str(item) for item in source_ids if item not in (None, ""))
            message_id = result.get("message_id")
            if message_id not in (None, ""):
                covered_message_ids.add(str(message_id))

        merged: list[dict[str, Any]] = list(turn_results)
        for result in legacy_results:
            message_id = str(result.get("message_id") or "")
            if message_id and message_id in covered_message_ids:
                continue
            merged.append(result)

        if sort_by in {"newest", "oldest"}:
            reverse = sort_by == "newest"
            merged.sort(
                key=lambda item: cls._parse_search_timestamp(item.get("timestamp")),
                reverse=reverse,
            )

        has_more = bool(getattr(turn_results, "has_more", False) or getattr(legacy_results, "has_more", False) or len(merged) > limit)
        return _SearchSessionHistoryResults(merged[:limit], has_more=has_more)

    @classmethod
    def _merge_split_turn_pages(
        cls,
        *,
        fts_docs: list[dict[str, Any]],
        fuzzy_docs: list[dict[str, Any]],
        sort_by: str,
    ) -> list[dict[str, Any]]:
        """Merge the FTS and fuzzy-only passes back into one ordered page.

        The two passes are disjoint by construction, so this only has to restore
        the requested order across them. Relevance order needs no explicit sort:
        each pass already arrives ordered by `(rank DESC, timestamp DESC)` and
        every FTS row outranks every fuzzy-only row.

        Deduplication is applied to the fuzzy page only. Distinct projection
        documents can share an `anchor_message_id`, so filtering the FTS page
        against itself would silently drop rows the single-statement form
        returned.
        """

        seen_message_ids = {
            str(item.get("message_id")) for item in fts_docs if item.get("message_id") not in (None, "")
        }
        merged: list[dict[str, Any]] = list(fts_docs)
        for item in fuzzy_docs:
            message_id = str(item.get("message_id") or "")
            if message_id and message_id in seen_message_ids:
                continue
            if message_id:
                seen_message_ids.add(message_id)
            merged.append(item)

        if sort_by in {"newest", "oldest"}:
            merged.sort(
                key=lambda item: cls._parse_search_timestamp(item.get("timestamp")),
                reverse=sort_by == "newest",
            )
        return merged

    @staticmethod
    def _is_missing_turn_documents_error(exc: Exception) -> bool:
        for candidate in (exc, getattr(exc, "orig", None), getattr(exc, "__cause__", None)):
            if candidate is None:
                continue
            sqlstate = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
            if sqlstate == "42P01":
                return True
        message = str(exc).lower()
        return "session_turn_search_documents" in message and (
            "does not exist" in message or "undefinedtable" in message or "undefined table" in message
        )

    @staticmethod
    def _is_missing_turn_vector_error(exc: Exception) -> bool:
        for candidate in (exc, getattr(exc, "orig", None), getattr(exc, "__cause__", None)):
            if candidate is None:
                continue
            sqlstate = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
            if sqlstate == "42703":
                message = str(candidate).lower()
                return "search_tsvector" in message or "body_tsvector" in message
        message = str(exc).lower()
        return "undefinedcolumn" in message and ("search_tsvector" in message or "body_tsvector" in message)

    async def _turn_documents_projection_has_rows(
        self,
        *,
        user_id: str | UUID,
        ai_instance_id: str | UUID | None,
        session_id: str | UUID | None,
        sender_type: str | None,
        scope: str,
        start_date: str | None,
        end_date: str | None,
    ) -> bool:
        """Return whether the turn-search projection has rows for a scope.

        This is a bounded indexed existence probe used only to decide whether a
        broad no-hit read-model search may fall back to legacy chat_messages.
        It does not make the projection a history authority; it only prevents
        populated broad read-model searches from reintroducing legacy full-table
        scans when the query has no indexed match.
        """

        turn_timestamp_sql = "COALESCE(anchor_message_timestamp, last_message_timestamp, updated_at)"
        sql = "SELECT 1 FROM session_turn_search_documents WHERE user_id = :user_id"
        params: dict[str, Any] = {"user_id": str(user_id)}

        if ai_instance_id:
            sql += " AND ai_instance_id = :ai_instance_id"
            params["ai_instance_id"] = str(ai_instance_id)
        if session_id:
            sql += " AND session_id = :session_id"
            params["session_id"] = str(session_id)
        if scope == self.HISTORY_SCOPE_TOOLS_ONLY:
            sql += " AND has_tool_activity = true"
        elif scope == self.HISTORY_SCOPE_BODY_ONLY:
            sql += " AND COALESCE(body_text, '') <> ''"

        sender_values = self.build_sender_type_filter(sender_type)
        if sender_values:
            sender_clauses: list[str] = []
            sender_doc_values: list[str] = []
            for value in sender_values:
                doc_value = "assistant" if value == "ai" else value
                if doc_value not in sender_doc_values:
                    sender_doc_values.append(doc_value)
            for idx, value in enumerate(sender_doc_values):
                key = f"projection_sender_type_{idx}"
                sender_clauses.append(f"sender_types ? :{key}")
                params[key] = value
            sql += " AND (" + " OR ".join(sender_clauses) + ")"

        if start_date:
            sql += f" AND {turn_timestamp_sql} >= CAST(:start_date AS timestamptz)"
            params["start_date"] = self._coerce_timestamptz_bound(start_date)
        if end_date:
            sql += f" AND {turn_timestamp_sql} < CAST(:end_date AS timestamptz) + interval '1 day'"
            params["end_date"] = self._coerce_timestamptz_bound(end_date)

        sql += " LIMIT 1"
        try:
            result = await self.db.execute(text(sql), params)
            return bool(result.fetchall())
        except Exception as exc:
            if self._is_missing_turn_documents_error(exc):
                return False
            raise

    async def _search_turn_documents(
        self,
        *,
        query: str,
        user_id: str | UUID,
        ai_instance_id: str | UUID | None,
        session_id: str | UUID | None,
        sender_type: str | None,
        scope: str,
        start_date: str | None,
        end_date: str | None,
        sort_by: str,
        limit: int,
        overfetch_limit: int,
        offset: int,
        lang_expr: str,
        use_bound_language: bool,
        normalized_lang: str,
        query_terms: list[str],
        use_stored_vectors: bool = True,
        diagnostics: dict[str, Any] | None = None,
    ) -> _SearchSessionHistoryResults | None:
        diagnostics = diagnostics if isinstance(diagnostics, dict) else {}
        fts_text_sql = "body_text" if scope == self.HISTORY_SCOPE_BODY_ONLY else "search_text"
        stored_vector_sql = "body_tsvector" if scope == self.HISTORY_SCOPE_BODY_ONLY else "search_tsvector"
        # Stored/generated vectors are English-regconfig projections. Preserve
        # legacy runtime language semantics by falling back to request-time
        # to_tsvector whenever the caller selects a non-English regconfig.
        use_vector_sql = bool(use_stored_vectors and not use_bound_language)
        fts_vector_sql = stored_vector_sql if use_vector_sql else f"to_tsvector({lang_expr}, COALESCE({fts_text_sql}, ''))"
        fts_query_sql = f"plainto_tsquery({lang_expr}, :query)"
        fts_match_sql = f"{fts_vector_sql} @@ {fts_query_sql}"
        fts_rank_sql = f"ts_rank({fts_vector_sql}, {fts_query_sql})"
        # Folding is pure overhead when the query carries no ASCII letters; see
        # _query_needs_case_folding for the measured equivalence. ILIKE stays in
        # force whenever an ASCII letter is present, where case genuinely changes
        # which rows match.
        like_operator = "ILIKE" if _query_needs_case_folding(query) else "LIKE"
        raw_like_sql = f"{fts_text_sql} {like_operator} :query_like ESCAPE '{self._LIKE_ESCAPE_CHAR}'"
        token_like_sql: str | None = None
        if len(query_terms) >= 2:
            token_clauses = []
            for idx, _term in enumerate(query_terms):
                token_key = f"query_like_term_{idx}"
                token_clauses.append(f"{fts_text_sql} {like_operator} :{token_key} ESCAPE '{self._LIKE_ESCAPE_CHAR}'")
            token_like_sql = "(" + " AND ".join(token_clauses) + ")"

        # For multi-term queries, a contiguous full-query substring necessarily
        # satisfies every per-term substring predicate. Keeping
        # ``raw_like OR token_like`` is therefore redundant, and the OR can prevent
        # PostgreSQL from using the trigram GIN index for the token conjunction,
        # forcing wide detoast scans. Use the logically
        # equivalent conjunction alone; single-term queries retain the raw pattern.
        fuzzy_match_sql = token_like_sql or raw_like_sql

        base_params: dict[str, Any] = {
            "query": query,
            "user_id": str(user_id),
        }
        if use_bound_language:
            base_params["language"] = normalized_lang
        if token_like_sql:
            for idx, term in enumerate(query_terms):
                base_params[f"query_like_term_{idx}"] = f"%{self.escape_like_pattern(term)}%"
        else:
            base_params["query_like"] = f"%{self.escape_like_pattern(query.strip())}%"

        def _apply_common_filters(sql: str, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
            if ai_instance_id:
                sql += " AND ai_instance_id = :ai_instance_id"
                params["ai_instance_id"] = str(ai_instance_id)
            if session_id:
                sql += " AND session_id = :session_id"
                params["session_id"] = str(session_id)
            if scope == self.HISTORY_SCOPE_TOOLS_ONLY:
                sql += " AND has_tool_activity = true"
            elif scope == self.HISTORY_SCOPE_BODY_ONLY:
                sql += " AND COALESCE(body_text, '') <> ''"

            sender_values = self.build_sender_type_filter(sender_type)
            if sender_values:
                sender_clauses = []
                sender_doc_values: list[str] = []
                for value in sender_values:
                    doc_value = "assistant" if value == "ai" else value
                    if doc_value not in sender_doc_values:
                        sender_doc_values.append(doc_value)
                for idx, value in enumerate(sender_doc_values):
                    key = f"turn_sender_type_{idx}"
                    sender_clauses.append(f"sender_types ? :{key}")
                    params[key] = value
                sql += " AND (" + " OR ".join(sender_clauses) + ")"

            turn_timestamp_sql = "COALESCE(anchor_message_timestamp, last_message_timestamp, updated_at)"
            if start_date:
                sql += f" AND {turn_timestamp_sql} >= CAST(:start_date AS timestamptz)"
                params["start_date"] = self._coerce_timestamptz_bound(start_date)
            if end_date:
                sql += f" AND {turn_timestamp_sql} < CAST(:end_date AS timestamptz) + interval '1 day'"
                params["end_date"] = self._coerce_timestamptz_bound(end_date)
            return sql, params

        def _build_sql(
            *,
            match_mode: str,
            effective_limit: int,
            effective_offset: int,
            chronological_bound: Any | None = None,
        ) -> tuple[str, dict[str, Any]]:
            if match_mode == "fts":
                match_where_sql = fts_match_sql
            elif match_mode == "fuzzy_only":
                match_where_sql = f"({fuzzy_match_sql} AND NOT ({fts_match_sql}))"
            elif match_mode == "combined":
                match_where_sql = f"({fts_match_sql} OR {fuzzy_match_sql})"
            else:
                raise ValueError(f"Unsupported turn-search match mode: {match_mode}")

            params = dict(base_params)
            chronological_candidates_sql = ""
            chronological_candidates_join = ""
            if match_mode == "fuzzy_only" and chronological_bound is not None:
                comparison = ">=" if sort_by == "newest" else "<="
                chronological_candidates_sql = f"""
            WITH chronological_candidates AS MATERIALIZED (
                SELECT document_id
                FROM session_turn_search_documents
                WHERE user_id = :user_id
                  AND anchor_message_timestamp {comparison} :chronological_bound
                UNION ALL
                SELECT document_id
                FROM session_turn_search_documents
                WHERE user_id = :user_id
                  AND anchor_message_timestamp IS NULL
                  AND COALESCE(last_message_timestamp, updated_at) {comparison} :chronological_bound
            )
                """
                chronological_candidates_join = " JOIN chronological_candidates USING (document_id)"
                params["chronological_bound"] = chronological_bound

            sql = f"""
            {chronological_candidates_sql}
            SELECT
                document_id,
                session_id,
                ai_instance_id,
                anchor_message_id,
                first_message_order,
                search_text,
                body_text,
                tool_text,
                COALESCE(anchor_message_timestamp, last_message_timestamp, updated_at) AS result_timestamp,
                updated_at,
                search_metadata,
                source_message_ids,
                sender_types,
                has_tool_activity,
                {fts_rank_sql} AS rank
            FROM session_turn_search_documents{chronological_candidates_join}
            WHERE user_id = :user_id
              AND {match_where_sql}
        """
            sql, params = _apply_common_filters(sql, params)
            if sort_by == "newest":
                sql += " ORDER BY result_timestamp DESC"
            elif sort_by == "oldest":
                sql += " ORDER BY result_timestamp ASC"
            elif match_mode == "fuzzy_only":
                # fuzzy_only rows satisfy `NOT (search_tsvector @@ query)`, so
                # ts_rank is mathematically 0 for every candidate. Ordering by
                # `rank DESC, result_timestamp DESC` therefore degenerates to
                # `result_timestamp DESC`, but it forces the planner to sort the
                # whole matched set. Dropping the constant key lets
                # idx_session_turn_search_user_result_ts walk backwards and stop
                # at LIMIT (measured 1,217.841ms -> 6.886ms, identical top-10).
                sql += " ORDER BY result_timestamp DESC"
            else:
                sql += " ORDER BY rank DESC, result_timestamp DESC"
            sql += " LIMIT :limit OFFSET :offset"
            params["limit"] = effective_limit
            params["offset"] = effective_offset
            return sql, params

        def _materialize_rows(rows: list[Any]) -> list[dict[str, Any]]:
            docs: list[dict[str, Any]] = []
            for row in rows:
                metadata = row.search_metadata or {}
                if not isinstance(metadata, dict):
                    metadata = {}
                metadata = {
                    **metadata,
                    "search_projection": "session_turn_search_documents",
                    "source_message_ids": row.source_message_ids or [],
                    "sender_types": row.sender_types or [],
                    "has_tool_activity": bool(row.has_tool_activity),
                }
                if scope == self.HISTORY_SCOPE_BODY_ONLY:
                    display_text = row.body_text or row.search_text or ""
                elif scope == self.HISTORY_SCOPE_TOOLS_ONLY:
                    display_text = row.tool_text or row.search_text or ""
                else:
                    display_text = row.search_text or row.body_text or row.tool_text or ""
                docs.append(
                    {
                        "message_id": str(row.anchor_message_id or row.document_id),
                        "session_id": str(row.session_id),
                        "ai_instance_id": str(row.ai_instance_id) if row.ai_instance_id else None,
                        "sender_type": "turn",
                        "message_order": int(row.first_message_order) if row.first_message_order is not None else None,
                        "content": [{"type": "text", "text": display_text}],
                        "timestamp": row.result_timestamp.isoformat() if row.result_timestamp else None,
                        "metadata": metadata,
                        "is_tool_related": bool(row.has_tool_activity),
                        "score": float(row.rank),
                    }
                )
            return docs

        async def _execute_sql(sql: str, params: dict[str, Any]) -> list[dict[str, Any]] | None:
            used_savepoint = False
            try:
                begin_nested = getattr(self.db, "begin_nested", None)
                if callable(begin_nested):
                    used_savepoint = True
                    async with begin_nested():
                        result = await self.db.execute(text(sql), params)
                        rows = result.fetchall()
                else:
                    result = await self.db.execute(text(sql), params)
                    rows = result.fetchall()
            except Exception as exc:
                if self._is_missing_turn_documents_error(exc):
                    logger.info("[PostgresFTS] turn search documents table unavailable; falling back to chat_messages")
                    if not used_savepoint:
                        rollback = getattr(self.db, "rollback", None)
                        if callable(rollback):
                            await rollback()
                    return None
                if use_stored_vectors and self._is_missing_turn_vector_error(exc):
                    logger.info("[PostgresFTS] turn search tsvector columns unavailable; using expression FTS path")
                    if not used_savepoint:
                        rollback = getattr(self.db, "rollback", None)
                        if callable(rollback):
                            await rollback()
                    raise
                raise
            return _materialize_rows(rows)

        async def _run_query(
            match_mode: str,
            *,
            effective_limit: int,
            effective_offset: int,
            chronological_bound: Any | None = None,
        ) -> list[dict[str, Any]] | None:
            sql, params = _build_sql(
                match_mode=match_mode,
                effective_limit=effective_limit,
                effective_offset=effective_offset,
                chronological_bound=chronological_bound,
            )
            query_started_at = time.perf_counter()
            try:
                return await _execute_sql(sql, params)
            finally:
                query_duration_ms = (time.perf_counter() - query_started_at) * 1000
                timing_field = {
                    "fts": "search_turn_fts_ms",
                    "fuzzy_only": "search_turn_fuzzy_ms",
                    "combined": "search_turn_combined_ms",
                }[match_mode]
                count_field = {
                    "fts": "search_turn_fts_query_count",
                    "fuzzy_only": "search_turn_fuzzy_query_count",
                    "combined": "search_turn_combined_query_count",
                }[match_mode]
                diagnostics["search_db_query_count"] = int(diagnostics.get("search_db_query_count", 0)) + 1
                diagnostics["search_turn_query_count"] = int(diagnostics.get("search_turn_query_count", 0)) + 1
                diagnostics[count_field] = int(diagnostics.get(count_field, 0)) + 1
                diagnostics[timing_field] = round(float(diagnostics.get(timing_field, 0.0)) + query_duration_ms, 3)

        try:
            # A single `(FTS OR ILIKE)` statement always plans as a sequential
            # scan: PostgreSQL will not BitmapOr the tsvector-GIN branch with the
            # trigram-GIN branch, so every projection row gets detoasted for the
            # ILIKE recheck. Issuing each match mode as its own statement lets the
            # fuzzy branch reach the trigram index instead.
            #
            # Splitting preserves the exact result set and order because
            # `fuzzy_only` is defined as `(ILIKE AND NOT FTS)`: the two passes
            # partition the same match set, so the global top-N under any single
            # order key is contained in the union of each pass's own top-N.
            #
            # The split only pays off while the fuzzy branch is indexable. Below
            # the pg_trgm trigram floor both branches scan sequentially, so two
            # statements do strictly more I/O than one. Those requests keep the
            # existing single-statement shape.
            #
            # Measured in buffers touched per request (cache-state independent;
            # wall clock on this data set is not, because the projection's TOAST
            # plus indexes are far larger than shared_buffers):
            #   3+ char terms   114.7k -> 8.9k / 114.3k -> 5.3k / 104.6k -> 98.1k
            #   2 char terms    108.9k -> 133.5k  (regression -> stays combined)
            diagnostics["search_turn_vector_mode"] = "stored" if use_stored_vectors else "expression"
            relevance_order = sort_by == "relevance"
            page_end = offset + limit
            fetch_limit = page_end + 1
            relevance_first_page = relevance_order and offset == 0
            trigram_usable = len(query.strip()) >= self._TRIGRAM_MIN_PATTERN_CHARS

            if not relevance_first_page and not trigram_usable:
                diagnostics["search_query_strategy"] = "turn_chronological_combined"
                combined_docs = await _run_query(
                    "combined", effective_limit=fetch_limit, effective_offset=offset
                )
                if combined_docs is None:
                    return None
                return _SearchSessionHistoryResults(
                    combined_docs[:limit], has_more=len(combined_docs) > limit
                )

            diagnostics["search_query_strategy"] = (
                "turn_relevance_split" if relevance_order else "turn_chronological_split"
            )

            fts_docs = await _run_query("fts", effective_limit=fetch_limit, effective_offset=0)
            if fts_docs is None:
                return None
            if relevance_first_page and len(fts_docs) >= fetch_limit:
                # All FTS matches rank above every fuzzy-only match (rank 0), so a
                # full first page of FTS rows already answers the request and the
                # fuzzy pass can be skipped entirely.
                return _SearchSessionHistoryResults(fts_docs[:limit], has_more=True)

            # Under relevance order the fuzzy rows can only ever occupy the tail of
            # the page, so only the shortfall has to be fetched. Chronological order
            # interleaves both passes, but when the FTS pass fills the requested
            # prefix, fuzzy-only rows outside the last fetched FTS timestamp cannot
            # enter that prefix. Bound only that fuzzy pass; equality is retained so
            # timestamp ties are never dropped. If FTS underfills, no bound is used
            # and fuzzy expansion remains exhaustive within the read-model limits.
            fuzzy_limit = max(fetch_limit - len(fts_docs), 1) if relevance_order else fetch_limit
            chronological_bound = None
            if not relevance_order and len(fts_docs) >= fetch_limit:
                chronological_bound = self._parse_search_timestamp(fts_docs[-1].get("timestamp"))
            fuzzy_docs = await _run_query(
                "fuzzy_only",
                effective_limit=fuzzy_limit,
                effective_offset=0,
                chronological_bound=chronological_bound,
            )
            if fuzzy_docs is None:
                return None

            merged = self._merge_split_turn_pages(
                fts_docs=fts_docs,
                fuzzy_docs=fuzzy_docs,
                sort_by=sort_by,
            )
            return _SearchSessionHistoryResults(
                merged[offset:page_end],
                has_more=len(merged) > page_end,
            )
        except Exception as exc:
            if use_stored_vectors and self._is_missing_turn_vector_error(exc):
                diagnostics["search_turn_expression_retry_count"] = int(
                    diagnostics.get("search_turn_expression_retry_count", 0)
                ) + 1
                return await self._search_turn_documents(
                    query=query,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    session_id=session_id,
                    sender_type=sender_type,
                    scope=scope,
                    start_date=start_date,
                    end_date=end_date,
                    sort_by=sort_by,
                    limit=limit,
                    overfetch_limit=overfetch_limit,
                    offset=offset,
                    lang_expr=lang_expr,
                    use_bound_language=use_bound_language,
                    normalized_lang=normalized_lang,
                    query_terms=query_terms,
                    use_stored_vectors=False,
                    diagnostics=diagnostics,
                )
            raise

    @staticmethod
    def _session_row_match_enabled() -> bool:
        """Whether one session may be matched against its complete original text."""

        try:
            from kait_os_main.core.config import Config

            return bool(getattr(Config, "SESSION_TURN_SEARCH_ROW_MATCH_ENABLED", True))
        except Exception:  # noqa: BLE001
            return True

    async def _search_session_rows(
        self,
        *,
        query: str,
        user_id: str | UUID,
        session_id: str | UUID,
        ai_instance_id: str | UUID | None,
        sender_type: str | None,
        scope: str,
        start_date: str | None,
        end_date: str | None,
        sort_by: str,
        limit: int,
        lang_expr: str,
        use_bound_language: bool,
        normalized_lang: str,
        diagnostics: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Match the complete original text of one session's messages.

        The turn-document read model keeps a bounded copy of each turn (body
        24k / search 36k chars), so a term in the omitted middle of a long turn
        is invisible to it: asked for `7초짜리` in one session the document
        surface returned 3 rows while the original text held 12. One session's
        rows are small enough to match completely with a single indexed session
        scan, so this pass reads chat_messages directly and is complete for that
        session.

        It is additive: callers merge these rows only where the document surface
        did not already cover the message, so it can add recall and cannot
        remove or reorder a document hit.
        """

        diagnostics = diagnostics if isinstance(diagnostics, dict) else {}
        text_sql = "extract_text_from_ucf(content)"
        fts_vector_sql = f"to_tsvector({lang_expr}, {text_sql})"
        fts_query_sql = f"plainto_tsquery({lang_expr}, :query)"
        like_operator = "ILIKE" if _query_needs_case_folding(query) else "LIKE"
        match_sql = (
            f"({fts_vector_sql} @@ {fts_query_sql} OR {text_sql} {like_operator} :query_like "
            f"ESCAPE '{self._LIKE_ESCAPE_CHAR}')"
        )

        params: dict[str, Any] = {
            "query": query,
            "user_id": str(user_id),
            "session_id": str(session_id),
            "query_like": f"%{self.escape_like_pattern(query.strip())}%",
        }
        if use_bound_language:
            params["language"] = normalized_lang

        sql = f"""
            SELECT
                message_id,
                session_id,
                ai_instance_id,
                sender_type,
                message_order,
                content,
                timestamp,
                message_metadata,
                ts_rank({fts_vector_sql}, {fts_query_sql}) AS rank
            FROM chat_messages
            WHERE user_id = :user_id
              AND session_id = :session_id
              AND {match_sql}
        """

        if ai_instance_id:
            sql += " AND ai_instance_id = :ai_instance_id"
            params["ai_instance_id"] = str(ai_instance_id)
        if scope == self.HISTORY_SCOPE_TOOLS_ONLY:
            sql += f" AND ({self._TOOL_RELATED_PREDICATE_SQL})"
        elif scope == self.HISTORY_SCOPE_BODY_ONLY:
            sql += (
                " AND NOT ("
                "LOWER(COALESCE(sender_type, '')) = 'tool' "
                f"OR LOWER(COALESCE(sender_type, '')) LIKE 'tool:%' ESCAPE '{self._LIKE_ESCAPE_CHAR}' "
                "OR LOWER(COALESCE(sender_type, '')) = 'function' "
                f"OR LOWER(COALESCE(sender_type, '')) LIKE 'function:%' ESCAPE '{self._LIKE_ESCAPE_CHAR}'"
                ")"
            )

        sql, params = self.apply_sender_type_filter_sql(
            sql=sql,
            params=params,
            sender_type=self.normalize_sender_type(sender_type),
        )

        if start_date:
            sql += " AND timestamp >= CAST(:start_date AS timestamptz)"
            params["start_date"] = self._coerce_timestamptz_bound(start_date)
        if end_date:
            sql += " AND timestamp < CAST(:end_date AS timestamptz) + interval '1 day'"
            params["end_date"] = self._coerce_timestamptz_bound(end_date)

        if sort_by == "newest":
            sql += " ORDER BY timestamp DESC"
        elif sort_by == "oldest":
            sql += " ORDER BY timestamp ASC"
        else:
            sql += " ORDER BY rank DESC, timestamp DESC"
        sql += " LIMIT :limit"
        params["limit"] = max(int(limit), 1)

        query_started_at = time.perf_counter()
        try:
            result = await self.db.execute(text(sql), params)
            rows = result.fetchall()
        finally:
            query_duration_ms = (time.perf_counter() - query_started_at) * 1000
            diagnostics["search_db_query_count"] = int(diagnostics.get("search_db_query_count", 0)) + 1
            diagnostics["search_row_match_query_count"] = int(diagnostics.get("search_row_match_query_count", 0)) + 1
            diagnostics["search_row_match_ms"] = round(
                float(diagnostics.get("search_row_match_ms", 0.0)) + query_duration_ms, 3
            )

        docs: list[dict[str, Any]] = []
        for row in rows:
            metadata = row.message_metadata or {}
            if not isinstance(metadata, dict):
                metadata = {}
            metadata = {
                **metadata,
                "search_projection": "chat_messages_original_text",
                "match_surface": "original_text",
            }
            docs.append(
                {
                    "message_id": str(row.message_id),
                    "session_id": str(row.session_id),
                    "ai_instance_id": str(row.ai_instance_id) if row.ai_instance_id else None,
                    "sender_type": row.sender_type,
                    "message_order": int(row.message_order) if row.message_order is not None else None,
                    "content": row.content,
                    "timestamp": row.timestamp.isoformat() if row.timestamp else None,
                    "metadata": metadata,
                    "is_tool_related": False,
                    "score": float(row.rank),
                }
            )
        return docs

    async def search(
        self, store_ids: str | list[str], query: str, top_k: int = 5, metadata_filter: str | None = None, **kwargs
    ) -> RAGResult:
        """
        BaseRAGProvider 인터페이스 구현.

        Note: PostgresFTS는 store 개념 대신 user_id 기반으로 동작합니다.
        store_ids는 user_id로 해석됩니다.
        """
        user_id = store_ids if isinstance(store_ids, str) else store_ids[0]
        ai_instance_id = kwargs.get("ai_instance_id")
        session_id = kwargs.get("session_id")

        results = await self.search_session_history(
            query=query,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            session_id=session_id,
            top_k=top_k,
        )

        # RAGChunk 형태로 변환
        chunks = []
        for result in results:
            content = result["content"]
            content_text = self._content_to_text(content)

            chunks.append(
                RAGChunk(
                    content=content_text,
                    score=result["score"],
                    document_id=result["message_id"],
                    filename=f"session_{result['session_id'][:8]}",
                    metadata={
                        "sender_type": result["sender_type"],
                        "timestamp": result["timestamp"],
                        "ai_instance_id": result["ai_instance_id"],
                        "session_id": result["session_id"],
                    },
                )
            )

        return RAGResult(
            mode=RAGMode.MANUAL,
            query=query,
            chunks=chunks,
        )

    # BaseRAGProvider 추상 메서드 구현 (FTS에서는 미사용)

    async def create_store(self, name: str, metadata: dict[str, Any] | None = None, **kwargs) -> RAGStore:
        """FTS는 별도 store를 생성하지 않음 (chat_messages 테이블 사용)"""
        raise NotImplementedError("PostgresFTS uses existing chat_messages table. No store creation needed.")

    async def get_store(self, store_id: str) -> RAGStore | None:
        """FTS는 store 개념을 사용하지 않음"""
        return None

    async def list_stores(self) -> list[RAGStore]:
        """FTS는 store 개념을 사용하지 않음"""
        return []

    async def delete_store(self, store_id: str, force: bool = False) -> bool:
        """FTS는 store 개념을 사용하지 않음"""
        return False

    async def upload_document(
        self,
        store_id: str,
        content: str | bytes,
        filename: str,
        content_type: str = "text/plain",
        metadata: dict[str, Any] | None = None,
        chunking_config: ChunkingConfig | None = None,
    ) -> RAGDocument:
        """FTS는 chat_messages를 직접 검색하므로 별도 업로드 불필요"""
        raise NotImplementedError("PostgresFTS searches chat_messages directly. No document upload needed.")

    async def list_documents(self, store_id: str) -> list[RAGDocument]:
        """FTS는 store/document 개념을 사용하지 않음"""
        return []

    async def delete_document(self, store_id: str, document_id: str) -> bool:
        """FTS는 store/document 개념을 사용하지 않음"""
        return False
