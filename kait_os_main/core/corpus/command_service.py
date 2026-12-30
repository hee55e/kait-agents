"""Authoritative Corpus mutation application service.

This service owns transaction-local orchestration shared by REST and Tool adapters.
It deliberately does not commit and does not emit transport/UI receipts. Callers own
commit/rollback and immediate derived-projection delivery; durable projection recovery
work is registered here with the authoritative mutation and revision evidence.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.corpus.asset_contract import (
    prepare_create_imprint_data as _prepare_create_imprint_data,
    prepare_update_imprint_data as _prepare_update_imprint_data,
)

from kait_os_main.core.corpus.infrastructure.relation_manager import RelationManager
from kait_os_main.core.corpus.mutation_lock import (
    corpus_imprint_mutation_lock_key as _corpus_imprint_mutation_lock_key,
    lock_corpus_imprint_mutation_scope as _shared_lock_corpus_imprint_mutation_scope,
    lock_corpus_partition_mutation_scope,
)
from kait_os_main.core.corpus.projection_reconciliation import (
    ProjectionOperation,
    enqueue_corpus_projection_work,
)
from kait_os_main.core.corpus.revision_events import (
    append_corpus_revision_event,
    canonical_imprint_version,
    capture_imprint_revision_state,
)
from kait_os_main.core.corpus.utils.vfs_paths import (
    is_folder_imprint,
    normalize_optional_vfs_path,
    normalize_vfs_path,
    parent_vfs_path,
    resolve_vfs_path_from_imprint,
)
from kait_os_main.core.corpus.vfs_identity import (
    CorpusVfsIdentityError,
    assert_corpus_vfs_path_ownership,
    canonical_vfs_path_for_data,
    canonicalize_create_vfs_identity,
    canonicalize_update_vfs_identity,
)
from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.schemas.corpus import NeuralImprintCreate, NeuralImprintUpdate


BeforeRevisionHook = Callable[[Any], Awaitable[None]]


class CorpusVersionMismatchError(RuntimeError):
    """Authoritative optimistic-concurrency conflict after lock/reload."""

    code = "version_mismatch"
    message = "expected_version이 현재 버전과 다릅니다. 변경하지 않았습니다. corpus.read로 대상을 다시 읽고 변경 내용을 확인한 뒤, 반환된 version을 그대로 사용하세요."
    recovery_hint = "version은 추측하거나 증가시키는 번호가 아닙니다. 오류의 current_version만 복사해 이전 패치를 재시도하지 마세요."

    def __init__(
        self,
        *,
        expected_version: str,
        current_version: str | None,
        imprint_id: UUID,
    ) -> None:
        self.expected_version = expected_version
        self.current_version = current_version
        self.imprint_id = imprint_id
        super().__init__(self.message)

    @property
    def details(self) -> dict[str, str | None]:
        return {
            "expected_version": self.expected_version,
            "current_version": self.current_version,
        }


def _assert_expected_version(
    imprint: Any,
    expected_version: str | None,
) -> None:
    if not expected_version:
        return
    current_version = canonical_imprint_version(imprint)
    if current_version != expected_version:
        raise CorpusVersionMismatchError(
            expected_version=expected_version,
            current_version=current_version,
            imprint_id=imprint.imprint_id,
        )


def _coerce_event_uuid(value: Any) -> UUID | None:
    if isinstance(value, UUID):
        return value
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


async def _lock_corpus_imprint_mutation_scope(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_id: UUID,
) -> bool:
    """Compatibility wrapper over the shared partition-first lock owner."""
    return await _shared_lock_corpus_imprint_mutation_scope(
        db,
        user_id=user_id,
        processor_id=processor_id,
        imprint_id=imprint_id,
    )


async def _lock_corpus_imprint_mutation_scopes(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_ids: list[UUID] | tuple[UUID, ...] | set[UUID],
) -> bool:
    """Compatibility seam preserving ``partition -> sorted imprint IDs`` ordering.

    Keep the per-imprint wrapper observable to focused contract tests and older
    monkeypatch-based callers. The shared owner remains authoritative; repeated
    acquisition of the same PostgreSQL transaction advisory partition lock is safe.
    """
    locked = await lock_corpus_partition_mutation_scope(
        db,
        user_id=user_id,
        processor_id=processor_id,
    )
    for imprint_id in sorted(set(imprint_ids), key=str):
        locked = (
            await _lock_corpus_imprint_mutation_scope(
                db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_id=imprint_id,
            )
            or locked
        )
    return locked


@dataclass(slots=True)
class CorpusCommandResult:
    imprint: Any
    mutation_diff: dict[str, Any]
    relation_result: dict[str, Any] | None = None
    projection_work_items: list[Any] | None = None


class CorpusCommandService:
    """Coordinate authoritative imprint mutations inside one DB transaction."""

    def __init__(self, db: AsyncSession):
        self.db = db


    @staticmethod
    def prepare_create_data(
        imprint_data: NeuralImprintCreate,
        *,
        now: datetime | None = None,
    ) -> NeuralImprintCreate:
        """Run the same canonical preparation used by authoritative create."""
        return _prepare_create_imprint_data(imprint_data, now=now)

    @staticmethod
    def prepare_update_data(
        existing_imprint: Any,
        imprint_data: NeuralImprintUpdate,
        *,
        asset_contract_explicit: bool | None = None,
        now: datetime | None = None,
    ) -> NeuralImprintUpdate:
        """Run the same canonical preparation used by authoritative update."""
        return _prepare_update_imprint_data(
            existing_imprint,
            imprint_data,
            asset_contract_explicit=asset_contract_explicit,
            now=now,
        )

    async def create_imprint(
        self,
        *,
        user_id: UUID,
        processor_id: UUID,
        imprint_data: NeuralImprintCreate,
        source_surface: str,
        actor_id: UUID | None,
        actor_type: str = "user",
        parent_id: UUID | None = None,
        auto_extract: bool = False,
        changed_fields: list[str] | None = None,
        change_reason: str | None = None,
        bulk_operation_id: UUID | None = None,
        request_id: str | None = None,
        before_revision: BeforeRevisionHook | None = None,
        projection_imprint_ids: list[UUID] | None = None,
        projection_reason: str | None = None,
        canonicalization_now: datetime | None = None,
    ) -> CorpusCommandResult:
        await lock_corpus_partition_mutation_scope(
            self.db,
            user_id=user_id,
            processor_id=processor_id,
        )
        effective_now = canonicalization_now or datetime.now(UTC)
        imprint_data = self.prepare_create_data(imprint_data, now=effective_now)
        imprint_data = canonicalize_create_vfs_identity(imprint_data)
        create_path = canonical_vfs_path_for_data(imprint_data)
        if create_path is not None:
            await assert_corpus_vfs_path_ownership(
                self.db,
                user_id=user_id,
                processor_id=processor_id,
                path_by_imprint_id={UUID(int=0): create_path},
            )
        created = await crud_corpus.create_imprint(
            db=self.db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_data=imprint_data,
        )
        if before_revision is not None:
            await before_revision(created)
        if parent_id is not None:
            await self._replace_parent_hierarchy(
                user_id=user_id,
                processor_id=processor_id,
                imprint_id=created.imprint_id,
                parent_id=parent_id,
            )

        relation_result = None
        if auto_extract and created.content:
            relation_result = await RelationManager(self.db).process_relations(
                imprint=created,
                user_id=user_id,
                processor_id=processor_id,
            )

        await self.db.flush()
        await self.db.refresh(created)
        mutation_diff = await append_corpus_revision_event(
            db=self.db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_id=created.imprint_id,
            operation="create",
            before_state=None,
            after_state=capture_imprint_revision_state(created),
            source_surface=source_surface,
            actor_id=actor_id,
            actor_type=actor_type,
            request_id=request_id,
            changed_fields=changed_fields,
            change_reason=change_reason,
            bulk_operation_id=bulk_operation_id,
        )
        projection_work_items = await self._enqueue_projection_work(
            user_id=user_id,
            processor_id=processor_id,
            imprint_ids=[created.imprint_id, *(projection_imprint_ids or [])],
            operation="upsert",
            source_surface=source_surface,
            reason=projection_reason or change_reason or "create_imprint",
        )
        return CorpusCommandResult(
            imprint=created,
            mutation_diff=mutation_diff,
            relation_result=relation_result,
            projection_work_items=projection_work_items,
        )

    async def assert_imprint_version(
        self,
        *,
        user_id: UUID,
        processor_id: UUID,
        imprint_id: UUID,
        expected_version: str,
    ) -> Any:
        """Reload durable truth and assert one OCC token without mutating it."""
        current = await crud_corpus.get_imprint_scoped(
            self.db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
            for_update=False,
        )
        if current is None:
            raise CorpusVersionMismatchError(
                expected_version=expected_version,
                current_version=None,
                imprint_id=imprint_id,
            )
        _assert_expected_version(current, expected_version)
        return current

    async def update_imprint(
        self,
        *,
        user_id: UUID,
        processor_id: UUID,
        imprint_id: UUID,
        imprint_data: NeuralImprintUpdate,
        source_surface: str,
        actor_id: UUID | None,
        actor_type: str = "user",
        operation: str = "update",
        before_state: dict[str, Any] | None = None,
        auto_extract: bool = False,
        changed_fields: list[str] | None = None,
        change_reason: str | None = None,
        bulk_operation_id: UUID | None = None,
        request_id: str | None = None,
        parent_id: UUID | None = None,
        replace_parent: bool = False,
        before_revision: BeforeRevisionHook | None = None,
        projection_imprint_ids: list[UUID] | None = None,
        projection_reason: str | None = None,
        asset_contract_explicit: bool | None = None,
        canonicalization_now: datetime | None = None,
        expected_version: str | None = None,
    ) -> CorpusCommandResult | None:
        await _lock_corpus_imprint_mutation_scope(
            self.db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
        )
        existing = await crud_corpus.get_imprint_scoped(
            self.db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
            for_update=True,
        )
        if existing is None:
            if expected_version:
                raise CorpusVersionMismatchError(
                    expected_version=expected_version,
                    current_version=None,
                    imprint_id=imprint_id,
                )
            return None

        _assert_expected_version(existing, expected_version)
        # The locked durable predecessor is the only authoritative before-state.
        # Adapter snapshots remain accepted for call compatibility, but they may be
        # stale and must never drive Asset Contract normalization or revision truth.
        _ = before_state
        captured_before = capture_imprint_revision_state(existing)

        effective_now = canonicalization_now or datetime.now(UTC)
        imprint_data = self.prepare_update_data(
            existing,
            imprint_data,
            asset_contract_explicit=asset_contract_explicit,
            now=effective_now,
        )
        imprint_data = canonicalize_update_vfs_identity(existing, imprint_data)
        update_path = canonical_vfs_path_for_data(imprint_data)
        if update_path is not None and is_folder_imprint(existing):
            existing_path = normalize_optional_vfs_path(resolve_vfs_path_from_imprint(existing))
            if existing_path is not None and normalize_vfs_path(update_path) != existing_path:
                raise CorpusVfsIdentityError(
                    "Direct folder path changes are not allowed; use "
                    "CorpusCommandService.apply_move_imprints() so descendants move atomically."
                )
        if update_path is not None:
            await assert_corpus_vfs_path_ownership(
                self.db,
                user_id=user_id,
                processor_id=processor_id,
                path_by_imprint_id={imprint_id: update_path},
            )
        updated = await crud_corpus.update_imprint_scoped(
            db=self.db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
            imprint_data=imprint_data,
        )
        if updated is None:
            return None

        if before_revision is not None:
            await before_revision(updated)
        if replace_parent:
            await self._replace_parent_hierarchy(
                user_id=user_id,
                processor_id=processor_id,
                imprint_id=updated.imprint_id,
                parent_id=parent_id,
            )

        relation_result = None
        if auto_extract and updated.content:
            relation_result = await RelationManager(self.db).process_relations(
                imprint=updated,
                user_id=user_id,
                processor_id=processor_id,
            )

        await self.db.flush()
        await self.db.refresh(updated)
        mutation_diff = await append_corpus_revision_event(
            db=self.db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_id=updated.imprint_id,
            operation=operation,
            before_state=captured_before,
            after_state=capture_imprint_revision_state(updated),
            source_surface=source_surface,
            actor_id=actor_id,
            actor_type=actor_type,
            request_id=request_id,
            changed_fields=changed_fields,
            change_reason=change_reason,
            bulk_operation_id=bulk_operation_id,
        )
        projection_work_items = await self._enqueue_projection_work(
            user_id=user_id,
            processor_id=processor_id,
            imprint_ids=[updated.imprint_id, *(projection_imprint_ids or [])],
            operation="upsert",
            source_surface=source_surface,
            reason=projection_reason or change_reason or operation,
        )
        return CorpusCommandResult(
            imprint=updated,
            mutation_diff=mutation_diff,
            relation_result=relation_result,
            projection_work_items=projection_work_items,
        )

    async def change_context_projection(
        self,
        *,
        user_id: UUID,
        processor_id: UUID,
        imprint_id: UUID,
        context_projection: str,
        source_surface: str,
        actor_id: UUID | None,
        actor_type: str = "user",
        before_state: dict[str, Any] | None = None,
        change_reason: str | None = None,
        bulk_operation_id: UUID | None = None,
        request_id: str | None = None,
        before_revision: BeforeRevisionHook | None = None,
        expected_version: str | None = None,
    ) -> CorpusCommandResult | None:
        """Apply one explicit projection change through the authoritative update lane."""
        return await self.update_imprint(
            user_id=user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
            imprint_data=NeuralImprintUpdate(context_projection=context_projection),
            source_surface=source_surface,
            actor_id=actor_id,
            actor_type=actor_type,
            operation="context_projection",
            before_state=before_state,
            changed_fields=["context_projection"],
            change_reason=change_reason,
            bulk_operation_id=bulk_operation_id,
            request_id=request_id,
            before_revision=before_revision,
            projection_reason="context_projection",
            expected_version=expected_version,
        )

    async def apply_move_imprints(
        self,
        *,
        user_id: UUID,
        processor_id: UUID,
        updates: list[tuple[UUID, NeuralImprintUpdate, dict[str, Any] | None]],
        parent_by_imprint_id: dict[UUID, UUID | None],
        source_surface: str,
        actor_id: UUID | None,
        actor_type: str = "user",
        changed_fields: list[str] | None = None,
        changed_fields_by_imprint_id: dict[UUID, list[str]] | None = None,
        change_reason: str | None = None,
        bulk_operation_id: UUID | None = None,
        request_id: str | None = None,
        before_revision: BeforeRevisionHook | None = None,
        parent_event_root_id: UUID | None = None,
        projection_imprint_ids: list[UUID] | None = None,
        projection_reason: str | None = None,
        operation_by_imprint_id: dict[UUID, str] | None = None,
        asset_contract_explicit_by_imprint_id: dict[UUID, bool] | None = None,
        relation_extract_imprint_ids: set[UUID] | None = None,
        move_root_ids: set[UUID] | None = None,
        canonicalization_now: datetime | None = None,
        expected_version_by_imprint_id: dict[UUID, str] | None = None,
    ) -> list[CorpusCommandResult]:
        """Validate and apply a planned move, then record hierarchy/revision/projection work."""
        if not updates:
            return []
        adapter_updates = {imprint_id: (data, before) for imprint_id, data, before in updates}
        if len(adapter_updates) != len(updates):
            raise ValueError("Move plan contains duplicate imprint targets.")


        expected_versions = expected_version_by_imprint_id or {}

        # Partition serialization is authoritative for hierarchy membership and path
        # ownership. Adapter plans are hints only; live descendants are rediscovered
        # after this lock and missing descendants are added to the command plan.
        await lock_corpus_partition_mutation_scope(
            self.db,
            user_id=user_id,
            processor_id=processor_id,
        )
        partition_imprints = await crud_corpus.list_imprints(
            db=self.db,
            user_id=user_id,
            processor_id=processor_id,
        )
        partition_by_id = {imprint.imprint_id: imprint for imprint in partition_imprints}
        partition_edges = await crud_corpus.get_edges_by_processor_scoped(
            db=self.db,
            user_id=user_id,
            processor_id=processor_id,
        )
        children_by_parent: dict[UUID, list[UUID]] = {}
        for edge in partition_edges:
            if str(getattr(edge, "relation_type", "") or "").strip().lower() == "part_of":
                children_by_parent.setdefault(edge.target_id, []).append(edge.source_id)

        authoritative_root_ids = set(move_root_ids or set())
        if not authoritative_root_ids:
            authoritative_root_ids.update(parent_by_imprint_id)
        if not authoritative_root_ids and parent_event_root_id is not None:
            authoritative_root_ids.add(parent_event_root_id)
        if not authoritative_root_ids:
            authoritative_root_ids.update(adapter_updates)
        if not authoritative_root_ids.issubset(adapter_updates):
            raise ValueError("Every move root must have an explicit root update.")

        authoritative_updates: dict[UUID, tuple[NeuralImprintUpdate, dict[str, Any] | None]] = {}
        for root_id in sorted(authoritative_root_ids, key=str):
            root = partition_by_id.get(root_id)
            if root is None:
                expected_version = expected_versions.get(root_id)
                if expected_version:
                    raise CorpusVersionMismatchError(
                        expected_version=expected_version,
                        current_version=None,
                        imprint_id=root_id,
                    )
                raise ValueError("Move root must belong to the same user + processor partition.")
            root_update, root_before = adapter_updates[root_id]
            authoritative_updates[root_id] = (root_update, root_before)
            root_metadata = getattr(root_update, "imprint_metadata", None)
            root_path = (
                normalize_optional_vfs_path((root_metadata or {}).get("path") or (root_metadata or {}).get("vfs_path"))
                if isinstance(root_metadata, dict)
                else None
            )
            if not root_path or not is_folder_imprint(root):
                continue
            stack: list[tuple[UUID, str]] = [(root_id, root_path)]
            seen = {root_id}
            while stack:
                parent_id, parent_path = stack.pop()
                for child_id in sorted(children_by_parent.get(parent_id, []), key=str):
                    if child_id in seen:
                        continue
                    seen.add(child_id)
                    child = partition_by_id.get(child_id)
                    if child is None:
                        continue
                    child_name = str(getattr(child, "name", "") or "")
                    if not child_name.strip():
                        raise ValueError("Move descendant must have a non-empty name.")
                    # Preserve an unchanged legacy leaf byte-for-byte. Stripping here
                    # silently renamed descendants with leading/Unicode whitespace.
                    child_path = f"{parent_path.rstrip('/')}/{child_name}"
                    child_metadata = dict(getattr(child, "imprint_metadata", {}) or {})
                    child_metadata["path"] = child_path
                    child_metadata.pop("vfs_path", None)
                    child_metadata["folder"] = parent_vfs_path(child_path)
                    child_metadata["is_dir"] = is_folder_imprint(child)
                    child_metadata.setdefault("vfs", True)
                    authoritative_updates[child_id] = (
                        NeuralImprintUpdate(imprint_metadata=child_metadata),
                        None,
                    )
                    stack.append((child_id, child_path))

        # When explicit roots were supplied, stale adapter-only descendants are
        # intentionally discarded. Independent multi-target commands omit roots and
        # therefore retain every explicit target as its own root.
        update_ids = list(authoritative_updates)
        unknown_parent_targets = set(parent_by_imprint_id) - set(update_ids)
        if unknown_parent_targets:
            raise ValueError("Move parent replacement targeted an imprint outside the mutation set.")

        await _lock_corpus_imprint_mutation_scopes(
            self.db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_ids=update_ids,
        )
        existing_by_id: dict[UUID, Any] = {}
        for imprint_id in sorted(update_ids, key=str):
            existing = await crud_corpus.get_imprint_scoped(
                self.db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_id=imprint_id,
                for_update=True,
            )
            if existing is None:
                expected_version = expected_versions.get(imprint_id)
                if expected_version:
                    raise CorpusVersionMismatchError(
                        expected_version=expected_version,
                        current_version=None,
                        imprint_id=imprint_id,
                    )
                raise ValueError("Move target must belong to the same user + processor partition.")
            existing_by_id[imprint_id] = existing

        unknown_expected_targets = set(expected_versions) - set(existing_by_id)
        if unknown_expected_targets:
            imprint_id = sorted(unknown_expected_targets, key=str)[0]
            raise CorpusVersionMismatchError(
                expected_version=expected_versions[imprint_id],
                current_version=None,
                imprint_id=imprint_id,
            )
        for imprint_id, expected_version in expected_versions.items():
            _assert_expected_version(existing_by_id[imprint_id], expected_version)

        locked_before_by_id = {
            imprint_id: capture_imprint_revision_state(existing)
            for imprint_id, existing in existing_by_id.items()
        }

        effective_now = canonicalization_now or datetime.now(UTC)
        mutations: list[tuple[Any, dict[str, Any] | None]] = []
        canonical_updates: list[tuple[UUID, NeuralImprintUpdate, dict[str, Any] | None]] = []
        final_paths: dict[UUID, str] = {}
        for imprint_id, (imprint_data, adapter_before_state) in authoritative_updates.items():
            # Adapter snapshots are compatibility inputs only. The locked durable
            # predecessor owns both Asset Contract preservation and revision truth.
            _ = adapter_before_state
            imprint_data = self.prepare_update_data(
                existing_by_id[imprint_id],
                imprint_data,
                asset_contract_explicit=(asset_contract_explicit_by_imprint_id or {}).get(
                    imprint_id, False
                ),
                now=effective_now,
            )
            imprint_data = canonicalize_update_vfs_identity(
                existing_by_id[imprint_id],
                imprint_data,
            )
            final_path = canonical_vfs_path_for_data(imprint_data)
            if final_path is not None:
                final_paths[imprint_id] = final_path
            canonical_updates.append((imprint_id, imprint_data, adapter_before_state))

        await assert_corpus_vfs_path_ownership(
            self.db,
            user_id=user_id,
            processor_id=processor_id,
            path_by_imprint_id=final_paths,
        )

        for imprint_id, imprint_data, _adapter_before_state in canonical_updates:
            updated = await crud_corpus.update_imprint_scoped(
                db=self.db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_id=imprint_id,
                imprint_data=imprint_data,
            )
            if updated is None:
                raise ValueError("Move target disappeared or crossed the command scope boundary.")
            if before_revision is not None:
                await before_revision(updated)
            mutations.append((updated, locked_before_by_id[imprint_id]))

        relation_results: dict[UUID, dict[str, Any]] = {}
        for imprint, _before in mutations:
            imprint_id = getattr(imprint, "imprint_id", None)
            if imprint_id not in (relation_extract_imprint_ids or set()) or not imprint.content:
                continue
            relation_results[imprint_id] = await RelationManager(self.db).process_relations(
                imprint=imprint,
                user_id=user_id,
                processor_id=processor_id,
            )

        results = await self.move_imprints(
            user_id=user_id,
            processor_id=processor_id,
            mutations=mutations,
            parent_by_imprint_id=parent_by_imprint_id,
            source_surface=source_surface,
            actor_id=actor_id,
            actor_type=actor_type,
            changed_fields=changed_fields,
            changed_fields_by_imprint_id=changed_fields_by_imprint_id,
            change_reason=change_reason,
            bulk_operation_id=bulk_operation_id,
            request_id=request_id,
            parent_event_root_id=parent_event_root_id,
            projection_imprint_ids=projection_imprint_ids,
            projection_reason=projection_reason,
            operation_by_imprint_id=operation_by_imprint_id,
        )
        for result in results:
            result.relation_result = relation_results.get(result.imprint.imprint_id)
        return results

    async def move_imprints(
        self,
        *,
        user_id: UUID,
        processor_id: UUID,
        mutations: list[tuple[Any, dict[str, Any] | None]],
        parent_by_imprint_id: dict[UUID, UUID | None],
        source_surface: str,
        actor_id: UUID | None,
        actor_type: str = "user",
        changed_fields: list[str] | None = None,
        changed_fields_by_imprint_id: dict[UUID, list[str]] | None = None,
        change_reason: str | None = None,
        bulk_operation_id: UUID | None = None,
        request_id: str | None = None,
        parent_event_root_id: UUID | None = None,
        projection_imprint_ids: list[UUID] | None = None,
        projection_reason: str | None = None,
        operation_by_imprint_id: dict[UUID, str] | None = None,
    ) -> list[CorpusCommandResult]:
        """Finalize a planned subtree move: scoped hierarchy replacement plus revision evidence."""
        mutation_ids = {getattr(imprint, "imprint_id", None) for imprint, _before in mutations}
        unknown_parent_targets = set(parent_by_imprint_id) - mutation_ids
        if unknown_parent_targets:
            raise ValueError("Move parent replacement targeted an imprint outside the mutation set.")

        for imprint_id, parent_id in parent_by_imprint_id.items():
            await self._replace_parent_hierarchy(
                user_id=user_id,
                processor_id=processor_id,
                imprint_id=imprint_id,
                parent_id=parent_id,
            )

        return await self.record_mutated_imprints(
            user_id=user_id,
            processor_id=processor_id,
            mutations=mutations,
            operation="move",
            source_surface=source_surface,
            actor_id=actor_id,
            actor_type=actor_type,
            changed_fields=changed_fields,
            changed_fields_by_imprint_id=changed_fields_by_imprint_id,
            change_reason=change_reason,
            bulk_operation_id=bulk_operation_id,
            request_id=request_id,
            parent_event_root_id=parent_event_root_id,
            projection_imprint_ids=projection_imprint_ids,
            projection_reason=projection_reason or change_reason or "move",
            operation_by_imprint_id=operation_by_imprint_id,
        )

    async def record_mutated_imprints(
        self,
        *,
        user_id: UUID,
        processor_id: UUID,
        mutations: list[tuple[Any, dict[str, Any] | None]],
        operation: str,
        source_surface: str,
        actor_id: UUID | None,
        actor_type: str = "user",
        changed_fields: list[str] | None = None,
        changed_fields_by_imprint_id: dict[UUID, list[str]] | None = None,
        change_reason: str | None = None,
        bulk_operation_id: UUID | None = None,
        request_id: str | None = None,
        parent_event_root_id: UUID | None = None,
        projection_imprint_ids: list[UUID] | None = None,
        projection_reason: str | None = None,
        operation_by_imprint_id: dict[UUID, str] | None = None,
    ) -> list[CorpusCommandResult]:
        """Record already-applied transaction-local mutations through the command boundary."""
        if not mutations:
            return []
        from uuid import uuid4

        effective_bulk_operation_id = bulk_operation_id or (uuid4() if len(mutations) > 1 else None)
        ordered_mutations = list(mutations)
        if parent_event_root_id is not None:
            ordered_mutations.sort(
                key=lambda pair: 0 if getattr(pair[0], "imprint_id", None) == parent_event_root_id else 1
            )
        results: list[CorpusCommandResult] = []
        parent_event_id: UUID | None = None
        for imprint, before_state in ordered_mutations:
            if imprint.user_id != user_id or imprint.processor_id != processor_id:
                raise ValueError("Mutated corpus imprint crossed the command scope boundary.")
            await self.db.flush()
            await self.db.refresh(imprint)
            mutation_diff = await append_corpus_revision_event(
                db=self.db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_id=imprint.imprint_id,
                operation=(operation_by_imprint_id or {}).get(imprint.imprint_id, operation),
                before_state=before_state,
                after_state=capture_imprint_revision_state(imprint),
                source_surface=source_surface,
                actor_id=actor_id,
                actor_type=actor_type,
                request_id=request_id,
                bulk_operation_id=effective_bulk_operation_id,
                parent_event_id=(
                    parent_event_id
                    if parent_event_root_id is not None and imprint.imprint_id != parent_event_root_id
                    else None
                ),
                changed_fields=(changed_fields_by_imprint_id or {}).get(imprint.imprint_id, changed_fields),
                change_reason=change_reason,
            )
            results.append(CorpusCommandResult(imprint=imprint, mutation_diff=mutation_diff))
            if parent_event_root_id is not None and imprint.imprint_id == parent_event_root_id:
                parent_event_id = _coerce_event_uuid(mutation_diff.get("event_id"))
        projection_work_items = await self._enqueue_projection_work(
            user_id=user_id,
            processor_id=processor_id,
            imprint_ids=[
                *(getattr(imprint, "imprint_id", None) for imprint, _before in ordered_mutations),
                *(projection_imprint_ids or []),
            ],
            operation="upsert",
            source_surface=source_surface,
            reason=projection_reason or change_reason or operation,
        )
        for result in results:
            result.projection_work_items = projection_work_items
        return results

    async def delete_imprint(
        self,
        *,
        user_id: UUID,
        processor_id: UUID,
        imprint_id: UUID,
        source_surface: str,
        actor_id: UUID | None,
        actor_type: str = "user",
        recursive: bool = True,
        corpus_store: Any | None = None,
        change_reason: str | None = None,
        changed_fields: list[str] | None = None,
        bulk_operation_id: UUID | None = None,
        request_id: str | None = None,
        projection_reason: str | None = None,
        expected_version: str | None = None,
    ) -> list[CorpusCommandResult]:
        await lock_corpus_partition_mutation_scope(
            self.db,
            user_id=user_id,
            processor_id=processor_id,
        )
        imprints = await crud_corpus.list_imprints(
            db=self.db,
            user_id=user_id,
            processor_id=processor_id,
        )
        by_id = {imprint.imprint_id: imprint for imprint in imprints}
        if imprint_id not in by_id:
            if expected_version:
                raise CorpusVersionMismatchError(
                    expected_version=expected_version,
                    current_version=None,
                    imprint_id=imprint_id,
                )
            return []
        delete_ids = [imprint_id]
        if recursive:
            edges = await crud_corpus.get_edges_by_processor_scoped(
                db=self.db,
                user_id=user_id,
                processor_id=processor_id,
            )
            children_by_parent: dict[UUID, list[UUID]] = {}
            for edge in edges:
                if edge.relation_type == "part_of":
                    children_by_parent.setdefault(edge.target_id, []).append(edge.source_id)
            stack = list(children_by_parent.get(imprint_id, []))
            seen = {imprint_id}
            while stack:
                child_id = stack.pop()
                if child_id in seen or child_id not in by_id:
                    continue
                seen.add(child_id)
                delete_ids.append(child_id)
                stack.extend(children_by_parent.get(child_id, []))

        await _lock_corpus_imprint_mutation_scopes(
            self.db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_ids=delete_ids,
        )

        # Re-read hierarchy and predecessors after every target row is locked. The
        # partition lock prevents a new child/reparent operation from entering while
        # this authoritative delete set and its revision evidence are finalized.
        locked_by_id: dict[UUID, Any] = {}
        for target_id in sorted(delete_ids, key=str):
            locked = await crud_corpus.get_imprint_scoped(
                self.db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_id=target_id,
                for_update=True,
            )
            if locked is not None:
                locked_by_id[target_id] = locked
        if imprint_id not in locked_by_id:
            if expected_version:
                raise CorpusVersionMismatchError(
                    expected_version=expected_version,
                    current_version=None,
                    imprint_id=imprint_id,
                )
            return []

        _assert_expected_version(locked_by_id[imprint_id], expected_version)
        fresh_edges = await crud_corpus.get_edges_by_processor_scoped(
            db=self.db,
            user_id=user_id,
            processor_id=processor_id,
        )
        if recursive:
            fresh_children: dict[UUID, list[UUID]] = {}
            for edge in fresh_edges:
                if edge.relation_type == "part_of":
                    fresh_children.setdefault(edge.target_id, []).append(edge.source_id)
            fresh_ids: list[UUID] = [imprint_id]
            stack = list(fresh_children.get(imprint_id, []))
            seen = {imprint_id}
            while stack:
                child_id = stack.pop()
                if child_id in seen:
                    continue
                seen.add(child_id)
                fresh_ids.append(child_id)
                stack.extend(fresh_children.get(child_id, []))
            if set(fresh_ids) != set(delete_ids):
                raise RuntimeError("Corpus delete subtree changed after partition serialization")

        before_states = {
            target_id: capture_imprint_revision_state(locked_by_id[target_id])
            for target_id in delete_ids
            if target_id in locked_by_id
        }
        deleted_ids = await crud_corpus.delete_imprints_scoped_exact(
            db=self.db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_ids=list(reversed(delete_ids)),
            corpus_store=corpus_store,
        )
        if imprint_id not in deleted_ids:
            return []

        effective_bulk_operation_id = bulk_operation_id
        if effective_bulk_operation_id is None and len(before_states) > 1:
            from uuid import uuid4

            effective_bulk_operation_id = uuid4()
        results: list[CorpusCommandResult] = []
        for target_id, before_state in before_states.items():
            mutation_diff = await append_corpus_revision_event(
                db=self.db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_id=target_id,
                operation="delete",
                before_state=before_state,
                after_state=None,
                source_surface=source_surface,
                actor_id=actor_id,
                actor_type=actor_type,
                request_id=request_id,
                bulk_operation_id=effective_bulk_operation_id,
                changed_fields=changed_fields,
                change_reason=change_reason,
            )
            results.append(
                CorpusCommandResult(
                    imprint=locked_by_id.get(target_id),
                    mutation_diff=mutation_diff,
                )
            )
        projection_work_items = await self._enqueue_projection_work(
            user_id=user_id,
            processor_id=processor_id,
            imprint_ids=list(before_states),
            operation="delete",
            source_surface=source_surface,
            reason=projection_reason or change_reason or "delete",
        )
        for result in results:
            result.projection_work_items = projection_work_items
        return results

    async def _enqueue_projection_work(
        self,
        *,
        user_id: UUID,
        processor_id: UUID,
        imprint_ids: list[Any],
        operation: ProjectionOperation,
        source_surface: str,
        reason: str | None,
    ) -> list[Any]:
        scoped_ids = list(dict.fromkeys(imprint_id for imprint_id in imprint_ids if isinstance(imprint_id, UUID)))
        if not scoped_ids:
            return []
        return await enqueue_corpus_projection_work(
            self.db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_ids=scoped_ids,
            operation=operation,
            source_surface=source_surface,
            reason=reason,
        )

    async def _replace_parent_hierarchy(
        self,
        *,
        user_id: UUID,
        processor_id: UUID,
        imprint_id: UUID,
        parent_id: UUID | None,
    ) -> None:
        if parent_id is not None:
            parent = await crud_corpus.get_imprint_scoped(
                self.db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_id=parent_id,
            )
            if parent is None:
                raise ValueError("Corpus parent must belong to the same user + processor partition.")
            await crud_corpus.assert_part_of_edge_acyclic_scoped(
                self.db,
                user_id=user_id,
                processor_id=processor_id,
                source_id=imprint_id,
                target_id=parent_id,
            )

        edges = await crud_corpus.get_edges_by_node_scoped(
            self.db,
            user_id=user_id,
            processor_id=processor_id,
            node_id=imprint_id,
            direction="outgoing",
        )
        for edge in edges:
            if edge.relation_type == "part_of":
                await crud_corpus.delete_edge_scoped(
                    self.db,
                    user_id=user_id,
                    processor_id=processor_id,
                    edge_id=edge.edge_id,
                )

        if parent_id is not None:
            await crud_corpus.create_edge_scoped(
                db=self.db,
                user_id=user_id,
                processor_id=processor_id,
                source_id=imprint_id,
                target_id=parent_id,
                relation_type="part_of",
                provenance="hierarchy",
                weight=1.0,
                is_directed=True,
                deduplicate=True,
            )


__all__ = [
    "CorpusCommandResult",
    "CorpusCommandService",
    "_corpus_imprint_mutation_lock_key",
]
