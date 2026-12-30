"""Single feedback domain authority. Caller owns commit/rollback and trusted identity."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID

from kait_os_main.db_models.feedback import FeedbackEvent, FeedbackItem
from kait_os_main.utils.logger import redact_sensitive_text
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

STATUSES = {"submitted", "in_progress", "deferred", "completed", "rejected"}
KINDS = {"bug", "usability", "efficiency", "idea"}
PRIORITIES = {"low", "normal", "high", "critical"}
CLOSED = {"completed", "rejected"}


class FeedbackError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _text(value, field, maximum=8000, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value.strip()):
        raise FeedbackError("INVALID_ARGUMENT", f"{field} must be nonempty text")
    value = value.strip()
    if len(value) > maximum:
        raise FeedbackError("INVALID_ARGUMENT", f"{field} exceeds {maximum} characters")
    return redact_sensitive_text(value)


def _choice(value, choices, field):
    if not isinstance(value, str) or value not in choices:
        raise FeedbackError("INVALID_ARGUMENT", f"{field} must be one of {', '.join(sorted(choices))}")
    return value


def _uuid(value, field="feedback_id"):
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise FeedbackError("INVALID_ARGUMENT", f"{field} must be a UUID") from None


def _number(value, field, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise FeedbackError("INVALID_ARGUMENT", f"{field} must be an integer in {minimum}..{maximum}")
    return value


def _summary(item, detail=False):
    result = {k: getattr(item, k) for k in ("title", "kind", "area", "status", "priority", "occurrences", "version")}
    result.update(
        feedback_id=str(item.feedback_id),
        duplicate_of=str(item.duplicate_of) if item.duplicate_of else None,
        created_at=item.created_at.isoformat() if item.created_at else None,
        updated_at=item.updated_at.isoformat() if item.updated_at else None,
    )
    if detail:
        result.update(description=item.description, details=item.details, actor=item.actor)
    return result


def _fingerprint(title, description, kind, area, details):
    return hashlib.sha256(
        json.dumps(
            [title.casefold(), description, kind, area.casefold(), details], ensure_ascii=False, sort_keys=True
        ).encode()
    ).hexdigest()


class FeedbackService:
    async def _account_lock(self, db, user_id):
        if db.get_bind().dialect.name == "postgresql":
            lock = int.from_bytes(hashlib.sha256(str(user_id).encode()).digest()[:8], "big", signed=True)
            await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})

    async def _load(self, db, user_id, feedback_id, lock=False):
        stmt = select(FeedbackItem).where(
            FeedbackItem.user_id == user_id, FeedbackItem.feedback_id == _uuid(feedback_id)
        )
        if lock:
            stmt = stmt.with_for_update()
        stmt = stmt.execution_options(populate_existing=True)
        item = (await db.execute(stmt)).scalar_one_or_none()
        if item is None:
            raise FeedbackError("NOT_FOUND", "Feedback not found in this account")
        return item

    def _event(self, db, item, kind, content, actor):
        db.add(FeedbackEvent(feedback_id=item.feedback_id, event_type=kind, content=content, actor=actor))

    async def execute(
        self, db: AsyncSession, *, user_id: UUID, action: str, payload: dict, actor: dict | None = None
    ) -> dict:
        user_id = _uuid(user_id, "user_id")
        actor = {
            k: str(v)
            for k, v in (actor or {}).items()
            if k in {"ai_instance_id", "processor_id", "session_id", "execution_id"} and v is not None
        }
        allowed = {
            "submit": {
                "title",
                "description",
                "kind",
                "area",
                "priority",
                "expected",
                "actual",
                "impact",
                "suggestion",
                "evidence",
                "idempotency_key",
            },
            "list": {"query", "statuses", "include_closed", "kind", "area", "limit", "offset"},
            "get": {"feedback_id", "limit", "offset"},
            "update": {
                "feedback_id",
                "status",
                "title",
                "description",
                "priority",
                "reason",
                "verification",
                "duplicate_of",
                "expected_version",
                "expected",
                "actual",
                "impact",
                "suggestion",
                "evidence",
            },
            "comment": {"feedback_id", "content", "expected_version"},
        }
        if action not in allowed:
            raise FeedbackError("INVALID_ACTION", "Use submit, list, get, update or comment")
        if not isinstance(payload, dict) or set(payload) - allowed[action]:
            raise FeedbackError("INVALID_ARGUMENT", "Unexpected fields for feedback action")
        if action == "submit":
            return await self._submit(db, user_id, payload, actor)
        if action == "list":
            return await self._list(db, user_id, payload)
        if action != "get":
            await self._account_lock(db, user_id)
        item = await self._load(db, user_id, payload.get("feedback_id"), lock=action != "get")
        if action == "get":
            limit = _number(payload.get("limit", 30), "limit", 1, 100)
            offset = _number(payload.get("offset", 0), "offset", 0, 1000000)
            events = (
                (
                    await db.execute(
                        select(FeedbackEvent)
                        .where(FeedbackEvent.feedback_id == item.feedback_id)
                        .order_by(FeedbackEvent.created_at.desc(), FeedbackEvent.event_id.desc())
                        .offset(offset)
                        .limit(limit + 1)
                    )
                )
                .scalars()
                .all()
            )
            return {
                "item": _summary(item, True),
                "events": [
                    {
                        "event_id": str(e.event_id),
                        "type": e.event_type,
                        "content": e.content,
                        "actor": e.actor,
                        "created_at": e.created_at.isoformat(),
                    }
                    for e in events[:limit]
                ],
                "has_more": len(events) > limit,
                "offset": offset,
            }
        expected = payload.get("expected_version")
        if expected is not None and _number(expected, "expected_version", 1, 2147483647) != item.version:
            raise FeedbackError("VERSION_CONFLICT", "Feedback changed; get current version before updating")
        if action == "comment":
            content = _text(payload.get("content"), "content", required=True)
            self._event(db, item, "comment", {"content": content}, actor)
        else:
            changes = {}
            for key in ("title", "description", "status", "priority", "duplicate_of"):
                if key not in payload:
                    continue
                value = payload[key]
                if key in {"title", "description"}:
                    value = _text(value, key, 255 if key == "title" else 8000, True)
                elif key == "status":
                    value = _choice(value, STATUSES, key)
                elif key == "priority":
                    value = _choice(value, PRIORITIES, key)
                elif value is not None:
                    target = await self._load(db, user_id, value)
                    if target.feedback_id == item.feedback_id:
                        raise FeedbackError("INVALID_ARGUMENT", "Cannot mark feedback as its own duplicate")
                    if target.duplicate_of is not None:
                        raise FeedbackError(
                            "INVALID_ARGUMENT", "Use the canonical duplicate target, not a duplicate chain"
                        )
                    # A linked item cannot itself become a duplicate target chain.
                    inbound = (
                        await db.execute(
                            select(FeedbackItem.feedback_id)
                            .where(FeedbackItem.user_id == user_id, FeedbackItem.duplicate_of == item.feedback_id)
                            .limit(1)
                        )
                    ).first()
                    if inbound:
                        raise FeedbackError(
                            "INVALID_ARGUMENT", "Relink existing duplicates before merging their canonical item"
                        )
                    value = target.feedback_id
                changes[key] = value
            reason = _text(payload.get("reason"), "reason")
            verification = _text(payload.get("verification"), "verification")
            detail_fields = {"expected", "actual", "impact", "suggestion", "evidence"} & payload.keys()
            if detail_fields:
                if not reason:
                    raise FeedbackError("REASON_REQUIRED", "Detail correction requires a reason")
                if expected is None:
                    raise FeedbackError("VERSION_REQUIRED", "Detail correction requires expected_version from get")
                details = dict(item.details or {})
                for key in sorted(detail_fields):
                    if key == "evidence":
                        evidence = payload[key]
                        if not isinstance(evidence, list) or len(evidence) > 20:
                            raise FeedbackError("INVALID_ARGUMENT", "evidence must contain at most 20 references")
                        details[key] = [_text(v, "evidence", 1000, True) for v in evidence]
                    else:
                        details[key] = _text(payload[key], key, required=True)
                changes["details"] = details
            new_status = changes.get("status")
            if new_status == "completed" and not verification:
                raise FeedbackError(
                    "VERIFICATION_REQUIRED", "Completion requires the change and observed verification result"
                )
            if new_status in {"deferred", "rejected"} and not reason:
                raise FeedbackError("REASON_REQUIRED", "Deferral or rejection requires a reason")
            if changes.get("duplicate_of") and not reason:
                raise FeedbackError("REASON_REQUIRED", "Duplicate merge requires a reason")
            if not changes and not reason and not verification:
                raise FeedbackError("INVALID_ARGUMENT", "No update provided")
            before = {
                k: str(getattr(item, k)) if k == "duplicate_of" and getattr(item, k) else getattr(item, k)
                for k in changes
            }
            for key, value in changes.items():
                setattr(item, key, value)
            if {"title", "description", "details"} & changes.keys():
                item.fingerprint = _fingerprint(item.title, item.description, item.kind, item.area, item.details)
            self._event(
                db,
                item,
                "updated",
                {
                    "before": before,
                    "after": {k: str(v) if isinstance(v, UUID) else v for k, v in changes.items()},
                    "reason": reason,
                    "verification": verification,
                },
                actor,
            )
        item.version += 1
        item.updated_at = datetime.now(UTC)
        await db.flush()
        return {"item": _summary(item, True)}

    async def _submit(self, db, user_id, p, actor):
        title = _text(p.get("title"), "title", 255, True)
        description = _text(p.get("description"), "description", 8000, True)
        kind = _choice(p.get("kind", "usability"), KINDS, "kind")
        priority = _choice(p.get("priority", "normal"), PRIORITIES, "priority")
        area = _text(p.get("area", "system"), "area", 120, True)
        details = {k: _text(p[k], k) for k in ("expected", "actual", "impact", "suggestion") if k in p}
        evidence = p.get("evidence", [])
        if not isinstance(evidence, list) or len(evidence) > 20:
            raise FeedbackError("INVALID_ARGUMENT", "evidence must contain at most 20 references")
        details["evidence"] = [_text(v, "evidence", 1000, True) for v in evidence]
        key = _text(p.get("idempotency_key"), "idempotency_key", 160) or None
        fingerprint = _fingerprint(title, description, kind, area, details)
        await self._account_lock(db, user_id)
        if key:
            existing = (
                await db.execute(
                    select(FeedbackItem)
                    .where(FeedbackItem.user_id == user_id, FeedbackItem.idempotency_key == key)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if existing:
                submitted = (
                    await db.execute(
                        select(FeedbackEvent)
                        .where(
                            FeedbackEvent.feedback_id == existing.feedback_id, FeedbackEvent.event_type == "submitted"
                        )
                        .limit(1)
                    )
                ).scalar_one_or_none()
                original = (
                    submitted.content.get("request_fingerprint", existing.fingerprint)
                    if submitted
                    else existing.fingerprint
                )
                if original != fingerprint:
                    raise FeedbackError("IDEMPOTENCY_CONFLICT", "Idempotency key belongs to different feedback")
                return {"item": _summary(existing), "idempotent_replay": True, "deduplicated": False}
        existing = (
            await db.execute(
                select(FeedbackItem)
                .where(
                    FeedbackItem.user_id == user_id,
                    FeedbackItem.fingerprint == fingerprint,
                    FeedbackItem.status.notin_(CLOSED),
                )
                .order_by(FeedbackItem.created_at)
                .limit(1)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        # Keyed submissions retain their own durable retry identity; unkeyed exact repeats accumulate.
        if existing and not key:
            existing.occurrences += 1
            existing.version += 1
            existing.updated_at = datetime.now(UTC)
            self._event(db, existing, "observed_again", {"evidence": details["evidence"]}, actor)
            await db.flush()
            return {"item": _summary(existing), "deduplicated": True, "idempotent_replay": False}
        item = FeedbackItem(
            user_id=user_id,
            title=title,
            description=description,
            kind=kind,
            area=area,
            priority=priority,
            details=details,
            actor=actor,
            fingerprint=fingerprint,
            idempotency_key=key,
        )
        db.add(item)
        await db.flush()
        self._event(db, item, "submitted", {"request_fingerprint": fingerprint}, actor)
        await db.flush()
        return {"item": _summary(item, True), "deduplicated": False, "idempotent_replay": False}

    async def _list(self, db, user_id, p):
        conditions = [FeedbackItem.user_id == user_id]
        statuses = p.get("statuses")
        include_closed = p.get("include_closed", False)
        if not isinstance(include_closed, bool):
            raise FeedbackError("INVALID_ARGUMENT", "include_closed must be boolean")
        if statuses is not None:
            if not isinstance(statuses, list) or not statuses:
                raise FeedbackError("INVALID_ARGUMENT", "statuses must be a nonempty list")
            conditions.append(FeedbackItem.status.in_([_choice(s, STATUSES, "statuses") for s in statuses]))
        elif not include_closed:
            conditions.append(FeedbackItem.status.notin_(CLOSED))
        for field, choices in (("kind", KINDS), ("area", None)):
            if field in p:
                value = _choice(p[field], choices, field) if choices else _text(p[field], field, 120, True)
                conditions.append(getattr(FeedbackItem, field) == value)
        if p.get("query") is not None:
            query = _text(p["query"], "query", 255, True)
            pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            conditions.append(
                or_(
                    FeedbackItem.title.ilike(pattern, escape="\\"),
                    FeedbackItem.description.ilike(pattern, escape="\\"),
                    FeedbackItem.area.ilike(pattern, escape="\\"),
                )
            )
        limit = _number(p.get("limit", 20), "limit", 1, 100)
        offset = _number(p.get("offset", 0), "offset", 0, 1000000)
        total = (await db.execute(select(func.count()).select_from(FeedbackItem).where(*conditions))).scalar_one()
        items = (
            (
                await db.execute(
                    select(FeedbackItem)
                    .where(*conditions)
                    .order_by(FeedbackItem.updated_at.desc(), FeedbackItem.feedback_id)
                    .offset(offset)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return {
            "items": [_summary(i) for i in items],
            "total": total,
            "offset": offset,
            "limit": limit,
            "has_more": offset + len(items) < total,
        }
