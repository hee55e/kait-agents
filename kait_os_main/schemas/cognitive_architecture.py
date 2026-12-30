# 파일명: schemas/cognitive_architecture.py

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_serializer, field_validator, model_validator

from kait_os_main.contracts.ai_profile_limits import (
    AI_PROFILE_DESCRIPTION_MAX_LENGTH,
    AI_PROFILE_PURPOSE_MAX_LENGTH,
)
from kait_os_main.contracts.intelligence_taxonomy import (
    UNCATEGORIZED_CATEGORY,
    normalize_category_path,
)
from kait_os_main.core.ai_identity.visual_identity import derive_ai_visual_identity
from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.common.numeric_utils import coerce_positive_int
from kait_os_main.core.common.uuid_utils import normalize_uuid_str
from kait_os_main.core.execution.processor_type_normalizer import (
    ProcessorTypeNormalizationError,
    normalize_processor_type,
    reject_removed_processor_type,
)
from kait_os_main.schemas.jsonb_validation_models_processors import PerceptionConfigSchema
from kait_os_main.schemas.profile_image import (
    reconcile_profile_image_output,
    sanitize_profile_image_url_output,
    sanitize_profile_image_urls_output,
    validate_profile_image_url_input,
    validate_profile_image_urls_input,
)


def instance_triggers_enabled(ai_instance: Any) -> bool:
    """This owner switch is independent of AI availability and definition.enabled."""
    return bool(getattr(ai_instance, "triggers_enabled", True))


class TriggerDefinition(BaseModel):
    """Generic trigger definition attached to a cognitive pipeline."""

    trigger_id: str = Field(..., min_length=1)
    type: str = Field(..., min_length=1)
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    max_invocations: int | None = None
    remaining_invocations: int | None = None

    model_config = ConfigDict(extra="allow")

    @field_validator("enabled", mode="before")
    @classmethod
    def _normalize_enabled(cls, value: Any) -> bool:
        return coerce_bool_value(value, default=True)

    @field_validator("max_invocations", mode="before")
    @classmethod
    def _normalize_max_invocations(cls, value: Any) -> int | None:
        return _coerce_trigger_max_invocations(value)

    @field_validator("remaining_invocations", mode="before")
    @classmethod
    def _normalize_remaining_invocations(cls, value: Any) -> int | None:
        return _coerce_trigger_remaining_invocations(value)


def _coerce_trigger_max_invocations(value: Any) -> int | None:
    return coerce_positive_int(value)


def _coerce_trigger_remaining_invocations(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            parsed = int(raw)
        except ValueError:
            return None
        return parsed if parsed >= 0 else None
    return None


def normalize_trigger_invocation_limits(entry: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(entry)
    max_invocations = _coerce_trigger_max_invocations(normalized.get("max_invocations"))
    if max_invocations is None:
        normalized.pop("max_invocations", None)
        normalized.pop("remaining_invocations", None)
        return normalized

    remaining_invocations = _coerce_trigger_remaining_invocations(normalized.get("remaining_invocations"))
    if remaining_invocations is None:
        remaining_invocations = max_invocations
    remaining_invocations = max(0, min(remaining_invocations, max_invocations))

    normalized["max_invocations"] = max_invocations
    normalized["remaining_invocations"] = remaining_invocations
    return normalized


def recharge_trigger_invocation_limit_on_enable(
    entry: dict[str, Any],
    *,
    previously_enabled: bool | None,
) -> dict[str, Any]:
    normalized = normalize_trigger_invocation_limits(entry)
    if previously_enabled is not False:
        return normalized
    if not coerce_bool_value(normalized.get("enabled"), default=True):
        return normalized

    max_invocations = _coerce_trigger_max_invocations(normalized.get("max_invocations"))
    if max_invocations is None:
        return normalized
    remaining_invocations = _coerce_trigger_remaining_invocations(normalized.get("remaining_invocations"))
    if remaining_invocations is not None and remaining_invocations <= 0:
        normalized["remaining_invocations"] = max_invocations
    return normalized


def is_trigger_exhausted(trigger: TriggerDefinition | dict[str, Any] | None) -> bool:
    if trigger is None:
        return False
    if isinstance(trigger, TriggerDefinition):
        max_invocations = trigger.max_invocations
        remaining_invocations = trigger.remaining_invocations
    elif isinstance(trigger, dict):
        max_invocations = _coerce_trigger_max_invocations(trigger.get("max_invocations"))
        remaining_invocations = _coerce_trigger_remaining_invocations(trigger.get("remaining_invocations"))
    else:
        return False

    if max_invocations is None:
        return False
    if remaining_invocations is None:
        remaining_invocations = max_invocations
    return remaining_invocations <= 0


TRIGGER_TYPE_ALIASES: dict[str, str] = {
    "event": "event_bus",
    "eventbus": "event_bus",
    "event-bus": "event_bus",
    "manual": "api",
    "web_hook": "webhook",
    "web-hook": "webhook",
}


def normalize_trigger_type(trigger_type: Any) -> str:
    """Normalize trigger type aliases to canonical type names."""
    normalized = str(trigger_type or "").strip().lower()
    return TRIGGER_TYPE_ALIASES.get(normalized, normalized)


TRIGGER_SESSION_BINDING_CONFIG_KEY = "session_binding"
TRIGGER_SESSION_BINDING_MODE_NEW = "new"
TRIGGER_SESSION_BINDING_MODE_EXPLICIT = "explicit"
TRIGGER_SESSION_BINDING_MODE_NAMED = "named"
TRIGGER_SESSION_REUSE_POLICY_SKIP_IF_ACTIVE = "skip_if_active"
TRIGGER_SESSION_REUSE_POLICY_ALLOW_PARALLEL = "allow_parallel"

_TRIGGER_SESSION_BINDING_MODE_ALIASES: dict[str, str] = {
    "": TRIGGER_SESSION_BINDING_MODE_NEW,
    "auto": TRIGGER_SESSION_BINDING_MODE_NEW,
    "new": TRIGGER_SESSION_BINDING_MODE_NEW,
    "new_session": TRIGGER_SESSION_BINDING_MODE_NEW,
    "fresh": TRIGGER_SESSION_BINDING_MODE_NEW,
    "explicit": TRIGGER_SESSION_BINDING_MODE_EXPLICIT,
    "session": TRIGGER_SESSION_BINDING_MODE_EXPLICIT,
    "existing": TRIGGER_SESSION_BINDING_MODE_EXPLICIT,
    "existing_session": TRIGGER_SESSION_BINDING_MODE_EXPLICIT,
    "named": TRIGGER_SESSION_BINDING_MODE_NAMED,
    "named_session": TRIGGER_SESSION_BINDING_MODE_NAMED,
    "continuation": TRIGGER_SESSION_BINDING_MODE_NAMED,
    "named_continuation": TRIGGER_SESSION_BINDING_MODE_NAMED,
    "dedicated": TRIGGER_SESSION_BINDING_MODE_NAMED,
    "dedicated_session": TRIGGER_SESSION_BINDING_MODE_NAMED,
}

_TRIGGER_SESSION_REUSE_POLICY_ALIASES: dict[str, str] = {
    "": TRIGGER_SESSION_REUSE_POLICY_SKIP_IF_ACTIVE,
    "skip": TRIGGER_SESSION_REUSE_POLICY_SKIP_IF_ACTIVE,
    "skip_if_active": TRIGGER_SESSION_REUSE_POLICY_SKIP_IF_ACTIVE,
    "drop_if_active": TRIGGER_SESSION_REUSE_POLICY_SKIP_IF_ACTIVE,
    "no_parallel": TRIGGER_SESSION_REUSE_POLICY_SKIP_IF_ACTIVE,
    "single_flight": TRIGGER_SESSION_REUSE_POLICY_SKIP_IF_ACTIVE,
    "allow": TRIGGER_SESSION_REUSE_POLICY_ALLOW_PARALLEL,
    "parallel": TRIGGER_SESSION_REUSE_POLICY_ALLOW_PARALLEL,
    "allow_parallel": TRIGGER_SESSION_REUSE_POLICY_ALLOW_PARALLEL,
}


def _normalize_trigger_session_binding_mode(value: Any) -> str | None:
    raw = str(value or "").strip().lower().replace("-", "_")
    if raw in _TRIGGER_SESSION_BINDING_MODE_ALIASES:
        return _TRIGGER_SESSION_BINDING_MODE_ALIASES[raw]
    return None


def _normalize_trigger_session_reuse_policy(value: Any) -> str:
    raw = str(value or "").strip().lower().replace("-", "_")
    return _TRIGGER_SESSION_REUSE_POLICY_ALIASES.get(raw, TRIGGER_SESSION_REUSE_POLICY_SKIP_IF_ACTIVE)


def normalize_trigger_session_binding(value: Any, *, session_id: str | None = None) -> dict[str, Any] | None:
    """Normalize trigger-owned session binding config.

    Backward compatibility is intentionally preserved: callers that only provide
    top-level ``session_id`` still use the legacy explicit-session path. A
    first-class ``session_binding`` object is used for named continuation
    sessions and for making session reuse policy explicit.
    """

    normalized_session_id = normalize_uuid_str(session_id)

    if isinstance(value, str):
        raw_value = value.strip()
        if not raw_value:
            return (
                {
                    "mode": TRIGGER_SESSION_BINDING_MODE_EXPLICIT,
                    "session_id": normalized_session_id,
                    "reuse_policy": TRIGGER_SESSION_REUSE_POLICY_SKIP_IF_ACTIVE,
                }
                if normalized_session_id
                else None
            )
        mode_from_string = _normalize_trigger_session_binding_mode(raw_value)
        binding: dict[str, Any] = {"mode": mode_from_string} if mode_from_string else {"mode": TRIGGER_SESSION_BINDING_MODE_NAMED, "name": raw_value}
    elif isinstance(value, dict):
        binding = dict(value)
    else:
        return (
            {
                "mode": TRIGGER_SESSION_BINDING_MODE_EXPLICIT,
                "session_id": normalized_session_id,
                "reuse_policy": TRIGGER_SESSION_REUSE_POLICY_SKIP_IF_ACTIVE,
            }
            if normalized_session_id
            else None
        )

    mode = _normalize_trigger_session_binding_mode(binding.get("mode") or binding.get("type"))
    if mode is None:
        if normalize_uuid_str(binding.get("session_id") or normalized_session_id):
            mode = TRIGGER_SESSION_BINDING_MODE_EXPLICIT
        elif any(isinstance(binding.get(key), str) and binding.get(key).strip() for key in ("name", "session_name", "key", "title")):
            mode = TRIGGER_SESSION_BINDING_MODE_NAMED
        else:
            mode = TRIGGER_SESSION_BINDING_MODE_NEW

    reuse_policy = _normalize_trigger_session_reuse_policy(binding.get("reuse_policy") or binding.get("active_policy"))

    if mode == TRIGGER_SESSION_BINDING_MODE_EXPLICIT:
        explicit_session_id = normalize_uuid_str(binding.get("session_id") or normalized_session_id)
        if not explicit_session_id:
            return None
        return {
            "mode": TRIGGER_SESSION_BINDING_MODE_EXPLICIT,
            "session_id": explicit_session_id,
            "reuse_policy": reuse_policy,
        }

    if mode == TRIGGER_SESSION_BINDING_MODE_NAMED:
        raw_name = (
            binding.get("name")
            or binding.get("session_name")
            or binding.get("key")
            or binding.get("title")
        )
        name = str(raw_name or "").strip()
        if not name:
            return None
        display_name_raw = binding.get("display_name") or binding.get("title")
        display_name = str(display_name_raw or "").strip() or name
        return {
            "mode": TRIGGER_SESSION_BINDING_MODE_NAMED,
            "name": name,
            "display_name": display_name,
            "create_if_missing": coerce_bool_value(binding.get("create_if_missing"), default=True),
            "reuse_policy": reuse_policy,
        }

    return {
        "mode": TRIGGER_SESSION_BINDING_MODE_NEW,
        "reuse_policy": reuse_policy,
    }


def _normalize_common_trigger_config(config: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(config)

    start_node_id = normalized.get("start_node_id")
    if isinstance(start_node_id, str) and start_node_id.strip():
        normalized["start_node_id"] = start_node_id.strip()
    else:
        normalized.pop("start_node_id", None)

    payload = normalized.get("input_payload")
    input_payload = dict(payload) if isinstance(payload, dict) else {}

    session_id = normalize_uuid_str(normalized.get("session_id") or normalized.get("chat_session_id"))
    session_binding = normalize_trigger_session_binding(
        normalized.get(TRIGGER_SESSION_BINDING_CONFIG_KEY),
        session_id=session_id,
    )
    if session_binding is not None:
        normalized[TRIGGER_SESSION_BINDING_CONFIG_KEY] = session_binding
        binding_mode = session_binding.get("mode")
        if binding_mode == TRIGGER_SESSION_BINDING_MODE_EXPLICIT:
            session_id = str(session_binding["session_id"])
            normalized["session_id"] = session_id
            input_payload.setdefault("session_id", session_id)
        else:
            normalized.pop("session_id", None)
            input_payload.pop("session_id", None)
    elif session_id:
        normalized["session_id"] = session_id
        input_payload.setdefault("session_id", session_id)
    else:
        normalized.pop("session_id", None)
    normalized.pop("chat_session_id", None)

    world_session_id = normalize_uuid_str(normalized.get("world_session_id"))
    if world_session_id:
        normalized["world_session_id"] = world_session_id
        input_payload.setdefault("world_session_id", world_session_id)
    else:
        normalized.pop("world_session_id", None)

    normalized["input_payload"] = input_payload
    return normalized


def _normalize_processor_type_value(value: Any) -> str:
    try:
        return normalize_processor_type(value)
    except ProcessorTypeNormalizationError as exc:
        raise ValueError(str(exc)) from exc


def _normalize_schedule_config(config: dict[str, Any]) -> dict[str, Any]:
    normalized = _normalize_common_trigger_config(config)

    schedule_kind_raw = str(normalized.get("schedule_kind") or "").strip().lower()
    cron = normalized.get("cron")
    cron_expression = cron.strip() if isinstance(cron, str) else ""

    interval_seconds = coerce_positive_int(normalized.get("interval_seconds"))
    if interval_seconds is None:
        every_seconds = coerce_positive_int(normalized.get("every_seconds"))
        if every_seconds is not None:
            interval_seconds = every_seconds

    if schedule_kind_raw not in {"cron", "interval"}:
        schedule_kind_raw = "interval" if interval_seconds else "cron"

    normalized["schedule_kind"] = schedule_kind_raw

    timezone = normalized.get("timezone") or normalized.get("tz")
    if isinstance(timezone, str) and timezone.strip():
        normalized["timezone"] = timezone.strip()
    else:
        normalized.pop("timezone", None)
    normalized.pop("tz", None)

    if schedule_kind_raw == "interval":
        if interval_seconds is not None:
            normalized["interval_seconds"] = interval_seconds
        else:
            normalized.pop("interval_seconds", None)
        normalized.pop("every_seconds", None)
        normalized.pop("cron", None)
    else:
        if cron_expression:
            normalized["cron"] = cron_expression
        else:
            normalized.pop("cron", None)
        normalized.pop("interval_seconds", None)
        normalized.pop("every_seconds", None)

    return normalized


def _normalize_event_bus_config(config: dict[str, Any]) -> dict[str, Any]:
    normalized = _normalize_common_trigger_config(config)
    topic = normalized.get("topic")
    if isinstance(topic, str) and topic.strip():
        normalized["topic"] = topic.strip()
    else:
        normalized.pop("topic", None)
    return normalized


def _normalize_webhook_config(config: dict[str, Any]) -> dict[str, Any]:
    normalized = _normalize_common_trigger_config(config)

    signature_header = normalized.get("signature_header")
    if isinstance(signature_header, str) and signature_header.strip():
        normalized["signature_header"] = signature_header.strip()
    else:
        normalized["signature_header"] = "X-Webhook-Signature"

    signature_algorithm = normalized.get("signature_algorithm")
    if isinstance(signature_algorithm, str) and signature_algorithm.strip():
        normalized["signature_algorithm"] = signature_algorithm.strip().lower()
    else:
        normalized["signature_algorithm"] = "sha256"

    secret = normalized.get("secret")
    if isinstance(secret, str) and secret.strip():
        normalized["secret"] = secret
    else:
        normalized.pop("secret", None)

    return normalized


def normalize_trigger_config(trigger_type: str, config: Any) -> dict[str, Any]:
    """Normalize trigger config structure so runtime and UI can rely on stable keys."""
    base_config = dict(config) if isinstance(config, dict) else {}
    normalized_type = normalize_trigger_type(trigger_type)

    if normalized_type == "schedule":
        return _normalize_schedule_config(base_config)
    if normalized_type == "event_bus":
        return _normalize_event_bus_config(base_config)
    if normalized_type == "webhook":
        return _normalize_webhook_config(base_config)
    return _normalize_common_trigger_config(base_config)


def parse_trigger_definitions(pipeline: Any | None) -> list[TriggerDefinition]:
    """Safely parse trigger definitions from a pipeline structure.

    The cognitive pipeline has historically been represented as both a mapping (graph
    metadata) and a linear list. In either case we want to gracefully collect any
    trigger definitions without assuming a specific shape so startup never fails.
    """

    if not pipeline:
        return []

    definitions: list[TriggerDefinition] = []
    seen: set[str] = set()

    def _register(entry: dict) -> None:
        try:
            definition = TriggerDefinition.model_validate(entry)
        except Exception:
            # Skip malformed triggers; validation layer will log details later.
            return

        payload = definition.model_dump()
        trigger_id = str(payload.get("trigger_id") or "").strip()
        if not trigger_id:
            return

        requested_type = str(payload.get("requested_type") or "").strip().lower()
        if not requested_type:
            requested_type = str(payload.get("type") or "").strip().lower()

        trigger_type = normalize_trigger_type(payload.get("type"))
        if not trigger_type:
            return

        payload["trigger_id"] = trigger_id
        payload["type"] = trigger_type
        payload["enabled"] = coerce_bool_value(payload.get("enabled"), default=True)
        if requested_type == "manual" and trigger_type == "api":
            payload["requested_type"] = "manual"
        else:
            payload["requested_type"] = trigger_type
        payload["config"] = normalize_trigger_config(trigger_type, payload.get("config"))
        payload = normalize_trigger_invocation_limits(payload)

        try:
            definition = TriggerDefinition.model_validate(payload)
        except Exception:
            return

        dedupe_key = f"{definition.trigger_id}:{definition.type}"
        if dedupe_key in seen:
            return

        seen.add(dedupe_key)
        definitions.append(definition)

    def _collect_entries(node: Any) -> None:
        """Recursively collect trigger definition dictionaries."""

        if isinstance(node, dict):
            triggers = node.get("triggers")
            if isinstance(triggers, list):
                for item in triggers:
                    _collect_entries(item)

            if {"trigger_id", "type"}.issubset(node.keys()):
                _register(node)

            for key, value in node.items():
                if key == "triggers":
                    continue
                if isinstance(value, (dict, list)):
                    _collect_entries(value)

        elif isinstance(node, list):
            for item in node:
                _collect_entries(item)

    _collect_entries(pipeline)

    return definitions


class PerceptionConfig(PerceptionConfigSchema):
    """Canonical perception JSONB contract plus runtime-consumed convenience fields."""

    # 첨부 문서 처리 정책: 기본값은 '전체 본문을 컨텍스트에 삽입'
    include_full_documents: bool = True

    # Chat history runtime override. The canonical owner preserves it as an allowed extension.
    history_limit: int | None = None


class ProcessorUnitBase(BaseModel):
    name: str = Field(..., min_length=1)
    description: str | None = None
    processor_type: str = Field(..., min_length=1)
    config: dict[str, Any] = {}
    perception_config: PerceptionConfig | None = Field(default_factory=PerceptionConfig)
    # [✨ 추가] 인식 파이프라인: 사용할 컨텍스트 필터 ID들의 순서 배열
    perception_pipeline: list[UUID] = []
    allowed_tools: list[str] = []
    # [🎯 추가] 최종 컨텍스트에서 제외 옵션
    exclude_from_final_context: bool = Field(
        default=False, description="True일 경우, 이 프로세서의 출력은 UI에만 표시되고 최종 응답 컨텍스트에서 제외됨"
    )
    category: str = Field(default=UNCATEGORIZED_CATEGORY, description="Intelligence Taxonomy 카테고리")

    @field_validator("processor_type", mode="before")
    @classmethod
    def normalize_processor_type_field(cls, value: Any) -> Any:
        normalized = _normalize_processor_type_value(value)
        return normalized or value


class ProcessorUnitCreate(ProcessorUnitBase):
    @field_validator("processor_type", mode="before")
    @classmethod
    def reject_removed_processor_type_field(cls, value: Any) -> Any:
        return reject_removed_processor_type(value)

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> str:
        return normalize_category_path(value)

    @field_serializer("perception_config")
    def serialize_perception_config(self, value: PerceptionConfig | None) -> dict[str, Any] | None:
        if value is None:
            return None
        if "perception_config" in self.model_fields_set:
            return value.model_dump(exclude_unset=True)
        return value.model_dump()


class ProcessorUnitUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    processor_type: str | None = None
    config: dict[str, Any] | None = None
    perception_config: PerceptionConfig | None = None
    perception_pipeline: list[UUID] | None = Field(default=None)
    allowed_tools: list[str] | None = None
    exclude_from_final_context: bool | None = None
    category: str | None = None

    @field_validator("processor_type", mode="before")
    @classmethod
    def normalize_processor_type_field(cls, value: Any) -> Any:
        if value is None:
            return value
        normalized = reject_removed_processor_type(value)
        return normalized or value

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> Any:
        if value is None:
            return None
        return normalize_category_path(value)

    @field_serializer("perception_config")
    def serialize_perception_config(self, value: PerceptionConfig | None) -> dict[str, Any] | None:
        if value is None:
            return None
        return value.model_dump(exclude_unset=True)


class ProcessorUnit(ProcessorUnitBase):
    processor_id: UUID
    user_id: UUID
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_serializer("processor_id", "user_id", when_used="json")
    def serialize_uuid(self, value: UUID) -> str:
        """UUID를 문자열로 직렬화"""
        return str(value)



class AiVisualIdentitySource(BaseModel):
    anchor: Literal["ai_instance_id"] = "ai_instance_id"
    default_projection_version: Literal["v1"] = "v1"
    has_override: bool = False


class AiVisualIdentityPalette(BaseModel):
    primary: str
    accent: str
    glow: str
    contrast: str


class AiVisualIdentityCursor(BaseModel):
    body: Literal["high_contrast_pointer"] = "high_contrast_pointer"
    haloColor: str
    trailStyle: Literal["none", "soft", "ribbon", "spark", "scanline"]
    clickRippleStyle: Literal["ring", "pulse", "spark", "scanline"]
    labelMode: Literal["initials", "name", "avatar"]


class AiVisualIdentityTraits(BaseModel):
    rarity: Literal["common", "uncommon", "rare", "epic", "legendary"]
    shiny: bool
    archetype: Literal["Navigator", "Archivist", "Builder", "Sentinel", "Conductor", "Trickster"]
    element: Literal["Circuit", "Solar", "Lunar", "Bloom", "Ocean", "Void", "Ember"]
    aura: Literal["soft", "pulse", "scanline", "ribbon", "spark", "glitch"]


class AiVisualIdentityFingerprint(BaseModel):
    shortCode: str
    label: str


class AiVisualIdentity(BaseModel):
    ai_instance_id: str
    version: Literal["v1"] = "v1"
    source: AiVisualIdentitySource
    palette: AiVisualIdentityPalette
    cursor: AiVisualIdentityCursor
    traits: AiVisualIdentityTraits
    fingerprint: AiVisualIdentityFingerprint


MOTION_AVATAR_ACTIVITY_MAX_LENGTH = 64
_RENDERABLE_MEDIA_PREFIXES = ("/", "http://", "https://", "assets://", "files/", "api/")


def _validate_motion_media_url(value: str, field_label: str) -> str:
    """Shared renderable-URL gate for atlas, video and poster references."""
    normalized = str(value).strip()
    if not normalized:
        raise ValueError(f"{field_label} must not be empty")
    if normalized.startswith(_RENDERABLE_MEDIA_PREFIXES):
        return normalized
    raise ValueError(f"{field_label} must be a renderable URL or KAIT asset path")


class AiMotionSlot(BaseModel):
    """One activity -> media binding inside AIInstance.motion_avatar.slots.

    ``activity`` is deliberately an open string. The schema does not know what
    "thinking", "browser" or "corpus" mean, so adding a new activity never
    requires a schema change: the renderer resolves the activity key to a slot
    and plays whatever that slot declares. This is what makes per-AI motion
    authorable by the Owner and by the AI itself instead of a fixed enum.

    ``media`` selects the rendering lane:
      * ``video`` - play ``asset_url`` (mp4/webm); ``poster_url`` is the still
        frame shown before playback.
      * ``atlas`` - borrow ``state`` from the parent atlas, so a brand-new
        activity can reuse existing sprite art with no new rendering work.
    """

    activity: str = Field(..., min_length=1, max_length=MOTION_AVATAR_ACTIVITY_MAX_LENGTH)
    media: Literal["atlas", "video"] = "video"
    surface: Literal["profile", "overlay", "both"] = "profile"
    asset_url: str | None = Field(default=None, description="media='video' clip or media='atlas' atlas URL")
    poster_url: str | None = Field(default=None, description="Still frame shown before video playback")
    state: str | None = Field(default=None, description="media='atlas' state row borrowed for this activity")
    loop: bool = True
    muted: bool = True
    label: str | None = Field(default=None, max_length=120)

    model_config = ConfigDict(extra="allow")

    @field_validator("activity")
    @classmethod
    def normalize_activity(cls, value: str) -> str:
        normalized = str(value).strip()
        if not normalized:
            raise ValueError("motion_avatar.slots[].activity must not be empty")
        return normalized

    @field_validator("asset_url", "poster_url")
    @classmethod
    def validate_slot_media_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_motion_media_url(value, "motion_avatar.slots[].asset_url")

    @model_validator(mode="after")
    def validate_media_binding(self) -> "AiMotionSlot":
        if self.media == "video" and not self.asset_url:
            raise ValueError("motion_avatar.slots[].asset_url is required when media='video'")
        if self.media == "atlas" and not self.state:
            raise ValueError("motion_avatar.slots[].state is required when media='atlas'")
        return self


class AiMotionAvatar(BaseModel):
    """Visual/personality-only resident motion payload for AIInstance.motion_avatar.

    Two lanes share one payload. The atlas lane is the original PetDex sprite
    contract and is unchanged. The slots lane maps open activity keys to media,
    so an AI can carry per-activity motion without the schema learning the
    activity vocabulary.
    """

    enabled: bool = True
    format: Literal["petdex-atlas.v1", "motion-slots.v1"] = "petdex-atlas.v1"
    spriteVersionNumber: Literal[1, 2] | None = None
    asset_url: str | None = Field(default=None, description="Renderable atlas URL/path, e.g. /api/v1/assets/images/...")
    frame_width: int | None = Field(default=None, gt=0)
    frame_height: int | None = Field(default=None, gt=0)
    columns: int | None = Field(default=None, gt=0)
    rows: int | None = Field(default=None, gt=0)
    frames_by_row: dict[str, int] = Field(default_factory=dict)
    state_rows: dict[str, int] = Field(default_factory=dict)
    loop_ms: int = Field(default=900, gt=0)
    scale: float = Field(default=1.0, gt=0)
    default_state: str = "idle"
    frame_transition_ms: float | None = Field(default=None, ge=0, le=250)
    look_deadzone_px: float | None = Field(default=None, ge=0)
    slots: list[AiMotionSlot] = Field(default_factory=list)
    fallback: list[str] = Field(default_factory=list, description="Activity resolution chain when a slot is absent")

    model_config = ConfigDict(extra="allow")

    @field_validator("asset_url")
    @classmethod
    def validate_asset_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_motion_media_url(value, "motion_avatar.asset_url")

    @field_validator("fallback")
    @classmethod
    def normalize_fallback(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for raw in value:
            activity = str(raw).strip()
            if not activity:
                raise ValueError("motion_avatar.fallback entries must not be empty")
            if activity not in normalized:
                normalized.append(activity)
        return normalized

    @field_validator("slots")
    @classmethod
    def validate_slots_unique_activity(cls, value: list[AiMotionSlot]) -> list[AiMotionSlot]:
        seen: set[str] = set()
        for slot in value:
            if slot.activity in seen:
                raise ValueError(f"motion_avatar.slots activity {slot.activity!r} is declared more than once")
            seen.add(slot.activity)
        return value

    @field_validator("frames_by_row", "state_rows")
    @classmethod
    def validate_positive_integer_map(cls, value: dict[str, int]) -> dict[str, int]:
        normalized: dict[str, int] = {}
        for key, raw in value.items():
            state = str(key).strip()
            if not state:
                raise ValueError("motion_avatar state keys must not be empty")
            number = int(raw)
            if number < 0:
                raise ValueError("motion_avatar state map values must be non-negative")
            normalized[state] = number
        return normalized

    @model_validator(mode="after")
    def validate_atlas_bounds(self) -> "AiMotionAvatar":
        # A payload must carry at least one renderable lane. This keeps the
        # pre-slots contract honest (an atlas payload still needs asset_url)
        # while allowing a slots-only avatar with no spritesheet at all.
        if not self.slots and not self.asset_url:
            raise ValueError("motion_avatar requires asset_url or at least one slot")
        if self.columns is not None:
            max_frames = max(self.columns, 1)
            for state, frame_count in self.frames_by_row.items():
                if frame_count > max_frames:
                    raise ValueError(f"motion_avatar.frames_by_row[{state!r}] exceeds atlas columns")
        if self.rows is not None:
            for state, row_index in self.state_rows.items():
                if row_index >= self.rows:
                    raise ValueError(f"motion_avatar.state_rows[{state!r}] exceeds atlas rows")
        if self.default_state and self.state_rows and self.default_state not in self.state_rows:
            raise ValueError("motion_avatar.default_state must exist in state_rows")
        if self.spriteVersionNumber == 2 and (
            self.frame_width,
            self.frame_height,
            self.columns,
            self.rows,
        ) != (192, 208, 8, 11):
            raise ValueError("motion_avatar spriteVersionNumber 2 requires an 8x11 atlas of 192x208 cells")
        return self


class AIInstanceBase(BaseModel):
    name: str = Field(..., min_length=1)
    description: str | None = Field(None, max_length=AI_PROFILE_DESCRIPTION_MAX_LENGTH)
    purpose: str | None = Field(None, max_length=AI_PROFILE_PURPOSE_MAX_LENGTH, description="AI 조직 내 존재 목적 및 협업/라우팅 힌트")
    is_active: bool = Field(default=True, description="Operational AI instance lifecycle state; not permission authority")
    profile_image_url: str | None = Field(None, description="AI Instance 프로필 이미지 (URL 또는 base64 data URL)")

    profile_image_urls: list[str] = Field(default_factory=list, description="AI Instance ordered profile image gallery (max 5)")
    motion_avatar: AiMotionAvatar | None = Field(None, description="AI Instance resident sprite atlas display payload")
    category: str = Field(default=UNCATEGORIZED_CATEGORY, description="Intelligence Taxonomy 카테고리")
    # [🏷️ Memory System] 태그 - 임베딩 검색 및 필터링용
    tags: list[str] = Field(default_factory=list, description="검색 및 필터링용 태그")


class AIInstanceCreate(AIInstanceBase):
    # Graph-based pipeline structure (optional when creating)
    cognitive_pipeline: dict[str, Any] | None = None

    @field_validator("purpose")
    @classmethod
    def normalize_purpose(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("profile_image_url")
    @classmethod
    def validate_profile_image_url(cls, value: str | None) -> str | None:
        return validate_profile_image_url_input(value)

    @field_validator("profile_image_urls", mode="before")
    @classmethod
    def validate_profile_image_urls(cls, value: Any) -> list[str]:
        return validate_profile_image_urls_input(value)

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> str:
        return normalize_category_path(value)


class AIInstanceUpdate(BaseModel):
    """AI Instance 부분 업데이트용 스키마 - 모든 필드 Optional"""

    name: str | None = Field(None, min_length=1)
    description: str | None = Field(None, max_length=AI_PROFILE_DESCRIPTION_MAX_LENGTH)
    purpose: str | None = Field(None, max_length=AI_PROFILE_PURPOSE_MAX_LENGTH, description="AI 조직 내 존재 목적 및 협업/라우팅 힌트")
    is_active: bool | None = Field(None, description="Operational AI instance lifecycle state; not permission authority")
    profile_image_url: str | None = Field(None, description="AI Instance 프로필 이미지 (URL 또는 base64 data URL)")

    profile_image_urls: list[str] | None = Field(None, description="AI Instance ordered profile image gallery (max 5)")
    motion_avatar: AiMotionAvatar | None = Field(None, description="AI Instance resident sprite atlas display payload")
    category: str | None = Field(None, description="Intelligence Taxonomy 카테고리")
    cognitive_pipeline: dict[str, Any] | None = None
    tags: list[str] | None = Field(None, description="검색 및 필터링용 태그")

    @field_validator("purpose")
    @classmethod
    def normalize_purpose(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("profile_image_url")
    @classmethod
    def validate_profile_image_url(cls, value: str | None) -> str | None:
        return validate_profile_image_url_input(value)

    @field_validator("profile_image_urls", mode="before")
    @classmethod
    def validate_profile_image_urls(cls, value: Any) -> list[str]:
        return validate_profile_image_urls_input(value)

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category_field(cls, value: Any) -> Any:
        if value is None:
            return None
        return normalize_category_path(value)


class AIInstance(AIInstanceBase):
    ai_instance_id: UUID
    user_id: UUID
    # Graph-based pipeline structure (optional - set later via Graph Builder)
    cognitive_pipeline: dict[str, Any] | None = None
    is_favorite: bool = Field(default=False, description="현재 사용자 기준 즐겨찾기 여부")
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


    @model_validator(mode="after")
    def reconcile_profile_image_gallery(self) -> "AIInstance":
        self.profile_image_url, self.profile_image_urls = reconcile_profile_image_output(
            self.profile_image_url,
            self.profile_image_urls,
        )
        return self

    @computed_field(return_type=AiVisualIdentity | None)
    @property
    def visual_identity(self) -> AiVisualIdentity | None:
        """Canonical Phase 1 visual projection derived from AIInstance.ai_instance_id."""
        try:
            return AiVisualIdentity.model_validate(derive_ai_visual_identity(self.ai_instance_id))
        except ValueError:
            return None

    @field_serializer("ai_instance_id", "user_id", when_used="json")
    def serialize_uuid(self, value: UUID) -> str:
        """UUID를 문자열로 직렬화"""
        return str(value)

    @field_serializer("profile_image_url", when_used="json")
    def serialize_profile_image_url(self, value: str | None) -> str | None:
        return sanitize_profile_image_url_output(value)


    @field_serializer("profile_image_urls", when_used="json")
    def serialize_profile_image_urls(self, value: list[str] | None) -> list[str]:
        return sanitize_profile_image_urls_output(value)