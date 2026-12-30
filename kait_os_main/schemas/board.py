from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from kait_os_main.core.board.contracts import (
    BOARD_ACTOR_TYPES,
    BOARD_ATTACHMENT_KINDS,
    BOARD_ATTACHMENT_ROLES,
    BOARD_FRAME_TYPES,
    BOARD_PATCH_ENTITIES,
    BOARD_PATCH_OPS,
    BOARD_RELATION_TYPES,
    BOARD_SCOPES,
    BOARD_STATUSES,
    BOARD_VIEWS,
    MAX_BOARD_PATCH_OPERATIONS,
    json_size,
)


class BoardFrameInput(BaseModel):
    frame_id: UUID | None = None
    parent_frame_id: UUID | None = None
    frame_type: str = "note"
    custom_type: str | None = Field(default=None, max_length=80)
    title: str = Field(min_length=1, max_length=255)
    summary: str | None = None
    content: dict[str, Any] = Field(default_factory=dict)
    layout: dict[str, Any] = Field(default_factory=dict)
    order_key: str | None = Field(default=None, max_length=80)
    status: str = Field(default="active", max_length=30)

    @field_validator("frame_type")
    @classmethod
    def _frame_type(cls, value: str) -> str:
        normalized = str(value or "").strip().lower()
        if normalized not in BOARD_FRAME_TYPES:
            raise ValueError(f"unsupported frame_type: {normalized}")
        return normalized

    @model_validator(mode="after")
    def _custom_type_required(self) -> "BoardFrameInput":
        if self.frame_type == "custom" and not str(self.custom_type or "").strip():
            raise ValueError("custom_type is required for custom frames")
        return self


class BoardCreateRequest(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=255)
    title: str = Field(min_length=1, max_length=255)
    description: str | None = None
    profile: str = Field(default="general", max_length=40)
    scope: Literal["session", "ai", "user", "project"] = "session"
    session_id: UUID | None = None
    ai_instance_id: UUID | None = None
    project_id: str | None = Field(default=None, max_length=255)
    initial_frames: list[BoardFrameInput] = Field(default_factory=list, max_length=200)
    settings: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _scope_bindings(self) -> "BoardCreateRequest":
        if self.scope == "project":
            raise ValueError("project-scoped Boards are disabled until project ACL authority is available")
        if self.scope == "session" and self.session_id is None:
            raise ValueError("session scope requires session_id")
        if self.scope == "ai" and self.ai_instance_id is None:
            raise ValueError("ai scope requires ai_instance_id")
        return self


class BoardPatchOperation(BaseModel):
    op: str
    entity: str
    id: UUID | None = None
    value: dict[str, Any] = Field(default_factory=dict)
    patch: dict[str, Any] = Field(default_factory=dict)
    if_entity_revision: int | None = Field(default=None, ge=1)

    @field_validator("op")
    @classmethod
    def _op(cls, value: str) -> str:
        normalized = str(value or "").strip().lower()
        if normalized not in BOARD_PATCH_OPS:
            raise ValueError(f"unsupported patch op: {normalized}")
        return normalized

    @field_validator("entity")
    @classmethod
    def _entity(cls, value: str) -> str:
        normalized = str(value or "").strip().lower()
        if normalized not in BOARD_PATCH_ENTITIES:
            raise ValueError(f"unsupported patch entity: {normalized}")
        return normalized


class BoardPatchRequest(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=255)
    base_revision: int = Field(ge=1)
    operations: list[BoardPatchOperation] = Field(min_length=1, max_length=MAX_BOARD_PATCH_OPERATIONS)
    message: str | None = Field(default=None, max_length=2000)


class BoardComparePinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: str = Field(min_length=1, max_length=255, pattern=r"\S")
    base_revision: int = Field(ge=1, strict=True)
    session_id: UUID
    message_id: UUID
    block_index: int = Field(ge=0, strict=True)
    source_refs: tuple[str, str]

    @field_validator("source_refs")
    @classmethod
    def _distinct_bounded_refs(cls, refs: tuple[str, str]) -> tuple[str, str]:
        if refs[0] == refs[1] or any(not 1 <= len(ref) <= 2048 for ref in refs):
            raise ValueError("Expected two distinct source refs, in displayed order")
        return refs


class BoardCheckpointRequest(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=255)
    base_revision: int = Field(ge=1)
    message: str | None = Field(default=None, max_length=2000)
    session_compaction_snapshot_id: str | None = Field(default=None, max_length=255)
    selection_digest: str | None = Field(default=None, max_length=255)


class BoardRestoreRequest(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=255)
    base_revision: int = Field(ge=1)
    checkpoint_revision: int = Field(ge=1)
    message: str | None = Field(default=None, max_length=2000)


class BoardSnapshotLinkRequest(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=255)
    base_revision: int = Field(ge=1)
    asset_ref: str = Field(min_length=1, max_length=512)
    captured_revision: int = Field(ge=1)
    media_type: str | None = Field(default=None, max_length=120)
    metadata: dict[str, Any] = Field(default_factory=dict)


class BoardDerivePlanRequest(BaseModel):
    mode: Literal["draft", "apply"] = "draft"
    frame_ids: list[UUID] = Field(default_factory=list, max_length=200)
    plan_key: str | None = Field(default=None, max_length=255)
    title: str | None = Field(default=None, max_length=255)


class BoardArchiveRequest(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=255)


class BoardFrameResponse(BaseModel):
    frame_id: UUID
    board_id: UUID
    parent_frame_id: UUID | None = None
    frame_type: str
    custom_type: str | None = None
    title: str
    summary: str | None = None
    content: dict[str, Any]
    layout: dict[str, Any]
    order_key: str | None = None
    status: str
    entity_revision: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class BoardRelationResponse(BaseModel):
    relation_id: UUID
    board_id: UUID
    source_frame_id: UUID
    target_frame_id: UUID
    relation_type: str
    custom_type: str | None = None
    label: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict, validation_alias="relation_metadata")
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class BoardAttachmentResponse(BaseModel):
    attachment_id: UUID
    board_id: UUID
    frame_id: UUID | None = None
    attachment_kind: str
    role: str
    ref_id: str
    ref_version: str | None = None
    media_type: str | None = None
    label: str | None = None
    caption: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict, validation_alias="attachment_metadata")
    created_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class BoardSummaryResponse(BaseModel):
    board_id: UUID
    user_id: UUID
    ai_instance_id: UUID | None = None
    session_id: UUID | None = None
    project_id: str | None = None
    scope: str
    scope_key: str
    title: str
    description: str | None = None
    profile: str
    status: str
    active_view: str
    active_frame_id: UUID | None = None
    brief: str | None = None
    settings: dict[str, Any]
    current_revision: int
    frame_count: int = 0
    relation_count: int = 0
    attachment_count: int = 0
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class BoardDetailResponse(BoardSummaryResponse):
    projection: Literal["summary", "active", "full"] = "full"
    frames: list[BoardFrameResponse] = Field(default_factory=list)
    relations: list[BoardRelationResponse] = Field(default_factory=list)
    attachments: list[BoardAttachmentResponse] = Field(default_factory=list)
    truncated: bool = False


class BoardListResponse(BaseModel):
    boards: list[BoardSummaryResponse]
    count: int
    next_cursor: str | None = None


class BoardMutationReceipt(BaseModel):
    idempotency_replayed: bool = False
    ok: bool = True
    action: str
    board_id: UUID
    previous_revision: int | None = None
    revision: int
    changed: dict[str, Any] = Field(default_factory=dict)
    event: str | None = None
    revision_id: UUID | None = None
    snapshot_asset_ref: str | None = None


class BoardProjectionDescriptor(BaseModel):
    descriptor_version: Literal["board_projection_descriptor.v1"] = "board_projection_descriptor.v1"
    board_id: UUID
    basis_revision: int = Field(ge=1)
    detail: Literal["brief", "active", "selected"]
    selected_frame_ids: list[UUID] = Field(default_factory=list)
    selection_digest: str = Field(min_length=64, max_length=64)
    projection_digest: str = Field(min_length=64, max_length=64)
    descriptor_digest: str = Field(min_length=64, max_length=64)


class BoardContextResponse(BaseModel):
    board_id: UUID
    revision: int
    detail: Literal["brief", "active", "selected"]
    brief: str
    frames: list[dict[str, Any]] = Field(default_factory=list)
    relations: list[dict[str, Any]] = Field(default_factory=list)
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    selected_frame_ids: list[UUID] = Field(default_factory=list)
    truncated: bool = False
    omitted: dict[str, int] = Field(default_factory=dict)
    budget: dict[str, Any] = Field(default_factory=dict)
    trust: Literal["untrusted_user_selected_data"] = "untrusted_user_selected_data"
    projection_descriptor: BoardProjectionDescriptor


class BoardCompactionHandoffResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    handoff_id: UUID
    board_id: UUID
    user_id: UUID
    session_id: UUID
    snapshot_id: str
    basis_revision: int
    detail: Literal["brief", "active", "selected"]
    selected_frame_ids: list[UUID] = Field(default_factory=list)
    selection_digest: str
    projection_digest: str
    descriptor_digest: str
    created_at: datetime


class BoardRevisionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    revision_id: UUID
    board_id: UUID
    revision_number: int
    parent_revision: int | None = None
    revision_kind: str
    actor_type: str
    actor_id: str | None = None
    action: str
    change_summary: dict[str, Any]
    snapshot_asset_ref: str | None = None
    message: str | None = None
    created_at: datetime


class _BoardToolNestedModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BoardToolCreatePayload(_BoardToolNestedModel):
    idempotency_key: str = Field(min_length=1, max_length=255)
    title: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=20_000)
    profile: str = Field(default="general", max_length=40)
    scope: Literal["session", "ai", "user", "project"] = "session"
    session_id: UUID | None = None
    ai_instance_id: UUID | None = None
    project_id: str | None = Field(default=None, max_length=255)
    initial_frames: list[BoardFrameInput] = Field(default_factory=list, max_length=200)
    settings: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _bounded_payload(self) -> "BoardToolCreatePayload":
        if self.scope == "project":
            raise ValueError("project-scoped Boards are disabled until project ACL authority is available")
        if json_size(self.settings) > 256 * 1024:
            raise ValueError("settings exceeds 262144 serialized bytes")
        if json_size([item.model_dump(mode="json") for item in self.initial_frames]) > 2 * 1024 * 1024:
            raise ValueError("initial_frames exceeds 2097152 serialized bytes")
        return self


class BoardToolListQuery(_BoardToolNestedModel):
    scope: Literal["session", "ai", "user", "project"] | None = None
    session_id: UUID | None = None
    ai_instance_id: UUID | None = None
    status: Literal["active", "archived"] | None = "active"
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = Field(default=None, max_length=512)


class BoardToolGetQuery(_BoardToolNestedModel):
    projection: Literal["summary", "active", "full"] = "full"
    frame_ids: list[UUID] = Field(default_factory=list, max_length=200)
    since_revision: int | None = Field(default=None, ge=1)
    max_output_chars: int = Field(default=50_000, ge=1_024, le=200_000)


class BoardToolPatchPayload(_BoardToolNestedModel):
    idempotency_key: str = Field(min_length=1, max_length=255)
    operations: list[BoardPatchOperation] = Field(min_length=1, max_length=MAX_BOARD_PATCH_OPERATIONS)
    message: str | None = Field(default=None, max_length=2_000)

    @model_validator(mode="after")
    def _bounded_payload(self) -> "BoardToolPatchPayload":
        if json_size(self.model_dump(mode="json")) > 2 * 1024 * 1024:
            raise ValueError("patch request exceeds 2097152 serialized bytes")
        return self


class BoardToolCheckpointPayload(_BoardToolNestedModel):
    idempotency_key: str = Field(min_length=1, max_length=255)
    message: str | None = Field(default=None, max_length=2_000)
    session_compaction_snapshot_id: str | None = Field(default=None, max_length=255)
    selection_digest: str | None = Field(default=None, max_length=255)


class BoardToolRestorePayload(_BoardToolNestedModel):
    idempotency_key: str = Field(min_length=1, max_length=255)
    checkpoint_revision: int = Field(ge=1)
    message: str | None = Field(default=None, max_length=2_000)


class BoardToolSnapshotLinkPayload(_BoardToolNestedModel):
    idempotency_key: str = Field(min_length=1, max_length=255)
    asset_ref: str = Field(min_length=1, max_length=512)
    captured_revision: int = Field(ge=1)
    media_type: str | None = Field(default=None, max_length=120)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _bounded_metadata(self) -> "BoardToolSnapshotLinkPayload":
        if json_size(self.metadata) > 64 * 1024:
            raise ValueError("metadata exceeds 65536 serialized bytes")
        return self


class BoardToolDerivePlanPayload(_BoardToolNestedModel):
    mode: Literal["draft", "apply"] = "draft"
    frame_ids: list[UUID] = Field(default_factory=list, max_length=200)
    plan_key: str | None = Field(default=None, max_length=255)
    title: str | None = Field(default=None, max_length=255)


class BoardToolContextQuery(_BoardToolNestedModel):
    detail: Literal["brief", "active", "selected"] = "brief"
    frame_ids: list[UUID] = Field(default_factory=list, max_length=200)
    max_chars: int = Field(default=50_000, ge=1_024, le=50_000)


class BoardToolArchivePayload(_BoardToolNestedModel):
    idempotency_key: str = Field(min_length=1, max_length=255)


_BOARD_TOOL_REQUEST_MODELS: dict[str, type[BaseModel]] = {
    "create": BoardToolCreatePayload,
    "patch": BoardToolPatchPayload,
    "checkpoint": BoardToolCheckpointPayload,
    "restore": BoardToolRestorePayload,
    "link_snapshot": BoardToolSnapshotLinkPayload,
    "derive_plan": BoardToolDerivePlanPayload,
    "archive": BoardToolArchivePayload,
}
_BOARD_TOOL_QUERY_MODELS: dict[str, type[BaseModel]] = {
    "list": BoardToolListQuery,
    "get": BoardToolGetQuery,
    "context": BoardToolContextQuery,
}


class BoardToolRequest(BaseModel):
    action: Literal[
        "create",
        "list",
        "get",
        "patch",
        "checkpoint",
        "restore",
        "link_snapshot",
        "derive_plan",
        "context",
        "archive",
    ]
    board_id: UUID | None = None
    if_revision: int | None = Field(default=None, ge=1)
    request: dict[str, Any] = Field(default_factory=dict)
    query: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _action_envelope(self) -> "BoardToolRequest":
        mutation_actions = {"patch", "checkpoint", "restore", "link_snapshot", "archive"}
        request_actions = set(_BOARD_TOOL_REQUEST_MODELS)
        query_actions = set(_BOARD_TOOL_QUERY_MODELS)
        board_actions = mutation_actions | {"get", "derive_plan", "context"}
        supplied = self.model_fields_set

        if self.action in board_actions and self.board_id is None:
            raise ValueError(f"board_id is required for {self.action}")
        if self.action in mutation_actions and self.if_revision is None:
            raise ValueError(f"if_revision is required for {self.action}")
        if self.action in {"create", "list", "get", "context"} and self.if_revision is not None:
            raise ValueError(f"if_revision is not accepted for {self.action}")
        if self.action in {"create", "list"} and self.board_id is not None:
            raise ValueError(f"board_id is not accepted for {self.action}")

        if self.action in request_actions:
            if "request" not in supplied:
                raise ValueError(f"request is required for {self.action}")
            if self.query or "query" in supplied:
                raise ValueError(f"query is not accepted for {self.action}")
            payload = _BOARD_TOOL_REQUEST_MODELS[self.action].model_validate(self.request)
            self.request = payload.model_dump(mode="python", exclude_none=True)
        else:
            if self.request or "request" in supplied:
                raise ValueError(f"request is not accepted for {self.action}")

        if self.action in query_actions:
            payload = _BOARD_TOOL_QUERY_MODELS[self.action].model_validate(self.query)
            self.query = payload.model_dump(mode="python", exclude_none=True)
        elif self.query or "query" in supplied:
            raise ValueError(f"query is not accepted for {self.action}")
        return self
