from __future__ import annotations

from collections import Counter
from uuid import UUID


class FindingCollector:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.findings: list[dict[str, object]] = []
        self.counts: Counter[str] = Counter()

    def add(self, finding_type: str, *, severity: str, **details: object) -> None:
        self.counts[finding_type] += 1
        if len(self.findings) >= self.limit:
            return
        self.findings.append({"type": finding_type, "severity": severity, **details})


def _compatibility_readiness(
    *,
    is_on_mismatches: int,
    legacy_tag_nodes: int,
    legacy_tag_edges: int,
    coverage_complete: bool,
) -> dict[str, object]:
    return {
        "is_on": {
            "ready": False,
            "status": "blocked",
            "scope_evidence_complete": coverage_complete,
            "data_evidence": {"projection_mismatches": is_on_mismatches},
            "blockers": [
                "DB/search projection/context-filter compatibility consumers still read or mirror is_on.",
                "A dedicated schema migration and zero-runtime-read/write audit are required.",
            ],
            "rollback_condition": "Restore the compatibility mirror until context_projection-only reads and writes are verified across filters, API, search projection, SDK, and Studio.",
        },
        "set_active_aliases": {
            "ready": False,
            "status": "unproven",
            "scope_evidence_complete": False,
            "data_evidence": {"usage_telemetry": "unavailable"},
            "blockers": [
                "Runtime input normalization still accepts set_active/corpus_set_active.",
                "Stored allowed_tools values and historical tool-call rendering have not been proven alias-free.",
            ],
            "rollback_condition": "Re-enable aliases if stored calls or historical receipts fail canonical context_projection replay.",
        },
        "legacy_tag_nodes": {
            "ready": False,
            "status": "blocked" if legacy_tag_nodes or legacy_tag_edges else "unproven",
            "scope_evidence_complete": coverage_complete,
            "data_evidence": {
                "tag_nodes": legacy_tag_nodes,
                "tagged_with_edges": legacy_tag_edges,
            },
            "blockers": [
                "A processor-scoped audit cannot prove that all user/processors are free of legacy tag rows.",
                "Runtime cleanup/visibility guards must remain until an explicit global migration audit reports zero legacy rows.",
            ],
            "rollback_condition": "Keep metadata tags authoritative and restore cleanup/visibility guards if legacy tag rows reappear.",
        },
    }


def assemble_hygiene_report(
    *,
    user_id: UUID,
    processor_id: UUID,
    path_prefix: str | None,
    evaluated_at: str,
    coverage: dict[str, object],
    collector: FindingCollector,
    is_on_mismatches: int,
    legacy_tag_nodes: int,
    legacy_tag_edges: int,
    search_status: str,
    work_status: str,
) -> dict[str, object]:
    surface_coverage = [
        coverage.get(name)
        for name in (
            "imprints",
            "edges",
            "search_documents",
            "projection_work_items",
            "revision_events",
        )
    ]
    coverage_complete = path_prefix is None and bool(surface_coverage) and all(
        isinstance(item, dict)
        and item.get("status") == "used"
        and bool(item.get("exhaustive", False))
        for item in surface_coverage
    )
    removal_readiness = _compatibility_readiness(
        is_on_mismatches=is_on_mismatches,
        legacy_tag_nodes=legacy_tag_nodes,
        legacy_tag_edges=legacy_tag_edges,
        coverage_complete=coverage_complete,
    )
    total_findings = sum(collector.counts.values())
    degraded = search_status == "unavailable" or work_status == "unavailable"
    partial = not coverage_complete or degraded
    status = "partial" if partial else ("findings" if total_findings else "clean")
    return {
        "status": status,
        "read_only": True,
        "dry_run": True,
        "durable_authority": "neural_imprints+corpus_edges+corpus_revision_events",
        "derived_projections": ["corpus_search_documents", "chroma"],
        "scope": {
            "user_id": str(user_id),
            "processor_id": str(processor_id),
            **({"path_prefix": path_prefix} if path_prefix is not None else {}),
        },
        "evaluated_at": evaluated_at,
        "coverage": coverage,
        "summary": {
            "finding_count": total_findings,
            "returned_findings": len(collector.findings),
            "findings_truncated": total_findings > len(collector.findings),
            "finding_counts": dict(sorted(collector.counts.items())),
            "projection_health": {
                "search_documents": search_status,
                "recovery_work": work_status,
            },
        },
        "findings": collector.findings,
        "removal_readiness": removal_readiness,
        "cleanup_policy": {
            "automatic_cleanup": False,
            "requires_review": True,
            "next_step": "Use scoped dry-run/migration evidence before any delete, merge, move, or compatibility removal.",
        },
    }


__all__ = ["FindingCollector", "assemble_hygiene_report"]
