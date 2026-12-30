# 파일명: schemas/ai_export.py
"""
AI Export/Import 스키마 정의

AI Instance와 관련된 모든 데이터를 JSON 형태로 내보내고 가져오기 위한 스키마.
Self-Modifying AI의 기반으로, AI가 자신의 "코드"(JSON)를 인식하고 개선할 수 있음.

Export JSON 구조:
{
    "export_version": "1.0",
    "exported_at": "2024-12-30T12:00:00Z",
    "ai_instance": {...},
    "processors": [...],
    "filters": [...],
    "tools": [...],
    "metadata": {...}
}
"""

import re
from datetime import datetime
from enum import Enum
from typing import Any, Literal
from urllib.parse import unquote_plus

from pydantic import BaseModel, ConfigDict, Field, field_validator

from kait_os_main.contracts.intelligence_taxonomy import (
    UNCATEGORIZED_CATEGORY,
    normalize_category_path,
)
from kait_os_main.core.corpus.context_projection import CONTEXT_PROJECTION_INDEX, ContextProjection

# =============================================================================
# Export Version
# =============================================================================

CURRENT_EXPORT_VERSION = "1.0"


class ExportVersion(str, Enum):
    """지원되는 Export 버전"""

    V1_0 = "1.0"


_NONPORTABLE_CONNECTOR_CONTAINER_KEYS = frozenset(
    {
        "connector_profile",
        "connector_profiles",
        "connector_profile_revision",
        "connector_profile_revisions",
        "connector_profile_entries",
        "connector_profile_assignment",
        "connector_profile_assignments",
        "profile_assignment",
        "profile_assignments",
        "ai_connector_profile_assignment",
        "ai_connector_profile_assignments",
        "connector_connection_binding",
        "connector_connection_bindings",
        "connector_binding",
        "connector_bindings",
        "connection_binding",
        "connection_bindings",
        "ai_connector_connection_binding",
        "ai_connector_connection_bindings",
        "connector_instance",
        "connector_instances",
        "connector_use_site_override",
        "connector_use_site_overrides",
        "use_site_override",
        "use_site_overrides",
    }
)
_NONPORTABLE_CONNECTOR_IDENTITY_KEYS = frozenset(
    {
        "connector_profile_id",
        "connector_profile_revision_id",
        "connector_profile_assignment_id",
        "connector_connection_binding_id",
        "connector_instance_id",
        "connector_instance_uuid",
        "connector_instance_ref",
        "connector_account_id",
        "connector_account_uuid",
        "connector_account_ref",
        "oauth_account_id",
        "oauth_account_uuid",
        "oauth_account_ref",
        "provider_account_id",
        "provider_account_uuid",
        "provider_account_ref",
        "github_account_id",
        "connected_account_id",
        "connector_use_site_override_id",
        "profile_revision_id",
        "pinned_revision_id",
        "user_id",
        "owner_user_id",
        "runtime_user_id",
        "account_id",
    }
)
_NONPORTABLE_CONNECTOR_CONTEXTUAL_ID_KEYS = frozenset(
    {"profile_id", "revision_id", "assignment_id", "binding_id", "override_id"}
)

_NONPORTABLE_CONNECTOR_CONTEXTUAL_LIVE_KEYS = frozenset(
    {
        "status",
        "status_message",
        "is_connected",
        "expires_at",
        "connected_at",
        "last_connected_at",
        "approval",
        "approved",
        "approval_required",
        "available",
        "ready",
        "connected",
        "disconnected",
        "live_state",
    }
)
_NONPORTABLE_SECRET_OR_LIVE_STATE_KEYS = frozenset(
    {
        "api_key",
        "access_token",
        "refresh_token",
        "id_token",
        "auth_token",
        "bearer_token",
        "token",
        "secret",
        "client_secret",
        "password",
        "passwd",
        "credential",
        "credentials",
        "encrypted_credentials",
        "authorization",
        "cookie",
        "private_key",
        "approval_state",
        "approval_status",
        "live_connection_state",
        "connection_state",
        "connection_status",
        "auth",
        "auth_data",
        "authentication",
        "authentication_data",
    }
)


def _normalize_portability_key(value: Any) -> str:
    raw = str(value or "").strip().replace("-", "_").replace(" ", "_")
    raw = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", raw)
    raw = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw)
    return raw.lower()


_CONNECTOR_CONTEXT_DISCRIMINATORS = frozenset(
    {
        "connector_id",
        "definition_id",
        "connector_type",
        "auth_type",
        "auth_mode",
        "selected_auth_mode",
        "connector_instance_id",
        "connector_instance_uuid",
    }
)
_CONTEXTUAL_ID_CONCEPTS = frozenset(
    {"profile", "revision", "assignment", "binding", "override", "instance", "connection", "account"}
)
_CONTEXTUAL_ID_SUFFIXES = frozenset({"id", "uuid", "ref"})


def _portability_key_parts(normalized_key: str) -> tuple[str, ...]:
    return tuple(part for part in normalized_key.split("_") if part)


def _is_connector_context_key(normalized_key: str) -> bool:
    if normalized_key == "connector_profile_portability":
        return False
    parts = _portability_key_parts(normalized_key)
    return "connector" in parts or "connection" in parts


def _is_nonportable_identity_key(normalized_key: str) -> bool:
    if normalized_key in _NONPORTABLE_CONNECTOR_IDENTITY_KEYS:
        return True
    parts = _portability_key_parts(normalized_key)
    if len(parts) >= 2 and parts[-1] in _CONTEXTUAL_ID_SUFFIXES:
        if parts[-2] == "account" or ("connector" in parts and "instance" in parts):
            return True
    return False


def _is_contextual_identity_key(normalized_key: str) -> bool:
    if normalized_key in _NONPORTABLE_CONNECTOR_CONTEXTUAL_ID_KEYS:
        return True
    if normalized_key in {"account", "connected_account", "provider_account", "oauth_account"}:
        return True
    parts = _portability_key_parts(normalized_key)
    return bool(
        len(parts) >= 2
        and parts[-1] in _CONTEXTUAL_ID_SUFFIXES
        and any(concept in parts[:-1] for concept in _CONTEXTUAL_ID_CONCEPTS)
    )


def _is_secret_or_live_state_key(normalized_key: str) -> bool:
    if normalized_key in _NONPORTABLE_SECRET_OR_LIVE_STATE_KEYS:
        return True
    if normalized_key.endswith(
        (
            "_access_token",
            "_refresh_token",
            "_auth_token",
            "_bearer_token",
            "_api_key",
            "_client_secret",
            "_password",
            "_passwd",
            "_credential",
            "_credentials",
            "_authorization",
            "_private_key",
        )
    ):
        return True
    parts = _portability_key_parts(normalized_key)
    if "token" not in parts:
        return False
    if any(part in {"access", "refresh", "id", "auth", "bearer", "session", "oauth", "api"} for part in parts):
        return True
    return normalized_key.startswith("token_") or normalized_key.endswith(
        ("_token", "_token_value", "_token_data", "_token_secret")
    )


def _strip_portability_url_credentials(value: str) -> str:
    """Omit URL credentials without rewriting reusable path/query templates.

    This is a whole-URL portability projection, not URL validation or a prose
    scanner. Decode parameter names only; retain safe values/order/encoding.
    """
    # Match the control normalization used by Python's URL consumers first.
    candidate = value.lstrip("".join(chr(code) for code in range(33)))
    candidate = candidate.replace("\t", "").replace("\r", "").replace("\n", "")
    match = re.match(r"^((?:[A-Za-z][A-Za-z0-9+.-]*:)?//)([^/?#]*)(.*)$", candidate, re.DOTALL)
    if not match:
        return value
    prefix, authority, tail = match.groups()
    clean_authority = authority.rsplit("@", 1)[-1]
    before_fragment, fragment_separator, fragment = tail.partition("#")
    path, query_separator, query = before_fragment.partition("?")

    def omit_secret_parameters(component: str) -> str:
        kept = []
        for field in component.split("&"):
            if "=" not in field:
                kept.append(field)
                continue
            name = _normalize_portability_key(unquote_plus(field.partition("=")[0]))
            if (_is_secret_or_live_state_key(name)
                    or name in {"key", "sig", "signature", "awsaccesskeyid"}
                    or name.endswith("_signature")):
                continue
            kept.append(field)
        return "&".join(kept)

    clean_query = omit_secret_parameters(query)
    clean_fragment = omit_secret_parameters(fragment)
    query_suffix = "?" + clean_query if query_separator and (clean_query or not query) else ""
    fragment_suffix = "#" + clean_fragment if fragment_separator and (clean_fragment or not fragment) else ""
    if clean_authority == authority and clean_query == query and clean_fragment == fragment:
        return value
    return prefix + clean_authority + path + query_suffix + fragment_suffix


def strip_nonportable_connector_state(value: Any, *, _connector_context: bool = False) -> Any:
    """Remove local Connector Profile/instance identity and secret/live state.

    Generic AI/template portability and caller cloning may carry reusable AI and
    Processor configuration, but Connector Profile ownership remains a separate
    asset flow. The function intentionally preserves the explicit
    ``connector_profile_portability`` omission receipt.
    """

    if isinstance(value, dict):
        normalized_keys = {_normalize_portability_key(key) for key in value}
        connector_context = _connector_context or bool(
            normalized_keys & _CONNECTOR_CONTEXT_DISCRIMINATORS
        )
        result: dict[Any, Any] = {}
        for key, child in value.items():
            normalized_key = _normalize_portability_key(key)
            if normalized_key in _NONPORTABLE_CONNECTOR_CONTAINER_KEYS:
                continue
            if _is_nonportable_identity_key(normalized_key):
                continue
            if _is_secret_or_live_state_key(normalized_key):
                continue
            if connector_context and _is_contextual_identity_key(normalized_key):
                continue
            if connector_context and normalized_key in _NONPORTABLE_CONNECTOR_CONTEXTUAL_LIVE_KEYS:
                continue
            child_connector_context = connector_context or _is_connector_context_key(normalized_key)
            result[key] = strip_nonportable_connector_state(
                child,
                _connector_context=child_connector_context,
            )
        return result
    if isinstance(value, list):
        return [
            strip_nonportable_connector_state(item, _connector_context=_connector_context)
            for item in value
        ]
    if isinstance(value, tuple):
        return tuple(
            strip_nonportable_connector_state(item, _connector_context=_connector_context)
            for item in value
        )
    if isinstance(value, str):
        return _strip_portability_url_credentials(value)
    return value


# =============================================================================
# Embedded Schemas (Export용 - UUID 없이)
# =============================================================================


class ExportedProcessorUnit(BaseModel):
    """Export용 ProcessorUnit (UUID 제외, 참조용 original_id만 유지)"""

    # 참조용 - import 시 매핑에 사용
    original_id: str | None = Field(None, description="원본 processor_id (문자열)")

    # 실제 데이터
    name: str = Field(..., min_length=1)
    description: str | None = None
    processor_type: str = Field(..., min_length=1)
    config: dict[str, Any] = Field(default_factory=dict)
    perception_config: dict[str, Any] | None = None
    perception_pipeline: list[str] = Field(default_factory=list, description="filter original_id 참조 배열")
    allowed_tools: list[str] = Field(default_factory=list)
    exclude_from_final_context: bool = False
    category: str = UNCATEGORIZED_CATEGORY

    model_config = ConfigDict(extra="ignore")

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> str:
        return normalize_category_path(value)

    @field_validator("config", "perception_config", mode="before")
    @classmethod
    def omit_nonportable_connector_state(cls, value: Any) -> Any:
        if value is None:
            return None
        return strip_nonportable_connector_state(value)


class ExportedContextFilter(BaseModel):
    """Export용 ContextFilter (UUID 제외)"""

    # 참조용
    original_id: str | None = Field(None, description="원본 filter_id (문자열)")

    # 실제 데이터
    name: str = Field(..., min_length=1)
    description: str | None = None
    filter_type: str = Field(..., min_length=1)
    config: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(extra="ignore")


    @field_validator("config", mode="before")
    @classmethod
    def omit_nonportable_connector_state(cls, value: Any) -> Any:
        return strip_nonportable_connector_state(value or {})


class ExportedTool(BaseModel):
    """Export용 Tool (UTCP 매뉴얼 정보)"""

    tool_name: str = Field(..., description="도구 이름 (category:name 형식)")
    is_user_tool: bool = Field(False, description="사용자 정의 도구 여부")

    # 사용자 도구인 경우 매뉴얼 포함
    manual: dict[str, Any] | None = Field(None, description="사용자 정의 도구의 UTCP 매뉴얼 (is_user_tool=True인 경우)")

    model_config = ConfigDict(extra="ignore")

    @field_validator("manual", mode="before")
    @classmethod
    def omit_nonportable_connector_state(cls, value: Any) -> Any:
        if value is None:
            return None
        return strip_nonportable_connector_state(value)


class ExportedCorpusImprint(BaseModel):
    """Export용 Corpus NeuralImprint.

    Corpus는 ProcessorUnit 소유 상태이므로 original_processor_id를 통해 import 시
    새 ProcessorUnit으로 재매핑한다. vector_id/embedded_at은 외부 인덱스 상태라
    export contract에 포함하지 않는다.
    """

    original_id: str | None = Field(None, description="원본 imprint_id")
    original_processor_id: str = Field(..., description="원본 processor_id")
    imprint_type: str
    name: str
    content: str | None = None
    imprint_metadata: dict[str, Any] = Field(default_factory=dict)
    context_projection: ContextProjection = CONTEXT_PROJECTION_INDEX
    node_type: str | None = "concept"
    visual_x: float | None = None
    visual_y: float | None = None
    embed_enabled: bool = True
    embed_inherited: bool = True

    model_config = ConfigDict(extra="ignore")

    @field_validator("imprint_metadata", mode="before")
    @classmethod
    def omit_nonportable_connector_state(cls, value: Any) -> Any:
        return strip_nonportable_connector_state(value or {})


class ExportedCorpusEdge(BaseModel):
    """Export용 CorpusEdge with imprint original-id references."""

    original_id: str | None = Field(None, description="원본 edge_id")
    original_processor_id: str = Field(..., description="원본 processor_id")
    source_original_id: str
    target_original_id: str
    relation_type: str
    provenance: Literal["manual", "wikilink", "hierarchy", "mined"] = "manual"
    weight: float = 1.0
    is_directed: bool = False

    model_config = ConfigDict(extra="ignore")


class ExportedAIInstance(BaseModel):
    """Export용 AIInstance (UUID 제외)"""

    # 참조용
    original_id: str | None = Field(None, description="원본 ai_instance_id (문자열)")

    # 실제 데이터
    name: str = Field(..., min_length=1)
    description: str | None = None
    purpose: str | None = None
    profile_image_url: str | None = None

    profile_image_urls: list[str] = Field(default_factory=list)
    motion_avatar: dict[str, Any] | None = None
    tags: list[str] = Field(default_factory=list)
    category: str = UNCATEGORIZED_CATEGORY

    # cognitive_pipeline은 노드/엣지 내 processor_id를 original_id 참조로 변환
    cognitive_pipeline: dict[str, Any] | None = None

    model_config = ConfigDict(extra="ignore")

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> str:
        return normalize_category_path(value)

    @field_validator("cognitive_pipeline", mode="before")
    @classmethod
    def omit_nonportable_connector_state(cls, value: Any) -> Any:
        if value is None:
            return None
        return strip_nonportable_connector_state(value)


class ConnectorProfilePortabilityMarker(BaseModel):
    """Bounded omission receipt for AI/template/clone portability.

    Connector Profile configuration is a separately owned asset. AI portability
    never carries local Profile/revision identity, assignment, Connection
    bindings, or Processor/node use-site overrides.
    """

    state: Literal["excluded_separate_asset"] = "excluded_separate_asset"
    portable_via: Literal["connector_profile_export_import"] = "connector_profile_export_import"
    includes_profile_entries: Literal[False] = False
    includes_local_profile_or_revision_identity: Literal[False] = False
    includes_ai_assignment: Literal[False] = False
    includes_connection_bindings: Literal[False] = False
    includes_use_site_overrides: Literal[False] = False

    model_config = ConfigDict(extra="forbid")


# =============================================================================
# Export Metadata
# =============================================================================


class ExportMetadata(BaseModel):
    """Export metadata without user or Connector Profile local identity."""

    source_system: str = Field("KAIT", description="원본 시스템")
    source_version: str | None = Field(None, description="원본 시스템 버전")
    checksum: str | None = Field(None, description="데이터 무결성 체크섬")

    # 의존성 정보
    required_processor_types: list[str] = Field(default_factory=list, description="필요한 processor_type 목록")
    required_filter_types: list[str] = Field(default_factory=list, description="필요한 filter_type 목록")
    required_tools: list[str] = Field(default_factory=list, description="필요한 시스템 도구 목록")
    corpus_imprint_count: int = Field(0, ge=0)
    corpus_edge_count: int = Field(0, ge=0)
    connector_profile_portability: ConnectorProfilePortabilityMarker = Field(
        default_factory=ConnectorProfilePortabilityMarker,
        description="Connector Profile state is excluded and portable only through its dedicated asset flow.",
    )

    # Ignore legacy/free-form metadata (including the removed exported_by field)
    # instead of transporting it into a new AI or full-state template.
    model_config = ConfigDict(extra="ignore")


# =============================================================================
# Main Export/Import Schemas
# =============================================================================


class AIExportData(BaseModel):
    """AI Export 전체 데이터 구조"""

    # 버전 정보
    export_version: str = Field(CURRENT_EXPORT_VERSION, description="Export 스키마 버전")
    exported_at: datetime = Field(default_factory=lambda: datetime.utcnow(), description="Export 시점")

    # 핵심 데이터
    ai_instance: ExportedAIInstance
    processors: list[ExportedProcessorUnit] = Field(default_factory=list)
    filters: list[ExportedContextFilter] = Field(default_factory=list)
    tools: list[ExportedTool] = Field(default_factory=list)
    corpus_imprints: list[ExportedCorpusImprint] = Field(default_factory=list)
    corpus_edges: list[ExportedCorpusEdge] = Field(default_factory=list)

    # 메타데이터
    metadata: ExportMetadata = Field(default_factory=ExportMetadata)

    model_config = ConfigDict(extra="ignore")

    @field_validator("export_version")
    @classmethod
    def validate_version(cls, v: str) -> str:
        """지원되는 버전인지 확인"""
        supported = [e.value for e in ExportVersion]
        if v not in supported:
            raise ValueError(f"Unsupported export version: {v}. Supported: {supported}")
        return v


class AIImportRequest(BaseModel):
    """AI Import 요청"""

    export_data: AIExportData

    # Import 옵션
    new_name: str | None = Field(None, description="새 AI 이름 (None이면 원본 이름 + ' (Imported)' 사용)")
    import_processors: bool = Field(True, description="ProcessorUnit도 함께 import할지 여부")
    import_filters: bool = Field(True, description="ContextFilter도 함께 import할지 여부")
    import_user_tools: bool = Field(True, description="사용자 정의 도구도 함께 import할지 여부")
    skip_existing: bool = Field(True, description="이미 존재하는 동일 이름의 리소스는 건너뛸지 여부")

    model_config = ConfigDict(extra="ignore")


class AIImportResult(BaseModel):
    """AI Import 결과"""

    success: bool
    ai_instance_id: str | None = Field(None, description="생성된 AI Instance ID")

    # 상세 결과
    processors_created: int = 0
    processors_skipped: int = 0
    filters_created: int = 0
    filters_skipped: int = 0
    tools_created: int = 0
    tools_skipped: int = 0
    corpus_imprints_created: int = 0
    corpus_edges_created: int = 0

    connector_profile_portability: ConnectorProfilePortabilityMarker = Field(
        default_factory=ConnectorProfilePortabilityMarker,
        description="Connector Profile assets were intentionally not imported.",
    )

    # ID 매핑 (original_id -> new_id)
    id_mapping: dict[str, str] = Field(default_factory=dict, description="원본 ID → 새 ID 매핑")

    # 경고/에러
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)

    model_config = ConfigDict(extra="ignore")


# =============================================================================
# Validation Request/Response
# =============================================================================


class AIExportValidationRequest(BaseModel):
    """Export 데이터 검증 요청"""

    export_data: AIExportData

    model_config = ConfigDict(extra="ignore")


class AIExportValidationResult(BaseModel):
    """Export 데이터 검증 결과"""

    is_valid: bool
    version_compatible: bool

    # 누락된 의존성
    missing_processor_types: list[str] = Field(default_factory=list)
    missing_filter_types: list[str] = Field(default_factory=list)
    missing_tools: list[str] = Field(default_factory=list)

    # 경고
    warnings: list[str] = Field(default_factory=list)

    model_config = ConfigDict(extra="ignore")
