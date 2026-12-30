"""
Corpus Manager Handler

목표:
- 현재 실행 중인 프로세서 "자신"의 corpus만 조작
- corpus 필터가 perception_pipeline에 활성화된 경우에만 동작
- 지식/기억(kind) 기반의 일관된 CRUD 인터페이스 제공
"""

from __future__ import annotations

import logging
import asyncio
from typing import Any
from uuid import UUID

from kait_os_main.core.common.db_error_utils import is_failed_transaction_error
from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.execution.components.filter_checker import FilterChecker
from kait_os_main.tools.handlers.ai_builder.shared import RuntimeContextMixin
from kait_os_main.tools.handlers.base import BaseHandler, HandlerContext

from .action_mixin import CorpusManagerActionMixin
from .constants import ACTION_VERB_HINTS
from .helper_mixin import CorpusManagerHelperMixin
from .options_mixin import CorpusManagerOptionsMixin
from .search_mixin import CorpusManagerSearchMixin

logger = logging.getLogger(__name__)


class CorpusManagerHandler(
    RuntimeContextMixin,
    CorpusManagerActionMixin,
    CorpusManagerSearchMixin,
    CorpusManagerOptionsMixin,
    CorpusManagerHelperMixin,
    BaseHandler,
):
    """
    현재 실행 컨텍스트의 ProcessorUnit 기준으로 corpus를 조작하는 핸들러.
    """

    PROVIDER_TYPES: set[str] = {"corpus_manager"}
    CATEGORY: str = "context"
    REQUIRED_EXTRAS: set[str] = set()
    ERROR_PREFIX: str = "CORPUS_"

    async def execute(
        self, provider: dict[str, Any], args: dict[str, Any], manual: dict[str, Any], context: HandlerContext
    ) -> dict[str, Any]:
        del provider
        self._active_action = None
        self._active_request_id = None
        self._active_processor_id = None
        self._active_is_unified_tool = False
        self._active_args = dict(args) if isinstance(args, dict) else {}

        manual_name = str((manual or {}).get("name") or "").strip().lower()
        is_unified_corpus_tool = manual_name == "corpus"
        raw_action = args.get("action")
        manual_action = self._normalize_action((manual or {}).get("name"))
        requested_action = self._normalize_action(raw_action)

        action = manual_action or requested_action
        if action is None:
            available = ", ".join(ACTION_VERB_HINTS)
            return self._error(
                "action을 해석할 수 없습니다. "
                f"허용 action: {available}. "
                "단일 도구(corpus) 사용 시에는 action을 반드시 지정하세요.",
                "missing_action",
                hint="예: corpus(action='patch', path='/knowledge/a.md', patches=[...])",
            )

        if manual_action and requested_action and requested_action != manual_action:
            logger.info(
                "[CorpusManager] mismatched action normalized: manual='%s' requested='%s' -> '%s'",
                (manual or {}).get("name"),
                raw_action,
                manual_action,
            )

        if is_unified_corpus_tool and action == "corpus_bulk":
            # bulk has no unified action contract: op/items are absent from the
            # unified inputs and UNIFIED_ALLOWED_KEYS_BY_ACTION, so a real bulk
            # call was rejected as unexpected fields while a bare action='bulk'
            # failed later inside _bulk asking for op. Fail once, here, and point
            # at the batch capability the unified tool actually has.
            return self._error(
                "action='bulk'은 통합 corpus 도구에서 지원되지 않습니다. "
                "여러 대상을 한 번에 처리하려면 paths[]를 받는 patch/delete/context_projection을 사용하세요.",
                "unsupported_unified_action",
                hint="예: corpus(action='delete', paths=['/knowledge/a', '/knowledge/b'])",
            )

        normalized_args = self._normalize_action_args(args, action, strict_minimal=False)
        if is_unified_corpus_tool and self._should_route_patch_projection_alias(action=action, args=normalized_args):
            action = "corpus_context_projection"
            normalized_args["action"] = self._to_public_action(action)
        if is_unified_corpus_tool:
            options_error = self._validate_unified_options_args(action=action, args=normalized_args)
            if options_error is not None:
                return self._error(
                    options_error["message"],
                    options_error["code"],
                    hint=options_error.get("hint"),
                    details=options_error.get("details"),
                )
            unexpected_error = self._validate_unified_unexpected_args(action=action, args=normalized_args)
            if unexpected_error is not None:
                return self._error(
                    unexpected_error["message"],
                    unexpected_error["code"],
                    hint=unexpected_error.get("hint"),
                    details=unexpected_error.get("details"),
                )
            args = self._normalize_action_args(normalized_args, action, strict_minimal=True)
        else:
            args = normalized_args

        if is_unified_corpus_tool:
            required_error = self._validate_unified_required_args(action=action, args=args)
            if required_error is not None:
                return self._error(
                    required_error["message"],
                    required_error["code"],
                    hint=required_error.get("hint"),
                    details=required_error.get("details"),
                )

        ctx = self._get_context_with_fallback(context)
        self._active_action = action
        self._active_request_id = self._extract_request_id(ctx)
        self._active_is_unified_tool = is_unified_corpus_tool
        self._active_args = dict(args) if isinstance(args, dict) else {}

        if ctx.get("db") is None:
            return self._error("데이터베이스 세션이 필요합니다.", "missing_db")

        user_id = coerce_uuid(ctx.get("user_id"))
        if user_id is None:
            return self._error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")

        action_db = ctx["db"]
        action_ctx = dict(ctx)
        action_ctx["db"] = action_db

        try:
            processor, processor_err = await self._resolve_active_processor(action_ctx, user_id)
            if processor_err:
                return self._error(processor_err, "processor_not_available")
            self._active_processor_id = str(processor.processor_id)

            checker = FilterChecker(action_db)
            has_corpus_filter = await checker.check_filter_enabled(processor, "corpus")
            if not has_corpus_filter:
                return self._error(
                    "현재 활성 프로세서에 corpus 필터가 비활성화되어 있어 corpus 도구를 사용할 수 없습니다.",
                    "corpus_filter_disabled",
                )

            # Subagent worker memory scope (server-owned contract in context):
            # every target of every action must live inside the worker's
            # namespace; list/search/audit default to it. Enforced here, once,
            # before any action owner runs (path, path lists, ids, prefixes).
            scoped = await self._confine_to_worker_memory_scope(
                ctx, action=action, args=args, db=action_db, user_id=user_id, processor=processor
            )
            if isinstance(scoped, dict) and scoped.get("success") is False:
                return scoped
            args = scoped

            if action == "corpus_write":
                return await self._write(args, action_db, user_id, processor)
            if action == "corpus_list":
                return await self._list(args, action_db, user_id, processor)
            if action == "corpus_read":
                return await self._read(args, action_db, user_id, processor)
            if action == "corpus_search":
                return await self._search(args, action_db, user_id, processor)

            if action == "corpus_audit":
                from kait_os_main.core.corpus.hygiene_audit import audit_corpus_hygiene

                audit_payload = await audit_corpus_hygiene(
                    action_db,
                    user_id=user_id,
                    processor_id=processor.processor_id,
                    max_findings=args.get("max_findings", 100),

                    path_prefix=args.get("path_prefix"),
                )
                return self._ok({"operation": "audit", **audit_payload})
            if action == "corpus_edit":
                return await self._edit(args, action_db, user_id, processor)
            if action == "corpus_move":
                return await self._move(args, action_db, user_id, processor)
            if action == "corpus_delete":
                return await self._delete(args, action_db, user_id, processor)
            if action == "corpus_context_projection":
                return await self._set_context_projection(args, action_db, user_id, processor)
            if action == "corpus_bulk":
                return await self._bulk(args, action_db, user_id, processor)

            available = ", ".join(ACTION_VERB_HINTS)
            return self._error(
                f"알 수 없는 action: {action}. 허용 action: {available}",
                "unknown_action",
            )
        except Exception as e:
            await self._safe_db_rollback(action_db, context=f"action={action}")
            if self._is_transaction_state_conflict(e):
                logger.warning("[CorpusManager] action '%s' failed by transaction state conflict: %s", action, e)
                return self._error(
                    "트랜잭션 상태 충돌로 처리되지 못했습니다. 잠시 뒤 다시 시도하세요.",
                    "transaction_state_conflict",
                )
            logger.error("[CorpusManager] action '%s' failed: %s", action, e, exc_info=True)
            # Provider exceptions can contain SQL parameters, private content,
            # credentials or local paths. Keep diagnostics in the operator log,
            # not in the public/model-facing error envelope.
            return self._error(
                "Corpus 작업 중 내부 오류가 발생했습니다. 진단 로그를 확인한 뒤 다시 시도하세요.",
                "internal_error",
            )

    async def _confine_to_worker_memory_scope(
        self, ctx: dict[str, Any], *, action: str, args: dict[str, Any], db, user_id: UUID, processor
    ) -> dict[str, Any]:
        # Plain-path guard FIRST: an ordinary (non-worker) corpus call must not
        # touch any subagent module. The worker modules and this handler can be
        # hot-reloaded at different times, so a worker-only import reached on
        # the plain path is a whole-tool outage (2026-09-09 incident).
        if not isinstance(ctx, dict) or ctx.get("subagent_worker") is None:
            return args
        from kait_os_main.core.agents.worker_memory import (
            WorkerMemoryScopeError,
            worker_memory_scope_from_context,
        )

        try:
            scope = worker_memory_scope_from_context(ctx)
        except Exception as exc:  # noqa: BLE001 - a malformed contract is a refusal, not a bypass
            return self._error(
                f"subagent worker memory scope could not be resolved: {exc}",
                "subagent_memory_scope_invalid",
            )
        if scope is None:
            return args

        async def _resolve_imprint_path(imprint_id: UUID) -> str | None:
            imprint, _err = await self._get_imprint_in_active_processor(db, user_id, processor.processor_id, imprint_id)
            if imprint is None:
                return None
            return self._extract_vfs_path_from_imprint(imprint)

        try:
            return await scope.enforce(action=action, args=args, resolve_imprint_path=_resolve_imprint_path)
        except WorkerMemoryScopeError as exc:
            return self._error(
                str(exc),
                exc.error_code,
                hint=f"이 워커의 메모리 네임스페이스는 {scope.namespace} 입니다. 그 아래 경로만 사용하세요.",
                details=exc.details,
            )

    async def _safe_db_commit(self, db, *, context: str = "") -> None:
        commit = getattr(db, "commit", None)
        if not callable(commit):
            return

        for attempt in range(2):
            try:
                await commit()
                return
            except Exception as exc:
                if attempt == 0 and self._is_transaction_state_conflict(exc):
                    logger.warning(
                        "[CorpusManager] DB commit state conflict (%s), retrying after micro-yield.",
                        context,
                    )
                    await asyncio.sleep(0)
                    continue
                raise

    async def _safe_db_flush(self, db, *, context: str = "") -> None:
        flush = getattr(db, "flush", None)
        if not callable(flush):
            return

        for attempt in range(2):
            try:
                await flush()
                return
            except Exception as exc:
                if attempt == 0 and self._is_transaction_state_conflict(exc):
                    logger.warning(
                        "[CorpusManager] DB flush state conflict (%s), retrying after micro-yield.",
                        context,
                    )
                    await asyncio.sleep(0)
                    continue
                raise

    async def _safe_db_rollback(self, db, *, context: str = "") -> bool:
        rollback = getattr(db, "rollback", None)
        if not callable(rollback):
            return False

        try:
            await rollback()
            return True
        except Exception as exc:
            if self._is_transaction_state_conflict(exc):
                logger.debug("[CorpusManager] rollback skipped due session state (%s): %s", context, exc)
                return False
            logger.warning("[CorpusManager] rollback failed (%s): %s", context, exc)
            return False

    def _is_transaction_state_conflict(self, exc: Exception) -> bool:
        if is_failed_transaction_error(exc):
            return True

        markers = (
            "method 'rollback()' can't be called here",
            "rollback() is already in progress",
            "session is already flushing",
            "already flushing",
            "is in progress and this would cause an unexpected state change",
            "sessiontransactionstate.closed",
            "unexpected state change",
        )

        queue: list[Exception] = [exc]
        seen: set[int] = set()
        while queue:
            current = queue.pop(0)
            if current is None or id(current) in seen:
                continue
            seen.add(id(current))

            message = str(current).strip().lower()
            if any(marker in message for marker in markers):
                return True

            nested = getattr(current, "orig", None)
            cause = getattr(current, "__cause__", None)
            context = getattr(current, "__context__", None)
            if isinstance(nested, Exception):
                queue.append(nested)
            if isinstance(cause, Exception):
                queue.append(cause)
            if isinstance(context, Exception):
                queue.append(context)

        return False
