from __future__ import annotations

import logging
from html import escape
from typing import Any
from uuid import UUID

from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.core.context.profile_field_screening import is_credential_bearing_text
from kait_os_main.core.context.session_prompt_pins import needs_live_evidence, record_user_scope
from kait_os_main.crud.auth import crud_user
from kait_os_main.schemas.context import ContextPart

logger = logging.getLogger(__name__)


class UserProfileFilter(BaseContextFilter):
    """Injects the current user's compact profile into system prompt context.

    SSOT is the authenticated user account profile returned by /api/v1/auth/me
    and stored on db_models.user.User. KAIT currently has no separate nickname
    field, so model-facing ``display_name`` resolves from ``full_name`` first
    and then ``username``.

    These fields are free-form, so a credential pasted into a bio would be
    re-sent on every request. ``profile_field_screening`` owns that decision:
    a credential-bearing field is excluded whole (never masked), and the value
    is never logged.
    """

    filter_type = "user_profile"
    _AUTHENTICATED_PROFILE_SNAPSHOT_KEY = "_authenticated_user_profile"

    _MAX_DISPLAY_NAME_CHARS = 120
    _MAX_BIO_CHARS = 1200

    def __init__(self, db_connection=None):
        super().__init__(db_connection)

    @staticmethod
    def _coerce_uuid(value: Any) -> UUID | None:
        if isinstance(value, UUID):
            return value
        if value is None:
            return None
        try:
            return UUID(str(value))
        except Exception:
            return None

    @staticmethod
    def _clean_text(value: Any, *, max_chars: int) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        # Keep the block compact and single-boundary. Whitespace normalization is
        # enough here; XML escaping happens at render time.
        text = " ".join(text.split())
        if max_chars > 0 and len(text) > max_chars:
            return text[: max_chars - 1].rstrip() + "…"
        return text

    @staticmethod
    def _profile_value(user: Any, field: str) -> Any:
        if isinstance(user, dict):
            return user.get(field)
        return getattr(user, field, None)

    @classmethod
    def _projectable_text(cls, value: Any, *, max_chars: int) -> str | None:
        """Cleaned field text, or ``None`` when the field must not be projected.

        The credential decision runs on the whole field, before truncation: a
        credential cut in half by the length budget would otherwise escape the
        value patterns and be projected as a partial secret.
        """
        if is_credential_bearing_text(value):
            return None
        text = cls._clean_text(value, max_chars=0)
        if text is None or (text != value and is_credential_bearing_text(text)):
            return None
        if max_chars > 0 and len(text) > max_chars:
            return text[: max_chars - 1].rstrip() + "…"
        return text

    @classmethod
    def _resolve_display_name(cls, user: Any) -> tuple[str | None, str | None]:
        for field in ("full_name", "username"):
            text = cls._projectable_text(cls._profile_value(user, field), max_chars=cls._MAX_DISPLAY_NAME_CHARS)
            if text:
                return text, field
        return None, None

    @classmethod
    def _resolve_bio(cls, user: Any) -> str | None:
        return cls._projectable_text(cls._profile_value(user, "description"), max_chars=cls._MAX_BIO_CHARS)

    @classmethod
    def _resolve_authenticated_snapshot(
        cls,
        pipeline_state: dict[str, Any] | None,
        resolved_user_id: UUID | None,
    ) -> dict[str, Any] | None:
        if resolved_user_id is None or not isinstance(pipeline_state, dict):
            return None
        # A long-running request snapshot cannot attest that a private field
        # still exists. Both the dynamic DB resolver and the renderer use this gate.
        if needs_live_evidence(cls.filter_type):
            return None
        snapshot = pipeline_state.get(cls._AUTHENTICATED_PROFILE_SNAPSHOT_KEY)
        if not isinstance(snapshot, dict):
            return None
        if cls._coerce_uuid(snapshot.get("user_id")) != resolved_user_id:
            return None
        if not all(key in snapshot for key in ("full_name", "username", "description")):
            return None
        return snapshot

    @classmethod
    def requires_database_for(
        cls,
        *,
        pipeline_state: dict[str, Any],
        user_id: UUID | None = None,
        **_kwargs: Any,
    ) -> bool:
        resolved_user_id = cls._coerce_uuid(user_id)
        if resolved_user_id is None:
            resolved_user_id = cls._coerce_uuid(pipeline_state.get("user_id"))
        if resolved_user_id is None:
            return False
        return cls._resolve_authenticated_snapshot(pipeline_state, resolved_user_id) is None

    async def apply(
        self,
        processor,
        pipeline_state: dict[str, Any],
        user_id: UUID | None = None,
    ) -> list[ContextPart]:
        """Return compact user profile context for the current authenticated user."""
        resolved_user_id = self._coerce_uuid(user_id)
        if resolved_user_id is None and isinstance(pipeline_state, dict):
            resolved_user_id = self._coerce_uuid(pipeline_state.get("user_id"))
        if resolved_user_id is None:
            logger.debug("UserProfileFilter: user_id is required")
            return []

        user = self._resolve_authenticated_snapshot(pipeline_state, resolved_user_id)
        if user is None:
            user = await crud_user.get_user(self.db, resolved_user_id)

        if user is None:
            logger.debug("UserProfileFilter: user not found: %s", resolved_user_id)
            return []

        display_name, display_field = self._resolve_display_name(user)
        bio = self._resolve_bio(user)
        if not display_name and not bio:
            return []

        if needs_live_evidence(self.filter_type):
            record_user_scope(display_field=display_field, has_bio=bool(bio))
        lines = ["<user_profile>"]
        if display_name:
            lines.append(f"  <display_name>{escape(display_name)}</display_name>")
        if bio:
            lines.append(f"  <bio>{escape(bio)}</bio>")
        lines.append("</user_profile>")

        return [
            ContextPart(
                type="system_prompt",
                content="\n".join(lines),
                metadata={"source_filter": "user_profile_filter"},
            )
        ]
