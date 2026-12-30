from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select

from kait_os_main.core.common.corpus_search_projection import (
    build_corpus_search_projection as build_corpus_search_projection,
)
from kait_os_main.core.corpus.asset_contract import AssetContractError, read_asset_contract
from kait_os_main.core.corpus.hygiene_audit_analysis import build_hygiene_report
from kait_os_main.core.corpus.utils.vfs_paths import normalize_optional_vfs_path
from kait_os_main.db_models.corpus import (
    CorpusEdge,
    CorpusProjectionWorkItem,
    CorpusRevisionEvent,
    NeuralImprint,
)
from kait_os_main.db_models.corpus_search import CorpusSearchDocument

DEFAULT_MAX_FINDINGS = 100
MAX_MAX_FINDINGS = 500
DEFAULT_SCAN_LIMIT = 2000
MAX_SCAN_LIMIT = 5000


def _parse_corpus_imprint_locator(locator: Any) -> tuple[UUID, UUID] | None:
    if not isinstance(locator, str):
        return None
    parts = locator.split("/")
    if len(parts) != 4 or parts[0] != "corpus:" or parts[1] != "":
        return None
    try:
        return UUID(parts[2]), UUID(parts[3])
    except (TypeError, ValueError, AttributeError):
        return None


def _referenced_revision_event_ids(imprints: list[Any]) -> set[UUID]:
    event_ids: set[UUID] = set()
    for imprint in imprints:
        try:
            contract = read_asset_contract(getattr(imprint, "imprint_metadata", None))
        except AssetContractError:
            continue
        if contract is None:
            continue
        references = [
            *(contract.get("source_references") or []),
            *(contract.get("verification_references") or []),
        ]
        superseded_by = contract.get("superseded_by")
        if isinstance(superseded_by, dict):
            references.append(superseded_by)
        for reference in references:
            if not isinstance(reference, dict) or reference.get("type") != "revision_event":
                continue
            try:
                event_ids.add(UUID(str(reference.get("locator"))))
            except (TypeError, ValueError, AttributeError):
                continue
    return event_ids


def _referenced_corpus_targets(
    imprints: list[Any],
    *,
    processor_id: UUID,
) -> tuple[set[UUID], set[str]]:
    imprint_ids: set[UUID] = set()
    paths: set[str] = set()
    for imprint in imprints:
        try:
            contract = read_asset_contract(getattr(imprint, "imprint_metadata", None))
        except AssetContractError:
            continue
        if contract is None:
            continue
        references = [
            *(contract.get("source_references") or []),
            *(contract.get("verification_references") or []),
        ]
        superseded_by = contract.get("superseded_by")
        if isinstance(superseded_by, dict):
            references.append(superseded_by)
        for reference in references:
            if not isinstance(reference, dict):
                continue
            reference_type = reference.get("type")
            locator = reference.get("locator")
            if reference_type == "corpus_imprint":
                parsed = _parse_corpus_imprint_locator(locator)
                if parsed is not None and parsed[0] == processor_id:
                    imprint_ids.add(parsed[1])
            elif reference_type == "corpus_path":
                normalized_path = normalize_optional_vfs_path(locator)
                if normalized_path is not None:
                    paths.add(normalized_path)
    return imprint_ids, paths


def _bounded_rows(rows: list[Any], limit: int) -> tuple[list[Any], bool]:
    return rows[:limit], len(rows) > limit


def _bounded_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(parsed, maximum))


def _coverage_entry(*, scanned: int, exhaustive: bool, status: str = "used") -> dict[str, Any]:
    return {"status": status, "scanned": scanned, "exhaustive": exhaustive}


def build_corpus_hygiene_audit(
    *,
    user_id: UUID,
    processor_id: UUID,
    imprints: list[Any],
    edges: list[Any],
    endpoint_imprints: list[Any] | None = None,
    search_documents: list[Any] | None = None,
    projection_work_items: list[Any] | None = None,
    revision_events: list[Any] | None = None,
    coverage: dict[str, Any] | None = None,
    max_findings: int = DEFAULT_MAX_FINDINGS,
    path_prefix: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build a read-only, bounded Corpus hygiene and removal-readiness report."""

    finding_limit = _bounded_int(
        max_findings,
        default=DEFAULT_MAX_FINDINGS,
        minimum=1,
        maximum=MAX_MAX_FINDINGS,
    )
    return build_hygiene_report(
        user_id=user_id,
        processor_id=processor_id,
        imprints=imprints,
        edges=edges,
        endpoint_imprints=endpoint_imprints,
        search_documents=search_documents,
        projection_work_items=projection_work_items,
        revision_events=revision_events,
        coverage=coverage,
        finding_limit=finding_limit,
        path_prefix=path_prefix,
        now=now,
    )

async def audit_corpus_hygiene(
    db,
    *,
    user_id: UUID,
    processor_id: UUID,
    max_findings: int = DEFAULT_MAX_FINDINGS,
    scan_limit: int | None = None,
    path_prefix: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Load a bounded processor-scoped snapshot and return a read-only audit."""

    safe_max_findings = _bounded_int(
        max_findings,
        default=DEFAULT_MAX_FINDINGS,
        minimum=1,
        maximum=MAX_MAX_FINDINGS,
    )
    computed_scan_limit = max(DEFAULT_SCAN_LIMIT, safe_max_findings * 10)
    safe_scan_limit = _bounded_int(
        scan_limit,
        default=computed_scan_limit,
        minimum=100,
        maximum=MAX_SCAN_LIMIT,
    )

    normalized_path_prefix = normalize_optional_vfs_path(path_prefix)
    imprint_scope = [
        NeuralImprint.user_id == user_id,
        NeuralImprint.processor_id == processor_id,
    ]
    if normalized_path_prefix is not None:
        escaped_prefix = normalized_path_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        imprint_path = NeuralImprint.imprint_metadata["path"].as_string()
        imprint_scope.append(
            or_(
                imprint_path == normalized_path_prefix,
                imprint_path.like(f"{escaped_prefix}/%", escape="\\"),
            )
        )
    imprint_result = await db.execute(
        select(NeuralImprint)
        .where(*imprint_scope)
        .order_by(NeuralImprint.imprint_id)
        .limit(safe_scan_limit + 1)
    )
    imprints, imprints_more = _bounded_rows(list(imprint_result.scalars().all()), safe_scan_limit)
    imprint_ids = [getattr(imprint, "imprint_id", None) for imprint in imprints]
    imprint_ids = [imprint_id for imprint_id in imprint_ids if imprint_id is not None]

    reference_imprints: list[Any] = []
    reference_targets_more = False
    reference_imprints_more = False
    if normalized_path_prefix is not None and imprints:
        reference_ids, reference_paths = _referenced_corpus_targets(
            imprints,
            processor_id=processor_id,
        )
        target_tokens = [
            *(("id", value) for value in sorted(reference_ids, key=str)),
            *(("path", value) for value in sorted(reference_paths)),
        ]
        reference_targets_more = len(target_tokens) > safe_scan_limit
        target_tokens = target_tokens[:safe_scan_limit]
        bounded_ids = [value for kind, value in target_tokens if kind == "id"]
        bounded_paths = [value for kind, value in target_tokens if kind == "path"]
        reference_predicates = []
        if bounded_ids:
            reference_predicates.append(NeuralImprint.imprint_id.in_(bounded_ids))
        if bounded_paths:
            reference_predicates.append(
                NeuralImprint.imprint_metadata["path"].as_string().in_(bounded_paths)
            )
        if reference_predicates:
            reference_result = await db.execute(
                select(NeuralImprint)
                .where(
                    NeuralImprint.user_id == user_id,
                    NeuralImprint.processor_id == processor_id,
                    or_(*reference_predicates),
                )
                .order_by(NeuralImprint.imprint_id)
                .limit(safe_scan_limit + 1)
            )
            reference_imprints, reference_imprints_more = _bounded_rows(
                list(reference_result.scalars().all()),
                safe_scan_limit,
            )

    known_imprint_ids = set(imprint_ids)
    imprints_for_audit = list(imprints)
    for reference_imprint in reference_imprints:
        reference_id = getattr(reference_imprint, "imprint_id", None)
        if reference_id is None or reference_id in known_imprint_ids:
            continue
        known_imprint_ids.add(reference_id)
        imprints_for_audit.append(reference_imprint)

    edges: list[Any] = []
    edges_more = False
    if normalized_path_prefix is None or imprint_ids:
        edge_scope = [CorpusEdge.processor_id == processor_id]
        if normalized_path_prefix is not None:
            edge_scope.append(
                or_(
                    CorpusEdge.source_id.in_(imprint_ids),
                    CorpusEdge.target_id.in_(imprint_ids),
                )
            )
        edge_result = await db.execute(
            select(CorpusEdge)
            .where(*edge_scope)
            .order_by(CorpusEdge.edge_id)
            .limit(safe_scan_limit + 1)
        )
        edges, edges_more = _bounded_rows(list(edge_result.scalars().all()), safe_scan_limit)

    endpoint_ids = {
        endpoint_id
        for edge in edges
        for endpoint_id in (getattr(edge, "source_id", None), getattr(edge, "target_id", None))
        if endpoint_id is not None
    }
    endpoint_imprints: list[Any] = []
    if endpoint_ids:
        endpoint_result = await db.execute(
            select(NeuralImprint).where(
                NeuralImprint.user_id == user_id,
                NeuralImprint.processor_id == processor_id,
                NeuralImprint.imprint_id.in_(endpoint_ids),
            )
        )
        endpoint_imprints = list(endpoint_result.scalars().all())

    search_documents: list[Any] | None
    search_more = False
    try:
        document_scope = [
            CorpusSearchDocument.user_id == user_id,
            CorpusSearchDocument.processor_id == processor_id,
        ]
        if normalized_path_prefix is not None:
            document_scope.append(
                or_(
                    CorpusSearchDocument.path == normalized_path_prefix,
                    CorpusSearchDocument.path.like(f"{escaped_prefix}/%", escape="\\"),
                )
            )
        document_query = select(CorpusSearchDocument).where(*document_scope)
        document_result = await db.execute(
            document_query.order_by(CorpusSearchDocument.document_id).limit(safe_scan_limit + 1)
        )
        search_documents, search_more = _bounded_rows(
            list(document_result.scalars().all()),
            safe_scan_limit,
        )
    except Exception:
        search_documents = None

    projection_work_items: list[Any] | None
    work_more = False
    revision_event_ids = sorted(_referenced_revision_event_ids(imprints), key=str)
    revision_reference_more = len(revision_event_ids) > safe_scan_limit
    revision_event_ids = revision_event_ids[:safe_scan_limit]
    revision_events: list[Any] | None
    revision_more = False
    try:
        revision_result = await db.execute(
            select(CorpusRevisionEvent)
            .where(
                CorpusRevisionEvent.user_id == user_id,
                CorpusRevisionEvent.processor_id == processor_id,
                CorpusRevisionEvent.event_id.in_(revision_event_ids),
            )
            .order_by(CorpusRevisionEvent.event_id)
            .limit(safe_scan_limit + 1)
        )
        revision_events, revision_more = _bounded_rows(
            list(revision_result.scalars().all()),
            safe_scan_limit,
        )
    except Exception:
        revision_events = None

    try:
        if normalized_path_prefix is not None and not imprint_ids:
            projection_work_items = []
        else:
            work_scope = [
                CorpusProjectionWorkItem.user_id == user_id,
                CorpusProjectionWorkItem.processor_id == processor_id,
                CorpusProjectionWorkItem.status.in_(("pending", "failed")),
            ]
            if normalized_path_prefix is not None:
                work_scope.append(CorpusProjectionWorkItem.imprint_id.in_(imprint_ids))
            work_result = await db.execute(
                select(CorpusProjectionWorkItem)
                .where(*work_scope)
                .order_by(CorpusProjectionWorkItem.created_at)
                .limit(safe_scan_limit + 1)
            )
            projection_work_items, work_more = _bounded_rows(
                list(work_result.scalars().all()),
                safe_scan_limit,
            )
    except Exception:
        projection_work_items = None

    coverage = {
        "imprints": _coverage_entry(
            scanned=len(imprints),
            exhaustive=(
                not imprints_more
                and not reference_targets_more
                and not reference_imprints_more
            ),
        ),
        "edges": _coverage_entry(scanned=len(edges), exhaustive=not edges_more),
        "search_documents": _coverage_entry(
            scanned=len(search_documents or []),
            exhaustive=search_documents is not None and not search_more,
            status="used" if search_documents is not None else "unavailable",
        ),
        "projection_work_items": _coverage_entry(
            scanned=len(projection_work_items or []),
            exhaustive=projection_work_items is not None and not work_more,
            status="used" if projection_work_items is not None else "unavailable",
        ),

        "revision_events": _coverage_entry(
            scanned=len(revision_events or []),
            exhaustive=(
                revision_events is not None
                and not revision_more
                and not revision_reference_more
            ),
            status="used" if revision_events is not None else "unavailable",
        ),
        "scan_limit": safe_scan_limit,
    }
    return build_corpus_hygiene_audit(
        user_id=user_id,
        processor_id=processor_id,
        imprints=imprints_for_audit,
        edges=edges,
        endpoint_imprints=endpoint_imprints,
        search_documents=search_documents,
        projection_work_items=projection_work_items,
        revision_events=revision_events,
        coverage=coverage,
        max_findings=safe_max_findings,
        path_prefix=path_prefix,
        now=now,
    )

__all__ = [
    "DEFAULT_MAX_FINDINGS",
    "DEFAULT_SCAN_LIMIT",
    "MAX_MAX_FINDINGS",
    "MAX_SCAN_LIMIT",
    "audit_corpus_hygiene",
    "build_corpus_hygiene_audit",
    "build_corpus_search_projection",
]
