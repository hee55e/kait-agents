from __future__ import annotations

import logging
import re
from difflib import SequenceMatcher
from typing import Any
from uuid import UUID

from kait_os_main.core.common.corpus_search_projection import (
    CORPUS_SEARCH_PROJECTION_CHAR_LIMITS,
)
from kait_os_main.core.corpus.asset_contract import project_asset_contract
from kait_os_main.core.corpus.context_projection import (
    coerce_projection_scope,
    context_projection_matches_scope,
    normalize_context_projection,
)

from .constants import KIND_TO_IMPRINT_TYPE, VALID_KINDS

logger = logging.getLogger(__name__)


class CorpusManagerSearchMixin:
    """Read-only corpus search action for the unified corpus tool.

    The durable truth stays in NeuralImprint/CorpusEdge. Semantic/vector search is
    treated as an optional projection source and never as corpus authority.
    """

    _SEARCH_MODES = {"auto", "lexical", "semantic", "hybrid"}
    _PROJECTION_SCOPES = {"all", "content", "index", "none", "visible", "hidden"}

    # Fusion policy for semantic/hybrid mode.
    #
    # Measured 2026-12-07 on 28 Korean corpus queries through the real tool path
    # (.kait-runtime/bench_fusion_formulas.py -- identical candidate set per query,
    # only the formula varied):
    #
    #   lexical*0.65 + semantic*0.35 + 0.05   10/28   (previous)
    #   max(lexical, semantic)                18/28
    #   semantic + lexical*0.25               18/28   (chosen)
    #   semantic only                         18/28
    #   reciprocal rank fusion k=60           19/28
    #
    # The previous formula REPLACED the semantic magnitude instead of fusing it: a
    # dense rank-1 note at semantic=0.5494 carrying lexical=0.2714 became 0.4187 and
    # fell below an untouched note at semantic=0.5231/lexical=0.0. Across the set it
    # pushed 200 candidate pairs below their own semantic score (worst -0.2939), so
    # "semantic" mode was not semantic and hybrid inherited the same inversion.
    #
    # Semantic is the base signal; lexical may only promote. That keeps the hybrid
    # intent (keyword hits help) without letting keyword presence demote a better
    # vector match. RRF measured +1 query over this and is the next step if rank
    # fusion is wanted, but it discards the magnitude this payload exposes as `score`.
    _LEXICAL_PROMOTION_WEIGHT = 0.25

    async def _search(self, args: dict[str, Any], db, user_id: UUID, processor) -> dict[str, Any]:
        args = self._normalize_options_aliases(dict(args or {}), "corpus_search")
        search_options = args.get("search") if isinstance(args.get("search"), dict) else {}

        query = self._normalize_optional_string(self._search_option(args, search_options, "query"))
        if not query:
            return await self._list_for_empty_search(
                args=args,
                search_options=search_options,
                db=db,
                user_id=user_id,
                processor=processor,
            )

        raw_mode = self._normalize_optional_string(self._search_option(args, search_options, "mode")) or "hybrid"
        mode = raw_mode.lower().replace("-", "_")
        if mode not in self._SEARCH_MODES:
            return self._error(
                "mode는 auto/lexical/semantic/hybrid 중 하나여야 합니다.",
                "invalid_mode",
                details={"received": raw_mode, "allowed": sorted(self._SEARCH_MODES)},
            )
        if mode == "auto":
            mode = "hybrid"

        raw_kind = self._normalize_optional_string(self._search_option(args, search_options, "kind")) or "all"
        kind = raw_kind.lower()
        if kind not in VALID_KINDS:
            return self._error(
                "kind는 knowledge/memory/all/other 중 하나여야 합니다.",
                "invalid_kind",
                details={"received": raw_kind, "allowed": sorted(VALID_KINDS)},
            )

        raw_path_prefix = self._normalize_optional_string(
            self._search_option(args, search_options, "path_prefix")
        )
        if raw_path_prefix is None:
            raw_path_prefix = self._extract_path_arg(args, for_new_path=False)
        path_prefix = self._normalize_vfs_path(raw_path_prefix) if raw_path_prefix else None
        if path_prefix in {"", "/"}:
            path_prefix = None

        include_dirs, bool_err = self._parse_bool(
            self._search_option(args, search_options, "include_dirs"), default=False
        )
        if bool_err:
            return self._error("include_dirs는 boolean이어야 합니다.", "invalid_boolean")
        include_tags, bool_err = self._parse_bool(
            self._search_option(args, search_options, "include_tags"), default=False
        )
        if bool_err:
            return self._error("include_tags는 boolean이어야 합니다.", "invalid_boolean")

        projection_scope = self._resolve_search_projection_scope(args=args, search_options=search_options)
        if projection_scope not in self._PROJECTION_SCOPES:
            return self._error(
                "projection_scope는 all/content/index/none/visible/hidden 중 하나여야 합니다.",
                "invalid_projection_scope",
                details={"received": projection_scope, "allowed": sorted(self._PROJECTION_SCOPES)},
            )

        max_results_raw = self._search_option(args, search_options, "max_results")
        if max_results_raw is None:
            max_results_raw = self._search_option(args, search_options, "page_size")
        try:
            max_results = int(max_results_raw) if max_results_raw is not None else 8
        except Exception:
            return self._error("max_results(page_size)는 1~100 범위의 정수여야 합니다.", "invalid_limit")
        if max_results < 1 or max_results > 100:
            return self._error("max_results(page_size)는 1~100 범위의 정수여야 합니다.", "invalid_limit")

        page_token = self._normalize_optional_string(self._search_option(args, search_options, "page_token"))
        try:
            page_offset = int(page_token) if page_token else 0
        except Exception:
            return self._error("page_token은 0 이상의 정수 문자열이어야 합니다.", "invalid_page_token")
        if page_offset < 0:
            return self._error("page_token은 0 이상의 정수 문자열이어야 합니다.", "invalid_page_token")

        snippet_chars_raw = self._search_option(args, search_options, "snippet_chars")
        try:
            snippet_chars = int(snippet_chars_raw) if snippet_chars_raw is not None else 120
        except Exception:
            return self._error("snippet_chars는 80~2000 범위의 정수여야 합니다.", "invalid_snippet_chars")
        if snippet_chars < 80 or snippet_chars > 2000:
            return self._error("snippet_chars는 80~2000 범위의 정수여야 합니다.", "invalid_snippet_chars")

        field_names = self._parse_fields_arg(self._search_option(args, search_options, "fields"), action="corpus_search")
        processor_id = processor.processor_id

        response_preferences = self._resolve_response_preferences()
        response_mode = str(response_preferences.get("response_mode") or "compact").lower()

        indexed_status = "not_requested"
        if mode in {"lexical", "hybrid"}:
            indexed_outcome = await self._search_indexed_read_model(
                db=db,
                query=query,
                user_id=user_id,
                processor_id=processor_id,
                mode=mode,
                kind=kind,
                path_prefix=path_prefix,
                projection_scope=projection_scope,
                include_dirs=include_dirs,
                include_tags=include_tags,
                max_results=max_results,
                page_offset=page_offset,
                page_token=page_token,
                snippet_chars=snippet_chars,
                field_names=field_names,
                response_mode=response_mode,
            )
            indexed_status = str(indexed_outcome.get("status") or "error")
            indexed_payload = indexed_outcome.get("payload")
            if isinstance(indexed_payload, dict):
                return self._ok(indexed_payload)

        all_imprints = await self._list_structured_imprints(
            db=db,
            user_id=user_id,
            processor_id=processor_id,
        )

        query_terms = self._tokenize_search_query(query)
        candidate_records: dict[str, dict[str, Any]] = {}
        total_filtered_candidates = 0
        for imprint in all_imprints:
            if self._is_tag_imprint(imprint) and not include_tags:
                continue

            payload = self._to_imprint_payload(imprint, include_content=False, include_content_preview=False)
            payload["content"] = getattr(imprint, "content", "") or ""
            if kind != "all" and payload.get("kind") != kind:
                continue
            payload_projection = normalize_context_projection(payload.get("context_projection"), is_on=payload.get("is_on"))
            payload["context_projection"] = payload_projection
            if not context_projection_matches_scope(payload_projection, projection_scope):
                continue
            if not include_dirs and bool(payload.get("is_dir")):
                continue
            if path_prefix and not self._path_is_within_root(payload.get("path"), path_prefix):
                continue

            total_filtered_candidates += 1
            record = self._build_search_record(
                imprint_payload=payload,
                query=query,
                query_terms=query_terms,
                snippet_chars=snippet_chars,
            )
            candidate_records[str(payload.get("imprint_id"))] = record

        semantic_status = "not_requested"
        if mode in {"semantic", "hybrid"}:
            semantic_status = await self._augment_semantic_search_records(
                records_by_imprint_id=candidate_records,
                query=query,
                user_id=user_id,
                processor_id=processor_id,
                kind=kind,
                path_prefix=path_prefix,
                max_results=max(max_results + page_offset, max_results) * 3,
                db=db,
            )

        matched: list[dict[str, Any]] = []
        for record in candidate_records.values():
            lexical_score = float(record.get("score_breakdown", {}).get("lexical", 0.0) or 0.0)
            semantic_score = float(record.get("score_breakdown", {}).get("semantic", 0.0) or 0.0)
            if mode == "lexical" and lexical_score <= 0:
                continue
            if mode == "semantic" and semantic_score <= 0:
                continue
            if mode == "hybrid" and lexical_score <= 0 and semantic_score <= 0:
                continue
            record["score"] = self._merge_search_scores(lexical_score=lexical_score, semantic_score=semantic_score)
            projection_reason = self._projection_search_reason(record.get("context_projection"))
            if projection_reason and projection_reason not in record["reasons"]:
                record["reasons"].append(projection_reason)
            matched.append(record)

        matched.sort(key=self._search_record_sort_key)
        recall_quality = await self._enrich_recall_quality_records(
            db=db,
            user_id=user_id,
            processor_id=processor_id,
            records=matched,
        )
        page_slice = matched[page_offset : page_offset + max_results]
        has_more = (page_offset + max_results) < len(matched)
        next_page_token = str(page_offset + max_results) if has_more else None

        items = [
            self._shape_search_item(item, field_names=field_names, response_mode=response_mode)
            for item in page_slice
        ]

        strategy = {
            "mode": mode,
            "lexical": "used" if mode in {"lexical", "hybrid"} else "not_requested",
            "semantic": semantic_status,
            "scope": "active_processor",
            "projection_scope": projection_scope,
        }
        if mode in {"lexical", "hybrid"}:
            strategy["indexed"] = indexed_status
            strategy["lexical_provider"] = "python_scan"
            if indexed_status in {"unavailable", "error"}:
                strategy["projection_health"] = "degraded"
                strategy["fallback_reason"] = f"indexed_projection_{indexed_status}"
            elif indexed_status == "empty":
                strategy["projection_health"] = "available"
                strategy["fallback_reason"] = "hybrid_semantic_candidate_expansion"
        if kind != "all":
            strategy["kind"] = kind
        if path_prefix:
            strategy["path_prefix"] = path_prefix

        payload: dict[str, Any] = {
            "operation": "search",
            "query": query,
            "processor_id": str(processor_id),
            "mode": mode,
            "search_status": "results" if items else "no_results",
            "strategy": strategy,
            "recall_quality": recall_quality,
            "count": len(items),
            "total_matches": len(matched),
            "total_candidates": total_filtered_candidates,
            "max_results": max_results,
            "page_token": page_token,
            "next_page_token": next_page_token,
            "has_more": has_more,
            "items": items,
        }
        if kind != "all":
            payload["kind_filter"] = kind
        if path_prefix:
            payload["path_prefix"] = path_prefix
        return self._ok(payload)

    async def _list_for_empty_search(
        self,
        *,
        args: dict[str, Any],
        search_options: dict[str, Any],
        db,
        user_id: UUID,
        processor,
    ) -> dict[str, Any]:
        """Treat an empty search as a browse/list request.

        UI surfaces use the search action as an entrypoint for opening Corpus.
        Requiring a query in that path makes a normal Open intent fail before
        the corpus panel can render, so the empty-query branch intentionally
        degrades to list while preserving search filters where they map cleanly.
        """
        list_args: dict[str, Any] = {"action": "list"}

        for source_key, target_key in (
            ("kind", "kind"),
            ("path_prefix", "path_prefix"),
            ("page_token", "page_token"),
            ("fields", "fields"),
            ("format", "format"),
        ):
            value = self._search_option(args, search_options, source_key)
            if not self._is_blank_search_placeholder(value):
                list_args[target_key] = value

        max_results = self._search_option(args, search_options, "max_results")
        if self._is_blank_search_placeholder(max_results):
            max_results = self._search_option(args, search_options, "page_size")
        if not self._is_blank_search_placeholder(max_results):
            list_args["page_size"] = max_results

        include_dirs = self._search_option(args, search_options, "include_dirs")
        if not self._is_blank_search_placeholder(include_dirs):
            list_args["include_dirs"] = include_dirs

        projection_scope = self._resolve_search_projection_scope(args=args, search_options=search_options)
        if projection_scope != "all":
            list_args["projection_scope"] = projection_scope

        for key in ("response_mode", "include_open", "include_imprint"):
            value = args.get(key)
            if not self._is_blank_search_placeholder(value):
                list_args[key] = value

        previous_action = getattr(self, "_active_action", None)
        previous_args = getattr(self, "_active_args", None)
        self._active_action = "corpus_list"
        self._active_args = dict(list_args)
        try:
            result = await self._list(list_args, db, user_id, processor)
        finally:
            self._active_action = previous_action
            self._active_args = previous_args

        if isinstance(result, dict):
            result.setdefault("operation", "list")
        return result

    async def _search_indexed_read_model(
        self,
        *,
        db,
        query: str,
        user_id: UUID,
        processor_id: UUID,
        mode: str,
        kind: str,
        path_prefix: str | None,
        projection_scope: str,
        include_dirs: bool,
        include_tags: bool,
        max_results: int,
        page_offset: int,
        page_token: str | None,
        snippet_chars: int,
        field_names: list[str] | None,
        response_mode: str,
    ) -> dict[str, Any]:
        try:
            from kait_os_main.core.common.corpus_search_read_model import search_corpus_documents

            indexed_limit = max_results + 1
            indexed_offset = page_offset
            if mode == "hybrid":
                # Fusion happens before pagination so semantic boosts cannot reorder
                # already-paged lexical rows and destabilize the result window.
                indexed_limit = page_offset + max_results + 1
                indexed_offset = 0
            rows, status = await search_corpus_documents(
                db,
                query=query,
                user_id=user_id,
                processor_id=processor_id,
                kind=kind,
                path_prefix=path_prefix,
                projection_scope=projection_scope,
                include_dirs=include_dirs,
                include_tags=include_tags,
                limit=indexed_limit,
                offset=indexed_offset,
            )
        except Exception as exc:
            logger.info("[CorpusManagerSearch] indexed corpus search failed; using durable fallback: %s", exc)
            return {"status": "error", "payload": None}

        indexed_status = str(status or ("used" if rows else "empty"))
        if rows is None:
            return {"status": indexed_status, "payload": None}
        if not rows:
            if mode == "hybrid":
                # Hybrid recall still needs the durable candidate set so semantic
                # results can be safely intersected with scoped NeuralImprints.
                return {"status": indexed_status, "payload": None}
            return {
                "status": indexed_status,
                "payload": self._build_indexed_search_payload(
                    query=query,
                    processor_id=processor_id,
                    mode=mode,
                    indexed_status=indexed_status,
                    semantic_status="not_requested",
                    recall_quality={
                        "status": "empty",
                        "derived": True,
                        "durable_authority": "neural_imprints+corpus_edges+corpus_revision_events",
                        "stale_after_days": 180,
                        "signal_counts": {},
                        "freshness": "empty",
                        "contradictions": "empty",
                        "duplicates": "empty",
                    },
                    records=[],
                    kind=kind,
                    path_prefix=path_prefix,
                    projection_scope=projection_scope,
                    max_results=max_results,
                    page_token=page_token,
                    next_page_token=None,
                    has_more=False,
                    field_names=field_names,
                    response_mode=response_mode,
                ),
            }

        lexical_has_more = len(rows) > (page_offset + max_results if mode == "hybrid" else max_results)
        candidate_rows = rows[: page_offset + max_results] if mode == "hybrid" else rows[:max_results]
        query_terms = self._tokenize_search_query(query)
        records = [
            self._build_indexed_search_record(
                row,
                query=query,
                query_terms=query_terms,
                snippet_chars=snippet_chars,
            )
            for row in candidate_rows
        ]
        if records:
            structured_imprints = await self._load_structured_imprints_by_ids(
                db=db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_ids=[record.get("imprint_id") for record in records],
            )
            public_identity_by_id: dict[str, dict[str, Any]] = {}
            for imprint in structured_imprints:
                if self._is_tag_imprint(imprint) and not include_tags:
                    continue
                payload = self._to_imprint_payload(
                    imprint,
                    include_content=False,
                    include_content_preview=False,
                )
                public_identity_by_id[str(payload.get("imprint_id"))] = payload

            reconciled_records: list[dict[str, Any]] = []
            for record in records:
                identity = public_identity_by_id.get(str(record.get("imprint_id")))
                if identity is None:
                    continue
                public_path = str(identity.get("path") or "")
                if path_prefix and not self._path_is_within_root(public_path, path_prefix):
                    continue
                record["path"] = public_path
                record["folder"] = identity.get("folder")
                record["name"] = identity.get("name")
                record["kind"] = identity.get("kind")
                record["context_projection"] = identity.get("context_projection")
                record["is_dir"] = bool(identity.get("is_dir"))
                record["node_type"] = identity.get("node_type")
                record["imprint_type"] = identity.get("imprint_type")
                record["version"] = identity.get("version")
                record["read"] = {"action": "read", "path": public_path}
                reconciled_records.append(record)
            records = reconciled_records
        semantic_status = "not_requested"
        if mode == "hybrid":
            records_by_imprint_id = {str(record.get("imprint_id")): record for record in records}
            semantic_status = await self._augment_semantic_search_records(
                records_by_imprint_id=records_by_imprint_id,
                query=query,
                user_id=user_id,
                processor_id=processor_id,
                kind=kind,
                path_prefix=path_prefix,
                max_results=max(max_results + page_offset, max_results) * 3,
                db=db,
                projection_scope=projection_scope,
                include_dirs=include_dirs,
                include_tags=include_tags,
                snippet_chars=snippet_chars,
                allow_new_records=True,
            )
            records = list(records_by_imprint_id.values())
        for record in records:
            lexical_score = float(record.get("score_breakdown", {}).get("lexical", 0.0) or 0.0)
            semantic_score = float(record.get("score_breakdown", {}).get("semantic", 0.0) or 0.0)
            record["score"] = self._merge_search_scores(
                lexical_score=lexical_score,
                semantic_score=semantic_score,
            )
        records.sort(key=self._search_record_sort_key)
        recall_quality = await self._enrich_recall_quality_records(
            db=db,
            user_id=user_id,
            processor_id=processor_id,
            records=records,
        )
        has_more = lexical_has_more or (page_offset + max_results) < len(records)
        page_records = records[page_offset : page_offset + max_results]
        next_page_token = str(page_offset + max_results) if has_more else None
        return {
            "status": indexed_status,
            "payload": self._build_indexed_search_payload(
                query=query,
                processor_id=processor_id,
                mode=mode,
                indexed_status=indexed_status,
                semantic_status=semantic_status,
                recall_quality=recall_quality,
                records=page_records,
                kind=kind,
                path_prefix=path_prefix,
                projection_scope=projection_scope,
                max_results=max_results,
                page_token=page_token,
                next_page_token=next_page_token,
                has_more=has_more,
                field_names=field_names,
                response_mode=response_mode,
            ),
        }

    def _build_indexed_search_payload(
        self,
        *,
        query: str,
        processor_id: UUID,
        mode: str,
        indexed_status: str,
        semantic_status: str,
        recall_quality: dict[str, Any],
        records: list[dict[str, Any]],
        kind: str,
        path_prefix: str | None,
        projection_scope: str,
        max_results: int,
        page_token: str | None,
        next_page_token: str | None,
        has_more: bool,
        field_names: list[str] | None,
        response_mode: str,
    ) -> dict[str, Any]:
        items = [
            self._shape_search_item(record, field_names=field_names, response_mode=response_mode)
            for record in records
        ]
        strategy: dict[str, Any] = {
            "mode": mode,
            "indexed": indexed_status,
            "lexical": "postgres_fts_trigram",
            "lexical_provider": "corpus_search_documents",
            "projection_health": "available",
            "semantic": semantic_status,
            "scope": "active_processor",
            "projection_scope": projection_scope,
        }
        payload: dict[str, Any] = {
            "operation": "search",
            "query": query,
            "processor_id": str(processor_id),
            "mode": "indexed",
            "search_status": "results" if items else "no_results",
            "strategy": strategy,
            "recall_quality": recall_quality,
            "count": len(items),
            "total_matches": None,
            "total_candidates": None,
            "max_results": max_results,
            "page_token": page_token,
            "next_page_token": next_page_token,
            "has_more": has_more,
            "items": items,
            "search_completeness": {
                "status": "bounded_projection",
                "exhaustive": False,
                "reason": "corpus_search_documents indexes bounded text projections; terms only in omitted text may not match",
                "char_limits": dict(CORPUS_SEARCH_PROJECTION_CHAR_LIMITS),
                "durable_authority": "neural_imprints",
                "full_read_action": "corpus(action='read', path=...)",
            },
        }
        if kind != "all":
            payload["kind_filter"] = kind
            strategy["kind"] = kind
        if path_prefix:
            payload["path_prefix"] = path_prefix
            strategy["path_prefix"] = path_prefix
        return payload

    def _build_indexed_search_record(
        self,
        row: dict[str, Any],
        *,
        query: str,
        query_terms: list[str],
        snippet_chars: int,
    ) -> dict[str, Any]:
        content = str(row.get("content_text") or row.get("search_text") or "")
        headings = self._extract_search_headings(content)
        path = str(row.get("path") or "")
        name = str(row.get("name") or "")
        folder = str(row.get("folder") or "")
        tag_text = ", ".join(str(tag) for tag in (row.get("tags") or []) if str(tag).strip())
        path_score, path_reasons, path_matches = self._score_search_field(
            field="path", text=path, query=query, query_terms=query_terms, exact_weight=1.0
        )
        name_score, name_reasons, name_matches = self._score_search_field(
            field="name", text=name, query=query, query_terms=query_terms, exact_weight=0.95
        )
        folder_score, folder_reasons, folder_matches = self._score_search_field(
            field="folder", text=folder, query=query, query_terms=query_terms, exact_weight=0.70
        )
        heading_score, heading_reasons, heading_matches = self._score_search_field(
            field="heading", text=str(row.get("heading_text") or "\n".join(headings)), query=query, query_terms=query_terms, exact_weight=0.85
        )
        tag_score, tag_reasons, tag_matches = self._score_search_field(
            field="tags", text=tag_text, query=query, query_terms=query_terms, exact_weight=0.80
        )
        content_score, content_reasons, content_matches = self._score_search_field(
            field="content", text=content, query=query, query_terms=query_terms, exact_weight=0.65
        )
        raw_rank = float(row.get("rank") or 0.0)
        score = min(1.0, max(raw_rank, path_score, name_score, heading_score, tag_score, content_score))
        reasons = self._dedupe_search_reasons(
            ["indexed_read_model"]
            + path_reasons
            + name_reasons
            + folder_reasons
            + heading_reasons
            + tag_reasons
            + content_reasons
        )
        projection_reason = self._projection_search_reason(row.get("context_projection"))
        if projection_reason and projection_reason not in reasons:
            reasons.append(projection_reason)
        return {
            "imprint_id": row.get("imprint_id"),
            "processor_id": row.get("processor_id"),
            "path": path,
            "kind": row.get("kind"),
            "name": name,
            "folder": folder,
            "context_projection": row.get("context_projection"),
            "is_dir": bool(row.get("is_dir")),
            "node_type": row.get("node_type"),
            "imprint_type": row.get("imprint_type"),
            # source_version identifies the bounded projection schema, not the
            # durable imprint revision used by expected_version/OCC.
            "version": (row.get("search_metadata") or {}).get("imprint_version")
            if isinstance(row.get("search_metadata"), dict)
            else None,
            "embedding_status": (row.get("search_metadata") or {}).get("embedding_status") if isinstance(row.get("search_metadata"), dict) else None,
            "embed_enabled": (row.get("search_metadata") or {}).get("embed_enabled") if isinstance(row.get("search_metadata"), dict) else None,
            "asset_contract": (row.get("search_metadata") or {}).get("asset_contract")
            if isinstance(row.get("search_metadata"), dict)
            else None,
            "score": round(score, 4),
            "score_breakdown": {
                "indexed_rank": round(raw_rank, 4),
                "lexical": round(score, 4),
                "semantic": 0.0,
                "path": round(path_score, 4),
                "name": round(name_score, 4),
                "folder": round(folder_score, 4),
                "heading": round(heading_score, 4),
                "tags": round(tag_score, 4),
                "content": round(content_score, 4),
            },
            "reasons": reasons,
            "snippet": self._build_search_snippet(
                content=content,
                query=query,
                query_terms=query_terms,
                headings=headings,
                fallback=name or path,
                snippet_chars=snippet_chars,
            ),
            "matches": (path_matches + name_matches + folder_matches + heading_matches + tag_matches + content_matches)[:8],
            "read": {"action": "read", "path": path},
            "tags": row.get("tags") or None,
            "_quality_content": content,
            "_quality_text_complete": bool((row.get("search_metadata") or {}).get("text_complete", True))
            if isinstance(row.get("search_metadata"), dict)
            else True,
        }

    async def _enrich_recall_quality_records(
        self,
        *,
        db,
        user_id: UUID,
        processor_id: UUID,
        records: list[dict[str, Any]],
    ) -> dict[str, Any]:
        from kait_os_main.core.corpus.recall_quality import enrich_corpus_recall_quality

        return await enrich_corpus_recall_quality(
            db=db,
            user_id=user_id,
            processor_id=processor_id,
            records=records,
        )


    @staticmethod
    def _search_option(args: dict[str, Any], search_options: dict[str, Any], key: str) -> Any:
        # The nested `search` object is the canonical search-control surface.
        # projection_scope="none" is a real hidden-memory scope, not a blank placeholder.
        if key in search_options:
            value = search_options.get(key)
            if key == "projection_scope":
                if value is not None and not (
                    isinstance(value, str) and value.strip().lower() in {"", "null", "undefined"}
                ):
                    return value
            elif not CorpusManagerSearchMixin._is_blank_search_placeholder(value):
                return value
        value = args.get(key)
        if key == "projection_scope" and value is not None:
            return value
        return value

    @staticmethod
    def _is_blank_search_placeholder(value: Any) -> bool:
        if value is None:
            return True
        if isinstance(value, str):
            return value.strip().lower() in {"", "null", "undefined"}
        if isinstance(value, (list, dict)):
            return len(value) == 0
        return False

    def _resolve_search_projection_scope(self, *, args: dict[str, Any], search_options: dict[str, Any]) -> str:
        raw_scope = self._normalize_optional_string(self._search_option(args, search_options, "projection_scope"))
        if raw_scope:
            parsed = coerce_projection_scope(raw_scope)
            return parsed if parsed is not None else "__invalid__"
        return "all"

    @staticmethod
    def _tokenize_search_query(query: str) -> list[str]:
        tokens = re.findall(r"[\w가-힣]+", query.lower(), flags=re.UNICODE)
        seen: set[str] = set()
        result: list[str] = []
        for token in tokens:
            if len(token) <= 1 or token in seen:
                continue
            seen.add(token)
            result.append(token)
        return result

    def _build_search_record(
        self,
        *,
        imprint_payload: dict[str, Any],
        query: str,
        query_terms: list[str],
        snippet_chars: int,
    ) -> dict[str, Any]:
        content = imprint_payload.get("content") if isinstance(imprint_payload.get("content"), str) else ""
        headings = self._extract_search_headings(content)
        metadata = imprint_payload.get("imprint_metadata") if isinstance(imprint_payload.get("imprint_metadata"), dict) else {}
        tag_text = self._stringify_search_tags(metadata)

        path = str(imprint_payload.get("path") or "")
        name = str(imprint_payload.get("name") or "")
        folder = str(imprint_payload.get("folder") or "")

        path_score, path_reasons, path_matches = self._score_search_field(
            field="path", text=path, query=query, query_terms=query_terms, exact_weight=1.0
        )
        name_score, name_reasons, name_matches = self._score_search_field(
            field="name", text=name, query=query, query_terms=query_terms, exact_weight=0.95
        )
        folder_score, folder_reasons, folder_matches = self._score_search_field(
            field="folder", text=folder, query=query, query_terms=query_terms, exact_weight=0.70
        )
        heading_score, heading_reasons, heading_matches = self._score_search_field(
            field="heading", text="\n".join(headings), query=query, query_terms=query_terms, exact_weight=0.85
        )
        tag_score, tag_reasons, tag_matches = self._score_search_field(
            field="tags", text=tag_text, query=query, query_terms=query_terms, exact_weight=0.80
        )
        content_score, content_reasons, content_matches = self._score_search_field(
            field="content", text=content, query=query, query_terms=query_terms, exact_weight=0.65
        )

        base_lexical_score = (
            max(path_score, name_score) * 0.35
            + folder_score * 0.08
            + heading_score * 0.22
            + tag_score * 0.15
            + content_score * 0.30
        )
        lexical_score = min(
            1.0,
            base_lexical_score,
        )
        if path_score >= 1.0 or name_score >= 0.95:
            lexical_score = max(lexical_score, 0.92)
        elif path_score >= 0.75 or name_score >= 0.75:
            lexical_score = max(lexical_score, 0.72)

        reasons = self._dedupe_search_reasons(
            path_reasons + name_reasons + folder_reasons + heading_reasons + tag_reasons + content_reasons
        )
        projection_reason = self._projection_search_reason(imprint_payload.get("context_projection"))
        if projection_reason:
            reasons.append(projection_reason)
        matches = path_matches + name_matches + folder_matches + heading_matches + tag_matches + content_matches
        snippet = self._build_search_snippet(
            content=content,
            query=query,
            query_terms=query_terms,
            headings=headings,
            fallback=name or path,
            snippet_chars=snippet_chars,
        )

        item = {
            "imprint_id": imprint_payload.get("imprint_id"),
            "processor_id": imprint_payload.get("processor_id"),
            "path": path,
            "kind": imprint_payload.get("kind"),
            "name": name,
            "folder": imprint_payload.get("folder"),
            "context_projection": imprint_payload.get("context_projection"),
            "is_dir": bool(imprint_payload.get("is_dir")),
            "node_type": imprint_payload.get("node_type"),
            "imprint_type": imprint_payload.get("imprint_type"),
            "version": imprint_payload.get("version"),
            "embedding_status": imprint_payload.get("embedding_status"),
            "embed_enabled": bool(imprint_payload.get("embed_enabled")),
            "asset_contract": project_asset_contract(metadata),
            "score": round(lexical_score, 4),
            "score_breakdown": {
                "lexical": round(lexical_score, 4),
                "semantic": 0.0,
                "path": round(path_score, 4),
                "name": round(name_score, 4),
                "folder": round(folder_score, 4),
                "heading": round(heading_score, 4),
                "tags": round(tag_score, 4),
                "content": round(content_score, 4),
            },
            "reasons": reasons,
            "snippet": snippet,
            "matches": matches[:8],
            "read": {"action": "read", "path": path},
            "_quality_content": content,
            "_quality_text_complete": True,
        }
        if tag_text:
            item["tags"] = tag_text.split(", ")
        return item

    def _score_search_field(
        self,
        *,
        field: str,
        text: str,
        query: str,
        query_terms: list[str],
        exact_weight: float,
    ) -> tuple[float, list[str], list[dict[str, Any]]]:
        if not text:
            return 0.0, [], []
        lowered = text.lower()
        query_lower = query.lower().strip()
        reasons: list[str] = []
        matches: list[dict[str, Any]] = []
        score = 0.0

        if query_lower and lowered == query_lower:
            score = max(score, exact_weight)
            reasons.append(f"{field}_exact")
            matches.append({"field": field, "text": text[:160], "start": 0, "end": len(text)})
        elif query_lower and query_lower in lowered:
            idx = lowered.find(query_lower)
            phrase_score = min(exact_weight, 0.72 + min(0.18, len(query_lower) / 120.0))
            score = max(score, phrase_score)
            reasons.append(f"{field}_phrase")
            matches.append({"field": field, "text": text[idx : idx + len(query_lower)], "start": idx, "end": idx + len(query_lower)})

        if query_terms:
            hits = [term for term in query_terms if term in lowered]
            if hits:
                coverage = len(hits) / max(1, len(query_terms))
                score = max(score, min(0.68, 0.22 + coverage * 0.46))
                reasons.append(f"{field}_tokens")
                for term in hits[:4]:
                    idx = lowered.find(term)
                    if idx >= 0:
                        matches.append({"field": field, "text": text[idx : idx + len(term)], "start": idx, "end": idx + len(term)})

        # Fuzzy support is deliberately path/name/heading/folder oriented; content
        # fuzzy over large bodies is noisy and expensive.
        if field in {"path", "name", "folder", "heading"} and query_lower and score < 0.35:
            ratio = SequenceMatcher(None, query_lower, lowered[: max(len(query_lower) * 3, 80)]).ratio()
            if ratio >= 0.55:
                score = max(score, min(0.55, ratio * 0.65))
                reasons.append(f"{field}_fuzzy")

        return round(score, 4), self._dedupe_search_reasons(reasons), matches[:6]

    @staticmethod
    def _projection_search_reason(context_projection: Any) -> str:
        projection = normalize_context_projection(context_projection)
        if projection == "content":
            return "content_projection_match"
        if projection == "index":
            return "index_projection_match"
        if projection == "none":
            return "hidden_projection_match"
        return ""

    @staticmethod
    def _dedupe_search_reasons(reasons: list[str]) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for reason in reasons:
            token = str(reason or "").strip()
            if not token or token in seen:
                continue
            seen.add(token)
            result.append(token)
        return result

    def _extract_search_headings(self, content: str, *, limit: int = 40) -> list[str]:
        headings: list[str] = []
        for line in str(content or "").splitlines():
            if self._parse_markdown_heading(line) is None:
                continue
            headings.append(line.strip())
            if len(headings) >= limit:
                break
        return headings

    @staticmethod
    def _stringify_search_tags(metadata: dict[str, Any]) -> str:
        tags = metadata.get("tags") or metadata.get("tag_names") or metadata.get("hashtags")
        if isinstance(tags, str):
            return tags.strip()
        if isinstance(tags, list):
            return ", ".join(str(tag).strip() for tag in tags if str(tag).strip())
        return ""

    def _build_search_snippet(
        self,
        *,
        content: str,
        query: str,
        query_terms: list[str],
        headings: list[str],
        fallback: str,
        snippet_chars: int,
    ) -> str:
        text = str(content or "")
        if not text:
            return fallback[:snippet_chars]

        lowered = text.lower()
        query_lower = query.lower().strip()
        match_index = lowered.find(query_lower) if query_lower else -1
        match_length = len(query_lower) if match_index >= 0 else 0
        if match_index < 0:
            for term in query_terms:
                normalized_term = str(term or "").lower().strip()
                match_index = lowered.find(normalized_term) if normalized_term else -1
                if match_index >= 0:
                    match_length = len(normalized_term)
                    break
        if match_index < 0:
            for heading in headings:
                heading_text = str(heading or "")
                heading_index = text.find(heading_text)
                if heading_index >= 0:
                    match_index = heading_index
                    match_length = len(heading_text)
                    break
        if match_index < 0:
            match_index = 0
            match_length = 1

        if len(text) <= snippet_chars:
            return text.strip()[:snippet_chars]

        match_end = min(len(text), match_index + max(1, match_length))
        one_sided_budget = max(1, snippet_chars - 1)
        if match_index < one_sided_budget:
            start = 0
            end = min(len(text), one_sided_budget)
        elif match_end > len(text) - one_sided_budget:
            end = len(text)
            start = max(0, end - one_sided_budget)
        else:
            visible_budget = max(1, snippet_chars - 2)
            bounded_match_length = min(visible_budget, max(1, match_length))
            left_context = max(0, (visible_budget - bounded_match_length) // 2)
            start = max(0, match_index - left_context)
            end = min(len(text), start + visible_budget)
            if end < match_end:
                end = match_end
                start = max(0, end - visible_budget)
            if end - start < visible_budget:
                start = max(0, end - visible_budget)

        prefix_ellipsis = start > 0
        suffix_ellipsis = end < len(text)
        snippet = text[start:end].strip()
        if prefix_ellipsis:
            snippet = "…" + snippet
        if suffix_ellipsis:
            snippet += "…"
        return snippet[:snippet_chars]

    async def _augment_semantic_search_records(
        self,
        *,
        records_by_imprint_id: dict[str, dict[str, Any]],
        query: str,
        user_id: UUID,
        processor_id: UUID,
        kind: str,
        path_prefix: str | None,
        max_results: int,
        db,
        projection_scope: str = "all",
        include_dirs: bool = False,
        include_tags: bool = False,
        snippet_chars: int = 120,
        allow_new_records: bool = False,
    ) -> str:
        try:
            from kait_os_main.core.config import Config

            if not bool(getattr(Config, "MEMORY_ENABLED", False)):
                return "skipped_memory_disabled"

            from kait_os_main.core.memory.retrievers.similarity_search import SimilaritySearcher

            imprint_type = None if kind in {"all", "other"} else KIND_TO_IMPRINT_TYPE.get(kind)
            raw_results = await SimilaritySearcher(db).search_corpus(
                query=query,
                user_id=user_id,
                processor_id=processor_id,
                imprint_type=imprint_type,
                folder=path_prefix,
                top_k=max(1, min(200, int(max_results))),
                use_query_expansion=True,
                include_full_content=False,
                deduplicate_by_imprint=True,
            )
        except Exception as exc:
            logger.info("[CorpusManagerSearch] semantic corpus search skipped: %s", exc)
            return "skipped_error"

        raw_results = [raw for raw in (raw_results or []) if isinstance(raw, dict)]
        if allow_new_records and raw_results:
            missing_ids: list[UUID] = []
            for raw in raw_results:
                imprint_id = self._normalize_optional_string(raw.get("imprint_id") or raw.get("id"))
                if not imprint_id or imprint_id in records_by_imprint_id:
                    continue
                try:
                    missing_ids.append(UUID(imprint_id))
                except (TypeError, ValueError):
                    continue
            if missing_ids:
                try:
                    from kait_os_main.crud.corpus import crud_corpus

                    imprint_map = await crud_corpus.get_imprints_by_ids_scoped(
                        db=db,
                        user_id=user_id,
                        processor_id=processor_id,
                        imprint_ids=list(dict.fromkeys(missing_ids)),
                    )
                except Exception as exc:
                    logger.info("[CorpusManagerSearch] semantic candidate hydration skipped: %s", exc)
                    imprint_map = {}
                query_terms = self._tokenize_search_query(query)
                for imprint in imprint_map.values():
                    if self._is_tag_imprint(imprint) and not include_tags:
                        continue
                    payload = self._to_imprint_payload(imprint, include_content=False, include_content_preview=False)
                    payload["content"] = getattr(imprint, "content", "") or ""
                    if kind != "all" and payload.get("kind") != kind:
                        continue
                    payload_projection = normalize_context_projection(
                        payload.get("context_projection"),
                        is_on=payload.get("is_on"),
                    )
                    payload["context_projection"] = payload_projection
                    if not context_projection_matches_scope(payload_projection, projection_scope):
                        continue
                    if not include_dirs and bool(payload.get("is_dir")):
                        continue
                    if path_prefix and not self._path_is_within_root(payload.get("path"), path_prefix):
                        continue
                    record = self._build_search_record(
                        imprint_payload=payload,
                        query=query,
                        query_terms=query_terms,
                        snippet_chars=snippet_chars,
                    )
                    records_by_imprint_id[str(payload.get("imprint_id"))] = record

        used = 0
        for raw in raw_results:
            imprint_id = self._normalize_optional_string(raw.get("imprint_id") or raw.get("id"))
            if not imprint_id or imprint_id not in records_by_imprint_id:
                continue
            record = records_by_imprint_id[imprint_id]
            semantic_score = raw.get("final_score", raw.get("similarity", 0.0))
            try:
                semantic = max(0.0, min(1.0, float(semantic_score)))
            except Exception:
                semantic = 0.0
            if semantic <= 0:
                continue
            record["score_breakdown"]["semantic"] = max(float(record["score_breakdown"].get("semantic") or 0.0), round(semantic, 4))
            if "semantic_block" not in record["reasons"]:
                record["reasons"].append("semantic_block")
            if raw.get("snippet") and not record.get("snippet"):
                record["snippet"] = raw.get("snippet")
            semantic_payload = {
                "similarity": raw.get("similarity"),
                "final_score": raw.get("final_score"),
                "block_id": raw.get("block_id"),
                "anchor_id": raw.get("anchor_id"),
                "header_path": raw.get("header_path"),
            }
            record["semantic"] = {k: v for k, v in semantic_payload.items() if v is not None}
            # Carry the reranker's judged position onto the record. The sort key in
            # `_search_record_sort_key` reads this to keep the rerank order instead of
            # re-sorting it away by fused score. Only stamped when a rerank actually
            # judged this record; absent means 'not judged' and falls back to score.
            rerank_rank = raw.get("rerank_rank")
            if isinstance(rerank_rank, int):
                record["rerank_rank"] = rerank_rank
            used += 1
        return "used" if used else "empty"

    @staticmethod
    def _search_record_sort_key(item: dict[str, Any]) -> tuple[int, float, str]:
        """Order search records so a reranker's judgment outranks fused scores.

        `corpus_rerank.rerank_candidates` reorders the top candidates by judged
        answer likelihood and stamps `rerank_rank` on the ones it judged. Sorting
        by the fused `score` alone silently cancels that reordering while its
        latency and tokens are still paid (measured 2026-12-07: reordered 7/7
        calls, discarded on 8/8 queries). Judged records therefore sort first in
        rank order; unjudged records keep the previous score-then-path order.

        Note that `score` stays the fusion score and is therefore not monotonic
        with the returned order when a rerank fired. The order is the signal; the
        score is the pre-rerank similarity, and `rerank_rank` makes the difference
        inspectable in full response mode.
        """
        rank = item.get("rerank_rank")
        if isinstance(rank, int):
            return (0, float(rank), "")
        return (1, -float(item.get("score", 0.0) or 0.0), str(item.get("path") or ""))

    @classmethod
    def _merge_search_scores(cls, *, lexical_score: float, semantic_score: float) -> float:
        lexical_score = max(0.0, min(1.0, lexical_score))
        semantic_score = max(0.0, min(1.0, semantic_score))
        if semantic_score > 0:
            # Semantic is the base; lexical can only raise it, never replace it.
            return round(
                min(1.0, semantic_score + lexical_score * cls._LEXICAL_PROMOTION_WEIGHT), 4
            )
        return round(lexical_score, 4)

    def _shape_search_item(
        self,
        item: dict[str, Any],
        *,
        field_names: list[str] | None,
        response_mode: str = "compact",
    ) -> dict[str, Any]:
        item = dict(item)
        path = item.get("path")
        if isinstance(path, str) and path and not path.startswith("/"):
            folder = str(item.get("folder") or "").strip()
            kind = str(item.get("kind") or "").strip().lower()
            if folder.startswith("/"):
                path = f"{folder.rstrip('/')}/{path.lstrip('/')}"
            elif kind in {"knowledge", "memory", "other"}:
                path = f"/{kind}/{path.lstrip('/')}"
            if path.startswith("/"):
                item["path"] = path
                read_hint = item.get("read")
                if isinstance(read_hint, dict):
                    item["read"] = {**read_hint, "path": path}
        if field_names:
            return {field: item.get(field) for field in field_names if item.get(field) is not None}

        compact = {
            "path": item.get("path"),
            "kind": item.get("kind"),
            "context_projection": item.get("context_projection"),
            "score": item.get("score"),
            "reasons": item.get("reasons"),
            "recall_quality": item.get("recall_quality"),
            "asset_contract": item.get("asset_contract"),
        }
        if response_mode != "full":
            return {key: value for key, value in compact.items() if value is not None}

        full = {
            **compact,
            "snippet": item.get("snippet"),
            "read": item.get("read"),
            "semantic": item.get("semantic"),
            "imprint_id": item.get("imprint_id"),
            "processor_id": item.get("processor_id"),
            "name": item.get("name"),
            "folder": item.get("folder"),
            "is_dir": item.get("is_dir"),
            "node_type": item.get("node_type"),
            "imprint_type": item.get("imprint_type"),
            "version": item.get("version"),
            "embedding_status": item.get("embedding_status"),
            "embed_enabled": item.get("embed_enabled"),
            "tags": item.get("tags"),
            "matches": item.get("matches"),
            "score_breakdown": item.get("score_breakdown"),
            # Exposes why the returned order can differ from descending `score`: a
            # reranker judged these records and its rank outranks the fused score.
            # Absent on records the reranker did not judge.
            "rerank_rank": item.get("rerank_rank"),
        }
        # Search remains discovery-first even in full mode: full document content is
        # intentionally not returned here and stays behind corpus(action="read").
        return {key: value for key, value in full.items() if value is not None}
