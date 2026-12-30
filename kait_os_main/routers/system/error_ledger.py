"""Error ledger APIs for the Studio panel.

Two read routes and one write route.

The read routes are a projection of :func:`build_error_ledger`; they never
change what the aggregator decided. The single write route appends an
acknowledgement, and an ack here means exactly what it means everywhere else in
the ledger: *the owner looked at this and did this*, not *this is fixed*. An
acked group keeps its row in the listing forever, and the ack watermark is taken
from the server-side group rather than from the request so a stale client cannot
under-report what it actually saw.

Reading the ledger costs a full JSONL scan (~1.1s over the current traces), so
every call goes through ``asyncio.to_thread``; running it inline would stall the
event loop for the whole server.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.observability.error_ledger import (
    DEFAULT_GROUP_LIMIT,
    AckRecord,
    AckView,
    ErrorGroup,
    FixBrief,
    LedgerResult,
    RecurrenceView,
    build_error_ledger,
)
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.error_ledger_ack import ErrorLedgerAck, record_ack
from kait_os_main.db_models.user import User
from kait_os_main.routers.dependencies import require_admin
from kait_os_main.utils.logger import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/system/error-ledger")

# The ack watermark must come from the whole ledger, not from the page the panel
# happens to be looking at, so the lookup pass is deliberately unpaged.
ACK_LOOKUP_LIMIT = 1000


# ============================================================
# Response models
# ============================================================


class ErrorExplanationModel(BaseModel):
    title: str
    what_happened: str
    why: str
    whose_fault: str
    impact: str
    where_to_look: str
    severity: str
    rule_id: str
    confidence: str


class AckViewModel(BaseModel):
    fingerprint: str
    acknowledged_at: str
    acknowledged_by: str
    ack_note: str
    ack_action_taken: str | None = None
    seen_through_last_seen_at: str
    seen_through_occurrence_count: int
    prior_ack_count: int


class RecurrenceViewModel(BaseModel):
    acknowledged_at: str
    ack_note: str
    occurrences_after_ack: int
    first_recurrence_at: str
    verdict: str


class FixBriefModel(BaseModel):
    fingerprint: str
    summary: str
    evidence: list[str] = Field(default_factory=list)
    suspect_files: list[str] = Field(default_factory=list)
    prior_attempts: list[str] = Field(default_factory=list)
    proposed_checks: list[str] = Field(default_factory=list)
    delegation_prompt: str


class ErrorLedgerGroupModel(BaseModel):
    """One fingerprint. Heavy evidence is only filled by the detail route."""

    fingerprint: str
    explanation: ErrorExplanationModel
    error_category: str
    occurrence_count: int
    incident_count: int
    first_seen: str
    last_seen: str
    affected_sessions: int
    affected_ai_instances: int
    affected_executions: int
    layers_touched: list[str] = Field(default_factory=list)
    providers: list[str] = Field(default_factory=list)
    models: list[str] = Field(default_factory=list)
    status: str
    ack: AckViewModel | None = None
    recurrence: RecurrenceViewModel | None = None
    # Cheap flags so a compact row can show "there is a traceback" without
    # shipping the traceback itself.
    has_traceback: bool = False
    has_fix_brief: bool = False
    representative_traceback: str | None = None
    raw_sample: list[str] = Field(default_factory=list)
    fix_brief: FixBriefModel | None = None


class SuppressionCountModel(BaseModel):
    pattern: str
    count: int


class ErrorLedgerResponse(BaseModel):
    generated_at: str
    trace_files: list[str] = Field(default_factory=list)
    since_seconds: int | None = None
    include_warning_tier: bool
    scanned_count: int
    considered_count: int
    # Nothing is dropped silently: the suppressed rows are reported as counts.
    suppressed_count: int
    suppression_breakdown: list[SuppressionCountModel] = Field(default_factory=list)
    out_of_scope_count: int
    outside_window_count: int
    incident_count: int
    group_count: int
    truncated: bool
    source_integrity: dict[str, int | str] | None = None
    groups: list[ErrorLedgerGroupModel] = Field(default_factory=list)


class ErrorLedgerAckRequest(BaseModel):
    """`ack_note` is mandatory by contract, not by convenience.

    The note is the record of what was tried; a later recurrence is what
    contradicts it. An ack without a note would leave nothing to contradict.
    """

    fingerprint: str = Field(..., min_length=1, max_length=12)
    ack_note: str = Field(..., min_length=1)
    ack_action_taken: str | None = Field(default=None, max_length=120)


class ErrorLedgerAckResponse(BaseModel):
    fingerprint: str
    status: str
    ack: AckViewModel
    recurrence: RecurrenceViewModel | None = None


# ============================================================
# Projection
# ============================================================


def _explanation_model(group: ErrorGroup) -> ErrorExplanationModel:
    explanation = group.explanation
    return ErrorExplanationModel(
        title=explanation.title,
        what_happened=explanation.what_happened,
        why=explanation.why,
        whose_fault=explanation.whose_fault,
        impact=explanation.impact,
        where_to_look=explanation.where_to_look,
        severity=explanation.severity,
        rule_id=explanation.rule_id,
        confidence=explanation.confidence,
    )


def _ack_model(ack: AckView | None) -> AckViewModel | None:
    if ack is None:
        return None
    return AckViewModel(
        fingerprint=ack.fingerprint,
        acknowledged_at=ack.acknowledged_at,
        acknowledged_by=ack.acknowledged_by,
        ack_note=ack.ack_note,
        ack_action_taken=ack.ack_action_taken,
        seen_through_last_seen_at=ack.seen_through_last_seen_at,
        seen_through_occurrence_count=ack.seen_through_occurrence_count,
        prior_ack_count=ack.prior_ack_count,
    )


def _recurrence_model(recurrence: RecurrenceView | None) -> RecurrenceViewModel | None:
    if recurrence is None:
        return None
    return RecurrenceViewModel(
        acknowledged_at=recurrence.acknowledged_at,
        ack_note=recurrence.ack_note,
        occurrences_after_ack=recurrence.occurrences_after_ack,
        first_recurrence_at=recurrence.first_recurrence_at,
        verdict=recurrence.verdict,
    )


def _fix_brief_model(brief: FixBrief | None) -> FixBriefModel | None:
    if brief is None:
        return None
    return FixBriefModel(
        fingerprint=brief.fingerprint,
        summary=brief.summary,
        evidence=list(brief.evidence),
        suspect_files=list(brief.suspect_files),
        prior_attempts=list(brief.prior_attempts),
        proposed_checks=list(brief.proposed_checks),
        delegation_prompt=brief.delegation_prompt,
    )


def _serialize_group(group: ErrorGroup, *, detail: bool) -> ErrorLedgerGroupModel:
    """Project one group. ``detail=False`` drops the verbatim evidence.

    The compact row is not a summary of the evidence, it is the absence of it:
    the traceback, the raw log lines and the fix brief only travel when the
    owner actually opened the row.
    """

    return ErrorLedgerGroupModel(
        fingerprint=group.fingerprint,
        explanation=_explanation_model(group),
        error_category=group.error_category,
        occurrence_count=group.occurrence_count,
        incident_count=group.incident_count,
        first_seen=group.first_seen,
        last_seen=group.last_seen,
        affected_sessions=group.affected_sessions,
        affected_ai_instances=group.affected_ai_instances,
        affected_executions=group.affected_executions,
        layers_touched=list(group.layers_touched),
        providers=list(group.providers),
        models=list(group.models),
        status=group.status,
        ack=_ack_model(group.ack),
        recurrence=_recurrence_model(group.recurrence),
        has_traceback=bool(group.representative_traceback),
        has_fix_brief=group.fix_brief is not None,
        representative_traceback=group.representative_traceback if detail else None,
        raw_sample=list(group.raw_sample) if detail else [],
        fix_brief=_fix_brief_model(group.fix_brief) if detail else None,
    )


def _serialize_result(result: LedgerResult, *, detail: bool) -> ErrorLedgerResponse:
    return ErrorLedgerResponse(
        generated_at=result.generated_at,
        trace_files=list(result.trace_files),
        since_seconds=result.since_seconds,
        include_warning_tier=result.include_warning_tier,
        scanned_count=result.scanned_count,
        considered_count=result.considered_count,
        suppressed_count=result.suppressed_count,
        suppression_breakdown=[
            SuppressionCountModel(pattern=item.pattern, count=item.count)
            for item in result.suppression_breakdown
        ],
        out_of_scope_count=result.out_of_scope_count,
        outside_window_count=result.outside_window_count,
        incident_count=result.incident_count,
        group_count=result.group_count,
        truncated=result.truncated,
        source_integrity=result.source_integrity,
        groups=[_serialize_group(group, detail=detail) for group in result.groups],
    )


# ============================================================
# Ledger construction
# ============================================================


async def _load_ack_history(db: AsyncSession) -> list[AckRecord]:
    """Every ack row, superseded ones included.

    `load_active_acks` would be enough to render the status chip, but
    `FixBrief.prior_attempts` is built from the superseded rows -- that is the
    list of actions already proven wrong -- so the whole history is loaded.
    """

    stmt = select(ErrorLedgerAck).order_by(
        ErrorLedgerAck.fingerprint,
        ErrorLedgerAck.acknowledged_at,
    )
    result = await db.execute(stmt)
    return [AckRecord.from_row(row) for row in result.scalars().all()]


async def _build_ledger(
    db: AsyncSession,
    *,
    since_seconds: int | None,
    include_warning_tier: bool,
    limit: int,
) -> LedgerResult:
    acks = await _load_ack_history(db)
    return await asyncio.to_thread(
        build_error_ledger,
        since_seconds=since_seconds,
        include_warning_tier=include_warning_tier,
        acks=acks,
        limit=limit,
    )


def _parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


# ============================================================
# Routes
# ============================================================


@router.get("", response_model=ErrorLedgerResponse)
async def read_error_ledger(
    since_seconds: int | None = Query(default=None, ge=0, description="Only rows newer than this many seconds"),
    include_warning_tier: bool = Query(default=True, description="Include the WARNING tier"),
    limit: int = Query(default=DEFAULT_GROUP_LIMIT, ge=1, le=200, description="Max groups returned"),
    detail: str = Query(default="compact", pattern="^(compact|full)$"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
) -> ErrorLedgerResponse:
    """The grouped ledger, already ordered recurrence-first then by severity."""

    _ = current_user
    result = await _build_ledger(
        db,
        since_seconds=since_seconds,
        include_warning_tier=include_warning_tier,
        limit=limit,
    )
    return _serialize_result(result, detail=detail == "full")


@router.get("/groups/{fingerprint}", response_model=ErrorLedgerGroupModel)
async def read_error_ledger_group(
    fingerprint: str,
    since_seconds: int | None = Query(default=None, ge=0),
    include_warning_tier: bool = Query(default=True),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
) -> ErrorLedgerGroupModel:
    """One group with its verbatim evidence, for an expanded panel row."""

    _ = current_user
    result = await _build_ledger(
        db,
        since_seconds=since_seconds,
        include_warning_tier=include_warning_tier,
        limit=ACK_LOOKUP_LIMIT,
    )
    group = next((item for item in result.groups if item.fingerprint == fingerprint), None)
    if group is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"지문 {fingerprint}에 해당하는 오류 그룹이 없습니다.",
        )
    return _serialize_group(group, detail=True)


@router.post("/acks", response_model=ErrorLedgerAckResponse, status_code=status.HTTP_201_CREATED)
async def acknowledge_error_group(
    payload: ErrorLedgerAckRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
) -> ErrorLedgerAckResponse:
    """Append an acknowledgement. This is not a fix claim.

    The group is looked up server-side first: its `last_seen` and
    `occurrence_count` become the recurrence watermark, so "what the owner had
    actually seen" is what the server measured, not what the client sent.
    """

    fingerprint = payload.fingerprint.strip()
    note = payload.ack_note.strip()
    if not note:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="확인 메모는 필수입니다. 무엇을 시도했는지 적어 주세요.",
        )

    result = await _build_ledger(
        db,
        since_seconds=None,
        include_warning_tier=True,
        limit=ACK_LOOKUP_LIMIT,
    )
    group = next((item for item in result.groups if item.fingerprint == fingerprint), None)
    if group is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"지문 {fingerprint}에 해당하는 오류 그룹이 없습니다.",
        )

    await record_ack(
        db,
        fingerprint=fingerprint,
        acknowledged_by=str(current_user.user_id),
        ack_note=note,
        seen_through_last_seen_at=_parse_iso(group.last_seen),
        seen_through_occurrence_count=group.occurrence_count,
        ack_action_taken=payload.ack_action_taken,
    )
    await db.commit()

    logger.info(
        "Error ledger ack recorded fingerprint=%s by=%s seen_through=%s",
        fingerprint,
        current_user.user_id,
        group.last_seen,
    )

    # Re-read so the response carries the status the panel will see next poll,
    # including the case where the ack lands on an already-recurred group.
    refreshed = await _build_ledger(
        db,
        since_seconds=None,
        include_warning_tier=True,
        limit=ACK_LOOKUP_LIMIT,
    )
    acked = next((item for item in refreshed.groups if item.fingerprint == fingerprint), None)
    ack_model = _ack_model(acked.ack) if acked is not None else None
    if acked is None or ack_model is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="확인 기록은 저장했지만 원장에서 다시 읽지 못했습니다.",
        )

    return ErrorLedgerAckResponse(
        fingerprint=fingerprint,
        status=acked.status,
        ack=ack_model,
        recurrence=_recurrence_model(acked.recurrence),
    )
