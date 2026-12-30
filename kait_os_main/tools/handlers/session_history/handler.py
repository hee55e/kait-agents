from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import and_, or_, select, text

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.db_error_utils import is_failed_transaction_error
from kait_os_main.core.common.payload_sanitizer import sanitize_visible_payload
from kait_os_main.core.common.session_compaction_summary_prompt import (
    SESSION_COMPACTION_SUMMARY_PAYLOAD_KIND,
)
from kait_os_main.core.common.session_history_read_model import (
    extract_history_row_role,
    rows_belong_to_same_turn,
    should_include_preceding_user_boundary,
)
from kait_os_main.core.common.session_turn_search_projection import (
    SESSION_TURN_SEARCH_PROJECTION_CHAR_LIMITS,
)
from kait_os_main.crud.chat import crud_chat_session
from kait_os_main.db_models.models import ChatMessage
from kait_os_main.services.conversation.flow import publish_session_sync_event
from kait_os_main.utils.json_utils import safe_json_dumps

from ..base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)


class _CanonicalTurnRowLimitExceededError(RuntimeError):
    pass


class SessionHistoryHandler(BaseHandler):
    """Session history tools: candidate search plus authoritative read-by-id.

    The search path is a locator over the local FTS/trigram read model. The read
    path dereferences a search result back to authoritative chat history rows.
    """

    PROVIDER_TYPES = {"session_history"}
    CATEGORY = "context"

    _HISTORY_SCOPE_ALIASES: dict[str, str] = {
        "auto": "auto",
        "all": "auto",
        "mixed": "auto",
        "자동": "auto",
        "전체": "auto",
        "혼합": "auto",
        "body_only": "body_only",
        "content_only": "body_only",
        "text_only": "body_only",
        "body": "body_only",
        "본문": "body_only",
        "본문만": "body_only",
        "tools_only": "tools_only",
        "tool_only": "tools_only",
        "tools": "tools_only",
        "tool": "tools_only",
        "도구": "tools_only",
        "도구만": "tools_only",
    }
    _HISTORY_SCOPE_LABELS: dict[str, str] = {
        "auto": "자동(전체+도구)",
        "body_only": "본문만",
        "tools_only": "도구 기록만",
    }
    _SEARCH_FILTER_KEYS = {
        "target_ai_id",
        "session_scope",
        "session_id",
        "sender_type",
        "scope",
        "start_date",
        "end_date",
    }
    _SEARCH_OPTION_KEYS = {"sort_by", "context_window", "limit", "offset"}
    _READ_SCOPES = {"message", "turn", "turn_summary"}
    _READ_SCOPE_ALIASES: dict[str, str] = {
        "compact": "turn_summary",
        "compact_turn": "turn_summary",
        "summary": "turn_summary",
    }
    _INCLUDE_TOOLS = {"none", "summary", "full"}
    # Headroom left to the caller so a context-expansion overrun degrades to the
    # base rows instead of tripping the outer search timeout.
    _CONTEXT_EXPANSION_SAFETY_MARGIN_SECONDS = 1.0
    _DEFAULT_READ_MAX_CHARS = 12_000
    _MAX_READ_CHARS = 60_000
    _MAX_READ_CURSOR = 10_000_000
    _MAX_SESSION_NAME_CHARS = 255
    _MAX_SESSION_DESCRIPTION_CHARS = 4000
    # resume action: how many compaction boundaries to walk, and how much of each
    # closed slice to show. Bounded so one call stays cheap on a long session.
    _RESUME_DEFAULT_BOUNDARIES = 5
    _RESUME_MAX_BOUNDARIES = 20
    _RESUME_DEFAULT_TURNS_PER_BOUNDARY = 3
    _RESUME_MAX_TURNS_PER_BOUNDARY = 8
    _RESUME_TURN_PREVIEW_CHARS = 160
    _RESUME_ORIGIN_PREVIEW_CHARS = 400
    _KST = timezone(timedelta(hours=9))
    _TURN_QUERY_PAGE_ROWS = 80
    _MAX_TURN_ROWS = 10_000
    _SESSION_ACTION_FIELDS: dict[str, set[str]] = {
        "get_current": set(),
        "resume": {"session_id", "options"},
        "search_history": {"query", "filter", "session_id", "options"},
        "read_history": {"message_id", "session_id", "read_scope", "options"},
        "update_metadata": {"session_id", "name", "description"},
    }

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any],
        context: HandlerContext | None = None,
    ) -> str:
        args = self._unwrap_exact_public_request_envelope(args)
        ctx_dict = self._context_to_dict(context)
        tool_name = str(manual.get("name") or "")
        action = str(provider.get("action") or provider.get("handler") or provider.get("function") or tool_name).strip()
        normalized_action = action.lower()

        if normalized_action in {"session", "history", "session_history"} or tool_name == "session":
            return await self.execute_session_action(args=args, context=ctx_dict)
        if normalized_action in {"search", "search_history", "search_session_history"} or tool_name == "search_session_history":
            return await self.execute_search_session_history(args=args, context=ctx_dict)
        if normalized_action in {"read", "read_history", "read_session_history", "read_message", "read_turn"} or tool_name == "read_session_history":
            return await self.execute_read_session_history(args=args, context=ctx_dict)

        return f"[Session History] Unknown action: {action or '<empty>'}"

    _REQUEST_ENVELOPE_METADATA_KEYS = {
        "tool",
        "tool_name",
        "function",
        "function_name",
        "provider",
        "provider_name",
        "call_id",
        "tool_call_id",
    }

    @staticmethod
    def _session_action_error(message: str) -> str:
        return f"[Session] Error: {message}"

    @staticmethod
    def _unwrap_exact_public_request_envelope(args: dict[str, Any] | None) -> dict[str, Any]:
        """Accept the model-facing request envelope at direct handler boundaries.

        ToolExecutorRuntimeMixin is the common SSOT that unwraps action-union
        request envelopes for normal tool execution. Some developer-tool/live
        call paths can invoke this handler with the public callable payload
        already shaped as {"request": {...}}. Unwrap that public envelope when
        the only siblings are underscore-prefixed runtime/adaptive metadata or
        known runtime metadata keys such as tool/tool_call_id;
        mixed root+request public payloads remain fail-closed upstream so
        action-specific argument ownership does not split.
        """
        if not isinstance(args, dict):
            return {}
        request = args.get("request")
        if not isinstance(request, dict):
            return args
        sibling_keys = set(args.keys()) - {"request"}
        if sibling_keys and not all(
            str(key or "").startswith("_") or str(key or "") in SessionHistoryHandler._REQUEST_ENVELOPE_METADATA_KEYS
            for key in sibling_keys
        ):
            return args
        return dict(request)

    @classmethod
    def _normalize_session_action(cls, value: Any) -> str | None:
        action = str(value or "").strip().lower()
        if not action:
            return None
        aliases = {
            "current": "get_current",
            "get_current": "get_current",
            "current_session": "get_current",
            "status": "get_current",
            "info": "get_current",
            "search": "search_history",
            "search_history": "search_history",
            "search_session_history": "search_history",
            "resume": "resume",
            "before_compaction": "resume",
            "pre_compaction": "resume",
            "compaction_context": "resume",
            "recent": "resume",
            "brief": "resume",
            "read": "read_history",
            "read_history": "read_history",
            "read_session_history": "read_history",
            "update": "update_metadata",
            "update_metadata": "update_metadata",
            "rename": "update_metadata",
        }
        return aliases.get(action)

    @classmethod
    def primitive_for_session_action(cls, action: Any) -> str | None:
        canonical = cls._normalize_session_action(action)
        if canonical == "search_history":
            return "search_session_history"
        if canonical == "read_history":
            return "read_session_history"
        return None

    @classmethod
    def _is_omitted_session_branch_payload(cls, payload: Any, *, branch: str) -> bool:
        """Return True for auto-materialized sibling branch defaults.

        Structured tool-call surfaces can occasionally include both action branches
        even when the model selected only one action. That is a caller/schema
        materialization artifact, not a user request to execute both actions. Keep
        explicit non-empty sibling branches fail-closed, but ignore branches whose
        fields are only empty/default/placeholder values.
        """
        if payload is None:
            return True
        if not isinstance(payload, dict):
            return False

        if branch == "read_history":
            # `message_id` is the read authority key. Without it, sibling read
            # options such as include_tools/max_chars are inert defaults or stale
            # form residue and must not block the selected search action. Some
            # structured tool-call bridges materialize omitted UUID fields as the
            # nil UUID; treat that as omitted only for the unselected sibling.
            message_id = payload.get("message_id")
            if isinstance(message_id, str) and message_id.strip().lower() in {
                "00000000-0000-0000-0000-000000000000",
                "00000000000000000000000000000000",
            }:
                return True
            return cls._is_optional_noise_value(message_id)

        if branch == "search_history":
            # `query` is the search authority key. Without it, sibling filters or
            # pagination options cannot identify a search request and must not
            # block the selected read action.
            return cls._is_optional_noise_value(payload.get("query"))

        return False

    @classmethod
    def _extract_session_action_args(cls, args: dict[str, Any], *, action: str) -> str | dict[str, Any]:
        args = dict(args or {})
        selected_key = action
        other_keys = {
            "resume": ("search_history", "read_history", "update_metadata"),
            "search_history": ("read_history", "update_metadata", "resume"),
            "read_history": ("search_history", "update_metadata", "resume"),
            "update_metadata": ("search_history", "read_history", "resume"),
        }.get(action, ())

        for other_key in other_keys:
            if other_key not in args:
                continue
            other_payload = args.get(other_key)
            if other_key in {"search_history", "read_history"} and cls._is_omitted_session_branch_payload(
                other_payload,
                branch=other_key,
            ):
                continue
            return cls._session_action_error(
                f"action={action!r} must not include {other_key!r} payload. "
                "session(action=...) runs exactly one action."
            )

        nested = args.get(selected_key)
        if nested is not None:
            if not isinstance(nested, dict):
                return cls._session_action_error(f"{selected_key!r} payload must be an object.")
            return dict(nested)

        # Compatibility path for direct callers that pass primitive fields at the root.
        # The public manual stays compact and advertises the nested action payloads.
        args.pop("action", None)
        args.pop("search_history", None)
        args.pop("read_history", None)
        args.pop("update_metadata", None)
        args.pop("resume", None)
        return args

    async def execute_session_action(self, args: dict[str, Any], context: dict[str, Any] | None = None) -> str:
        """Compact session facade for context/history reads and bounded metadata updates."""
        args = self._unwrap_exact_public_request_envelope(args)
        action = self._normalize_session_action((args or {}).get("action"))
        if action is None:
            return self._session_action_error(
                "action must be one of get_current, resume, search_history, read_history, or update_metadata."
            )

        field_error = self._validate_session_action_fields(args or {}, action=action)
        if field_error:
            return field_error

        if action == "get_current":
            return await self._format_current_session_context(context=context)

        action_args = self._extract_session_action_args(args or {}, action=action)
        if isinstance(action_args, str):
            return action_args

        action_args = self._sanitize_session_facade_action_args(action=action, args=action_args)

        if action == "resume":
            return await self.execute_resume_session_context(args=action_args, context=context)
        if action == "search_history":
            return await self.execute_search_session_history(args=action_args, context=context)
        if action == "read_history":
            return await self.execute_read_session_history(args=action_args, context=context)
        if action == "update_metadata":
            return await self.execute_update_session_metadata(args=action_args, context=context)

        return self._session_action_error(
            "action must be one of get_current, resume, search_history, read_history, or update_metadata."
        )

    @classmethod
    def _validate_session_action_fields(cls, args: dict[str, Any], *, action: str) -> str | None:
        allowed_fields = {"action", *cls._SESSION_ACTION_FIELDS.get(action, set())}
        branch_fields = {"resume", "search_history", "read_history", "update_metadata"}
        selected_nested = args.get(action)
        if selected_nested is not None:
            for field in cls._SESSION_ACTION_FIELDS.get(action, set()):
                if field in args:
                    return cls._session_action_error(
                        f"action={action!r} must not combine its nested payload "
                        f"with flat field {field!r}."
                    )
        for field in args:
            if field in allowed_fields or str(field).startswith("_") or field in cls._REQUEST_ENVELOPE_METADATA_KEYS:
                continue
            if field in branch_fields and field in {action}:
                continue
            if field in {"resume", "search_history", "read_history"} and cls._is_omitted_session_branch_payload(
                args.get(field),
                branch=field,
            ):
                continue
            return cls._session_action_error(
                f"action={action!r} does not accept field {field!r}."
            )
        return None

    @staticmethod
    def _metadata_display_value(value: Any) -> str:
        if value is None:
            return "<unset>"
        normalized = str(value).strip()
        return normalized or "<unset>"

    async def _format_current_session_context(self, context: dict[str, Any] | None = None) -> str:
        context = context or {}
        raw_session_id = context.get("session_id")
        current_ai_id = context.get("current_ai_id") or context.get("ai_instance_id") or "<unavailable>"
        session_id: UUID | None = None
        try:
            session_id = self._coerce_explicit_uuid(raw_session_id)
        except (TypeError, ValueError, AttributeError):
            session_id = None

        name: Any = None
        description: Any = None
        metadata_available = False
        db = context.get("db")
        user_id = context.get("user_id")
        if db is not None and session_id is not None and user_id is not None:
            try:
                session = await crud_chat_session.get_session(db, session_id)
            except Exception as exc:
                if self._is_database_error(exc) or is_failed_transaction_error(exc):
                    recovered = await self._safe_db_rollback(db)
                    if not recovered:
                        raise
                    logger.warning("[Session] Recovered metadata lookup transaction via rollback")
                logger.warning("[Session] Failed to load current metadata", exc_info=True)
            else:
                if session is not None and str(getattr(session, "user_id", "")) == str(user_id):
                    metadata_available = True
                    current_ai_id = getattr(session, "ai_instance_id", None) or current_ai_id
                    name = getattr(session, "name", None)
                    description = getattr(session, "summary", None)

        metadata_status = "available" if metadata_available else "unavailable"
        if not metadata_available:
            name = "<unavailable>"
            description = "<unavailable>"

        return "\n".join([
            "Session context",
            f"Current Session ID: {session_id or raw_session_id or '<unavailable>'}",
            f"Current AI ID: {current_ai_id}",
            f"Session Metadata Status: {metadata_status}",
            f"Session Name: {self._metadata_display_value(name)}",
            f"Session Description: {self._metadata_display_value(description)}",
            "Role: inspect persisted history or update bounded metadata for the current or copied session.",
            "Actions:",
            "- get_current: show current session boundary and owned metadata.",
            "- resume: report what this session was doing before each compaction boundary, "
            "most recent first, plus the origin request. Use this instead of guessing a "
            "search keyword when the question is what we were doing or where we left off.",
            "- search_history: locate past messages/turns by keyword; returns copy-safe Message ID and read_hint.",
            "- read_history: read an exact message or canonical turn by copied Message ID.",
            "- update_metadata: update session name and/or description; defaults to the current session.",
            "Non-goals: session create/delete, runtime interrupt, compaction execution, and history rewrite.",
        ])

    @staticmethod
    def _context_to_dict(context: HandlerContext | None) -> dict[str, Any] | None:
        if context is None:
            return None
        ctx_dict: dict[str, Any] = {
            "db": context.db,
            "user_id": context.user_id,
            "current_ai_id": context.ai_instance_id,
            "session_id": context.session_id,
            "ai_instance_id": context.ai_instance_id,
        }
        extras = context.extras if isinstance(context.extras, dict) else {}
        for key in ("execution_id", "trace_id", "request_id"):
            if extras.get(key):
                ctx_dict[key] = str(extras[key])
        return ctx_dict

    @classmethod
    def _is_current_placeholder_id(cls, value: Any) -> bool:
        """Return True for facade-emitted current-context ID sentinels.

        The session(action=...) facade is dispatch-only: callers should omit
        exact-ID filters unless they copied a full UUID from search results.
        Some structured tool-call forms materialize current-scope controls as
        literal strings such as ':current'. Those strings are not primitive UUID
        inputs; they mean "let the selected current_session/current_ai scope and
        runtime context decide" and must be stripped before primitive validation.
        """
        if value is None or not isinstance(value, str):
            return False
        normalized = value.strip().lower()
        if not normalized:
            return False
        placeholders = {
            "current",
            ":current",
            "current:",
            "<current>",
            "__current__",
            "current_session",
            ":current_session",
            "current_session:",
            "<current_session>",
            "__current_session__",
            "active_session",
            ":active_session",
            "this_session",
            ":this_session",
            "current_ai",
            ":current_ai",
            "current_ai:",
            "<current_ai>",
            "__current_ai__",
            "self",
            ":self",
            "me",
            ":me",
        }
        return normalized in placeholders

    @classmethod
    def _sanitize_session_facade_action_args(cls, *, action: str, args: dict[str, Any]) -> dict[str, Any]:
        """Remove facade-only placeholder IDs before dispatching primitives.

        Primitive tools still own exact UUID validation. This wrapper only strips
        optional placeholder IDs introduced by the compressed session facade so a
        valid current_session/current_ai search does not fail on ':current'.
        """
        sanitized = dict(args or {})
        if action == "search_history":
            if cls._is_current_placeholder_id(sanitized.get("session_id")):
                sanitized["session_id"] = None
            if cls._is_current_placeholder_id(sanitized.get("target_ai_id")):
                sanitized["target_ai_id"] = None
            filter_args = sanitized.get("filter")
            if isinstance(filter_args, dict):
                filter_args = dict(filter_args)
                if cls._is_current_placeholder_id(filter_args.get("session_id")):
                    filter_args["session_id"] = None
                if cls._is_current_placeholder_id(filter_args.get("target_ai_id")):
                    filter_args["target_ai_id"] = None
                sanitized["filter"] = filter_args
        elif action == "read_history":
            # session_id is an optional read boundary. A facade placeholder means
            # no extra boundary; message_id remains exact and is never pruned here.
            if cls._is_current_placeholder_id(sanitized.get("session_id")):
                sanitized["session_id"] = None
        elif action == "resume":
            # resume defaults to the current session; a placeholder is not an ID.
            if cls._is_current_placeholder_id(sanitized.get("session_id")):
                sanitized["session_id"] = None
        return sanitized

    @classmethod
    def _normalize_metadata_text(
        cls,
        value: Any,
        *,
        field: str,
        maximum: int,
    ) -> tuple[str | None, str | None]:
        if value is None:
            return None, None
        if not isinstance(value, str):
            return None, cls._session_action_error(f"{field} must be a string.")
        normalized = value.strip()
        if not normalized:
            return None, cls._session_action_error(f"{field} must not be blank.")
        if len(normalized) > maximum:
            return None, cls._session_action_error(f"{field} must be at most {maximum} characters.")
        return normalized, None

    async def execute_update_session_metadata(
        self,
        args: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> str:
        if not context:
            return self._session_action_error("update_metadata requires db, user_id, and a current or explicit session_id.")
        db = context.get("db")
        user_id = context.get("user_id")
        if not db:
            return self._session_action_error("update_metadata requires a database session.")
        if not user_id:
            return self._session_action_error("update_metadata requires the current user ID.")

        raw_session_id = args.get("session_id")
        if raw_session_id is None or self._is_current_placeholder_id(raw_session_id):
            raw_session_id = context.get("session_id")
        try:
            session_id = self._coerce_explicit_uuid(raw_session_id)
        except (TypeError, ValueError, AttributeError):
            return self._session_action_error("session_id must be a full Session ID UUID if provided.")
        if session_id is None:
            return self._session_action_error(
                "update_metadata needs a current session in context or an explicit session_id."
            )

        has_name = "name" in args and args.get("name") is not None
        has_description = "description" in args and args.get("description") is not None
        if not has_name and not has_description:
            return self._session_action_error("update_metadata requires name and/or description.")

        name, error = self._normalize_metadata_text(
            args.get("name"),
            field="name",
            maximum=self._MAX_SESSION_NAME_CHARS,
        )
        if error:
            return error
        description, error = self._normalize_metadata_text(
            args.get("description"),
            field="description",
            maximum=self._MAX_SESSION_DESCRIPTION_CHARS,
        )
        if error:
            return error

        try:
            session = await crud_chat_session.get_session(db, session_id)
            if session is None or str(getattr(session, "user_id", "")) != str(user_id):
                return self._session_action_error("session not found.")

            updated = await crud_chat_session.upsert_session(
                db=db,
                session_id=session_id,
                user_id=session.user_id,
                ai_instance_id=session.ai_instance_id,
                name=name,
                summary=description,
                overwrite_name=has_name,
                overwrite_summary=has_description,
            )
            await db.commit()
            await publish_session_sync_event(
                db,
                session.user_id,
                session_id,
                logger,
                source="session_tool_metadata_update",
                ai_instance_id=session.ai_instance_id,
            )
        except Exception as exc:
            recovered = await self._safe_db_rollback(db)
            if not recovered:
                raise
            logger.error("[Session] Failed to update session metadata: %s", exc, exc_info=True)
            return self._session_action_error("failed to update session metadata. Please try again.")

        changed = []
        if has_name:
            changed.append("name")
        if has_description:
            changed.append("description")
        return "\n".join([
            "Session metadata updated",
            f"Session ID: {updated.session_id}",
            f"Changed: {', '.join(changed)}",
        ])

    # ------------------------------------------------------------------
    # Search path
    # ------------------------------------------------------------------
    @staticmethod
    def _is_optional_noise_value(value: Any) -> bool:
        if value is None:
            return True
        if not isinstance(value, str):
            return False
        normalized = value.strip().lower()
        nullish_values = {
            "",
            ".",
            "-",
            "—",
            ".*",
            "<uuid>",
            "<session_id>",
            "<target_ai_id>",
            "session_id",
            "target_ai_id",
            "null",
            "none",
            "nil",
            "undefined",
            "omitted",
            "/omitted/",
            "<omitted>",
            "__omitted__",
            "n/a",
            "na",
        }
        if normalized in nullish_values:
            return True
        # Some structured/native tool-call bridges can serialize omitted optional
        # values as regex/wildcard-ish placeholders (for example '.*') or as
        # colon-prefixed/suffixed null sentinels (for example ':null').
        # Treat only nullish/placeholder payloads as omitted; arbitrary ':foo'
        # still reaches the UUID validator and remains an explicit invalid value.
        if normalized.startswith(":") and normalized[1:] in nullish_values:
            return True
        if normalized.endswith(":") and normalized[:-1] in nullish_values:
            return True
        return normalized in {
            # Structured tool forms can materialize non-user placeholder labels
            # into optional fields. Treat these as omitted so search_history can
            # keep its default current-session/current-ai scope instead of
            # failing UUID validation before the user provides a real copied ID.
            "request",
            "result",
            "response",
            "structured result captured",
        }

    @classmethod
    def _normalize_search_args(cls, raw_args: dict[str, Any] | None) -> dict[str, Any]:
        """Normalize the public root/filter/options search controls.

        The public schema owns exact session selection at root session_id and
        groups the remaining search controls under filter/options. Legacy nested
        filter.session_id and older root controls remain accepted before
        validation. Optional placeholder noise is pruned so generated calls like
        session_id='.' do not block the default scope path.
        """
        args = dict(raw_args or {})
        filter_args = args.get("filter") if isinstance(args.get("filter"), dict) else {}
        options_args = args.get("options") if isinstance(args.get("options"), dict) else {}

        for key in cls._SEARCH_FILTER_KEYS:
            if key in filter_args:
                args[key] = filter_args.get(key)
        for key in cls._SEARCH_OPTION_KEYS:
            if key in options_args:
                args[key] = options_args.get(key)

        content_scope = filter_args.get("content_scope")
        if cls._is_optional_noise_value(content_scope):
            content_scope = args.get("content_scope")
        if not cls._is_optional_noise_value(content_scope):
            args["scope"] = content_scope
        args.pop("content_scope", None)

        for key in cls._SEARCH_FILTER_KEYS:
            if cls._is_optional_noise_value(args.get(key)):
                args[key] = None
        for key in cls._SEARCH_OPTION_KEYS:
            if key in args and cls._is_optional_noise_value(args.get(key)):
                args.pop(key, None)
        return args

    @classmethod
    def _normalize_history_scope(cls, raw_scope: Any) -> str:
        normalized = str(raw_scope or "auto").strip().lower()
        return cls._HISTORY_SCOPE_ALIASES.get(normalized, "auto")

    @classmethod
    def _describe_history_scope(cls, normalized_scope: str) -> str:
        return cls._HISTORY_SCOPE_LABELS.get(normalized_scope, "자동(전체+도구)")

    @classmethod
    def _resolve_session_search_scope(
        cls,
        *,
        args: dict[str, Any],
        current_ai_id: Any,
        context_session_id: Any,
    ) -> dict[str, Any]:
        target_ai_id_arg = str(args.get("target_ai_id") or "").strip()
        session_id_arg = args.get("session_id")
        session_scope_arg = str(args.get("session_scope") or "").strip().lower()

        resolved_session_id = session_id_arg or context_session_id
        resolved_scope = session_scope_arg or "current_session"

        if resolved_scope not in {"current_session", "session", "current_ai", "ai", "all"}:
            resolved_scope = "current_session"

        if target_ai_id_arg:
            if target_ai_id_arg.lower() in {"all", "global", "*"}:
                resolved_scope = "all"
            else:
                resolved_scope = "ai"

        if session_id_arg:
            resolved_scope = "session"

        if resolved_scope in {"current_session", "session"}:
            session_id = resolved_session_id
            ai_instance_id = None
            if session_id is None:
                resolved_scope = "current_ai"
            else:
                return {
                    "resolved_scope": resolved_scope,
                    "ai_instance_id": ai_instance_id,
                    "session_id": session_id,
                    "scope_desc": f"세션 {str(session_id)[:8]}...",
                }

        if resolved_scope == "ai" and not target_ai_id_arg:
            resolved_scope = "current_ai"

        if resolved_scope in {"current_ai", "ai"}:
            ai_instance_id = target_ai_id_arg if resolved_scope == "ai" else current_ai_id
            return {
                "resolved_scope": resolved_scope,
                "ai_instance_id": ai_instance_id,
                "session_id": None,
                "scope_desc": "현재 AI" if resolved_scope == "current_ai" else f"AI {str(ai_instance_id)[:8]}...",
            }

        return {
            "resolved_scope": "all",
            "ai_instance_id": None,
            "session_id": None,
            "scope_desc": "전체 AI",
        }

    @classmethod
    def _build_history_no_result_guidance(
        cls,
        *,
        scope: str,
        sender_type: Any,
        session_scope: Any,
        session_id: Any,
        target_ai_id: Any,
    ) -> list[str]:
        guidance: list[str] = []

        if scope == "tools_only":
            guidance.append("힌트: tool 로그가 비어 있을 수 있습니다. scope='auto'로 다시 검색해보세요.")
        elif scope == "body_only":
            guidance.append("힌트: 본문만 검색 중입니다. tool 기록도 보려면 scope='auto'를 사용하세요.")
        else:
            guidance.append("힌트: 결과가 없으면 scope='body_only' 또는 scope='tools_only'로 범위를 좁혀보세요.")

        if sender_type:
            guidance.append("힌트: sender_type 필터를 제거하면 더 많은 결과가 나올 수 있습니다.")

        normalized_session_scope = str(session_scope or "").strip().lower()
        target_ai_id_text = str(target_ai_id or "").strip().lower()
        has_explicit_scope = bool(normalized_session_scope or session_id or target_ai_id_text)
        if not has_explicit_scope:
            guidance.append("힌트: 기본값은 current_session 입니다. 더 넓게 찾으려면 session_scope='current_ai' 또는 'all'을 시도하세요.")
        elif normalized_session_scope in {"current_session", "session"} or session_id:
            guidance.append("힌트: session_scope='current_ai' 또는 'all'로 넓히면 다른 대화에서도 찾을 수 있습니다.")

        return guidance

    @staticmethod
    def _parse_history_timestamp(value: Any) -> datetime | None:
        parsed: datetime | None = None
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str):
            candidate = value.strip()
            if not candidate:
                return None
            if candidate.endswith("Z"):
                candidate = candidate[:-1] + "+00:00"
            try:
                parsed = datetime.fromisoformat(candidate)
            except ValueError:
                return None
        if parsed is None:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)

    @staticmethod
    def _parse_history_date_bound(value: Any) -> date | datetime | None:
        if value in (None, ""):
            return None
        if isinstance(value, datetime):
            return value
        if isinstance(value, date):
            return value
        normalized = str(value).strip()
        if not normalized:
            return None
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"
        if "T" in normalized or ":" in normalized:
            try:
                return datetime.fromisoformat(normalized)
            except ValueError:
                return None
        try:
            return date.fromisoformat(normalized)
        except ValueError:
            try:
                return datetime.fromisoformat(normalized)
            except ValueError:
                return None

    @classmethod
    def _coerce_explicit_uuid(cls, value: Any) -> UUID | None:
        if cls._is_optional_noise_value(value):
            return None
        if isinstance(value, UUID):
            return value
        candidate = str(value).strip()
        return UUID(candidate)

    @classmethod
    def _validate_session_search_identifiers(cls, args: dict[str, Any]) -> str | None:
        try:
            cls._coerce_explicit_uuid(args.get("session_id"))
        except (TypeError, ValueError, AttributeError):
            return (
                "[Session Search] Error: invalid session_id. "
                "session_id must be a full UUID copied from a search result's Session ID. "
                "If you do not have one, omit session_id and use "
                "session_scope='current_session', 'current_ai', or 'all'."
            )

        target_ai_id = str(args.get("target_ai_id") or "").strip()
        if target_ai_id and target_ai_id.lower() not in {"all", "global", "*"}:
            try:
                cls._coerce_explicit_uuid(target_ai_id)
            except (TypeError, ValueError, AttributeError):
                return (
                    "[Session Search] Error: invalid target_ai_id. "
                    "target_ai_id must be a full UUID copied from a search result's AI ID. "
                    "To search every AI, omit target_ai_id and use session_scope='all'. "
                    "If you do not have a copied AI ID, omit target_ai_id and use "
                    "session_scope='current_ai' or 'all'."
                )
        return None

    @staticmethod
    def _history_bound_sort_key(value: date | datetime) -> date:
        if isinstance(value, datetime):
            if value.tzinfo is not None:
                return value.astimezone(UTC).date()
            return value.date()
        return value

    @classmethod
    def _validate_history_date_range(
        cls,
        *,
        start_date: date | datetime | None,
        end_date: date | datetime | None,
    ) -> str | None:
        if start_date is not None and end_date is not None and cls._history_bound_sort_key(start_date) > cls._history_bound_sort_key(end_date):
            return "[Session Search] Error: invalid date range. start_date must be on or before end_date."
        return None

    @staticmethod
    def _coerce_search_int_arg(
        args: dict[str, Any],
        name: str,
        *,
        default: int,
        minimum: int,
        maximum: int,
    ) -> tuple[int | None, str | None]:
        raw_value = args.get(name, default)
        if raw_value in (None, ""):
            value = default
        else:
            try:
                # Keep integral-string compatibility for legacy callers, but
                # never reinterpret bools or truncate fractional pagination.
                if isinstance(raw_value, bool) or not isinstance(raw_value, (int, str)):
                    raise ValueError("pagination requires an integer")
                value = int(raw_value)
            except (TypeError, ValueError):
                return None, (
                    f"[Session Search] Error: invalid {name}. "
                    f"Use an integer between {minimum} and {maximum}."
                )
        if value < minimum or value > maximum:
            return None, (
                f"[Session Search] Error: invalid {name}. "
                f"Use an integer between {minimum} and {maximum}."
            )
        return value, None

    @staticmethod
    def _mark_context_expansion_skipped(
        completeness: dict[str, Any] | None,
        *,
        reason: str,
    ) -> dict[str, Any]:
        """Record that neighbouring-message expansion was dropped, not the search.

        Kept as a separate key so it never overwrites the projection/legacy
        ``status`` the search itself reported.
        """

        merged = dict(completeness or {})
        merged["context_window_expansion"] = reason
        return merged

    @staticmethod
    def _session_search_timeout_seconds() -> float:
        raw_value = os.getenv("KAIT_SESSION_SEARCH_TIMEOUT_SECONDS", "15")
        try:
            timeout_seconds = float(raw_value)
        except (TypeError, ValueError):
            timeout_seconds = 15.0
        return max(1.0, min(120.0, timeout_seconds))

    @classmethod
    def _describe_exception_for_log(cls, exc: BaseException) -> dict[str, Any]:
        sqlstate = None
        pgcode = None
        for item in cls._iter_session_search_exceptions(exc):
            sqlstate = sqlstate or getattr(item, "sqlstate", None) or getattr(getattr(item, "orig", None), "sqlstate", None)
            pgcode = pgcode or getattr(item, "pgcode", None) or getattr(getattr(item, "orig", None), "pgcode", None)
        return {
            "exc_type": exc.__class__.__name__,
            "sqlstate": sqlstate if isinstance(sqlstate, str) and re.fullmatch(r"[A-Z0-9]{5}", sqlstate) else None,
            "pgcode": pgcode if isinstance(pgcode, str) and re.fullmatch(r"[A-Z0-9]{5}", pgcode) else None,
        }

    @staticmethod
    def _iter_session_search_exceptions(exc: BaseException):
        current: BaseException | None = exc
        seen: set[int] = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            yield current
            current = current.__cause__ or current.__context__

    @classmethod
    def _is_session_search_timeout(cls, exc: BaseException) -> bool:
        if isinstance(exc, TimeoutError):
            return True
        for item in cls._iter_session_search_exceptions(exc):
            sqlstate = str(getattr(item, "sqlstate", "") or getattr(item, "pgcode", "") or "")
            message = str(item).lower()
            if sqlstate in {"57014", "55p03"}:
                return True
            if "timeout" in message or "timed out" in message or "canceling statement" in message:
                return True
        return False

    @classmethod
    def _is_database_error(cls, exc: BaseException) -> bool:
        for item in cls._iter_session_search_exceptions(exc):
            if getattr(item, "sqlstate", None) or getattr(item, "pgcode", None):
                return True
            module = item.__class__.__module__.lower()
            message = str(item).lower()
            if "sqlalchemy" in module or "asyncpg" in module or "psycopg" in module:
                return True
            if "transaction" in message or "connection" in message:
                return True
        return False

    @classmethod
    def _sanitize_session_search_error(cls, exc: BaseException) -> str:
        if cls._is_session_search_timeout(exc):
            return (
                "[Session Search] Error: search timed out. "
                "Please narrow the scope or date range and try again."
            )
        if cls._is_database_error(exc) or is_failed_transaction_error(exc):
            return (
                "[Session Search] Error: search failed while querying conversation history. "
                "Please try a narrower scope or date range."
            )
        return "[Session Search] Error: internal search error. Please try again."

    @staticmethod
    async def _safe_db_rollback(db: Any) -> bool:
        rollback = getattr(db, "rollback", None)
        if not callable(rollback):
            return False
        try:
            result = rollback()
            if hasattr(result, "__await__"):
                await result
            return True
        except Exception:
            logger.debug("[Session History] Failed to rollback DB session")
            return False

    @classmethod
    async def _recover_context_expansion_db(
        cls,
        db: Any,
        *,
        reason: str,
    ) -> bool:
        """Restore the operation session after optional enrichment cancellation/failure.

        Context expansion owns this recovery boundary. A transient rollback failure
        gets one bounded retry so already-materialized base rows can still be
        returned. Returning False means both attempts failed; the caller must
        propagate the original expansion exception to ToolExecutor without asking
        the outer session-search handler to perform a third rollback.
        """

        for attempt in (1, 2):
            if await cls._safe_db_rollback(db):
                if attempt == 2:
                    logger.warning(
                        "[Session Search] Context expansion DB recovery succeeded on retry (%s)",
                        reason,
                    )
                return True
            logger.warning(
                "[Session Search] Context expansion DB recovery attempt %d/2 failed (%s)",
                attempt,
                reason,
            )
        return False

    def _resume_time_label(self, value: Any) -> str:
        """Render a stored UTC timestamp in the Owner's local clock."""
        if value is None:
            return "?"
        try:
            if getattr(value, "tzinfo", None) is None:
                value = value.replace(tzinfo=UTC)
            return value.astimezone(self._KST).strftime("%m-%d %H:%M")
        except (AttributeError, ValueError, OverflowError):
            return "?"

    async def execute_resume_session_context(
        self,
        args: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> str:
        """Report what the session was doing before its compaction boundaries.

        Keyword search cannot answer "what was I doing before compaction". The
        closed slice never contains the word "compaction", so a query for it
        jumps from the previous mention straight to the compaction turn and
        silently drops the work in between. Compaction boundaries are persisted
        rows, so the time axis is the authoritative locator: find the boundary,
        then read the slice immediately before it. No keyword guess, no shell.
        """
        args = self._unwrap_exact_public_request_envelope(args)
        if not context:
            return "[Session Resume] Context required (db, user_id)"
        db = context.get("db")
        user_id = context.get("user_id")
        if not db:
            return "[Session Resume] Database session required"
        if not user_id:
            return "[Session Resume] User ID required for security"

        raw_session_id = args.get("session_id") or context.get("session_id")
        try:
            session_id = self._coerce_explicit_uuid(raw_session_id)
        except (TypeError, ValueError, AttributeError):
            return f"[Session Resume] Error: invalid session_id: {raw_session_id!r}"
        if session_id is None:
            return "[Session Resume] Error: session_id is required and the current session is unavailable."

        options = args.get("options") if isinstance(args.get("options"), dict) else {}
        boundary_limit, validation_error = self._coerce_search_int_arg(
            options,
            "boundaries",
            default=self._RESUME_DEFAULT_BOUNDARIES,
            minimum=1,
            maximum=self._RESUME_MAX_BOUNDARIES,
        )
        if validation_error:
            return validation_error
        turns_per_boundary, validation_error = self._coerce_search_int_arg(
            options,
            "turns_per_boundary",
            default=self._RESUME_DEFAULT_TURNS_PER_BOUNDARY,
            minimum=1,
            maximum=self._RESUME_MAX_TURNS_PER_BOUNDARY,
        )
        if validation_error:
            return validation_error
        assert boundary_limit is not None and turns_per_boundary is not None

        # The model declares a generic JSON column, so SQLAlchemy infers jsonb for
        # both sides of `->>` and PostgreSQL has no text = jsonb operator. Express
        # the metadata predicates as raw SQL so the key and value stay text.
        is_boundary = text(
            "message_metadata->>'payload_kind' = :resume_payload_kind"
        ).bindparams(resume_payload_kind=SESSION_COMPACTION_SUMMARY_PAYLOAD_KIND)
        is_not_boundary = text(
            "coalesce(message_metadata->>'payload_kind', '') <> :resume_payload_kind"
        ).bindparams(resume_payload_kind=SESSION_COMPACTION_SUMMARY_PAYLOAD_KIND)
        # A user row is not automatically an Owner turn. Runtime notices (shell
        # terminal continuations, restart supervisor injections) are persisted with
        # sender_type='user' and would otherwise read as the Owner's own words.
        # Provenance decides, not the text: is_meta marks runtime envelopes, and
        # actor.kind names the author. Legacy rows without an actor stay owner.
        is_owner_input = text(
            "coalesce(message_metadata->>'is_meta', 'false') <> 'true' "
            "and coalesce(message_metadata->'actor'->>'kind', 'owner_user') = 'owner_user'"
        )
        boundary_rows = (
            await db.execute(
                select(
                    ChatMessage.message_order,
                    ChatMessage.message_metadata,
                    ChatMessage.timestamp,
                )
                .where(
                    ChatMessage.session_id == session_id,
                    ChatMessage.user_id == user_id,
                    is_boundary,
                )
                .order_by(ChatMessage.message_order.asc())
            )
        ).all()

        boundaries: list[tuple[int, int, Any]] = []
        for order, metadata, timestamp in boundary_rows:
            cutoff_raw = metadata.get("session_compaction_cutoff_order") if isinstance(metadata, dict) else None
            try:
                cutoff = int(cutoff_raw)
            except (TypeError, ValueError):
                cutoff = int(order or 0)
            boundaries.append((int(order or 0), cutoff, timestamp))
        boundary_orders = {order for order, _, _ in boundaries}

        origin_row = (
            await db.execute(
                select(
                    ChatMessage.message_id,
                    ChatMessage.message_order,
                    ChatMessage.content,
                    ChatMessage.timestamp,
                )
                .where(
                    ChatMessage.session_id == session_id,
                    ChatMessage.user_id == user_id,
                    ChatMessage.sender_type == "user",
                    is_not_boundary,
                    is_owner_input,
                )
                .order_by(ChatMessage.message_order.asc())
                .limit(1)
            )
        ).first()

        turn_columns = (
            ChatMessage.message_id,
            ChatMessage.message_order,
            ChatMessage.content,
            ChatMessage.timestamp,
        )
        selected = boundaries[-boundary_limit:]
        slices: list[tuple[tuple[int, int, Any], list[Any]]] = []
        if selected:
            first_index = len(boundaries) - len(selected)
            lower_bound = boundaries[first_index - 1][1] if first_index > 0 else -1
            upper_bound = selected[-1][1]
            turn_rows = (
                await db.execute(
                    select(*turn_columns)
                    .where(
                        ChatMessage.session_id == session_id,
                        ChatMessage.user_id == user_id,
                        ChatMessage.sender_type == "user",
                        is_owner_input,
                        ChatMessage.message_order > lower_bound,
                        ChatMessage.message_order < upper_bound,
                    )
                    .order_by(ChatMessage.message_order.asc())
                )
            ).all()
            real_turns = [row for row in turn_rows if int(row[1] or 0) not in boundary_orders]
            for boundary in selected:
                slice_lower = -1
                for candidate in boundaries:
                    if candidate[0] == boundary[0]:
                        break
                    slice_lower = candidate[1]
                slice_turns = [
                    row for row in real_turns if slice_lower < int(row[1] or 0) < boundary[1]
                ]
                slices.append((boundary, slice_turns))
        else:
            recent_rows = (
                await db.execute(
                    select(*turn_columns)
                    .where(
                        ChatMessage.session_id == session_id,
                        ChatMessage.user_id == user_id,
                        ChatMessage.sender_type == "user",
                        is_owner_input,
                    )
                    .order_by(ChatMessage.message_order.desc())
                    .limit(turns_per_boundary)
                )
            ).all()
            slices.append(((0, -1, None), list(reversed(recent_rows))))

        lines: list[str] = [
            "[Session Resume] "
            f"session={str(session_id)[:8]} boundaries_found={len(boundaries)} "
            f"shown={len(selected) if selected else 0} "
            f"mode={'compaction_slices' if selected else 'recent_turns'} "
            "authority=owner_input_only"
        ]
        if origin_row is not None:
            lines.append(
                f"Origin request (first user turn, {self._resume_time_label(origin_row[3])}):"
            )
            lines.append(
                "  "
                + self._one_line_preview(
                    extract_text(origin_row[2]), limit=self._RESUME_ORIGIN_PREVIEW_CHARS
                )
            )
            lines.append(f"  id={origin_row[0]}")
        else:
            lines.append("Origin request: <no user turn persisted>")

        if selected:
            lines.append("")
            lines.append(
                "Compaction boundaries, most recent first. Each slice is the work "
                "closed by that compaction:"
            )
            for index, (boundary, slice_turns) in enumerate(reversed(slices), start=1):
                order, cutoff, timestamp = boundary
                total = len(slice_turns)
                lines.append(
                    f"#{index} boundary {self._resume_time_label(timestamp)} "
                    f"order={order} cutoff={cutoff} slice_user_turns={total}"
                )
                if not total:
                    lines.append("   <no owner turn in this slice>")
                    continue
                # Head and tail, not just the tail: a slice is one work block, so
                # its opening turn names the task and its last turns show where it
                # stopped. Keeping only the tail silently dropped the work itself.
                if total <= turns_per_boundary * 2:
                    shown: list[Any] = list(slice_turns)
                    omitted = 0
                else:
                    shown = list(slice_turns[:turns_per_boundary]) + list(slice_turns[-turns_per_boundary:])
                    omitted = total - len(shown)
                head_count = len(shown) - min(turns_per_boundary, total) if omitted else 0
                for position, row in enumerate(shown):
                    if omitted and position == head_count:
                        lines.append(f"   … {omitted} turn(s) omitted …")
                    lines.append(
                        f"   - {self._resume_time_label(row[3])} [o={row[1]}] "
                        + self._one_line_preview(
                            extract_text(row[2]), limit=self._RESUME_TURN_PREVIEW_CHARS
                        )
                    )
                    lines.append(f"     id={row[0]}")
        else:
            lines.append("")
            lines.append(
                "No compaction boundary in this session. Most recent owner turns:"
            )
            for row in slices[0][1]:
                lines.append(
                    f"   - {self._resume_time_label(row[3])} [o={row[1]}] "
                    + self._one_line_preview(
                        extract_text(row[2]), limit=self._RESUME_TURN_PREVIEW_CHARS
                    )
                )
                lines.append(f"     id={row[0]}")

        lines.append("")
        lines.append(
            "Next: read_history(message_id=<id>, read_scope='turn') for exact evidence. "
            "search_history is keyword-only and will skip these slices unless the "
            "keyword happens to occur inside them."
        )
        return "\n".join(lines)

    async def execute_search_session_history(self, args: dict[str, Any], context: dict[str, Any] | None = None) -> str:
        """Search session history. Default scope is current_session / 현재 세션."""
        args = self._unwrap_exact_public_request_envelope(args)
        db = None
        use_nested_tx = False
        context_expansion_recovery_owned = False
        context_expansion_recovery_exhausted = False
        try:
            args = self._normalize_search_args(args)
            query = str(args.get("query", "")).strip()
            if not query:
                return (
                    "[Session Search] Error: query is required. "
                    "Provide a keyword to search, for example query='PostgreSQL error'."
                )

            if not context:
                return "[Session Search] Context required (db, user_id)"

            db = context.get("db")
            user_id = context.get("user_id")
            current_ai_id = context.get("current_ai_id")

            if not db:
                return "[Session Search] Database session required"
            if not user_id:
                return "[Session Search] User ID required for security"

            validation_error = self._validate_session_search_identifiers(args)
            if validation_error:
                return validation_error

            sender_type = args.get("sender_type")
            scope = self._normalize_history_scope(args.get("scope"))
            start_date_raw = args.get("start_date")
            end_date_raw = args.get("end_date")
            start_date = self._parse_history_date_bound(start_date_raw)
            end_date = self._parse_history_date_bound(end_date_raw)
            if start_date_raw not in (None, "") and start_date is None:
                return f"[Session Search] Error: invalid start_date format: {start_date_raw!r}"
            if end_date_raw not in (None, "") and end_date is None:
                return f"[Session Search] Error: invalid end_date format: {end_date_raw!r}"
            date_range_error = self._validate_history_date_range(start_date=start_date, end_date=end_date)
            if date_range_error:
                return date_range_error
            sort_by = args.get("sort_by", "relevance")
            context_window, validation_error = self._coerce_search_int_arg(
                args, "context_window", default=0, minimum=0, maximum=5
            )
            if validation_error:
                return validation_error
            limit, validation_error = self._coerce_search_int_arg(
                args, "limit", default=10, minimum=1, maximum=50
            )
            if validation_error:
                return validation_error
            offset, validation_error = self._coerce_search_int_arg(
                args, "offset", default=0, minimum=0, maximum=10_000
            )
            if validation_error:
                return validation_error
            assert context_window is not None and limit is not None and offset is not None

            scope_info = self._resolve_session_search_scope(
                args=args,
                current_ai_id=current_ai_id,
                context_session_id=context.get("session_id"),
            )
            ai_instance_id = scope_info["ai_instance_id"]
            session_id = scope_info["session_id"]
            scope_desc = scope_info["scope_desc"]

            from kait_os_main.core.rag_direct.providers.postgres_fts import PostgresFTSProvider

            expanded_queries = self._expand_session_search_queries(query)

            async def _run_search_query(
                active_db: Any,
            ) -> tuple[list[dict[str, Any]], bool, dict[str, Any] | None]:
                nonlocal db, use_nested_tx, context_expansion_recovery_owned, context_expansion_recovery_exhausted
                db = active_db
                search_started_at = time.monotonic()
                fts_provider = PostgresFTSProvider(db=active_db)
                use_nested_tx = False

                merged_rows: list[dict[str, Any]] = []
                seen_ids: set[str] = set()
                search_completeness: dict[str, Any] | None = None

                async def _search_variant(variant: str, *, top_k: int, variant_offset: int) -> Any:
                    nonlocal search_completeness
                    rows = await fts_provider.search_session_history(
                        query=variant,
                        user_id=user_id,
                        ai_instance_id=ai_instance_id,
                        session_id=session_id,
                        sender_type=sender_type,
                        scope=scope,
                        start_date=start_date,
                        end_date=end_date,
                        sort_by=sort_by,
                        top_k=top_k,
                        offset=variant_offset,
                    )
                    candidate_completeness = getattr(rows, "search_completeness", None)
                    if isinstance(candidate_completeness, dict):
                        search_completeness = dict(candidate_completeness)
                    return rows

                def _merge_rows(rows: Any) -> None:
                    for row in rows:
                        row_id = str(row.get("message_id") or "")
                        if row_id and row_id in seen_ids:
                            continue
                        if row_id:
                            seen_ids.add(row_id)
                        merged_rows.append(row)

                base_rows = await _search_variant(query, top_k=limit, variant_offset=offset)
                has_more = bool(getattr(base_rows, "has_more", False))
                _merge_rows(base_rows)

                # Query expansion is a first-page recall supplement, not a
                # second pagination owner. If the base query has another page,
                # mixing expansion-only rows into page one makes offset pages
                # overlap because later pages are necessarily base-query pages.
                if (
                    sort_by == "relevance"
                    and offset == 0
                    and not has_more
                    and len(merged_rows) < limit
                ):
                    for variant in expanded_queries[1:]:
                        remaining = limit - len(merged_rows)
                        if remaining <= 0:
                            break
                        variant_rows = await _search_variant(variant, top_k=remaining, variant_offset=0)
                        _merge_rows(variant_rows)

                result_rows = self._rerank_session_search_results(
                    query=query,
                    expanded_queries=expanded_queries,
                    results=merged_rows,
                    scope=scope,
                    sort_by=sort_by,
                    limit=limit,
                )

                result_rows, has_more = await self._merge_current_session_legacy_search_results(
                    db=active_db,
                    existing_results=result_rows,
                    existing_has_more=has_more,
                    query=query,
                    user_id=user_id,
                    ai_instance_id=ai_instance_id,
                    context_session_id=context.get("session_id") if context else None,
                    selected_session_id=session_id,
                    sender_type=sender_type,
                    scope=scope,
                    start_date=start_date,
                    end_date=end_date,
                    sort_by=sort_by,
                    limit=limit,
                    offset=offset,
                )

                if context_window > 0 and result_rows:
                    # Context expansion is enrichment, not the answer. It used to
                    # run on the caller's remaining budget with no bound of its
                    # own, so an overrun cancelled the whole call and threw away
                    # rows the base query had already returned. Give it a private
                    # sub-budget and degrade to the base rows instead.
                    expansion_budget = (
                        self._session_search_timeout_seconds()
                        - (time.monotonic() - search_started_at)
                        - self._CONTEXT_EXPANSION_SAFETY_MARGIN_SECONDS
                    )
                    if expansion_budget <= 0:
                        search_completeness = self._mark_context_expansion_skipped(
                            search_completeness, reason="no_budget_remaining"
                        )
                    else:
                        try:
                            result_rows = await asyncio.wait_for(
                                self._expand_context_window(
                                    active_db, result_rows, context_window, user_id
                                ),
                                timeout=expansion_budget,
                            )
                        except (TimeoutError, asyncio.TimeoutError):
                            context_expansion_recovery_owned = True
                            recovered = await self._recover_context_expansion_db(
                                active_db,
                                reason="timeout",
                            )
                            if not recovered:
                                context_expansion_recovery_exhausted = True
                                raise
                            logger.warning(
                                "[Session Search] Rolled back cancelled context expansion after timeout"
                            )
                            search_completeness = self._mark_context_expansion_skipped(
                                search_completeness, reason="timed_out"
                            )
                        except Exception as expansion_error:
                            if not (
                                self._is_database_error(expansion_error)
                                or is_failed_transaction_error(expansion_error)
                            ):
                                raise
                            context_expansion_recovery_owned = True
                            recovered = await self._recover_context_expansion_db(
                                active_db,
                                reason="database_error",
                            )
                            if not recovered:
                                context_expansion_recovery_exhausted = True
                                raise
                            logger.warning(
                                "[Session Search] Rolled back failed context expansion; preserving base rows",
                            )
                            search_completeness = self._mark_context_expansion_skipped(
                                search_completeness, reason="database_error"
                            )
                return result_rows, has_more, search_completeness

            use_nested_tx = False
            search_task = asyncio.create_task(_run_search_query(db))
            try:
                results, has_more, search_completeness = await asyncio.wait_for(
                    asyncio.shield(search_task),
                    timeout=self._session_search_timeout_seconds(),
                )
            except asyncio.TimeoutError:
                if context_expansion_recovery_owned:
                    # The enrichment owner entered its bounded two-attempt rollback
                    # boundary before the whole-search deadline. Do not cancel that
                    # cleanup or let the outer handler claim a third rollback.
                    results, has_more, search_completeness = await search_task
                else:
                    search_task.cancel()
                    try:
                        await search_task
                    except asyncio.CancelledError:
                        pass
                    raise
            except asyncio.CancelledError:
                # External cancellation remains authoritative, but an operation DB
                # already owned by context-expansion recovery must finish cleanup
                # first so it is not returned to the pool half-recovered.
                if context_expansion_recovery_owned:
                    try:
                        await search_task
                    except asyncio.CancelledError:
                        pass
                    except Exception as cleanup_exc:
                        logger.warning(
                            "[Session Search] Context-expansion cleanup failed during cancellation: %s",
                            type(cleanup_exc).__name__,
                        )
                else:
                    search_task.cancel()
                    try:
                        await search_task
                    except asyncio.CancelledError:
                        pass
                    except Exception as cleanup_exc:
                        logger.warning(
                            "[Session Search] Search task failed while cancellation was propagated: %s",
                            type(cleanup_exc).__name__,
                        )
                raise

            return self._format_search_results(
                query=query,
                scope_desc=scope_desc,
                scope=scope,
                results=results,
                offset=offset,
                has_more=has_more,
                args=args,
                sender_type=sender_type,
                search_completeness=search_completeness,
            )

        except Exception as e:
            if context_expansion_recovery_exhausted:
                # The optional enrichment boundary already made exactly two
                # rollback attempts. Propagate the original exception so the
                # ToolExecutor operation owner can invalidate/close the session;
                # do not issue a third handler-owned rollback here.
                raise

            should_recover = False
            if db is not None:
                if is_failed_transaction_error(e):
                    should_recover = True
                elif (not use_nested_tx) and self._is_database_error(e):
                    should_recover = True

            if should_recover:
                recovered = await self._safe_db_rollback(db)
                if not recovered:
                    raise
                logger.warning("[Session Search] Recovered aborted transaction via rollback")
            elif isinstance(e, asyncio.TimeoutError) and db is not None:
                # wait_for() cancels the in-flight SQL coroutine. PostgreSQL may
                # leave the operation transaction aborted even when the public
                # exception is only asyncio.TimeoutError, so always restore the
                # canonical ToolExecutor-owned session before it is returned.
                recovered = await self._safe_db_rollback(db)
                if not recovered:
                    raise
                logger.warning("[Session Search] Rolled back cancelled query after timeout")
            exc_info = self._describe_exception_for_log(e)
            logger.error(
                "[Session Search] Failed: exc_type=%s sqlstate=%s pgcode=%s",
                exc_info["exc_type"],
                exc_info["sqlstate"],
                exc_info["pgcode"],
            )
            return self._sanitize_session_search_error(e)

    async def _merge_current_session_legacy_search_results(
        self,
        *,
        db: Any,
        existing_results: list[dict[str, Any]],
        existing_has_more: bool,
        query: str,
        user_id: Any,
        ai_instance_id: Any,
        context_session_id: Any,
        selected_session_id: Any,
        sender_type: Any,
        scope: str,
        start_date: date | datetime | None,
        end_date: date | datetime | None,
        sort_by: str,
        limit: int,
        offset: int,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Merge the live current-session chat row path into broad indexed search.

        The turn-level projection is the primary broad search surface, but the
        current turn can be readable from chat_messages before it is projected.
        Keep the extra legacy query bounded to the active session only so broad
        current_ai/all searches do not silently miss fresh current-session rows
        and also do not reintroduce full-table legacy scans.
        """
        if selected_session_id or not context_session_id or int(offset or 0) != 0:
            return existing_results, existing_has_more

        from kait_os_main.core.rag_direct.providers.postgres_fts import PostgresFTSProvider

        legacy_provider = PostgresFTSProvider(db=db)
        legacy_provider.use_turn_search_documents = False
        legacy_results = await legacy_provider.search_session_history(
            query=query,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            session_id=context_session_id,
            sender_type=sender_type,
            scope=scope,
            start_date=start_date,
            end_date=end_date,
            sort_by=sort_by,
            top_k=limit,
            offset=0,
        )
        if not legacy_results:
            return existing_results, existing_has_more

        covered_ids: set[str] = set()
        merged: list[dict[str, Any]] = []
        for result in list(existing_results or []):
            metadata = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
            source_ids = metadata.get("source_message_ids")
            if isinstance(source_ids, list):
                covered_ids.update(str(item) for item in source_ids if item not in (None, ""))
            message_id = result.get("message_id")
            if message_id not in (None, ""):
                covered_ids.add(str(message_id))
            merged.append(result)

        for result in legacy_results:
            message_id = str(result.get("message_id") or "")
            if message_id and message_id in covered_ids:
                continue
            if message_id:
                covered_ids.add(message_id)
            merged.append(result)

        def _timestamp_or_min(item: dict[str, Any]) -> datetime:
            return self._parse_history_timestamp(item.get("timestamp")) or datetime.min.replace(tzinfo=UTC)

        if sort_by == "newest":
            merged.sort(key=_timestamp_or_min, reverse=True)
        elif sort_by == "oldest":
            merged.sort(key=_timestamp_or_min)
        else:
            merged.sort(
                key=lambda item: (float(item.get("score") or 0.0), _timestamp_or_min(item)),
                reverse=True,
            )

        has_more = bool(existing_has_more or getattr(legacy_results, "has_more", False) or len(merged) > limit)
        return merged[:limit], has_more

    @classmethod
    def _expand_session_search_queries(cls, query: str) -> list[str]:
        """Return bounded domain query variants for history recall.

        Expansion is intentionally small and KAIT-domain-specific. The search
        handler uses it only to fill an exhausted first relevance page; a base
        query with more pages remains the sole pagination owner.
        """
        base = str(query or "").strip()
        if not base:
            return []
        lowered = base.lower()
        variants = [base]
        rule_map: list[tuple[set[str], str]] = [
            (
                {"worker", "delegation", "delegate", "워커", "위임", "끝까지", "follow", "follow-through"},
                "delegation worker follow-through fetch_result mark_seen obligation final answer running wait cap",
            ),
            (
                {"terminal", "finality", "incomplete", "partial", "tool_result", "tool result", "false positive", "인터럽트"},
                "terminal finality incomplete partial terminal tool result false positive canonical_turn_transcript",
            ),
            (
                {"corpus", "코퍼스", "none", "projection", "projection_scope", "hidden", "memory", "기억", "메타인지"},
                "corpus context_projection none projection_scope hidden memory metacognitive search recall",
            ),
            (
                {"stream", "cutoff", "끊", "transport", "websocket", "provider"},
                "stream cutoff provider transport websocket retry backpressure partial output",
            ),
            (
                {"trigger", "wake", "트리거", "heartbeat", "goal", "resume"},
                "trigger wake runtime_wake goal_continue session_binding continuation heartbeat",
            ),
        ]
        for triggers, variant in rule_map:
            if any(token in lowered for token in triggers) and variant not in variants:
                variants.append(variant)
            if len(variants) >= 3:
                break
        return variants

    @staticmethod
    def _tokenize_relevance_terms(query: str) -> list[str]:
        terms: list[str] = []
        seen: set[str] = set()
        for token in re.findall(r"[\w가-힣][\w가-힣._:-]*", str(query or "").lower()):
            if len(token) <= 1 or token in seen:
                continue
            seen.add(token)
            terms.append(token)
            if len(terms) >= 24:
                break
        return terms

    @classmethod
    def _search_result_text(cls, result: dict[str, Any]) -> str:
        return extract_text(result.get("content", {}))

    @classmethod
    def _rerank_session_search_results(
        cls,
        *,
        query: str,
        expanded_queries: list[str],
        results: list[dict[str, Any]],
        scope: str,
        sort_by: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        if sort_by in {"newest", "oldest"}:
            return results[:limit]
        terms = cls._tokenize_relevance_terms(" ".join([query, *expanded_queries]))
        wants_tool = any(term in {"tool", "tools", "도구", "tool_result", "tool_call", "fetch_result"} for term in terms)
        query_l = str(query or "").strip().lower()

        def _timestamp(item: dict[str, Any]) -> datetime:
            return cls._parse_history_timestamp(item.get("timestamp")) or datetime.min.replace(tzinfo=UTC)

        def _score(item: dict[str, Any]) -> tuple[float, datetime]:
            text_l = cls._search_result_text(item).lower()
            base = float(item.get("score") or 0.0)
            score = base
            if query_l and query_l in text_l:
                score += 1.0
            if terms:
                overlap = sum(1 for term in terms if term in text_l)
                score += min(overlap / max(len(terms), 1), 1.0) * 0.6
            sender_type = str(item.get("sender_type") or "").lower()
            if sender_type in {"user", "turn"}:
                score += 0.08
            elif sender_type in {"tool", "function"} and scope != "tools_only" and not wants_tool:
                score -= 0.25
            if item.get("is_tool_related") and scope != "tools_only" and not wants_tool:
                score -= 0.12
            metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
            if metadata.get("search_projection") == "session_turn_search_documents":
                score += 0.05
            return (score, _timestamp(item))

        return sorted(results, key=_score, reverse=True)[:limit]

    @staticmethod
    def _one_line_preview(value: str, *, limit: int = 220) -> str:
        collapsed = " ".join(str(value or "").split())
        if len(collapsed) <= limit:
            return collapsed
        return collapsed[: max(0, limit - 1)] + "…"

    @classmethod
    def _match_centered_preview(cls, value: str, *, query: str, limit: int = 260) -> str:
        """Preview centred on where the query actually matched.

        A turn document is up to 36k characters, so the head preview can show
        text that has nothing to do with the hit. The reader needs to see the
        sentence that matched.
        """

        collapsed = " ".join(str(value or "").split())
        if len(collapsed) <= limit:
            return collapsed
        lowered = collapsed.lower()
        position = -1
        for candidate in [str(query or "").strip(), *cls._tokenize_relevance_terms(query)]:
            needle = candidate.lower()
            if not needle:
                continue
            found = lowered.find(needle)
            if found >= 0 and (position < 0 or found < position):
                position = found
        if position < 0:
            return cls._one_line_preview(collapsed, limit=limit)
        half = max(0, (limit - 2) // 2)
        start = max(0, position - half)
        end = min(len(collapsed), start + max(0, limit - 2))
        start = max(0, end - max(0, limit - 2))
        snippet = collapsed[start:end]
        prefix = "…" if start > 0 else ""
        suffix = "…" if end < len(collapsed) else ""
        return f"{prefix}{snippet}{suffix}"

    @staticmethod
    def _format_search_sender_label(result: dict[str, Any]) -> str:
        sender_type = str(result.get("sender_type", "unknown") or "unknown").upper()
        metadata = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
        if sender_type == "TURN":
            sender_types = metadata.get("sender_types")
            if isinstance(sender_types, list):
                contained = [
                    str(item or "").strip().upper()
                    for item in sender_types
                    if str(item or "").strip()
                ]
                if contained:
                    sender_type = "TURN (contains " + "+".join(contained[:6]) + ")"
            if result.get("is_tool_related"):
                sender_type = f"{sender_type} — tool activity"
            return sender_type
        if result.get("is_tool_related"):
            sender_type = f"{sender_type} [TOOL]"
        return sender_type

    def _format_search_results(
        self,
        *,
        query: str,
        scope_desc: str,
        scope: str,
        results: list[dict[str, Any]],
        offset: int,
        has_more: bool,
        args: dict[str, Any],
        sender_type: Any,
        projection_bounded: bool = False,
        search_completeness: dict[str, Any] | None = None,
    ) -> str:
        formatted: list[str] = []
        formatted.append(f"세션 히스토리 검색 결과: '{query}'")
        formatted.append(f"검색 범위: {scope_desc}")
        formatted.append(f"메시지 스코프: {self._describe_history_scope(scope)}")
        start_date = args.get("start_date")
        end_date = args.get("end_date")
        if start_date or end_date:
            formatted.append(f"날짜 범위: {start_date or '처음'} ~ {end_date or '현재'}")
        else:
            formatted.append("날짜 범위: 전체 기간 (암묵적 cutoff 없음)")
        if search_completeness is None and projection_bounded:
            search_completeness = {
                "status": "bounded_projection",
                "char_limits": dict(SESSION_TURN_SEARCH_PROJECTION_CHAR_LIMITS),
            }
        completeness_status = str((search_completeness or {}).get("status") or "")
        completeness_limits = (search_completeness or {}).get("char_limits")
        if not isinstance(completeness_limits, dict):
            completeness_limits = {}
        if completeness_status == "bounded_projection_with_original_text":
            formatted.append(
                "검색 완전성: 이 세션은 원문 전체에서 매칭했습니다 "
                "(chat_messages 원문 기준, 절단 없음). "
                "표시 텍스트는 턴 문서의 요약본이므로 긴 턴은 중간이 생략될 수 있습니다."
            )
        elif completeness_status == "bounded_projection":
            limits = SESSION_TURN_SEARCH_PROJECTION_CHAR_LIMITS
            formatted.append(
                "검색 완전성: bounded derived projection "
                f"(body {limits['body_text']}, tool {limits['tool_text']}, search {limits['search_text']} chars); "
                "생략된 중간 텍스트의 용어는 검색되지 않을 수 있으므로 결과의 read_hint로 원문 turn을 확인하세요."
            )
        elif completeness_status == "bounded_legacy_rows":
            row_limit = completeness_limits.get("per_message_search_text", "unknown")
            formatted.append(
                "검색 완전성: bounded legacy row scan "
                f"(per-message search text {row_limit} chars); "
                "제한 뒤 텍스트의 용어는 검색되지 않을 수 있으므로 read_hint로 원문을 확인하세요."
            )
        expansion_state = str((search_completeness or {}).get("context_window_expansion") or "")
        if expansion_state:
            expansion_reason = {
                "timed_out": "시간 초과",
                "no_budget_remaining": "남은 시간 부족",
                "database_error": "주변 문맥 DB 조회 실패",
            }.get(expansion_state, expansion_state)
            formatted.append(
                "주변 문맥 확장: 생략됨 "
                f"({expansion_reason}). "
                "검색 결과 자체는 온전하며, 앞뒤 메시지가 필요하면 read_hint로 원문 turn을 확인하세요."
            )
        formatted.append(f"찾은 메시지: {len(results)}개")
        if offset > 0:
            formatted.append(f"페이지 오프셋: {offset}")

        if not results:
            formatted.append("")
            formatted.append(f"[Session Search] No results found for: {query} (범위: {scope_desc})")
            for hint in self._build_history_no_result_guidance(
                scope=scope,
                sender_type=sender_type,
                session_scope=args.get("session_scope"),
                session_id=args.get("session_id"),
                target_ai_id=args.get("target_ai_id"),
            ):
                formatted.append(hint)
            return "\n".join(formatted)

        formatted.append("")
        for i, result in enumerate(results, 1):
            content_text = extract_text(result.get("content", {}))
            preview = self._match_centered_preview(content_text, query=query, limit=260)

            sender_label = self._format_search_sender_label(result)
            formatted.append(f"[{i}] {sender_label}")
            formatted.append(f"   시간: {result['timestamp']}")
            session_id_value = result.get("session_id")
            ai_instance_id_value = result.get("ai_instance_id")
            message_id_value = result.get("message_id")
            if session_id_value:
                formatted.append(f"   Session ID: {session_id_value}")
            if ai_instance_id_value:
                formatted.append(f"   AI ID: {ai_instance_id_value}")
            if message_id_value:
                formatted.append(f"   Message ID: {message_id_value}")
            formatted.append(f"   스니펫: {preview}")
            if message_id_value:
                formatted.append(
                    '   read_hint: session(action="read_history", message_id="'
                    f'{message_id_value}", session_id="{session_id_value}", read_scope="turn")'
                )

            if result.get("context"):
                formatted.append("   --- 컨텍스트 ---")
                for ctx in result["context"]:
                    ctx_text = extract_text(ctx.get("content", {}))
                    ctx_preview = self._one_line_preview(ctx_text, limit=140)
                    marker = "◀" if ctx["context_type"] == "before" else "▶"
                    formatted.append(f"   {marker} [{ctx['sender_type'].upper()}] {ctx_preview}")

            formatted.append("")

        if has_more:
            formatted.append("... (더 많은 결과가 존재합니다. 다음 결과를 보려면 offset 파라미터를 증가시켜 재호출하세요.)")
            formatted.append("")
        return "\n".join(formatted)

    async def _expand_context_window(
        self, db: Any, results: list[dict[str, Any]], window_size: int, user_id: str
    ) -> list[dict[str, Any]]:
        for result in results:
            try:
                timestamp = self._parse_history_timestamp(result.get("timestamp"))
                session_id = result.get("session_id")
                message_id = result.get("message_id")
                if timestamp is None or not session_id or not message_id:
                    continue

                context_sql = """
                    SELECT message_id, session_id, ai_instance_id, sender_type, content, timestamp,
                           CASE WHEN timestamp < :timestamp THEN 'before' ELSE 'after' END as context_type
                    FROM chat_messages
                    WHERE user_id = :user_id
                      AND session_id = :session_id
                      AND message_id != :message_id
                      AND timestamp BETWEEN (:timestamp - (:window_size * INTERVAL '1 minute'))
                                      AND (:timestamp + (:window_size * INTERVAL '1 minute'))
                    ORDER BY ABS(EXTRACT(EPOCH FROM (timestamp - :timestamp)))
                    LIMIT :limit
                """
                context_result = await db.execute(
                    text(context_sql),
                    {
                        "user_id": user_id,
                        "session_id": session_id,
                        "message_id": message_id,
                        "timestamp": timestamp,
                        "window_size": window_size,
                        "limit": window_size * 2,
                    },
                )
                context_rows = context_result.fetchall()
                result["context"] = [
                    {
                        "message_id": str(row.message_id),
                        "session_id": str(row.session_id),
                        "ai_instance_id": str(row.ai_instance_id),
                        "sender_type": row.sender_type,
                        "content": row.content,
                        "timestamp": row.timestamp,
                        "context_type": row.context_type,
                    }
                    for row in context_rows
                ]
            except Exception as e:
                if self._is_database_error(e) or is_failed_transaction_error(e):
                    raise
                logger.warning("[Session Search] Context expansion failed: exc_type=%s", type(e).__name__)
                continue
        return results

    # ------------------------------------------------------------------
    # Read path
    # ------------------------------------------------------------------
    @classmethod
    def _normalize_read_scope(cls, value: Any) -> str:
        normalized = str(value or "message").strip().lower()
        return cls._READ_SCOPE_ALIASES.get(normalized, normalized)

    async def execute_read_session_history(self, args: dict[str, Any], context: dict[str, Any] | None = None) -> str:
        args = self._unwrap_exact_public_request_envelope(args)
        if not context:
            return "[Session History Read] Context required (db, user_id)"
        db = context.get("db")
        user_id = context.get("user_id")
        if not db:
            return "[Session History Read] Database session required"
        if not user_id:
            return "[Session History Read] User ID required for security"

        try:
            message_id = self._coerce_explicit_uuid(args.get("message_id"))
        except (TypeError, ValueError, AttributeError):
            return "[Session History Read] Error: message_id must be a full Message ID UUID copied from search_session_history."
        if message_id is None:
            return "[Session History Read] Error: message_id is required. Use search_session_history first, then copy Message ID."

        try:
            session_id = self._coerce_explicit_uuid(args.get("session_id"))
        except (TypeError, ValueError, AttributeError):
            return "[Session History Read] Error: session_id must be a full Session ID UUID if provided."

        options = args.get("options") if isinstance(args.get("options"), dict) else {}

        def _read_arg(name: str, default: Any = None) -> Any:
            if name in args:
                return args.get(name)
            return options.get(name, default)

        def _read_arg_with_presence(name: str, default: Any = None) -> tuple[Any, bool]:
            if name in args:
                return args.get(name), True
            if name in options:
                return options.get(name), True
            return default, False

        read_scope = self._normalize_read_scope(_read_arg("read_scope", args.get("scope") or "message"))
        if read_scope not in self._READ_SCOPES:
            return "[Session History Read] Error: read_scope must be 'message', 'turn', or 'turn_summary'."
        include_tools = str(_read_arg("include_tools", "summary") or "summary").strip().lower()
        if include_tools not in self._INCLUDE_TOOLS:
            return "[Session History Read] Error: include_tools must be 'none', 'summary', or 'full'."
        include_canonical_turn_transcript = self._coerce_bool(
            _read_arg("include_canonical_turn_transcript", True),
            default=True,
        )
        include_metadata = self._coerce_bool(_read_arg("include_metadata", False), default=False)
        context_window, read_int_error = self._parse_read_int_arg(
            *_read_arg_with_presence("context_window", 0),
            field="context_window",
            default=0,
            minimum=0,
            maximum=5,
        )
        if read_int_error:
            return read_int_error
        max_chars, read_int_error = self._parse_read_int_arg(
            *_read_arg_with_presence("max_chars", self._DEFAULT_READ_MAX_CHARS),
            field="max_chars",
            default=self._DEFAULT_READ_MAX_CHARS,
            minimum=500,
            maximum=self._MAX_READ_CHARS,
        )
        if read_int_error:
            return read_int_error
        cursor, read_int_error = self._parse_read_int_arg(
            *_read_arg_with_presence("cursor", 0),
            field="cursor",
            default=0,
            minimum=0,
            maximum=self._MAX_READ_CURSOR,
        )
        if read_int_error:
            return read_int_error

        try:
            async def _run_read_query(active_db: Any) -> str:
                target_row = await self._get_message_row(
                    active_db,
                    message_id=message_id,
                    user_id=user_id,
                    session_id=session_id,
                )
                if target_row is None:
                    return "[Session History Read] No message found for the provided Message ID under the current user/session boundary."

                if read_scope in {"turn", "turn_summary"}:
                    rows = await self._load_turn_rows(active_db, target_row=target_row, user_id=user_id)
                elif context_window > 0:
                    rows = await self._load_message_context_rows(
                        active_db,
                        target_row=target_row,
                        user_id=user_id,
                        context_window=context_window,
                    )
                else:
                    rows = [target_row]

                if read_scope == "turn_summary":
                    rendered = self._format_read_compact_result(
                        target_row=target_row,
                        rows=rows,
                        read_scope=read_scope,
                        include_tools=include_tools,
                    )
                else:
                    rendered = self._format_read_result(
                        target_row=target_row,
                        rows=rows,
                        read_scope=read_scope,
                        include_tools=include_tools,
                        include_metadata=include_metadata,
                        include_canonical_turn_transcript=include_canonical_turn_transcript,
                    )
                return self._paginate_read_output(rendered, cursor=cursor, max_chars=max_chars)

            return await _run_read_query(db)
        except _CanonicalTurnRowLimitExceededError as exc:
            logger.warning("[Session History Read] %s", exc)
            return (
                "[Session History Read] Error: canonical turn exceeds the safe row limit; "
                "read the target message scope or narrow the requested history boundary."
            )
        except Exception as exc:
            if self._is_database_error(exc) or is_failed_transaction_error(exc):
                recovered = await self._safe_db_rollback(db)
                if not recovered:
                    raise
                logger.warning("[Session History Read] Recovered aborted transaction via rollback")
                return "[Session History Read] Error: failed while reading conversation history. Please try again."
            logger.error("[Session History Read] Failed: %s", exc, exc_info=True)
            return "[Session History Read] Error: internal read error. Please try again."

    @staticmethod
    def _coerce_bool(value: Any, *, default: bool) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        normalized = str(value).strip().lower()
        if normalized in {"1", "true", "yes", "y", "on"}:
            return True
        if normalized in {"0", "false", "no", "n", "off"}:
            return False
        return default

    @staticmethod
    def _parse_read_int_arg(
        value: Any,
        present: bool,
        *,
        field: str,
        default: int,
        minimum: int,
        maximum: int,
    ) -> tuple[int, str | None]:
        if not present or value is None:
            return default, None
        if isinstance(value, str) and value.strip().lower() in {"", "null", "undefined"}:
            return default, None
        if isinstance(value, bool) or not isinstance(value, int):
            return (
                default,
                f"[Session History Read] Error: {field} must be an integer between {minimum} and {maximum}.",
            )
        if value < minimum or value > maximum:
            return (
                default,
                f"[Session History Read] Error: {field} must be an integer between {minimum} and {maximum}.",
            )
        return value, None

    async def _get_message_row(
        self,
        db: Any,
        *,
        message_id: UUID,
        user_id: Any,
        session_id: UUID | None,
    ) -> ChatMessage | None:
        conditions = [ChatMessage.message_id == message_id, ChatMessage.user_id == user_id]
        if session_id is not None:
            conditions.append(ChatMessage.session_id == session_id)
        stmt = select(ChatMessage).where(and_(*conditions))
        result = await db.execute(stmt)
        return self._scalar_one_or_none(result)

    @staticmethod
    def _scalar_one_or_none(result: Any) -> Any | None:
        if hasattr(result, "scalar_one_or_none"):
            return result.scalar_one_or_none()
        scalars = getattr(result, "scalars", None)
        if callable(scalars):
            scalar_result = scalars()
            if hasattr(scalar_result, "first"):
                return scalar_result.first()
            if hasattr(scalar_result, "all"):
                rows = list(scalar_result.all())
                return rows[0] if rows else None
        if hasattr(result, "scalar"):
            return result.scalar()
        rows = result.fetchall() if hasattr(result, "fetchall") else []
        return rows[0] if rows else None

    @staticmethod
    def _scalars_all(result: Any) -> list[Any]:
        scalars = getattr(result, "scalars", None)
        if callable(scalars):
            scalar_result = scalars()
            if hasattr(scalar_result, "all"):
                return list(scalar_result.all())
        if hasattr(result, "fetchall"):
            return list(result.fetchall())
        return []

    @staticmethod
    def _turn_row_key(row: Any) -> tuple[int, Any, Any]:
        return (
            int(getattr(row, "message_order", 0) or 0),
            row.timestamp,
            row.message_id,
        )

    def _assert_turn_row_capacity(self, row_count: int) -> None:
        if row_count > self._MAX_TURN_ROWS:
            raise _CanonicalTurnRowLimitExceededError(
                f"canonical turn exceeds safe row limit {self._MAX_TURN_ROWS}"
            )

    async def _load_turn_direction_rows(
        self,
        db: Any,
        *,
        target_row: ChatMessage,
        user_id: Any,
        direction: str,
        bound_key: tuple[int, Any, Any],
        limit: int,
    ) -> list[ChatMessage]:
        bound_order, bound_timestamp, bound_message_id = bound_key
        conditions = [
            ChatMessage.user_id == user_id,
            ChatMessage.session_id == target_row.session_id,
        ]
        if direction == "before":
            conditions.append(
                or_(
                    ChatMessage.message_order < bound_order,
                    and_(
                        ChatMessage.message_order == bound_order,
                        ChatMessage.timestamp < bound_timestamp,
                    ),
                    and_(
                        ChatMessage.message_order == bound_order,
                        ChatMessage.timestamp == bound_timestamp,
                        ChatMessage.message_id < bound_message_id,
                    ),
                )
            )
            ordering = (
                ChatMessage.message_order.desc(),
                ChatMessage.timestamp.desc(),
                ChatMessage.message_id.desc(),
            )
        else:
            conditions.append(
                or_(
                    ChatMessage.message_order > bound_order,
                    and_(
                        ChatMessage.message_order == bound_order,
                        ChatMessage.timestamp > bound_timestamp,
                    ),
                    and_(
                        ChatMessage.message_order == bound_order,
                        ChatMessage.timestamp == bound_timestamp,
                        ChatMessage.message_id > bound_message_id,
                    ),
                )
            )
            ordering = (
                ChatMessage.message_order.asc(),
                ChatMessage.timestamp.asc(),
                ChatMessage.message_id.asc(),
            )
        stmt = select(ChatMessage).where(*conditions).order_by(*ordering).limit(limit)
        result = await db.execute(stmt)
        return self._scalars_all(result)

    async def _load_turn_rows(self, db: Any, *, target_row: ChatMessage, user_id: Any) -> list[ChatMessage]:
        target_key = self._turn_row_key(target_row)
        before: list[ChatMessage] = []
        bound_key = target_key
        adjacent_newer = target_row

        while True:
            page = await self._load_turn_direction_rows(
                db,
                target_row=target_row,
                user_id=user_id,
                direction="before",
                bound_key=bound_key,
                limit=self._TURN_QUERY_PAGE_ROWS,
            )
            if not page:
                break
            stop = False
            for row in page:
                if rows_belong_to_same_turn(row, adjacent_newer):
                    before.append(row)
                    self._assert_turn_row_capacity(1 + len(before))
                    adjacent_newer = row
                    continue
                if should_include_preceding_user_boundary(row, adjacent_newer):
                    before.append(row)
                    self._assert_turn_row_capacity(1 + len(before))
                stop = True
                break
            if stop or len(page) < self._TURN_QUERY_PAGE_ROWS:
                break
            bound_key = self._turn_row_key(page[-1])

        after: list[ChatMessage] = []
        bound_key = target_key
        adjacent_older = target_row
        target_is_user = extract_history_row_role(target_row) == "user"
        while True:
            page = await self._load_turn_direction_rows(
                db,
                target_row=target_row,
                user_id=user_id,
                direction="after",
                bound_key=bound_key,
                limit=self._TURN_QUERY_PAGE_ROWS,
            )
            if not page:
                break
            stop = False
            for row in page:
                first_response_to_user = (
                    target_is_user
                    and not after
                    and extract_history_row_role(row) in {"assistant", "tool"}
                )
                if first_response_to_user or rows_belong_to_same_turn(adjacent_older, row):
                    after.append(row)
                    self._assert_turn_row_capacity(1 + len(before) + len(after))
                    adjacent_older = row
                    continue
                stop = True
                break
            if stop or len(page) < self._TURN_QUERY_PAGE_ROWS:
                break
            bound_key = self._turn_row_key(page[-1])

        return list(reversed(before)) + [target_row] + after

    async def _load_message_context_rows(
        self,
        db: Any,
        *,
        target_row: ChatMessage,
        user_id: Any,
        context_window: int,
    ) -> list[ChatMessage]:
        target_order = int(getattr(target_row, "message_order", 0) or 0)
        stmt = (
            select(ChatMessage)
            .where(
                ChatMessage.user_id == user_id,
                ChatMessage.session_id == target_row.session_id,
                ChatMessage.message_order >= max(0, target_order - context_window),
                ChatMessage.message_order <= target_order + context_window,
            )
            .order_by(ChatMessage.message_order.asc(), ChatMessage.timestamp.asc())
        )
        result = await db.execute(stmt)
        rows = self._scalars_all(result)
        return rows or [target_row]

    def _select_turn_rows(self, candidates: list[ChatMessage], target_row: ChatMessage) -> list[ChatMessage]:
        target_id = str(getattr(target_row, "message_id", ""))
        target_index = next(
            (idx for idx, row in enumerate(candidates) if str(getattr(row, "message_id", "")) == target_id),
            -1,
        )
        if target_index < 0:
            return [target_row]

        target_role = extract_history_row_role(target_row)
        if target_role == "user":
            end = target_index + 1
            while end < len(candidates):
                next_role = extract_history_row_role(candidates[end])
                if next_role not in {"assistant", "tool"}:
                    break
                if end == target_index + 1 or rows_belong_to_same_turn(candidates[end - 1], candidates[end]):
                    end += 1
                    continue
                break
            return candidates[target_index:end]

        start = target_index
        while start > 0 and rows_belong_to_same_turn(candidates[start - 1], candidates[start]):
            start -= 1
        if start > 0 and should_include_preceding_user_boundary(candidates[start - 1], candidates[start]):
            start -= 1

        end = target_index + 1
        while end < len(candidates) and rows_belong_to_same_turn(candidates[end - 1], candidates[end]):
            end += 1
        return candidates[start:end]

    def _format_read_result(
        self,
        *,
        target_row: ChatMessage,
        rows: list[ChatMessage],
        read_scope: str,
        include_tools: str,
        include_metadata: bool,
        include_canonical_turn_transcript: bool,
    ) -> str:
        lines: list[str] = []
        lines.append("세션 히스토리 읽기 결과")
        lines.append(f"Read Scope: {read_scope}")
        lines.append(f"Target Message ID: {target_row.message_id}")
        lines.append(f"Session ID: {target_row.session_id}")
        lines.append(f"AI ID: {target_row.ai_instance_id}")
        lines.append(f"Rows: {len(rows)}")
        lines.append("")

        for index, row in enumerate(rows, 1):
            self._append_read_row(
                lines,
                row=row,
                index=index,
                include_tools=include_tools,
                include_metadata=include_metadata,
            )

        if include_canonical_turn_transcript:
            transcript = self._find_canonical_turn_transcript(rows)
            if transcript is not None:
                lines.append("--- Canonical Turn Transcript ---")
                lines.append(self._json_dumps(transcript))
                lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    def _format_read_compact_result(
        self,
        *,
        target_row: ChatMessage,
        rows: list[ChatMessage],
        read_scope: str,
        include_tools: str,
    ) -> str:
        lines: list[str] = []
        lines.append("세션 히스토리 읽기 결과 (compact)")
        lines.append(f"Read Scope: {read_scope}")
        lines.append(f"Target Message ID: {target_row.message_id}")
        lines.append(f"Session ID: {target_row.session_id}")
        lines.append(f"AI ID: {target_row.ai_instance_id}")
        lines.append(f"Rows: {len(rows)}")
        lines.append("")
        for index, row in enumerate(rows, 1):
            sender_label = str(getattr(row, "sender_type", "unknown") or "unknown").upper()
            tool_call_id = getattr(row, "tool_call_id", None)
            if tool_call_id:
                sender_label = f"{sender_label} [TOOL_RESULT]"
            content = getattr(row, "content", None)
            preview = self._one_line_preview(extract_text(content), limit=260)
            if not preview and content not in (None, "", [], {}):
                preview = self._one_line_preview(self._json_dumps(
                    content, preserve_tool_payload=bool(tool_call_id or sender_label == "TOOL")
                ), limit=260)
            if not preview:
                preview = "<empty>"
            lines.append(
                f"[{index}] {sender_label} order={row.message_order} time={row.timestamp} id={row.message_id}"
            )
            if tool_call_id:
                lines.append(f"    tool_call_id={tool_call_id}")
            if include_tools != "none":
                tool_calls = getattr(row, "tool_calls", None)
                if isinstance(tool_calls, list) and tool_calls:
                    names: list[str] = []
                    for call in tool_calls:
                        if not isinstance(call, dict):
                            continue
                        function_payload = call.get("function") if isinstance(call.get("function"), dict) else {}
                        names.append(str(function_payload.get("name") or call.get("name") or call.get("id") or "<tool>"))
                    if names:
                        lines.append(f"    tool_calls={', '.join(names[:8])}")
            lines.append(f"    snippet={preview}")
        return "\n".join(lines).rstrip() + "\n"

    def _append_read_row(
        self,
        lines: list[str],
        *,
        row: ChatMessage,
        index: int,
        include_tools: str,
        include_metadata: bool,
    ) -> None:
        sender_label = str(getattr(row, "sender_type", "unknown") or "unknown").upper()
        lines.append(f"[{index}] {sender_label}")
        lines.append(f"   Message ID: {row.message_id}")
        lines.append(f"   Order: {row.message_order}")
        lines.append(f"   Time: {row.timestamp}")
        tool_call_id = getattr(row, "tool_call_id", None)
        if tool_call_id:
            lines.append(f"   Tool Call ID: {tool_call_id}")

        content = getattr(row, "content", None)
        content_text = extract_text(content)
        if content_text:
            lines.append("   Content:")
            lines.extend(f"     {line}" for line in content_text.splitlines() or [content_text])
        elif content not in (None, "", [], {}):
            lines.append("   Content JSON:")
            lines.extend(f"     {line}" for line in self._json_dumps(
                content, preserve_tool_payload=bool(tool_call_id or sender_label == "TOOL")
            ).splitlines())
        else:
            lines.append("   Content: <empty>")

        tool_calls = getattr(row, "tool_calls", None)
        if include_tools != "none":
            if isinstance(tool_calls, list) and tool_calls:
                if include_tools == "full":
                    lines.append("   Tool Calls JSON:")
                    lines.extend(f"     {line}" for line in self._json_dumps(tool_calls).splitlines())
                else:
                    names = []
                    for call in tool_calls:
                        if not isinstance(call, dict):
                            continue
                        function_payload = call.get("function") if isinstance(call.get("function"), dict) else {}
                        names.append(str(function_payload.get("name") or call.get("name") or call.get("id") or "<tool>"))
                    lines.append(f"   Tool Calls: {', '.join(names) if names else len(tool_calls)}")
            elif tool_call_id:
                lines.append("   Tool Result Row: true")

        metadata = getattr(row, "message_metadata", None)
        if include_metadata and isinstance(metadata, dict) and metadata:
            lines.append("   Metadata JSON:")
            lines.extend(f"     {line}" for line in self._json_dumps(metadata).splitlines())
        lines.append("")

    @staticmethod
    def _find_canonical_turn_transcript(rows: list[ChatMessage]) -> list[dict[str, Any]] | None:
        for row in rows:
            metadata = getattr(row, "message_metadata", None)
            if not isinstance(metadata, dict):
                continue
            transcript = metadata.get("canonical_turn_transcript")
            if isinstance(transcript, list) and transcript:
                return transcript
        return None

    @staticmethod
    def _project_history_evidence(value: Any) -> Any:
        """Omit provider-only replay state from evidence, never from stored history.

        Use structural provider blocks, not entropy/base64 guesses: URL-safe and
        short ciphertext are opaque too. Tool inputs/results are business evidence
        and must not be interpreted as provider state, even with matching keys.
        """
        if isinstance(value, list):
            return [SessionHistoryHandler._project_history_evidence(item) for item in value]
        if not isinstance(value, dict):
            return value
        part_type = str(value.get("type") or "").lower()
        role = str(value.get("role") or "").lower()
        if role == "tool" or part_type in {"tool_result", "tool_use", "function_call", "function_call_output"}:
            return value
        if part_type in {"thinking", "reasoning", "redacted_thinking"}:
            projected = {key: value[key] for key in ("type", "id", "status") if key in value}
            projected["provider_state"] = "[reasoning replay omitted]"
            encrypted = value.get("encrypted_content")
            if isinstance(encrypted, str):
                projected["encrypted_content_chars"] = len(encrypted)
            return projected
        projected = {}
        for key, item in value.items():
            if key in {"tool_calls", "function", "arguments"}:
                projected[key] = item
            elif part_type == "compaction" and key == "encrypted_content":
                projected[key] = "[provider compaction replay omitted]"
            elif key in {"openai_reasoning_context", "xai_encrypted_reasoning"}:
                projected[key] = "[provider reasoning replay omitted]"
            else:
                projected[key] = SessionHistoryHandler._project_history_evidence(item)
        return projected

    @staticmethod
    def _json_dumps(value: Any, *, preserve_tool_payload: bool = False) -> str:
        projected = value if preserve_tool_payload else SessionHistoryHandler._project_history_evidence(value)
        return safe_json_dumps(sanitize_visible_payload(projected), ensure_ascii=False, indent=2)

    @staticmethod
    def _read_continuation_context(text_value: str) -> list[str]:
        context_lines: list[str] = []
        for line in text_value.splitlines():
            if not line.strip():
                break
            context_lines.append(line)
            if len(context_lines) >= 8:
                break
        return context_lines

    @classmethod
    def _paginate_read_output(cls, text_value: str, *, cursor: int, max_chars: int) -> str:
        total_chars = len(text_value)
        if cursor > total_chars:
            return f"[Session History Read] Error: cursor {cursor} exceeds content length {total_chars}."
        end = min(total_chars, cursor + max_chars)
        next_cursor = end if end < total_chars else None
        header = [
            f"[Session History Read] total_chars={total_chars} cursor={cursor} max_chars={max_chars}",
            f"[Session History Read] content_range={cursor}-{end} of {total_chars}",
        ]
        if cursor > 0:
            header.append("[Session History Read] continuation=true")
            context_lines = cls._read_continuation_context(text_value)
            if context_lines:
                header.append("[Session History Read] continuation_context:")
                header.extend(f"  {line}" for line in context_lines)
            header.append("[Session History Read] page_body follows at exact character cursor; it may resume mid-line.")
        if next_cursor is not None:
            header.append(f"[Session History Read] next_cursor={next_cursor}")
        header.append("")
        return "\n".join(header) + text_value[cursor:end]
