"""Idempotent evidence imports: provider billing statements and operating-cost batches."""
# quality-gate: allow-any because=audit/snapshot state is JSON-compatible untyped data at this boundary; code moved verbatim from cost_control_service.py (cost_control_service split), annotation-level Any count unchanged

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.cost_control import (
    CostEvidenceImportBatch,
    OperatingCostEntry,
    ProviderBillingStatement,
)
from kait_os_main.schemas.cost_control import (
    CostImportReceipt,
    OperatingCostImportRequest,
    ProviderBillingImportRequest,
)

from ..core.accounting import _canonical_decimal_text, _import_receipt, _sha256_json, _snapshot
from ..core.errors import CostControlConflictError


class CostEvidenceImportMixin:
    """Apply an evidence import batch exactly once per ``import_key``.

    A repeated key with an identical normalized payload is reused; a repeated
    key with different content raises ``CostControlConflictError``.
    """

    async def _load_import_batch_by_key(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        import_key: str,
    ) -> CostEvidenceImportBatch | None:
        return (
            await db.execute(
                select(CostEvidenceImportBatch).where(
                    CostEvidenceImportBatch.user_id == user_id,
                    CostEvidenceImportBatch.import_key == import_key,
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    def _reuse_import_batch_or_raise(
        existing: CostEvidenceImportBatch | None,
        *,
        import_kind: str,
        period_start: date,
        period_end: date,
        source_name: str,
        source_ref: str,
        source_file_name: str | None,
        source_sha256: str,
        payload_sha256: str,
        row_count: int,
    ) -> CostImportReceipt | None:
        if existing is None:
            return None
        expected = {
            "import_kind": import_kind,
            "period_start": period_start,
            "period_end": period_end,
            "source_name": source_name,
            "source_ref": source_ref,
            "source_file_name": source_file_name,
            "source_sha256": source_sha256,
            "payload_sha256": payload_sha256,
            "row_count": row_count,
        }
        actual = {field_name: getattr(existing, field_name) for field_name in expected}
        if actual != expected:
            raise CostControlConflictError(
                "import_key가 다른 원본, 정규화 payload, 기간 또는 출처 메타데이터로 이미 사용되었습니다."
            )
        return _import_receipt(existing, action="reused")

    async def import_provider_billing(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        actor_user_id: UUID,
        payload: ProviderBillingImportRequest,
    ) -> CostImportReceipt:
        normalized_rows = sorted(
            (
                {
                    "provider": row.provider,
                    "currency": row.currency,
                    "amount": _canonical_decimal_text(row.amount),
                    "coverage_status": row.coverage_status,
                    "source_kind": row.source_kind,
                    "source_ref": row.source_ref or payload.source_ref,
                }
                for row in payload.statements
            ),
            key=lambda item: item["provider"],
        )
        payload_sha256 = _sha256_json({"statements": normalized_rows})
        existing_batch = await self._load_import_batch_by_key(
            db,
            user_id=user_id,
            import_key=payload.import_key,
        )
        reused_receipt = self._reuse_import_batch_or_raise(
            existing_batch,
            import_kind="provider_billing",
            period_start=payload.period_start,
            period_end=payload.period_end,
            source_name=payload.source_name,
            source_ref=payload.source_ref,
            source_file_name=payload.source_file_name,
            source_sha256=payload.source_sha256,
            payload_sha256=payload_sha256,
            row_count=len(normalized_rows),
        )
        if reused_receipt is not None:
            return reused_receipt

        providers = [item["provider"] for item in normalized_rows]
        existing_rows = list(
            (
                await db.execute(
                    select(ProviderBillingStatement).where(
                        ProviderBillingStatement.user_id == user_id,
                        ProviderBillingStatement.period_start == payload.period_start,
                        ProviderBillingStatement.period_end == payload.period_end,
                        ProviderBillingStatement.provider.in_(providers),
                    )
                )
            )
            .scalars()
            .all()
        )
        by_provider = {row.provider: row for row in existing_rows}
        row_fields = (
            "provider",
            "period_start",
            "period_end",
            "currency",
            "amount",
            "coverage_status",
            "source_kind",
            "source_ref",
            "import_batch_id",
        )
        row_actions: list[tuple[str, dict[str, Any], ProviderBillingStatement | None]] = []
        created_count = 0
        updated_count = 0
        reused_count = 0
        for item in normalized_rows:
            existing = by_provider.get(item["provider"])
            requested_state = {
                "provider": item["provider"],
                "period_start": payload.period_start.isoformat(),
                "period_end": payload.period_end.isoformat(),
                "currency": item["currency"],
                "amount": item["amount"],
                "coverage_status": item["coverage_status"],
                "source_kind": item["source_kind"],
                "source_ref": item["source_ref"],
            }
            if existing is None:
                row_actions.append(("create", requested_state, None))
                created_count += 1
                continue
            existing_state = _snapshot(existing, row_fields[:-1])
            comparable_existing = {**existing_state, "amount": _canonical_decimal_text(existing.amount)}
            if comparable_existing == requested_state:
                row_actions.append(("reuse", requested_state, existing))
                reused_count += 1
            else:
                row_actions.append(("update", requested_state, existing))
                updated_count += 1

        batch = CostEvidenceImportBatch(
            user_id=user_id,
            import_key=payload.import_key,
            import_kind="provider_billing",
            period_start=payload.period_start,
            period_end=payload.period_end,
            source_name=payload.source_name,
            source_ref=payload.source_ref,
            source_file_name=payload.source_file_name,
            source_sha256=payload.source_sha256,
            payload_sha256=payload_sha256,
            row_count=len(normalized_rows),
            created_count=created_count,
            updated_count=updated_count,
            reused_count=reused_count,
            imported_by_user_id=actor_user_id,
        )
        db.add(batch)
        await db.flush()

        for action, requested_state, existing in row_actions:
            if action == "reuse":
                continue
            before_state = _snapshot(existing, row_fields) if existing is not None else None
            row = existing
            if row is None:
                row = ProviderBillingStatement(
                    user_id=user_id,
                    provider=requested_state["provider"],
                    period_start=payload.period_start,
                    period_end=payload.period_end,
                )
                db.add(row)
            row.currency = requested_state["currency"]
            row.amount = Decimal(requested_state["amount"])
            row.coverage_status = requested_state["coverage_status"]
            row.source_kind = requested_state["source_kind"]
            row.source_ref = requested_state["source_ref"]
            row.import_batch_id = batch.import_batch_id
            row.imported_by_user_id = actor_user_id
            await db.flush()
            await self._append_audit(
                db,
                user_id=user_id,
                actor_user_id=actor_user_id,
                action=f"provider_billing_statement.{action}",
                entity_type="provider_billing_statement",
                entity_id=str(row.statement_id),
                before_state=before_state,
                after_state=_snapshot(row, row_fields),
                reason=payload.reason,
            )

        batch_fields = (
            "import_key",
            "import_kind",
            "period_start",
            "period_end",
            "source_name",
            "source_ref",
            "source_file_name",
            "source_sha256",
            "payload_sha256",
            "row_count",
            "created_count",
            "updated_count",
            "reused_count",
        )
        await self._append_audit(
            db,
            user_id=user_id,
            actor_user_id=actor_user_id,
            action="cost_evidence_import.applied",
            entity_type="cost_evidence_import_batch",
            entity_id=str(batch.import_batch_id),
            before_state=None,
            after_state=_snapshot(batch, batch_fields),
            reason=payload.reason,
        )
        await db.refresh(batch)
        return _import_receipt(batch, action="applied")

    async def import_operating_costs(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        actor_user_id: UUID,
        payload: OperatingCostImportRequest,
    ) -> CostImportReceipt:
        normalized_rows = sorted(
            (
                {
                    "entry_key": row.entry_key,
                    "category": row.category,
                    "currency": row.currency,
                    "amount": _canonical_decimal_text(row.amount),
                    "source_kind": row.source_kind,
                    "source_ref": row.source_ref or payload.source_ref,
                    "note": row.note,
                    "allocation_scope_type": row.allocation_scope_type,
                    "allocation_scope_key": row.allocation_scope_key,
                    "allocation_scope_label": row.allocation_scope_label,
                }
                for row in payload.entries
            ),
            key=lambda item: item["entry_key"],
        )
        payload_sha256 = _sha256_json({"entries": normalized_rows})
        existing_batch = await self._load_import_batch_by_key(
            db,
            user_id=user_id,
            import_key=payload.import_key,
        )
        reused_receipt = self._reuse_import_batch_or_raise(
            existing_batch,
            import_kind="operating_cost",
            period_start=payload.period_start,
            period_end=payload.period_end,
            source_name=payload.source_name,
            source_ref=payload.source_ref,
            source_file_name=payload.source_file_name,
            source_sha256=payload.source_sha256,
            payload_sha256=payload_sha256,
            row_count=len(normalized_rows),
        )
        if reused_receipt is not None:
            return reused_receipt

        entry_keys = [item["entry_key"] for item in normalized_rows]
        existing_rows = list(
            (
                await db.execute(
                    select(OperatingCostEntry).where(
                        OperatingCostEntry.user_id == user_id,
                        OperatingCostEntry.entry_key.in_(entry_keys),
                    )
                )
            )
            .scalars()
            .all()
        )
        by_entry_key = {row.entry_key: row for row in existing_rows}
        row_fields = (
            "entry_key",
            "category",
            "period_start",
            "period_end",
            "currency",
            "amount",
            "source_kind",
            "source_ref",
            "note",
            "allocation_scope_type",
            "allocation_scope_key",
            "allocation_scope_label",
            "import_batch_id",
        )
        row_actions: list[tuple[dict[str, Any], OperatingCostEntry | None]] = []
        created_count = 0
        reused_count = 0
        for item in normalized_rows:
            existing = by_entry_key.get(item["entry_key"])
            requested_state = {
                "entry_key": item["entry_key"],
                "category": item["category"],
                "period_start": payload.period_start.isoformat(),
                "period_end": payload.period_end.isoformat(),
                "currency": item["currency"],
                "amount": item["amount"],
                "source_kind": item["source_kind"],
                "source_ref": item["source_ref"],
                "note": item["note"],
                "allocation_scope_type": item["allocation_scope_type"],
                "allocation_scope_key": item["allocation_scope_key"],
                "allocation_scope_label": item["allocation_scope_label"],
            }
            if existing is None:
                row_actions.append((requested_state, None))
                created_count += 1
                continue
            existing_state = _snapshot(existing, row_fields[:-1])
            comparable_existing = {**existing_state, "amount": _canonical_decimal_text(existing.amount)}
            if comparable_existing != requested_state:
                raise CostControlConflictError(
                    f"entry_key '{item['entry_key']}'가 다른 운영비 내용으로 이미 사용되었습니다."
                )
            row_actions.append((requested_state, existing))
            reused_count += 1

        batch = CostEvidenceImportBatch(
            user_id=user_id,
            import_key=payload.import_key,
            import_kind="operating_cost",
            period_start=payload.period_start,
            period_end=payload.period_end,
            source_name=payload.source_name,
            source_ref=payload.source_ref,
            source_file_name=payload.source_file_name,
            source_sha256=payload.source_sha256,
            payload_sha256=payload_sha256,
            row_count=len(normalized_rows),
            created_count=created_count,
            updated_count=0,
            reused_count=reused_count,
            imported_by_user_id=actor_user_id,
        )
        db.add(batch)
        await db.flush()

        for requested_state, existing in row_actions:
            if existing is not None:
                continue
            row = OperatingCostEntry(
                user_id=user_id,
                entry_key=requested_state["entry_key"],
                category=requested_state["category"],
                period_start=payload.period_start,
                period_end=payload.period_end,
                currency=requested_state["currency"],
                amount=Decimal(requested_state["amount"]),
                source_kind=requested_state["source_kind"],
                source_ref=requested_state["source_ref"],
                note=requested_state["note"],
                allocation_scope_type=requested_state["allocation_scope_type"],
                allocation_scope_key=requested_state["allocation_scope_key"],
                allocation_scope_label=requested_state["allocation_scope_label"],
                import_batch_id=batch.import_batch_id,
                imported_by_user_id=actor_user_id,
            )
            db.add(row)
            await db.flush()
            await self._append_audit(
                db,
                user_id=user_id,
                actor_user_id=actor_user_id,
                action="operating_cost.create",
                entity_type="operating_cost_entry",
                entity_id=str(row.operating_cost_id),
                before_state=None,
                after_state=_snapshot(row, row_fields),
                reason=payload.reason,
            )

        batch_fields = (
            "import_key",
            "import_kind",
            "period_start",
            "period_end",
            "source_name",
            "source_ref",
            "source_file_name",
            "source_sha256",
            "payload_sha256",
            "row_count",
            "created_count",
            "updated_count",
            "reused_count",
        )
        await self._append_audit(
            db,
            user_id=user_id,
            actor_user_id=actor_user_id,
            action="cost_evidence_import.applied",
            entity_type="cost_evidence_import_batch",
            entity_id=str(batch.import_batch_id),
            before_state=None,
            after_state=_snapshot(batch, batch_fields),
            reason=payload.reason,
        )
        await db.refresh(batch)
        return _import_receipt(batch, action="applied")
