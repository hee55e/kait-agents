"""
Execution State Model - 비동기 그래프 실행 상태 추적

이 모델은 arq 작업 큐를 통해 실행되는 그래프 실행의 상태를 추적합니다.
클라이언트가 연결을 끊어도 실행이 계속되며, 나중에 결과를 조회할 수 있습니다.
"""

from uuid import uuid4

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    event,
    func,
    inspect,
)

from kait_os_main.contracts.execution_status import ExecutionStatusValues

from .database import Base
from .types import JSONType, UUIDType


class ExecutionState(Base):
    """
    그래프 실행 상태 테이블

    실행 흐름:
    1. POST /conversation/execute → pending 상태로 생성
    2. arq 워커가 픽업 → running 상태로 변경
    3. 노드 실행 중 → current_node_id, current_step 업데이트
    4. 완료/실패 → completed/failed 상태로 변경

    상태 전이:
    pending → running → completed
                     → failed
                     → interrupted (HITL 등)
    """

    __tablename__ = "execution_states"

    # === Primary Key ===
    execution_id = Column(
        UUIDType(), primary_key=True, default=uuid4, comment="고유 실행 ID (클라이언트에게 즉시 반환)"
    )

    # === Foreign Keys ===
    session_id = Column(
        UUIDType(),
        ForeignKey("chat_sessions.session_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="연관된 채팅 세션 ID",
    )
    ai_instance_id = Column(
        UUIDType(),
        ForeignKey("ai_instances.ai_instance_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="실행 대상 AI 인스턴스 ID",
    )
    user_id = Column(
        UUIDType(),
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="실행 요청 사용자 ID",
    )

    parent_snapshot_session_id = Column(
        UUIDType(),
        nullable=True,
        comment="Parent-session history snapshot의 authoritative source session ID",
    )

    # === Execution Status ===
    status = Column(
        String(50),
        nullable=False,
        default=ExecutionStatusValues.PENDING,
        index=True,
        comment="실행 상태: pending, running, completed, failed, interrupted",
    )
    current_node_id = Column(String(255), nullable=True, comment="현재 실행 중인 노드 ID")
    current_step = Column(Integer, default=0, comment="현재 실행 단계 번호")
    total_steps = Column(Integer, default=0, comment="예상 총 단계 수")

    # === Data Storage (JSONB) ===
    input_data = Column(JSONType(), nullable=False, comment="원본 요청 데이터 (ConversationTurnRequest)")
    run_cache = Column(JSONType(), nullable=True, default=dict, comment="실행 중 캐시 데이터 (노드 출력 등)")
    final_output = Column(JSONType(), nullable=True, comment="최종 실행 결과")
    error_info = Column(JSONType(), nullable=True, comment="에러 발생 시 상세 정보")
    error_traceback = Column(String, nullable=True, comment="에러 발생 시 전체 스택트레이스")

    # === Retry Tracking (Memory System) ===
    retry_count = Column(Integer, default=0, comment="재시도 횟수")
    retry_of = Column(
        UUIDType(),
        ForeignKey("execution_states.execution_id", ondelete="SET NULL"),
        nullable=True,
        comment="재시도 원본 실행 ID (이 실행이 재시도인 경우)",
    )

    # === Process Lease / Restart Continuity ===
    lease_owner = Column(String(255), nullable=True, comment="현재 실행 lease owner")
    process_generation = Column(String(36), nullable=True, comment="lease를 소유한 process-scoped generation UUID")
    lease_expires_at = Column(DateTime(timezone=True), nullable=True, comment="현재 실행 lease 만료 시각")
    recovery_source_execution_id = Column(
        UUIDType(),
        ForeignKey("execution_states.execution_id", ondelete="SET NULL"),
        nullable=True,
        comment="restart recovery continuation의 원본 execution ID",
    )
    recovery_disposition = Column(
        String(50),
        nullable=True,
        comment="restart recovery 판정: claimed, verification_required 등",
    )

    # === Timestamps ===
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), comment="실행 요청 시간")
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
        comment="마지막 상태 업데이트 시간",
    )
    started_at = Column(DateTime(timezone=True), nullable=True, comment="실제 실행 시작 시간 (워커 픽업 시)")
    completed_at = Column(DateTime(timezone=True), nullable=True, comment="실행 완료 시간")

    # === Indexes ===
    __table_args__ = (
        # 사용자별 최근 실행 조회용 복합 인덱스
        Index("ix_execution_states_user_created", "user_id", "created_at"),
        # 상태별 조회용 (모니터링)
        Index("ix_execution_states_status_created", "status", "created_at"),
        # AI 인스턴스별 실행 조회
        Index("ix_execution_states_ai_instance_created", "ai_instance_id", "created_at"),

        # Parent-session history deletion에서 snapshot-bearing worker root를
        # deterministic order로 찾고 잠그는 privacy lifecycle locator.
        Index(
            "ix_execution_states_parent_snapshot_lifecycle",
            "user_id",
            "parent_snapshot_session_id",
            "execution_id",
        ),
        # startup successor recovery 후보 조회
        Index(
            "ix_execution_states_restart_recovery_scan",
            "status",
            "lease_expires_at",
            "process_generation",
        ),
        Index(
            "ix_execution_states_worker_fact_continuation_retry",
            "updated_at",
            "created_at",
            "execution_id",
            postgresql_where=(
                "(input_data ->> 'source') = 'worker_fact_terminal_parent_continuation' "
                "AND (((status = 'failed') AND ((error_info ->> 'code') = "
                "'WORKER_FACT_CONTINUATION_ENQUEUE_FAILED')) OR ((status = 'pending') "
                "AND ((error_info ->> 'code') = "
                "'WORKER_FACT_CONTINUATION_ENQUEUE_RETRYING')))"
            ),
        ),
        Index(
            "ix_execution_states_restart_worker_fact_reconciliation",
            "completed_at",
            "updated_at",
            "created_at",
            "execution_id",
            postgresql_where=(
                "status = 'interrupted' AND (input_data ->> 'source') = "
                "'agent_delegate_tool' AND (error_info ->> 'code') = "
                "'EXECUTION_INTERRUPTED_BY_BACKEND_RESTART' AND "
                "(input_data -> 'metadata' -> 'result_delivery' ->> "
                "'expected_primary_surface') = 'parent_worker_fact' AND "
                "((input_data -> 'metadata' -> "
                "'restart_interrupted_worker_fact_reconciliation' ->> 'state') IS NULL "
                "OR (input_data -> 'metadata' -> "
                "'restart_interrupted_worker_fact_reconciliation' ->> 'state') "
                "NOT IN ('reconciled', 'rejected'))"
            ),
        ),
        UniqueConstraint(
            "recovery_source_execution_id",
            name="uq_execution_states_recovery_source_execution_id",
        ),
        CheckConstraint(
            "(lease_owner IS NULL AND process_generation IS NULL AND lease_expires_at IS NULL) "
            "OR (lease_owner IS NOT NULL AND process_generation IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_execution_states_lease_triplet_complete",
        ),
        CheckConstraint(
            "recovery_source_execution_id IS NULL OR recovery_source_execution_id <> execution_id",
            name="ck_execution_states_recovery_source_not_self",
        ),
        CheckConstraint(
            "recovery_disposition IS NULL OR recovery_disposition IN "
            "('claimed', 'verification_required', 'hold_unresolved_tool', "
            "'recursion_hitl_parked', 'continuation_created')",
            name="ck_execution_states_recovery_disposition",
        ),
    )


@event.listens_for(ExecutionState, "before_update")
def _prevent_parent_snapshot_locator_reassignment(_mapper, _connection, target: ExecutionState) -> None:
    """The Parent snapshot locator is write-once at root execution creation."""

    history = inspect(target).attrs.parent_snapshot_session_id.history
    if history.has_changes():
        raise ValueError("ExecutionState.parent_snapshot_session_id is immutable after creation")


class ExecutionStatus:
    """실행 상태 상수 (contracts.execution_status SSOT 재사용)."""

    PENDING = ExecutionStatusValues.PENDING  # 대기 중 (큐에 등록됨)
    RUNNING = ExecutionStatusValues.RUNNING  # 실행 중 (워커가 처리 중)
    COMPLETED = ExecutionStatusValues.COMPLETED  # 정상 완료
    FAILED = ExecutionStatusValues.FAILED  # 실패 (에러 발생)
    INTERRUPTED = ExecutionStatusValues.INTERRUPTED  # 중단됨 (HITL, 사용자 취소 등)
    TIMEOUT = ExecutionStatusValues.TIMEOUT  # 타임아웃


class ExecutionRecoveryDisposition:
    """Restart continuity recovery 판정 상수."""

    CLAIMED = "claimed"
    VERIFICATION_REQUIRED = "verification_required"
    HOLD_UNRESOLVED_TOOL = "hold_unresolved_tool"
    RECURSION_HITL_PARKED = "recursion_hitl_parked"
    CONTINUATION_CREATED = "continuation_created"
