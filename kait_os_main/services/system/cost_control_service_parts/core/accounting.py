"""Pure accounting primitives: month windows, usage records, money/JSON helpers."""
# quality-gate: allow-any because=audit/snapshot state is JSON-compatible untyped data at this boundary; code moved verbatim from cost_control_service.py (cost_control_service split), annotation-level Any count unchanged

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.cost_control import CostEvidenceImportBatch
from kait_os_main.schemas.cost_control import CostEvidenceImportView, CostImportReceipt

_UNASSIGNED_KEY = "__unassigned__"
_UNASSIGNED_LABEL = "미귀속"
_BREAKDOWN_ORDER = (
    "user",
    "institution",
    "course",
    "project",
    "student",
    "task",
    "session",
    "ai",
    "provider",
    "model",
)


@dataclass(frozen=True)
class _MonthWindow:
    start_date: date
    end_date: date
    start_at: datetime
    end_at: datetime


@dataclass(frozen=True)
class _UsageRecord:
    session_id: UUID
    session_name: str | None
    ai_instance_id: UUID | None
    ai_name: str | None
    attribution_id: UUID | None
    institution_key: str | None
    institution_label: str | None
    course_key: str | None
    course_label: str | None
    project_key: str | None
    project_label: str | None
    student_key: str | None
    student_label: str | None
    task_key: str | None
    task_label: str | None
    model: str
    provider: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    cache_creation_tokens: int
    reasoning_tokens: int
    cost_usd: Decimal | None
    estimated: bool

    accuracy_status: str
    accuracy_reasons: tuple[str, ...]
    pricing_conditions: dict[str, Any]
    rate_card_provenance: dict[str, Any] | None
    priced_tokens: int
    unpriced_tokens: int


@dataclass
class _BreakdownAccumulator:
    scope_type: str
    scope_key: str
    scope_label: str
    session_ids: set[str] = field(default_factory=set)
    cost_usd: Decimal = Decimal("0")
    has_priced_cost: bool = False
    priced_tokens: int = 0
    unpriced_tokens: int = 0
    estimated: bool = False

    accuracy_statuses: set[str] = field(default_factory=set)
    accuracy_reasons: set[str] = field(default_factory=set)


def _as_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value or 0))


def _canonical_decimal_text(value: Any) -> str:
    return format(_as_decimal(value).normalize(), "f")


def _money_float(value: Decimal | None, *, places: int = 6) -> float | None:
    if value is None:
        return None
    quantum = Decimal(1).scaleb(-places)
    return float(value.quantize(quantum))


def _month_window(month: date | None, now_utc: datetime) -> _MonthWindow:
    target = month or now_utc.date()
    start_date = date(target.year, target.month, 1)
    if target.month == 12:
        end_date = date(target.year + 1, 1, 1)
    else:
        end_date = date(target.year, target.month + 1, 1)
    return _MonthWindow(
        start_date=start_date,
        end_date=end_date,
        start_at=datetime.combine(start_date, time.min, tzinfo=UTC),
        end_at=datetime.combine(end_date, time.min, tzinfo=UTC),
    )


def _dialect_name(db: AsyncSession) -> str:
    bind = db.get_bind()
    return str(getattr(getattr(bind, "dialect", None), "name", "") or "")


def _bind_datetime(value: datetime, *, dialect: str) -> datetime:
    if dialect == "sqlite":
        return value.replace(tzinfo=None)
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _json_compatible(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _json_compatible(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_compatible(item) for item in value]
    return str(value)


def _snapshot(entity: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    return {field_name: _json_compatible(getattr(entity, field_name, None)) for field_name in fields}


def _sha256_json(value: Any) -> str:
    serialized = json.dumps(
        _json_compatible(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


def _import_batch_view(row: CostEvidenceImportBatch) -> CostEvidenceImportView:
    return CostEvidenceImportView(
        import_batch_id=row.import_batch_id,
        import_key=row.import_key,
        import_kind=row.import_kind,
        period_start=row.period_start,
        period_end=row.period_end,
        source_name=row.source_name,
        source_ref=row.source_ref,
        source_file_name=row.source_file_name,
        source_sha256=row.source_sha256,
        payload_sha256=row.payload_sha256,
        row_count=row.row_count,
        created_count=row.created_count,
        updated_count=row.updated_count,
        reused_count=row.reused_count,
        created_at=row.created_at,
    )


def _import_receipt(row: CostEvidenceImportBatch, *, action: str) -> CostImportReceipt:
    return CostImportReceipt(
        import_batch_id=row.import_batch_id,
        import_key=row.import_key,
        import_kind=row.import_kind,
        action=action,
        row_count=row.row_count,
        created_count=row.created_count,
        updated_count=row.updated_count,
        reused_count=row.reused_count,
        source_sha256=row.source_sha256,
        payload_sha256=row.payload_sha256,
        created_at=row.created_at,
    )


def _currency_to_krw(currency: str, amount: Decimal, fx_rate: Decimal | None) -> Decimal | None:
    normalized = str(currency or "").upper()
    if normalized == "KRW":
        return amount
    if normalized == "USD" and fx_rate is not None:
        return amount * fx_rate
    return None


def _billable_token_count(*, provider: str, usage: dict[str, int]) -> int:
    count = int(usage.get("input_tokens", 0)) + int(usage.get("output_tokens", 0))
    count += int(usage.get("cache_creation_tokens", 0))
    if provider == "anthropic":
        count += int(usage.get("cached_tokens", 0))
    return max(count, 0)


def _scope_identity(record: _UsageRecord, scope_type: str, user_id: UUID) -> tuple[str, str]:
    if scope_type == "user":
        return str(user_id), "현재 사용자"
    if scope_type == "institution":
        return record.institution_key or _UNASSIGNED_KEY, record.institution_label or _UNASSIGNED_LABEL
    if scope_type == "course":
        return record.course_key or _UNASSIGNED_KEY, record.course_label or _UNASSIGNED_LABEL
    if scope_type == "project":
        return record.project_key or _UNASSIGNED_KEY, record.project_label or _UNASSIGNED_LABEL
    if scope_type == "student":
        return record.student_key or _UNASSIGNED_KEY, record.student_label or _UNASSIGNED_LABEL
    if scope_type == "task":
        return record.task_key or _UNASSIGNED_KEY, record.task_label or _UNASSIGNED_LABEL
    if scope_type == "session":
        return str(record.session_id), record.session_name or str(record.session_id)
    if scope_type == "ai":
        if record.ai_instance_id is None:
            return _UNASSIGNED_KEY, _UNASSIGNED_LABEL
        return str(record.ai_instance_id), record.ai_name or str(record.ai_instance_id)
    if scope_type == "provider":
        return record.provider or _UNASSIGNED_KEY, record.provider or "공급자 미확인"
    if scope_type == "model":
        return record.model or _UNASSIGNED_KEY, record.model or "모델 미기록"
    raise ValueError(f"Unsupported cost breakdown scope: {scope_type}")
