# 파일명: schemas/conversation.py

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kait_os_main.core.common.content import UniversalContent
from kait_os_main.schemas.user_executor_config import (
    ToolAuthorizationEffect,
    ToolAuthorizationEquivalentRestriction,
    ToolAuthorizationEquivalentTarget,
    ToolAuthorizationRule,
)


class ConversationTokenPreviewRequest(BaseModel):
    ai_instance_id: UUID = Field(..., description="AI instance whose runtime model should count the composer draft")
    user_message: UniversalContent = Field("", description="Current unsent composer text or structured content")
    attachments: list[dict[str, Any]] = Field(default_factory=list, description="Enabled composer attachment metadata")
    viewport_summary: str | None = Field(None, description="Current enabled viewport context summary")


class ConversationTokenPreviewResponse(BaseModel):
    draft_tokens: int = Field(..., ge=0, description="Provider-family tokenizer count for the current unsent payload")
    model: str | None = Field(None, description="Resolved runtime model used for counting")
    tokenizer: str = Field(..., description="Tokenizer/heuristic method used")
    exactness: Literal["tokenizer", "heuristic"] = Field(..., description="Whether a local tokenizer or fallback heuristic produced the count")


class ConversationTurnRequest(BaseModel):
    ai_instance_id: UUID = Field(..., description="대화할 AI의 고유 ID")
    session_id: UUID | None = Field(None, description="기존 대화를 이어갈 세션 ID. 없을 경우 새로운 세션이 시작됩니다.")
    session_seed: UUID | None = Field(
        None,
        description="새 대화 진입 시 백엔드가 발급한 임시 세션 시드. 첫 유효 턴에서 session_id로 materialize됩니다.",
    )
    user_message: UniversalContent = Field(..., description="사용자가 전달하는 메시지 (텍스트 또는 멀티모달)")
    # File inputs support both inline bytes and pre-uploaded URL references.
    attachments: list["Attachment"] | None = None
    # Optional client-provided secrets (never persisted). Example: {"OPENAI_API_KEY": "sk-..."}
    client_secrets: dict | None = None
    # Optional custom tools (never persisted). Stateless - client provides with each request
    custom_tools: list[dict] | None = Field(None, description="Custom UTCP tools (provided per request)")
    input_type: str = Field("text", description="사용자 입력 유형 (e.g., 'text', 'voice', 'button_click')")
    # World Session support (optional, completely independent)
    world_session_id: UUID | None = Field(None, description="월드 세션 ID - 여러 AI가 협업하는 경우")
    # Metadata for AI-to-AI calls and other purposes
    metadata: dict[str, Any] | None = Field(None, description="추가 메타데이터 (AI-to-AI 호출 등)")
    # Optional start node for graph execution (overrides default entry point)
    start_node_id: str | None = Field(
        None, description="그래프 실행 시작 노드 ID (기본 entry 노드 대체, Tool-only graphs에 필수)"
    )
    # External filter parameters (Discord channel history, etc.)
    filter_params: dict[str, Any] | None = Field(None, description="외부 필터 파라미터 (Discord channel history 등)")


class Attachment(BaseModel):
    filename: str
    content_base64: str = ""
    mime: str | None = None
    url: str | None = None  # 저장된 파일 URL (AI 인용용)

    @model_validator(mode="after")
    def require_content_or_reference(self) -> "Attachment":
        # Uploads travel by reference; viewport/legacy inputs can still be inline.
        # Resolution and access checks remain with the attachment/asset owners.
        if not self.content_base64.strip() and not (self.url or "").strip():
            raise ValueError("Attachment requires content_base64 or url")
        return self


class ConversationAttachmentUploadResponse(BaseModel):
    filename: str = Field(..., description="저장된 첨부파일 파일명")
    mime: str | None = Field(None, description="저장된 첨부파일 MIME")
    url: str = Field(..., description="런타임에서 참조 가능한 저장 URL")
    size_bytes: int = Field(..., description="업로드된 원본 파일 바이트 수")
    temporary: bool = Field(False, description="임시 pre-upload 여부")
    expires_at: str | None = Field(None, description="임시 업로드 만료 시각 (ISO8601 UTC)")
    ttl_seconds: int | None = Field(None, description="임시 업로드 TTL(초)")


class SaveInterruptedMessageRequest(BaseModel):
    """중단된 대화 턴 저장 요청 스키마"""

    session_id: UUID = Field(..., description="세션 ID")
    user_message: UniversalContent | None = Field(None, description="사용자 메시지 (optional)")
    content: UniversalContent = Field(..., description="AI 응답 내용")
    ai_instance_id: UUID | None = Field(None, description="AI 인스턴스 ID")
    cognitive_segments: list[dict[str, Any]] | None = Field(default_factory=list, description="인지 세그먼트")
    user_metadata: dict[str, Any] | None = Field(None, description="사용자 메타데이터")
    reason: str | None = Field(None, description="중단 reason (optional, backend reconciliation)")
    processing_time_ms: int | None = Field(0, description="처리 시간 (밀리초)")


class SessionGoalLifecycleRequest(BaseModel):
    """Session-bound active-goal lifecycle control request.

    This is intentionally narrower than the generic plan tool surface: Studio
    controls can pause/resume/clear the current session goal without routing
    through the unscoped UTCP executor.
    """

    action: Literal["pause", "resume", "clear"] = Field(..., description="Lifecycle action for the active session goal")
    goal_id: str | None = Field(None, description="Optional active goal id guard")
    notes: str | None = Field(None, description="Optional note attached to the lifecycle mutation")


class SessionGoalLifecycleResponse(BaseModel):
    success: bool = Field(..., description="Whether the lifecycle mutation succeeded")
    session_id: UUID = Field(..., description="Conversation session whose planning scope was mutated")
    scope_key: str | None = Field(None, description="Canonical planning scope key, e.g. session:<session_id>")
    goal_action: str = Field(..., description="Applied goal lifecycle action")
    goal_status: str | None = Field(None, description="Resulting active goal status")
    goal_id: str | None = Field(None, description="Active goal id after mutation, if present")
    goal: dict[str, Any] | None = Field(None, description="Resulting active goal snapshot, when still present")
    removed: bool = Field(False, description="Whether the active goal was removed by this mutation")
    noop: bool = Field(False, description="Whether the requested state was already applied")
    changed: dict[str, Any] | None = Field(None, description="Compact changed fields from the planning owner")
    continuation_scheduled: bool = Field(False, description="Whether resume requested a goal-continuation wake")
    message: str | None = Field(None, description="Compact result message")
    result: dict[str, Any] = Field(default_factory=dict, description="Underlying session-scoped planning result")
    planning_projection: dict[str, Any] | None = Field(None, description="Session-scoped live planning read-model after the mutation")

class SessionPlanningProjectionResponse(BaseModel):
    session_id: UUID = Field(..., description="Conversation session for this planning read-model")
    planning_projection: dict[str, Any] = Field(default_factory=dict, description="Session-scoped live planning projection")


class SessionCollaborationParticipant(BaseModel):
    key: str
    kind: Literal["owner_user", "external_user"]
    id: str | None = None
    name: str | None = None


class SessionCollaborationActivityItem(BaseModel):
    key: str
    actor_kind: Literal["owner_user", "external_user", "resident_ai", "worker_fact", "tool_result"]
    actor_id: str | None = None
    actor_name: str | None = None
    content: str
    timestamp: str | None = None
    message_order: int | None = None


class SessionCollaborationWorkerItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    ticket_id: str
    worker_ai_id: str | None = None
    worker_name: str | None = None
    worker_session_id: str | None = None
    worker_session_name: str | None = None
    parent_session_id: str | None = None
    parent_execution_id: str | None = None
    status: Literal[
        "processing",
        "processing_stale",
        "completed_unread",
        "completed_delivered",
        "completed_seen",
        "failed_unread",
        "failed_delivered",
        "failed_seen",
        "cancelled_unread",
        "cancelled_delivered",
        "cancelled_seen",
        "terminal_unread",
        "terminal_delivered",
        "terminal_seen",
    ]
    execution_status: str | None = None
    unread: bool = False
    terminal: bool = False
    delivered_via_worker_fact: bool = False
    fetch_required: bool = False
    auto_wake_expected: bool = False
    wait_strategy: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    last_checked_at: str | None = None
    result_seen_at: str | None = None
    parent_completion_report_published_at: str | None = None

    parent_completion_report_applied_at: str | None = None

    parent_disposition: Literal["continue_independent", "yield_until_result"] | None = None
    evidence_cohort: dict[str, Any] | None = None
    coordination_kind: Literal["independent", "single_worker_yield", "evidence_cohort"] = "independent"
    coordination_status: Literal[
        "waiting_on_worker",
        "worker_result_available",
        "continuation_deferred",
        "continuation_queued",
        "continuation_running",
        "continuation_retrying",
        "result_applied",
        "closed",
    ] | None = None
    coordination_active: bool = False
    continuation_execution_id: str | None = None
    continuation_enqueued_at: str | None = None
    continuation_execution_status: str | None = None
    continuation_admission_state: str | None = None
    continuation_queue_state: str | None = None
    continuation_error_code: str | None = None
    continuation_recoverable: bool = False
    continuation_updated_at: str | None = None
    continuation_linkage: dict[str, Any] | None = None
    task_summary: str | None = None
    progress: dict[str, Any] | None = None
    result_notification: dict[str, Any] | None = None


class SessionWorkerActivityResponse(BaseModel):
    session_id: UUID
    workers: list[SessionCollaborationWorkerItem] = Field(default_factory=list)


class SessionCollaborationResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    projection_schema: Literal["kait.session_collaboration_projection.v1"] = Field(alias="schema")
    session_id: UUID
    lead_ai_instance_id: UUID | None = None
    participants: list[SessionCollaborationParticipant] = Field(default_factory=list)
    activity: list[SessionCollaborationActivityItem] = Field(default_factory=list)
    workers: list[SessionCollaborationWorkerItem] = Field(default_factory=list)
    history_limit: int = Field(..., ge=1)
    activity_limit: int = Field(..., ge=1)
    worker_limit: int = Field(..., ge=1)
    unavailable_sources: list[Literal["history", "workers"]] = Field(default_factory=list)


class SessionObservedExternalActor(BaseModel):
    id: str = Field(..., min_length=1, description="Stable external actor identifier from durable message actor metadata")
    name: str | None = Field(None, description="Most recently observed durable display name")
    last_seen_at: str | None = Field(None, description="Timestamp of the newest observed durable row")
    last_message_order: int = Field(..., ge=0, description="Durable message order of the newest observation")


class SessionObservedActorScope(BaseModel):
    kind: Literal["recent_durable_rows"] = "recent_durable_rows"
    scan_limit: int = Field(..., ge=1)
    scanned_rows: int = Field(..., ge=0)
    truncated: bool = False


class SessionObservedActorResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    projection_schema: Literal["kait.session_observed_actors.v1"] = Field(alias="schema")
    session_id: UUID
    observed_external_actors: list[SessionObservedExternalActor] = Field(default_factory=list)
    observation_scope: SessionObservedActorScope


class ManualSessionCompactionRequest(BaseModel):
    processor_id: UUID | None = Field(
        None,
        description="요약 LLM을 명시적으로 고를 processor_id. 없으면 AI 인스턴스에 runnable LLM processor가 정확히 하나일 때만 자동 선택합니다.",
    )
    custom_instructions: str | None = Field(
        None,
        description="수동 compact 요약에만 적용되는 추가 지시문",
    )


class SessionCompactionResponse(BaseModel):
    status: Literal["applied"] = Field("applied", description="수동 compact 적용 결과")
    snapshot_id: UUID = Field(..., description="생성된 compact snapshot 식별자")
    cutoff_message_order: int = Field(..., description="summary boundary가 대체한 마지막 message_order")
    compacted_prompt_messages: int = Field(..., description="prompt에서 summary로 치환된 메시지 수")
    mode: str = Field(..., description="compact mode")
    summary_text: str = Field(..., description="생성된 compact summary")
    preserved_state: dict[str, Any] | None = Field(None, description="요약 외에 명시적으로 보존한 파일/도구/계획 상태")
    created_at: datetime = Field(..., description="summary 생성 시각 (UTC)")
    target_prompt_budget: int | None = Field(None, description="compact 이후 목표 prompt budget")

    board_handoff_attempted: int = Field(0, ge=0, description="기록을 시도한 Board compaction handoff 수")
    board_handoff_recorded: int = Field(0, ge=0, description="성공적으로 기록한 Board compaction handoff 수")
    board_handoff_failed: int = Field(0, ge=0, description="summary 성공 이후 best-effort 기록에 실패한 Board handoff 수")


class VoiceObservationFields(BaseModel):
    """Content-free browser observation fields admitted by event type."""

    model_config = ConfigDict(extra="forbid")

    chunk_bytes: int | None = Field(None, ge=0, le=128 * 1024 * 1024)
    chunk_index: int | None = Field(None, ge=0)
    decode_seq: int | None = Field(None, ge=0)
    duration_ms: float | None = Field(None, ge=0, le=60 * 60 * 1000)
    sample_rate: float | None = Field(None, ge=1, le=768_000)
    channel_count: int | None = Field(None, ge=1, le=64)
    segment_is_last: bool | None = None
    schedule_seq: int | None = Field(None, ge=0)
    start_at_context_s: float | None = Field(None, ge=0)
    current_context_s: float | None = Field(None, ge=0)
    lead_ms: float | None = Field(None, ge=0, le=60 * 1000)
    observer_kind: Literal["analyser"] | None = None
    peak: float | None = Field(None, ge=0, le=16)
    elapsed_ms: float | None = Field(None, ge=0, le=60 * 60 * 1000)
    reason: Literal[
        "timeout",
        "interrupted",
        "context_closed",
        "context_replaced",
        "observer_unavailable",
        "no_source",
        "playback_ended",
        "unmounted",
    ] | None = None


class VoiceObservationRequest(BaseModel):
    """Browser-clock voice observation fact admitted by the conversation owner."""

    model_config = ConfigDict(extra="forbid")

    event: Literal[
        "client.audio_chunk.received",
        "client.audio_segment.decoded",
        "client.audio_segment.scheduled",
        "client.audio_render.observed",
        "client.audio_render.not_observed",
    ]
    capture_id: str | None = Field(None, max_length=128)
    turn_id: str = Field(..., min_length=1, max_length=128)
    playback_id: str = Field(..., min_length=1, max_length=128)
    transport: Literal["http", "websocket"]
    client_monotonic_ms: float = Field(..., ge=0)
    client_time_origin_ms: float = Field(..., ge=0)
    fields: VoiceObservationFields = Field(default_factory=VoiceObservationFields)

    @model_validator(mode="after")
    def _validate_event_fields(self) -> "VoiceObservationRequest":
        populated = set(self.fields.model_dump(exclude_none=True))
        required_by_event = {
            "client.audio_chunk.received": {"chunk_bytes", "chunk_index"},
            "client.audio_segment.decoded": {"decode_seq", "duration_ms", "sample_rate", "channel_count"},
            "client.audio_segment.scheduled": {
                "schedule_seq",
                "duration_ms",
                "start_at_context_s",
                "current_context_s",
                "lead_ms",
            },
            "client.audio_render.observed": {"observer_kind", "peak", "elapsed_ms"},
            "client.audio_render.not_observed": {"reason", "elapsed_ms"},
        }
        optional_by_event = {
            "client.audio_chunk.received": {"segment_is_last"},
            "client.audio_segment.decoded": {"segment_is_last"},
            "client.audio_segment.scheduled": {"segment_is_last"},
            "client.audio_render.observed": set(),
            "client.audio_render.not_observed": set(),
        }
        required = required_by_event[self.event]
        allowed = required | optional_by_event[self.event]
        missing = required - populated
        unexpected = populated - allowed
        if missing:
            raise ValueError(f"missing voice observation fields: {', '.join(sorted(missing))}")
        if unexpected:
            raise ValueError(f"unexpected voice observation fields: {', '.join(sorted(unexpected))}")
        return self


class VoiceObservationResponse(BaseModel):
    accepted: Literal[True] = True


class VoicePlaybackAckRequest(BaseModel):
    """음성 재생 ACK 요청 (세그먼트 단위 동기화)"""

    playback_id: str = Field(..., description="서버가 발급한 재생 추적 ID")
    played_segment_ids: list[str] = Field(default_factory=list, description="완료 재생된 세그먼트 ID 목록")
    active_segment_id: str | None = Field(None, description="현재 재생 중인 세그먼트 ID")
    active_elapsed_ms: float | None = Field(None, description="active_segment 재생 경과 시간(ms)")
    active_total_ms: float | None = Field(None, description="active_segment 전체 길이(ms)")


class VoicePlaybackAckResponse(BaseModel):
    """음성 재생 ACK 응답"""

    partial_text: str = Field("", description="재생 완료 + 현재 세그먼트 비율 반영 텍스트")
    total_text: str = Field("", description="전체 TTS 원문 텍스트")
    completion_ratio: float = Field(0.0, description="partial/total 진행률")
    session_id: UUID | None = Field(None, description="관련 세션 ID")
    ai_instance_id: UUID | None = Field(None, description="관련 AI 인스턴스 ID")


class ConversationTurnResponse(BaseModel):
    session_id: UUID = Field(..., description="현재 대화가 진행된 세션의 ID")
    ai_message: str = Field(..., description="AI가 생성한 최종 응답 메시지")


class SessionSeedResponse(BaseModel):
    session_seed: UUID = Field(..., description="백엔드 발급 세션 시드 UUID")
    expires_at: datetime = Field(..., description="시드 만료 시각 (UTC)")
    ttl_seconds: int = Field(..., description="시드 TTL(초)")


class ResumeFromCheckpointRequest(BaseModel):
    """
    체크포인트에서 실행 재개 요청 스키마
    Human-in-the-loop 인터럽트 이후 실행 재개에 사용
    """

    checkpoint_id: str = Field(..., description="재개할 체크포인트 ID")
    execution_id: UUID | None = Field(
        None, description="ExecutionState 기반 재개용 실행 ID (SSE interrupt 이벤트에서 전달)"
    )
    user_response: dict[str, Any] | None = Field(None, description="사용자 응답 (approval/input 타입의 경우)")
    approved: bool | None = Field(None, description="승인 여부 (approval 타입의 경우)")


class HITLResolveRequest(BaseModel):
    """
    인라인 HITL 결정 요청 스키마
    재귀 루프 내에서 대기 중인 도구 호출에 대한 승인/거절 결정 전달
    """

    resume_token: str = Field(..., description="HITL 레지스트리 토큰")
    approved: bool = Field(..., description="승인 여부. 질문(interrupt_type='question')에서는 답변 제출 여부를 뜻하며, false는 '오너가 질문을 닫음'이다")
    modified_args: dict[str, Any] | None = Field(
        None,
        description="수정된 도구 인자 (승인 경로 전용). 질문 답변을 여기에 넣지 말 것 — 도구 인자로 실행된다",
    )
    answer: dict[str, Any] | None = Field(
        None,
        description="질문 인터럽트 답변 페이로드. {'answers': [{'header','selected','other','notes'}]} 또는 {header: 선택지} 매핑",
    )
    session_id: UUID | None = Field(None, description="HITL 요청이 발생한 세션 ID (강한 격리 검증용)")
    execution_id: UUID | None = Field(None, description="HITL 요청이 발생한 실행 ID (강한 격리 검증용)")




# ============================================================================
# Per-session tool authorization
# ============================================================================


class SessionToolAuthorizationDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)

    schema_: Literal["kait.session-tool-authorization.v1"] = Field(alias="schema")
    schema_version: Literal[1]
    revision: int = Field(ge=0)
    rules: list[ToolAuthorizationRule] = Field(default_factory=list, max_length=1000)
    digest: str
    updated_at: str | None = None
    updated_by_user_id: UUID | None = None


class SessionToolAuthorizationDocumentResponse(BaseModel):
    document: SessionToolAuthorizationDocument


class SessionToolAuthorizationUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(ge=0)
    rules: list[ToolAuthorizationRule] = Field(default_factory=list, max_length=1000)


class SessionToolAuthorizationEffectiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connector_instance_id: UUID | None = None
    tool_name: str = Field(min_length=1, max_length=255)
    action: str | None = Field(default=None, min_length=1, max_length=255)


class SessionToolAuthorizationEffectiveResponse(BaseModel):
    effect: ToolAuthorizationEffect
    matched_scope: str
    rule: ToolAuthorizationRule | None = None
    policy_source: Literal["session_override", "user_policy"]
    user_policy_revision: int = Field(ge=0)
    user_policy_digest: str
    session_policy_revision: int = Field(ge=0)
    session_policy_digest: str
    session_matched_scope: str | None = None
    session_rule: ToolAuthorizationRule | None = None
    # Set when a rule on an equivalent name of the same capability tightened the
    # decision (matched_scope/rule then describe that rule).
    equivalent_target: ToolAuthorizationEquivalentTarget | None = None
    equivalent_restrictions: list[ToolAuthorizationEquivalentRestriction] = Field(default_factory=list)


# ============================================================================
# Per-session execution override (model, reasoning effort, approval mode)
# ============================================================================


class SessionExecutionOverrideDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)

    schema_: Literal["kait.session-execution-override.v1"] = Field(alias="schema")
    schema_version: Literal[1]
    revision: int = Field(ge=0)
    model_id: str | None = None
    effort: str | None = None
    approval_mode: str | None = None
    digest: str
    updated_at: str | None = None
    updated_by_user_id: UUID | None = None


class SessionExecutionOverrideDocumentResponse(BaseModel):
    document: SessionExecutionOverrideDocument


class SessionExecutionOverrideUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(ge=0)
    model_id: str | None = None
    effort: str | None = None
    approval_mode: str | None = None


class SessionExecutionModelOption(BaseModel):
    id: str
    provider: str
    model: str
    label: str


class SessionExecutionEffortOption(BaseModel):
    value: str
    label: str


class SessionExecutionDefaults(BaseModel):
    """Processor defaults shown when the session has no override."""

    processor_id: str | None = None
    model: str | None = None
    provider: str | None = None
    effort: str | None = None
    show_reasoning: bool | None = None


class SessionExecutionOptionsResponse(BaseModel):
    defaults: SessionExecutionDefaults
    models: list[SessionExecutionModelOption] = Field(default_factory=list)
    efforts: list[SessionExecutionEffortOption] = Field(default_factory=list)
    approval_modes: list[str] = Field(default_factory=list)
