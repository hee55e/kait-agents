from __future__ import annotations

import hashlib
import logging
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased

from kait_os_main.db_models.corpus import CorpusEdge, CorpusRevisionEvent, NeuralImprint

logger = logging.getLogger(__name__)

DEFAULT_STALE_AFTER_DAYS = 180
_MIN_DUPLICATE_TEXT_CHARS = 80


def _normalize_duplicate_text(value: Any) -> str:
    text = str(value or "").strip().casefold()
    return " ".join(text.split())


def _content_fingerprint(value: Any) -> str | None:
    normalized = _normalize_duplicate_text(value)
    if len(normalized) < _MIN_DUPLICATE_TEXT_CHARS:
        return None
    return hashlib.sha256(normalized.encode("utf-8", errors="surrogatepass")).hexdigest()


def _coerce_uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _ensure_quality(record: dict[str, Any]) -> dict[str, Any]:
    current = record.get("recall_quality")
    if isinstance(current, dict):
        quality = current
    else:
        quality = {}
        record["recall_quality"] = quality
    signals = quality.get("signals")
    if not isinstance(signals, list):
        quality["signals"] = []
    return quality


def _append_signal(quality: dict[str, Any], signal: str) -> None:
    signals = quality.setdefault("signals", [])
    if signal not in signals:
        signals.append(signal)


async def _load_latest_revision_times(
    db,
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_ids: list[UUID],
) -> tuple[dict[UUID, datetime], str]:
    if not imprint_ids or db is None or not hasattr(db, "execute"):
        return {}, "unavailable"
    try:
        result = await db.execute(
            select(
                CorpusRevisionEvent.imprint_id,
                func.max(CorpusRevisionEvent.created_at).label("last_revision_at"),
            )
            .where(
                CorpusRevisionEvent.user_id == user_id,
                CorpusRevisionEvent.processor_id == processor_id,
                CorpusRevisionEvent.imprint_id.in_(imprint_ids),
            )
            .group_by(CorpusRevisionEvent.imprint_id)
        )
    except Exception as exc:
        logger.info("[CorpusRecallQuality] revision freshness unavailable: %s", exc)
        return {}, "error"

    revisions: dict[UUID, datetime] = {}
    for row in result.fetchall():
        imprint_id = _coerce_uuid(getattr(row, "imprint_id", None))
        revision_at = getattr(row, "last_revision_at", None)
        if imprint_id is not None and isinstance(revision_at, datetime):
            revisions[imprint_id] = revision_at
    return revisions, "used" if revisions else "empty"


async def _load_contradiction_pairs(
    db,
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_ids: list[UUID],
) -> tuple[list[tuple[UUID, UUID]], str]:
    if not imprint_ids or db is None or not hasattr(db, "execute"):
        return [], "unavailable"
    source = aliased(NeuralImprint)
    target = aliased(NeuralImprint)
    try:
        result = await db.execute(
            select(CorpusEdge.source_id, CorpusEdge.target_id)
            .join(source, source.imprint_id == CorpusEdge.source_id)
            .join(target, target.imprint_id == CorpusEdge.target_id)
            .where(
                CorpusEdge.processor_id == processor_id,
                CorpusEdge.relation_type == "contradicts",
                source.user_id == user_id,
                source.processor_id == processor_id,
                target.user_id == user_id,
                target.processor_id == processor_id,
                or_(CorpusEdge.source_id.in_(imprint_ids), CorpusEdge.target_id.in_(imprint_ids)),
            )
        )
    except Exception as exc:
        logger.info("[CorpusRecallQuality] contradiction relations unavailable: %s", exc)
        return [], "error"

    pairs: list[tuple[UUID, UUID]] = []
    for row in result.fetchall():
        source_id = _coerce_uuid(getattr(row, "source_id", None))
        target_id = _coerce_uuid(getattr(row, "target_id", None))
        if source_id is not None and target_id is not None:
            pairs.append((source_id, target_id))
    return pairs, "used" if pairs else "empty"


async def enrich_corpus_recall_quality(
    *,
    db,
    user_id: UUID,
    processor_id: UUID,
    records: list[dict[str, Any]],
    stale_after_days: int = DEFAULT_STALE_AFTER_DAYS,
) -> dict[str, Any]:
    """Annotate search records with derived recall-quality diagnostics.

    These signals are advisory read-time projections. They never mutate or replace
    NeuralImprint/CorpusEdge/revision-event truth.
    """

    by_id: dict[UUID, dict[str, Any]] = {}
    for record in records:
        imprint_id = _coerce_uuid(record.get("imprint_id"))
        if imprint_id is not None:
            by_id[imprint_id] = record
    imprint_ids = list(by_id)

    duplicate_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        fingerprint = _content_fingerprint(record.get("_quality_content"))
        if fingerprint:
            duplicate_groups[fingerprint].append(record)

    for fingerprint, group in duplicate_groups.items():
        if len(group) < 2:
            continue
        bounded = any(not bool(record.get("_quality_text_complete", True)) for record in group)
        signal = "possible_duplicate_bounded" if bounded else "duplicate_content"
        for record in group:
            quality = _ensure_quality(record)
            _append_signal(quality, signal)
            quality["duplicate_group"] = fingerprint[:16]
            quality["duplicate_candidates"] = [
                {
                    "imprint_id": str(other.get("imprint_id") or ""),
                    "path": other.get("path"),
                }
                for other in group
                if other is not record
            ]

    revision_times, freshness_status = await _load_latest_revision_times(
        db,
        user_id=user_id,
        processor_id=processor_id,
        imprint_ids=imprint_ids,
    )
    now = datetime.now(timezone.utc)
    safe_stale_days = max(1, int(stale_after_days))
    for imprint_id, revision_at in revision_times.items():
        record = by_id.get(imprint_id)
        if record is None:
            continue
        if revision_at.tzinfo is None:
            revision_at = revision_at.replace(tzinfo=timezone.utc)
        age_days = max(0, (now - revision_at.astimezone(timezone.utc)).days)
        quality = _ensure_quality(record)
        quality["last_revision_at"] = revision_at.isoformat()
        quality["age_days"] = age_days
        if age_days >= safe_stale_days:
            _append_signal(quality, "possibly_stale")

    contradiction_pairs, contradiction_status = await _load_contradiction_pairs(
        db,
        user_id=user_id,
        processor_id=processor_id,
        imprint_ids=imprint_ids,
    )
    for source_id, target_id in contradiction_pairs:
        for current_id, other_id in ((source_id, target_id), (target_id, source_id)):
            record = by_id.get(current_id)
            if record is None:
                continue
            quality = _ensure_quality(record)
            _append_signal(quality, "explicit_contradiction")
            partners = quality.setdefault("contradicts_with", [])
            partner_record = by_id.get(other_id)
            partner = {
                "imprint_id": str(other_id),
                "path": partner_record.get("path") if partner_record else None,
            }
            if partner not in partners:
                partners.append(partner)

    signal_counts: Counter[str] = Counter()
    for record in records:
        quality = record.get("recall_quality")
        if not isinstance(quality, dict):
            continue
        signals = quality.get("signals")
        if isinstance(signals, list):
            signal_counts.update(str(signal) for signal in signals)
        if not signals and set(quality) <= {"signals"}:
            record.pop("recall_quality", None)

    return {
        "status": "used" if records else "empty",
        "derived": True,
        "durable_authority": "neural_imprints+corpus_edges+corpus_revision_events",
        "stale_after_days": safe_stale_days,
        "signal_counts": dict(sorted(signal_counts.items())),
        "freshness": freshness_status,
        "contradictions": contradiction_status,
        "duplicates": "used" if any(len(group) > 1 for group in duplicate_groups.values()) else "empty",
    }


__all__ = [
    "DEFAULT_STALE_AFTER_DAYS",
    "enrich_corpus_recall_quality",
]
