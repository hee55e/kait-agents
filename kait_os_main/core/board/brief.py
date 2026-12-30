from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID

from kait_os_main.utils.json_utils import safe_json_dumps

from .contracts import MAX_BOARD_CONTEXT_CHARS, BoardDomainError

_PRIORITY_TYPES = (
    "context",
    "rule",
    "decision",
    "scene",
    "task",
    "expected_result",
    "observed_result",
    "question",
    "execution",
    "source",
    "note",
)


def _compact_json(value: Any, *, limit: int | None) -> str:
    if value in (None, {}, []):
        return ""
    if isinstance(value, str):
        text = value.strip()
    else:
        text = safe_json_dumps(value, ensure_ascii=False, separators=(",", ":"))
    return text if limit is None or len(text) <= limit else text[: max(0, limit - 1)] + "…"


def _frame_text(frame: Any, *, limit: int | None = 2_000) -> str:
    parts = [str(getattr(frame, "title", "") or "").strip()]
    summary = str(getattr(frame, "summary", "") or "").strip()
    if summary:
        parts.append(summary)
    content = _compact_json(getattr(frame, "content", {}) or {}, limit=limit)
    if content:
        parts.append(content)
    return " — ".join(part for part in parts if part)[:limit]


def build_board_brief(
    *,
    board: Any,
    frames: list[Any],
    attachments: list[Any],
    max_chars: int = 8_000,
) -> str:
    max_chars = max(0, min(int(max_chars), MAX_BOARD_CONTEXT_CHARS))
    ordered = sorted(
        frames,
        key=lambda row: (
            _PRIORITY_TYPES.index(row.frame_type) if row.frame_type in _PRIORITY_TYPES else len(_PRIORITY_TYPES),
            str(row.order_key or ""),
            str(row.frame_id),
        ),
    )
    lines = [
        f"Board: {board.title} ({board.board_id}) rev {board.current_revision}",
        f"Scope: {board.scope}; View: {board.active_view}; Active frame: {board.active_frame_id or 'none'}",
    ]
    if board.description:
        lines.append(f"Description: {str(board.description).strip()}")
    for frame in ordered[:32]:
        text = _frame_text(frame)
        if text:
            lines.append(f"[{frame.frame_type}] {text}")
    refs = [
        f"{row.attachment_kind}:{row.role}:{row.ref_id}"
        for row in attachments[:16]
        if getattr(row, "ref_id", None)
    ]
    if refs:
        lines.append("Linked refs: " + ", ".join(refs))
    brief = "\n".join(lines)
    return brief if len(brief) <= max_chars else (brief[: max_chars - 1] + "…" if max_chars else "")


def canonical_board_digest(payload: Any) -> str:
    canonical = safe_json_dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_projection_descriptor(
    *,
    board_id: UUID,
    basis_revision: int,
    detail: str,
    selected_frame_ids: list[str],
    projection: dict[str, Any],
) -> dict[str, Any]:
    canonical_selected = sorted({str(UUID(str(value))) for value in selected_frame_ids})
    selection_digest = canonical_board_digest(canonical_selected)
    projection_digest = canonical_board_digest(projection)
    descriptor_core = {
        "descriptor_version": "board_projection_descriptor.v1",
        "board_id": str(board_id),
        "basis_revision": int(basis_revision),
        "detail": str(detail),
        "selected_frame_ids": canonical_selected,
        "selection_digest": selection_digest,
        "projection_digest": projection_digest,
    }
    return {
        **descriptor_core,
        "descriptor_digest": canonical_board_digest(descriptor_core),
    }


def _context_brief(board: Any, frames: list[Any], attachments: list[Any]) -> tuple[str, list[tuple[str, int]], dict[str, int], int]:
    """Track summary-row positions; count caps before losing their candidates."""
    text = build_board_brief(board=board, frames=[], attachments=[], max_chars=MAX_BOARD_CONTEXT_CHARS)
    spans: list[tuple[str, int]] = []
    clipped_chars = 0
    ordered = sorted(frames, key=lambda row: (
        _PRIORITY_TYPES.index(row.frame_type) if row.frame_type in _PRIORITY_TYPES else len(_PRIORITY_TYPES),
        str(row.order_key or ""), str(row.frame_id),
    ))
    for frame in ordered[:32]:
        full_text = _frame_text(frame, limit=None)
        prefix = f"\n[{frame.frame_type}] "
        spans.append(("brief_frames", len(text) + len(prefix)))
        retained = full_text[:2_000]
        clipped_chars += len(full_text) - len(retained)
        text += prefix + retained
    refs = [row for row in attachments if getattr(row, "ref_id", None)]
    for index, row in enumerate(refs[:16]):
        prefix = "\nLinked refs: " if index == 0 else ", "
        spans.append(("brief_attachments", len(text) + len(prefix)))
        text += prefix + f"{row.attachment_kind}:{row.role}:{row.ref_id}"
    return text, spans, {"brief_frames": len(frames), "brief_attachments": len(refs)}, clipped_chars


def build_context_projection(
    *,
    board: Any,
    frames: list[Any],
    relations: list[Any],
    attachments: list[Any],
    detail: str,
    selected_frame_ids: list[UUID] | None,
    max_chars: int,
) -> dict[str, Any]:
    """Bound compact UTF-8 JSON *characters* of this entire returned mapping.

    Metadata is included. Service identity/trust/descriptor and viewport/tool
    envelopes are not: those owners add them after hashing this projection.
    A budget too small for immutable selection/identity returns a domain error,
    never a successful oversized payload or a silently evicted focus frame.
    """
    max_chars = min(int(max_chars), MAX_BOARD_CONTEXT_CHARS)
    selected = {UUID(str(value)) for value in selected_frame_ids or []}
    if detail == "selected" and not selected:
        raise BoardDomainError(
            "BOARD_VALIDATION_ERROR", "selected context requires frame_ids", status_code=422
        )

    if detail == "brief":
        included_frames: list[Any] = []
    elif detail == "active":
        active_id = UUID(str(board.active_frame_id)) if board.active_frame_id else None
        neighbors: set[UUID] = set()
        if active_id:
            neighbors.add(active_id)
            for relation in relations:
                source = UUID(str(relation.source_frame_id))
                target = UUID(str(relation.target_frame_id))
                if source == active_id:
                    neighbors.add(target)
                if target == active_id:
                    neighbors.add(source)
        included_frames = [row for row in frames if UUID(str(row.frame_id)) in neighbors]
        included_frames.sort(key=lambda row: UUID(str(row.frame_id)) != active_id)
    else:
        included_frames = [row for row in frames if UUID(str(row.frame_id)) in selected]

    included_ids = {UUID(str(row.frame_id)) for row in included_frames}
    included_relations = [
        row
        for row in relations
        if UUID(str(row.source_frame_id)) in included_ids and UUID(str(row.target_frame_id)) in included_ids
    ]
    included_attachments = [
        row for row in attachments if row.frame_id is None or UUID(str(row.frame_id)) in included_ids
    ]

    frame_payload = [
        {
            "frame_id": str(row.frame_id),
            "parent_frame_id": str(row.parent_frame_id) if row.parent_frame_id else None,
            "frame_type": row.frame_type,
            "title": row.title,
            "summary": row.summary,
            "content": _compact_json(row.content or {}, limit=2_000),
            "status": row.status,
        }
        for row in included_frames[:64]
    ]
    for row, rendered in zip(included_frames, frame_payload):
        full_content = _compact_json(row.content or {}, limit=None)
        if len(full_content) > len(rendered["content"]):
            rendered["omitted_chars"] = {"content": len(full_content) - len(rendered["content"]) + 1}
    rendered_ids = {UUID(row["frame_id"]) for row in frame_payload}
    relation_payload = [
        {
            "relation_id": str(row.relation_id),
            "source_frame_id": str(row.source_frame_id),
            "target_frame_id": str(row.target_frame_id),
            "relation_type": row.relation_type,
            "label": row.label,
        }
        for row in included_relations
        if UUID(str(row.source_frame_id)) in rendered_ids and UUID(str(row.target_frame_id)) in rendered_ids
    ][:128]
    attachment_payload = [
        {
            "attachment_id": str(row.attachment_id),
            "frame_id": str(row.frame_id) if row.frame_id else None,
            "kind": row.attachment_kind,
            "role": row.role,
            "ref_id": row.ref_id,
            "ref_version": row.ref_version or None,
            "media_type": row.media_type,
        }
        for row in included_attachments
        if row.frame_id is None or UUID(str(row.frame_id)) in rendered_ids
    ][:32]
    # Selected/active data already lives in frames; a global brief both duplicates
    # unrelated material and competes with the very focus the caller requested.
    brief, brief_spans, brief_totals, brief_clipped = (
        _context_brief(board, frames, attachments) if detail == "brief" else ("", [], {}, 0)
    )
    payload = {
        "brief": brief,
        "frames": frame_payload,
        "relations": relation_payload,
        "attachments": attachment_payload,
        "selected_frame_ids": sorted(str(value) for value in selected),
        "truncated": False,
        "omitted": {},
        "budget": {"version": 1, "max_chars": max_chars, "scope": "core_projection_json"},
    }
    brief_retained = len(brief)

    def measure() -> int:
        omitted = {
            "frames": len(included_frames) - len(frame_payload),
            "relations": len(included_relations) - len(relation_payload),
            "attachments": len(included_attachments) - len(attachment_payload),
        }
        for kind, total in brief_totals.items():
            missing = total - sum(1 for item_kind, start in brief_spans if item_kind == kind and start < brief_retained)
            if missing:
                omitted[kind] = missing
        missing_chars = brief_clipped + len(brief) - brief_retained
        if missing_chars:
            omitted["brief_chars"] = missing_chars
        payload["omitted"] = omitted
        payload["truncated"] = any(omitted.values()) or any(row.get("omitted_chars") for row in frame_payload)
        if payload["truncated"]:
            payload["budget"]["recovery"] = "board.get with query.frame_ids; verify revision"
        else:
            payload["budget"].pop("recovery", None)
        return len(safe_json_dumps(payload, ensure_ascii=False, separators=(",", ":")))

    def fit_text(container: dict[str, Any], key: str, *, limit: int | None = None) -> None:
        """Clip only text, preserving exact source-char loss and JSON escaping."""
        nonlocal brief_retained
        original = str(container.get(key) or "")
        prior_missing = container.get("omitted_chars", {}).get(key, 0)
        source = original[:-1] if prior_missing and original.endswith("…") else original

        def set_prefix(count: int) -> None:
            nonlocal brief_retained
            container[key] = source[:count] + ("…" if count else "")
            if container is payload:
                brief_retained = count
            else:
                container.setdefault("omitted_chars", {})[key] = prior_missing + len(source) - count

        # The all-empty text case is the safe floor; metadata can itself be too
        # large. The caller then removes lower-priority data or fails explicitly.
        set_prefix(0)
        if measure() > max_chars:
            return
        low, high = 0, max(0, min(len(source), limit if limit is not None else len(source)) - 1)
        while low < high:
            middle = (low + high + 1) // 2
            set_prefix(middle)
            if measure() <= max_chars:
                low = middle
            else:
                high = middle - 1
        set_prefix(low)
        measure()

    # Caps are work bounds, not counting boundaries. Keep all candidate totals
    # and preserve the first (active-first) frame even under severe pressure.
    while measure() > max_chars and (attachment_payload or relation_payload):
        (attachment_payload if attachment_payload else relation_payload).pop()
    if len(brief) > 8_000 or measure() > max_chars:
        fit_text(payload, "brief", limit=8_000)
    while measure() > max_chars and len(frame_payload) > 1:
        frame_payload.pop()
    if frame_payload:
        for key in ("content", "summary", "title"):
            if measure() <= max_chars:
                break
            if frame_payload[0].get(key):
                fit_text(frame_payload[0], key)
    minimum = measure()
    if minimum > max_chars:
        raise BoardDomainError(
            "BOARD_CONTEXT_BUDGET_TOO_SMALL",
            "Context budget cannot hold selection metadata and focus identity",
            status_code=422,
            details={
                "max_chars": max_chars, "min_chars": minimum,
                "next_action": "increase_max_chars_or_narrow_frame_ids",
            },
        )
    return payload
