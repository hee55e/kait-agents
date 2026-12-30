from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field


class ViewportContextViewport(BaseModel):
    """Identity of the viewport that authored the context."""

    session_id: str = Field(..., description="Viewport backend session ID")
    slot_type: str = Field(..., description="Viewport slot type")
    viewport_id: str | None = Field(default=None, description="Viewport/frontend instance ID if distinct")


class ViewportContextMeta(BaseModel):
    """Metadata about generated viewport context."""

    generated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    truncated: bool = False
    budget: dict[str, Any] = Field(default_factory=dict)


class ViewportAttachmentManifestRow(BaseModel):
    """Turn-scoped attachment consumer row frozen at submit time."""

    attachment_id: str
    source_kind: str
    label: str | None = None
    enabled: bool = True


class ViewportAttachmentManifest(BaseModel):
    """Frozen attachment row manifest consumed for this turn."""

    frozen_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    rows: list[ViewportAttachmentManifestRow] = Field(default_factory=list)


class ViewportContextEnvelope(BaseModel):
    """
    Canonical authored context envelope that viewport producers generate and
    downstream consumers (binding, attachments) can consume consistently.

    Phase-1 compatibility note:
    - `screenshot_base64` is kept as an explicit bridge field so the existing
      BindingContext transport can round-trip without forcing all consumers to
      migrate to attachments in one diff.
    """

    context_version: str = Field(default="v1")
    profile: str = Field(default="fill")
    viewport: ViewportContextViewport
    focus_element: dict[str, Any] | None = None
    state: dict[str, Any] = Field(default_factory=dict)
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    attachment_manifest: ViewportAttachmentManifest | None = None
    screenshot_base64: str | None = None
    meta: ViewportContextMeta = Field(default_factory=ViewportContextMeta)

    model_config = ConfigDict(arbitrary_types_allowed=True)

    @classmethod
    def from_binding_context_dict(
        cls,
        payload: Mapping[str, Any],
        *,
        profile: str = "fill",
        budget: dict[str, Any] | None = None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> "ViewportContextEnvelope":
        state = payload.get("state")
        focus_element = payload.get("focus_element")
        budget_payload = dict(budget or {})

        return cls(
            profile=profile,
            viewport=ViewportContextViewport(
                session_id=_coerce_text(payload.get("session_id") or payload.get("viewport_id")) or "unknown",
                slot_type=_coerce_text(payload.get("viewport_type")) or "unknown",
                viewport_id=_coerce_text(payload.get("viewport_id") or payload.get("session_id")) or None,
            ),
            focus_element=_coerce_mapping(focus_element),
            state=_coerce_mapping(state) or {},
            attachments=list(attachments or []),
            screenshot_base64=_coerce_text(payload.get("screenshot_base64")) or None,
            meta=ViewportContextMeta(
                generated_at=_coerce_text(payload.get("timestamp")) or datetime.now(UTC).isoformat(),
                truncated=False,
                budget=budget_payload,
            ),
        )

    def to_binding_context_dict(self, *, user_id: Any = None) -> dict[str, Any]:
        return {
            "viewport_id": self.viewport.viewport_id or self.viewport.session_id,
            "viewport_type": self.viewport.slot_type,
            "session_id": self.viewport.session_id,
            "user_id": str(user_id) if user_id is not None else None,
            "focus_element": dict(self.focus_element or {}),
            "state": dict(self.state),
            "screenshot_base64": self.screenshot_base64,
            "timestamp": self.meta.generated_at,
        }


def _coerce_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return str(value)


def _coerce_mapping(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, BaseModel):
        return value.model_dump(mode="python")
    return None
