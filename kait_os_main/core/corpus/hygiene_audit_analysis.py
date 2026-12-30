from __future__ import annotations

import hashlib
import posixpath
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from kait_os_main.core.common.corpus_search_projection import (
    SOURCE_VERSION as SEARCH_SOURCE_VERSION,
)
from kait_os_main.core.common.corpus_search_projection import (
    build_corpus_search_projection,
)
from kait_os_main.core.corpus.asset_contract import (
    ASSET_CONTRACT_KEY,
    AssetContractError,
    read_asset_contract,
)
from kait_os_main.core.corpus.context_projection import (
    is_on_from_context_projection,
    normalize_context_projection,
)
from kait_os_main.core.corpus.hygiene_audit_report import (
    FindingCollector,
    assemble_hygiene_report,
)
from kait_os_main.core.corpus.utils.vfs_paths import (
    VFS_ROOT_KINDS,
    infer_kind_from_imprint_type,
    infer_kind_from_path,
    is_folder_imprint,
    is_tag_imprint,
    normalize_optional_vfs_path,
    normalize_vfs_path,
    parent_vfs_path,
    path_is_within_root,
    resolve_vfs_path_from_imprint,
)

_MIN_DUPLICATE_TEXT_CHARS = 80


def _uuid_text(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


def _now_utc(now: datetime | None = None) -> datetime:
    value = now or datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_aware_datetime(value: object) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _parse_corpus_imprint_locator(locator: object) -> tuple[UUID, UUID] | None:
    if not isinstance(locator, str):
        return None
    parts = locator.split("/")
    if len(parts) != 4 or parts[0] != "corpus:" or parts[1] != "":
        return None
    try:
        return UUID(parts[2]), UUID(parts[3])
    except (TypeError, ValueError, AttributeError):
        return None


def _normalized_content_fingerprint(value: object) -> str | None:
    normalized = " ".join(str(value or "").strip().casefold().split())
    if len(normalized) < _MIN_DUPLICATE_TEXT_CHARS:
        return None
    return hashlib.sha256(normalized.encode("utf-8", errors="surrogatepass")).hexdigest()


def _edge_endpoint_map(imprints: list[object], endpoint_imprints: list[object] | None) -> dict[object, object]:
    rows = list(imprints)
    if endpoint_imprints:
        rows.extend(endpoint_imprints)
    return {
        getattr(imprint, "imprint_id", None): imprint
        for imprint in rows
        if getattr(imprint, "imprint_id", None) is not None
    }


def _projection_drift(expected: object, actual: object) -> list[str]:
    fields = (
        "path",
        "folder",
        "name",
        "kind",
        "imprint_type",
        "node_type",
        "is_on",
        "context_projection",
        "is_dir",
        "source_version",
    )
    changed: list[str] = []
    for field in fields:
        expected_value = SEARCH_SOURCE_VERSION if field == "source_version" else getattr(expected, field, None)
        actual_value = getattr(actual, field, None)
        if expected_value != actual_value:
            changed.append(field)
    return changed


class _CorpusHygieneAnalyzer:
    def __init__(
        self,
        *,
        user_id: UUID,
        processor_id: UUID,
        imprints: list[object],
        edges: list[object],
        endpoint_imprints: list[object] | None,
        search_documents: list[object] | None,
        projection_work_items: list[object] | None,
        revision_events: list[object] | None,
        coverage: dict[str, object] | None,
        finding_limit: int,
        path_prefix: str | None,
        now: datetime | None,
    ) -> None:
        self.user_id = user_id
        self.processor_id = processor_id
        self.edges = edges
        self.search_documents = search_documents
        self.projection_work_items = projection_work_items
        self.coverage = dict(coverage or {})
        self.path_prefix = normalize_optional_vfs_path(path_prefix)
        self.evaluated_at = _now_utc(now)
        self.collector = FindingCollector(finding_limit)
        self.is_on_mismatches = 0
        self.legacy_tag_nodes = 0
        self.legacy_tag_edges = 0
        self.path_by_id: dict[object, str] = {}
        self.ids_by_path: dict[str, list[object]] = defaultdict(list)
        self.duplicate_groups: dict[str, list[object]] = defaultdict(list)
        self.parent_ids_by_child: dict[object, list[object]] = defaultdict(list)

        self.processor_imprints = [
            imprint
            for imprint in imprints
            if getattr(imprint, "user_id", None) == user_id
            and getattr(imprint, "processor_id", None) == processor_id
        ]
        self.scoped_imprints = [
            imprint
            for imprint in self.processor_imprints
            if self.path_prefix is None
            or path_is_within_root(resolve_vfs_path_from_imprint(imprint), self.path_prefix)
        ]
        self.scoped_imprint_ids = {
            getattr(imprint, "imprint_id", None)
            for imprint in self.scoped_imprints
            if getattr(imprint, "imprint_id", None) is not None
        }
        if self.path_prefix is not None:
            self.coverage["scope"] = {
                "path_prefix": self.path_prefix,
                "matched_imprints": len(self.scoped_imprints),
            }
        self.by_id = {
            getattr(imprint, "imprint_id", None): imprint
            for imprint in self.scoped_imprints
            if getattr(imprint, "imprint_id", None) is not None
        }
        self.processor_paths_by_id = {
            getattr(imprint, "imprint_id", None): resolve_vfs_path_from_imprint(imprint)
            for imprint in self.processor_imprints
            if getattr(imprint, "imprint_id", None) is not None
        }
        self.processor_ids_by_path: dict[str, list[object]] = defaultdict(list)
        self.processor_asset_contracts: dict[object, dict[str, object]] = {}
        self._index_processor_assets()
        self.processor_by_id = {
            getattr(imprint, "imprint_id", None): imprint
            for imprint in self.processor_imprints
            if getattr(imprint, "imprint_id", None) is not None
        }
        self.endpoint_by_id = _edge_endpoint_map(self.scoped_imprints, endpoint_imprints)
        imprint_coverage = self.coverage.get("imprints")
        self.imprint_exhaustive = (
            isinstance(imprint_coverage, dict) and imprint_coverage.get("exhaustive") is True
        )
        revision_coverage = self.coverage.get("revision_events")
        self.revision_event_exhaustive = (
            revision_events is not None
            and isinstance(revision_coverage, dict)
            and revision_coverage.get("exhaustive") is True
        )
        self.revision_event_by_id = {
            getattr(event, "event_id", None): event
            for event in (revision_events or [])
            if getattr(event, "event_id", None) is not None
            and getattr(event, "user_id", None) == user_id
            and getattr(event, "processor_id", None) == processor_id
        }

    @property
    def add_finding(self) -> Callable[..., None]:
        return self.collector.add

    def _index_processor_assets(self) -> None:
        for imprint in self.processor_imprints:
            imprint_id = getattr(imprint, "imprint_id", None)
            if imprint_id is None:
                continue
            self.processor_ids_by_path[self.processor_paths_by_id[imprint_id]].append(imprint_id)
            try:
                contract = read_asset_contract(getattr(imprint, "imprint_metadata", None))
            except AssetContractError:
                continue
            if contract is not None:
                self.processor_asset_contracts[imprint_id] = contract

    def _resolve_internal_asset_reference(
        self,
        reference: object,
    ) -> tuple[object | None, str | None, dict[str, object]]:
        if not isinstance(reference, dict):
            return None, "asset_reference_malformed", {}
        reference_type = reference.get("type")
        locator = reference.get("locator")
        if reference_type == "corpus_imprint":
            parsed_locator = _parse_corpus_imprint_locator(locator)
            if parsed_locator is None:
                return None, "asset_reference_malformed", {}
            target_processor_id, candidate_id = parsed_locator
            if target_processor_id != self.processor_id:
                return None, "asset_reference_scope_mismatch", {
                    "target_processor_id": str(target_processor_id)
                }
            if candidate_id in self.processor_by_id:
                return candidate_id, None, {}
            failure = "asset_reference_dangling" if self.imprint_exhaustive else "asset_reference_unresolved"
            return None, failure, {"target_imprint_id": str(candidate_id)}
        if reference_type == "corpus_path":
            candidate_ids = self.processor_ids_by_path.get(str(locator), [])
            if not self.imprint_exhaustive:
                return None, "asset_reference_unresolved", {
                    "observed_candidate_imprint_ids": [str(value) for value in candidate_ids]
                }
            if len(candidate_ids) == 1:
                return candidate_ids[0], None, {}
            if len(candidate_ids) > 1:
                return None, "asset_reference_ambiguous", {
                    "candidate_imprint_ids": [str(value) for value in candidate_ids]
                }
            return None, "asset_reference_dangling", {}
        if reference_type == "revision_event":
            try:
                event_id = UUID(str(locator))
            except (TypeError, ValueError, AttributeError):
                return None, "asset_reference_malformed", {}
            if event_id in self.revision_event_by_id:
                return event_id, None, {}
            failure = (
                "asset_reference_dangling"
                if self.revision_event_exhaustive
                else "asset_reference_unresolved"
            )
            return None, failure, {"target_event_id": str(event_id)}
        return None, None, {}

    def analyze_imprints(self) -> None:
        for imprint in self.scoped_imprints:
            imprint_id = getattr(imprint, "imprint_id", None)
            if is_tag_imprint(imprint):
                self.legacy_tag_nodes += 1
                self.add_finding(
                    "legacy_tag_node",
                    severity="warning",
                    imprint_id=_uuid_text(imprint_id),
                    name=getattr(imprint, "name", None),
                    suggested_action="Keep compatibility guards; remove only through an explicit audited migration.",
                )
                continue
            self._analyze_regular_imprint(imprint, imprint_id)

    def _analyze_regular_imprint(self, imprint: object, imprint_id: object) -> None:
        metadata = getattr(imprint, "imprint_metadata", None)
        metadata = metadata if isinstance(metadata, dict) else {}
        expected_kind = infer_kind_from_imprint_type(getattr(imprint, "imprint_type", None))
        raw_path = metadata.get("path") or metadata.get("vfs_path")
        resolved_path = resolve_vfs_path_from_imprint(imprint)
        self.path_by_id[imprint_id] = resolved_path
        self.ids_by_path[resolved_path].append(imprint_id)

        self._analyze_asset_contract(imprint, imprint_id, metadata, resolved_path)
        self._analyze_vfs_identity(imprint, imprint_id, metadata, raw_path, resolved_path, expected_kind)
        self._analyze_projection_compatibility(imprint, imprint_id, resolved_path)
        fingerprint = _normalized_content_fingerprint(getattr(imprint, "content", None))
        if fingerprint:
            self.duplicate_groups[fingerprint].append(imprint)

    def _analyze_asset_contract(
        self,
        imprint: object,
        imprint_id: object,
        metadata: dict[str, object],
        resolved_path: str,
    ) -> None:
        if ASSET_CONTRACT_KEY not in metadata:
            return
        try:
            asset_contract = read_asset_contract(metadata)
        except AssetContractError as exc:
            self.add_finding(
                "asset_contract_malformed",
                severity="error",
                imprint_id=_uuid_text(imprint_id),
                path=resolved_path,
                error=str(exc)[:1000],
                suggested_action="Repair through a scoped Corpus write/patch so CorpusCommandService records revision and projection evidence.",
            )
            return
        if asset_contract is None:
            return
        self._analyze_asset_dates(imprint, imprint_id, resolved_path, asset_contract)
        self._analyze_asset_references(imprint_id, resolved_path, asset_contract)

    def _analyze_asset_dates(
        self,
        imprint: object,
        imprint_id: object,
        resolved_path: str,
        asset_contract: dict[str, object],
    ) -> None:
        review_due_at = _parse_aware_datetime(asset_contract.get("review_due_at"))
        if review_due_at is not None and review_due_at <= self.evaluated_at:
            self.add_finding(
                "asset_review_due",
                severity="warning",
                imprint_id=_uuid_text(imprint_id),
                path=resolved_path,
                review_due_at=review_due_at.isoformat(),
                suggested_action="Review the durable source and verification evidence; do not mark current or verified without evidence.",
            )
        expires_at = _parse_aware_datetime(asset_contract.get("expires_at"))
        expired = asset_contract.get("freshness") == "expired" or (
            expires_at is not None and expires_at <= self.evaluated_at
        )
        if expired:
            self.add_finding(
                "asset_expired",
                severity="warning",
                imprint_id=_uuid_text(imprint_id),
                path=resolved_path,
                freshness=asset_contract.get("freshness"),
                expires_at=expires_at.isoformat() if expires_at is not None else None,
                suggested_action="Revalidate or supersede through an explicit mutation; expired assets remain available to deliberate read/search but are excluded from default context.",
            )
        lifecycle = asset_contract.get("lifecycle")
        blocked = lifecycle in {"quarantined", "superseded", "archived"} or expired
        projection = normalize_context_projection(
            getattr(imprint, "context_projection", None),
            is_on=getattr(imprint, "is_on", False),
        )
        if projection == "content" and blocked:
            self.add_finding(
                "asset_default_context_blocked",
                severity="warning",
                imprint_id=_uuid_text(imprint_id),
                path=resolved_path,
                lifecycle=lifecycle,
                freshness=asset_contract.get("freshness"),
                suggested_action="Keep central fail-closed admission on every default-context and graph consumer; use deliberate read/search for diagnosis.",
            )

    def _analyze_asset_references(
        self,
        imprint_id: object,
        resolved_path: str,
        asset_contract: dict[str, object],
    ) -> None:
        for reference_field in ("source_references", "verification_references"):
            for reference_index, reference in enumerate(asset_contract.get(reference_field) or []):
                _, failure_type, failure_details = self._resolve_internal_asset_reference(reference)
                if failure_type is None:
                    continue
                self.add_finding(
                    failure_type,
                    severity="warning" if failure_type == "asset_reference_unresolved" else "error",
                    imprint_id=_uuid_text(imprint_id),
                    path=resolved_path,
                    reference_field=reference_field,
                    reference_index=reference_index,
                    reference=reference,
                    **failure_details,
                    suggested_action=(
                        "Repeat with exhaustive processor coverage before declaring the reference dangling."
                        if failure_type == "asset_reference_unresolved"
                        else "Repair the reference through an explicit scoped patch; never infer or auto-create evidence."
                    ),
                )

    def _analyze_vfs_identity(
        self,
        imprint: object,
        imprint_id: object,
        metadata: dict[str, object],
        raw_path: object,
        resolved_path: str,
        expected_kind: str,
    ) -> None:
        if not isinstance(raw_path, str) or not raw_path.strip():
            self.add_finding(
                "vfs_path_missing",
                severity="warning",
                imprint_id=_uuid_text(imprint_id),
                path=resolved_path,
                suggested_action="Repair VFS metadata through the authoritative move/repair command path.",
            )
        else:
            normalized_raw = normalize_optional_vfs_path(raw_path)
            raw_has_root = bool(
                normalized_raw
                and normalized_raw.strip("/").split("/", 1)[0].lower() in VFS_ROOT_KINDS
            )
            if normalized_raw != raw_path.replace("\\", "/").strip() or not raw_has_root:
                self.add_finding(
                    "vfs_path_noncanonical",
                    severity="warning",
                    imprint_id=_uuid_text(imprint_id),
                    raw_path=raw_path,
                    resolved_path=resolved_path,
                    suggested_action="Normalize via the Corpus VFS owner; do not edit metadata directly.",
                )

        actual_kind = infer_kind_from_path(resolved_path, expected_kind)
        if actual_kind != expected_kind:
            self.add_finding(
                "vfs_kind_mismatch",
                severity="error",
                imprint_id=_uuid_text(imprint_id),
                path=resolved_path,
                expected_kind=expected_kind,
                actual_kind=actual_kind,
                suggested_action="Move the node through CorpusCommandService so type and VFS root converge atomically.",
            )
        expected_folder = parent_vfs_path(resolved_path) or f"/{expected_kind}"
        raw_folder = metadata.get("folder")
        if isinstance(raw_folder, str) and raw_folder.strip():
            normalized_folder = normalize_vfs_path(raw_folder)
            if normalized_folder != expected_folder:
                self.add_finding(
                    "vfs_folder_mismatch",
                    severity="warning",
                    imprint_id=_uuid_text(imprint_id),
                    path=resolved_path,
                    metadata_folder=raw_folder,
                    expected_folder=expected_folder,
                    suggested_action="Repair folder/path metadata through the authoritative move/repair path.",
                )
        name = str(getattr(imprint, "name", "") or "")
        if name and posixpath.basename(resolved_path) != name:
            self.add_finding(
                "vfs_name_mismatch",
                severity="warning",
                imprint_id=_uuid_text(imprint_id),
                path=resolved_path,
                name=name,
                suggested_action="Use a Corpus move/rename command; do not patch name/path independently.",
            )

    def _analyze_projection_compatibility(
        self,
        imprint: object,
        imprint_id: object,
        resolved_path: str,
    ) -> None:
        projection = normalize_context_projection(
            getattr(imprint, "context_projection", None),
            is_on=getattr(imprint, "is_on", False),
        )
        expected_is_on = is_on_from_context_projection(projection)
        if bool(getattr(imprint, "is_on", False)) == expected_is_on:
            return
        self.is_on_mismatches += 1
        self.add_finding(
            "compat_is_on_mismatch",
            severity="warning",
            imprint_id=_uuid_text(imprint_id),
            path=resolved_path,
            context_projection=projection,
            is_on=bool(getattr(imprint, "is_on", False)),
            expected_is_on=expected_is_on,
            suggested_action="Reconcile through context_projection; retain is_on until the compatibility-removal gate is satisfied.",
        )

    def analyze_supersession(self) -> None:
        supersession_targets: dict[object, object] = {}
        for source_id, contract in self.processor_asset_contracts.items():
            reference = contract.get("superseded_by")
            if not isinstance(reference, dict) or reference.get("type") not in {
                "corpus_imprint",
                "corpus_path",
            }:
                continue
            target_id, reference_failure, failure_details = self._resolve_internal_asset_reference(reference)
            failure_type = (
                reference_failure.replace("asset_reference_", "asset_supersession_")
                if reference_failure is not None
                else None
            )
            if target_id is not None:
                supersession_targets[source_id] = target_id
                continue
            if source_id not in self.scoped_imprint_ids or failure_type is None:
                continue
            self.add_finding(
                failure_type,
                severity="warning" if failure_type == "asset_supersession_unresolved" else "error",
                imprint_id=_uuid_text(source_id),
                path=self.processor_paths_by_id.get(source_id),
                superseded_by=reference,
                **failure_details,
                suggested_action=(
                    "Repeat with exhaustive processor coverage before declaring the target dangling."
                    if failure_type == "asset_supersession_unresolved"
                    else "Repair the superseded_by locator through an explicit scoped patch; never infer or auto-create the replacement."
                ),
            )
        self._report_supersession_cycles(supersession_targets)

    def _report_supersession_cycles(self, supersession_targets: dict[object, object]) -> None:
        reported_cycles: set[tuple[str, ...]] = set()
        for start_id in sorted(self.scoped_imprint_ids, key=str):
            order: list[object] = []
            index_by_id: dict[object, int] = {}
            current_id = start_id
            while current_id in supersession_targets:
                if current_id in index_by_id:
                    cycle_ids = order[index_by_id[current_id] :]
                    cycle_key = tuple(sorted(str(value) for value in cycle_ids))
                    if cycle_key not in reported_cycles:
                        reported_cycles.add(cycle_key)
                        self.add_finding(
                            "asset_supersession_cycle",
                            severity="error",
                            imprint_ids=[str(value) for value in cycle_ids],
                            paths=[self.processor_paths_by_id.get(value) for value in cycle_ids],
                            suggested_action="Choose an acyclic durable replacement chain and patch each source explicitly with revision evidence.",
                        )
                    break
                index_by_id[current_id] = len(order)
                order.append(current_id)
                current_id = supersession_targets[current_id]

    def analyze_duplicates(self) -> None:
        for path, imprint_ids in sorted(self.ids_by_path.items()):
            if len(imprint_ids) < 2:
                continue
            self.add_finding(
                "duplicate_vfs_path",
                severity="error",
                path=path,
                imprint_ids=[_uuid_text(imprint_id) for imprint_id in imprint_ids],
                suggested_action="Choose the durable owner, then merge/move/delete only after review and dry-run evidence.",
            )
        for fingerprint, group in sorted(self.duplicate_groups.items()):
            if len(group) < 2:
                continue
            self.add_finding(
                "duplicate_document_content",
                severity="warning",
                duplicate_group=fingerprint[:16],
                candidates=[
                    {
                        "imprint_id": _uuid_text(getattr(imprint, "imprint_id", None)),
                        "path": self.path_by_id.get(getattr(imprint, "imprint_id", None)),
                    }
                    for imprint in group
                ],
                suggested_action="Review provenance and revision history before merging; never auto-delete duplicates.",
            )

    def analyze_edges(self) -> None:
        scoped_edges = [
            edge
            for edge in self.edges
            if self.path_prefix is None
            or getattr(edge, "source_id", None) in self.scoped_imprint_ids
            or getattr(edge, "target_id", None) in self.scoped_imprint_ids
        ]
        for edge in scoped_edges:
            self._analyze_edge(edge)
        for child_id, parent_ids in self.parent_ids_by_child.items():
            unique_parent_ids = list(dict.fromkeys(parent_ids))
            if len(unique_parent_ids) > 1:
                self.add_finding(
                    "multiple_hierarchy_parents",
                    severity="error",
                    child_id=_uuid_text(child_id),
                    parent_ids=[_uuid_text(parent_id) for parent_id in unique_parent_ids],
                    suggested_action="Select one canonical folder parent and repair via the authoritative move path.",
                )
        self._report_hierarchy_cycles()

    def _analyze_edge(self, edge: object) -> None:
        edge_id = getattr(edge, "edge_id", None)
        edge_processor_id = getattr(edge, "processor_id", None)
        source_id = getattr(edge, "source_id", None)
        target_id = getattr(edge, "target_id", None)
        source = self.endpoint_by_id.get(source_id)
        target = self.endpoint_by_id.get(target_id)
        relation_type = str(getattr(edge, "relation_type", "") or "")
        if source is None or target is None:
            self.add_finding(
                "orphan_edge",
                severity="error",
                edge_id=_uuid_text(edge_id),
                source_id=_uuid_text(source_id),
                target_id=_uuid_text(target_id),
                missing_endpoints=[
                    name for name, value in (("source", source), ("target", target)) if value is None
                ],
                suggested_action="Delete only after a scoped dry-run confirms the durable endpoint rows are absent.",
            )
            return
        self._analyze_edge_partition(edge_id, edge_processor_id, source, target)
        if source_id == target_id:
            self.add_finding(
                "self_referential_edge",
                severity="warning",
                edge_id=_uuid_text(edge_id),
                relation_type=relation_type,
                suggested_action="Review the relation before deletion; self-relations are usually accidental.",
            )
        if relation_type == "tagged_with":
            self.legacy_tag_edges += 1
            self.add_finding(
                "legacy_tagged_with_edge",
                severity="warning",
                edge_id=_uuid_text(edge_id),
                source_id=_uuid_text(source_id),
                target_id=_uuid_text(target_id),
                suggested_action="Keep cleanup guards; remove through an explicit audited legacy-tag migration.",
            )
        if relation_type == "part_of":
            self._analyze_hierarchy_edge(edge_id, source_id, target_id, target)

    def _analyze_edge_partition(
        self,
        edge_id: object,
        edge_processor_id: object,
        source: object,
        target: object,
    ) -> None:
        endpoint_partitions = {
            (getattr(source, "user_id", None), getattr(source, "processor_id", None)),
            (getattr(target, "user_id", None), getattr(target, "processor_id", None)),
        }
        expected_partition = (self.user_id, self.processor_id)
        if edge_processor_id == self.processor_id and endpoint_partitions == {expected_partition}:
            return
        self.add_finding(
            "cross_partition_edge",
            severity="error",
            edge_id=_uuid_text(edge_id),
            edge_processor_id=_uuid_text(edge_processor_id),
            source_partition=[
                _uuid_text(getattr(source, "user_id", None)),
                _uuid_text(getattr(source, "processor_id", None)),
            ],
            target_partition=[
                _uuid_text(getattr(target, "user_id", None)),
                _uuid_text(getattr(target, "processor_id", None)),
            ],
            suggested_action="Quarantine/recreate through scoped edge adapters; never repair by changing endpoint ownership.",
        )

    def _analyze_hierarchy_edge(
        self,
        edge_id: object,
        source_id: object,
        target_id: object,
        target: object,
    ) -> None:
        self.parent_ids_by_child[source_id].append(target_id)
        child_path = self.path_by_id.get(source_id)
        parent_path = self.path_by_id.get(target_id)
        if not is_folder_imprint(target):
            self.add_finding(
                "hierarchy_parent_not_folder",
                severity="error",
                path=child_path,
                edge_id=_uuid_text(edge_id),
                child_id=_uuid_text(source_id),
                parent_id=_uuid_text(target_id),
                suggested_action="Rebuild hierarchy through the authoritative move path.",
            )
        if child_path and parent_path and parent_vfs_path(child_path) != parent_path:
            self.add_finding(
                "hierarchy_path_mismatch",
                severity="error",
                path=child_path,
                edge_id=_uuid_text(edge_id),
                child_path=child_path,
                parent_path=parent_path,
                expected_parent_path=parent_vfs_path(child_path),
                suggested_action="Use CorpusCommandService move/repair so part_of and VFS metadata change together.",
            )

    def _report_hierarchy_cycles(self) -> None:
        for child_id in sorted(self.parent_ids_by_child, key=str):
            if not self._has_hierarchy_cycle(child_id):
                continue
            self.add_finding(
                "hierarchy_cycle",
                severity="error",
                path=self.path_by_id.get(child_id),
                child_id=_uuid_text(child_id),
                suggested_action="Break the cycle through an audited move/edge repair; preserve child-to-parent direction.",
            )

    def _has_hierarchy_cycle(self, start_id: object) -> bool:
        stack: list[tuple[object, set[object]]] = [(start_id, set())]
        while stack:
            current, ancestors = stack.pop()
            if current in ancestors:
                return True
            next_ancestors = set(ancestors)
            next_ancestors.add(current)
            for parent_id in self.parent_ids_by_child.get(current, []):
                stack.append((parent_id, next_ancestors))
        return False

    def analyze_search_projection(self) -> str:
        scoped_documents = self.search_documents
        if scoped_documents is not None and self.path_prefix is not None:
            scoped_documents = [
                document
                for document in scoped_documents
                if path_is_within_root(getattr(document, "path", None), self.path_prefix)
            ]
        if scoped_documents is None:
            return "unavailable"
        documents_by_imprint: dict[object, list[object]] = defaultdict(list)
        for document in scoped_documents:
            documents_by_imprint[getattr(document, "imprint_id", None)].append(document)
        self._analyze_expected_search_documents(documents_by_imprint)
        self._analyze_extra_search_documents(documents_by_imprint)
        return "used"

    def _analyze_expected_search_documents(
        self,
        documents_by_imprint: dict[object, list[object]],
    ) -> None:
        for imprint_id, imprint in self.by_id.items():
            expected = build_corpus_search_projection(imprint)
            documents = documents_by_imprint.get(imprint_id, [])
            if expected is not None and not documents:
                self.add_finding(
                    "search_projection_missing",
                    severity="warning",
                    imprint_id=_uuid_text(imprint_id),
                    path=self.path_by_id.get(imprint_id),
                    suggested_action="Reconcile the derived search projection; do not modify NeuralImprint truth to match it.",
                )
                continue
            if len(documents) > 1:
                self.add_finding(
                    "search_projection_duplicate",
                    severity="error",
                    imprint_id=_uuid_text(imprint_id),
                    document_ids=[
                        _uuid_text(getattr(document, "document_id", None)) for document in documents
                    ],
                    suggested_action="Rebuild the derived projection after preserving durable truth.",
                )
            if expected is not None and documents:
                changed_fields = _projection_drift(expected, documents[0])
                if changed_fields:
                    self.add_finding(
                        "search_projection_drift",
                        severity="warning",
                        imprint_id=_uuid_text(imprint_id),
                        path=self.path_by_id.get(imprint_id),
                        changed_fields=changed_fields,
                        suggested_action="Queue/reconcile an upsert from NeuralImprint durable truth.",
                    )

    def _analyze_extra_search_documents(
        self,
        documents_by_imprint: dict[object, list[object]],
    ) -> None:
        for imprint_id, documents in documents_by_imprint.items():
            if imprint_id in self.by_id:
                continue
            if self.path_prefix is not None and imprint_id in self.processor_by_id:
                durable_imprint = self.processor_by_id[imprint_id]
                expected = build_corpus_search_projection(durable_imprint)
                if expected is not None and documents:
                    changed_fields = _projection_drift(expected, documents[0])
                    if changed_fields:
                        self.add_finding(
                            "search_projection_drift",
                            severity="warning",
                            imprint_id=_uuid_text(imprint_id),
                            path=getattr(documents[0], "path", None),
                            durable_path=resolve_vfs_path_from_imprint(durable_imprint),
                            changed_fields=changed_fields,
                            suggested_action="Queue/reconcile an upsert from NeuralImprint durable truth.",
                        )
                continue
            if self.imprint_exhaustive:
                for document in documents:
                    self.add_finding(
                        "search_projection_orphan",
                        severity="warning",
                        imprint_id=_uuid_text(imprint_id),
                        document_id=_uuid_text(getattr(document, "document_id", None)),
                        path=getattr(document, "path", None),
                        suggested_action="Delete/rebuild the derived row only after confirming durable truth is absent.",
                    )

    def analyze_projection_work(self) -> str:
        scoped_work_items = self.projection_work_items
        if scoped_work_items is not None and self.path_prefix is not None:
            scoped_work_items = [
                work_item
                for work_item in scoped_work_items
                if getattr(work_item, "imprint_id", None) in self.scoped_imprint_ids
            ]
        if scoped_work_items is None:
            return "unavailable"
        for work_item in scoped_work_items:
            status = str(getattr(work_item, "status", "") or "").strip().lower()
            if status not in {"pending", "failed"}:
                continue
            self.add_finding(
                f"projection_work_{status}",
                severity="error" if status == "failed" else "warning",
                work_id=_uuid_text(getattr(work_item, "work_id", None)),
                imprint_id=_uuid_text(getattr(work_item, "imprint_id", None)),
                projection_type=getattr(work_item, "projection_type", None),
                operation=getattr(work_item, "operation", None),
                attempts=int(getattr(work_item, "attempts", 0) or 0),
                last_error=getattr(work_item, "last_error", None),
                suggested_action="Run the bounded reconciliation worker; durable Corpus truth remains authoritative.",
            )
        return "used"

    def build_report(self, *, search_status: str, work_status: str) -> dict[str, object]:
        return assemble_hygiene_report(
            user_id=self.user_id,
            processor_id=self.processor_id,
            path_prefix=self.path_prefix,
            evaluated_at=self.evaluated_at.isoformat(),
            coverage=self.coverage,
            collector=self.collector,
            is_on_mismatches=self.is_on_mismatches,
            legacy_tag_nodes=self.legacy_tag_nodes,
            legacy_tag_edges=self.legacy_tag_edges,
            search_status=search_status,
            work_status=work_status,
        )


def build_hygiene_report(
    *,
    user_id: UUID,
    processor_id: UUID,
    imprints: list[object],
    edges: list[object],
    endpoint_imprints: list[object] | None,
    search_documents: list[object] | None,
    projection_work_items: list[object] | None,
    revision_events: list[object] | None,
    coverage: dict[str, object] | None,
    finding_limit: int,
    path_prefix: str | None,
    now: datetime | None,
) -> dict[str, object]:
    analyzer = _CorpusHygieneAnalyzer(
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
    analyzer.analyze_imprints()
    analyzer.analyze_supersession()
    analyzer.analyze_duplicates()
    analyzer.analyze_edges()
    search_status = analyzer.analyze_search_projection()
    work_status = analyzer.analyze_projection_work()
    return analyzer.build_report(search_status=search_status, work_status=work_status)


__all__ = ["build_hygiene_report"]
