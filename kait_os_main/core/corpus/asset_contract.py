"""Strict Corpus Asset Contract v1 normalization and admission policy.

The contract is stored inside ``NeuralImprint.imprint_metadata["asset_contract"]``.
It is not a second persistence owner: CorpusCommandService canonicalizes it before
calling the existing durable mutation, revision, and projection-work owners.
"""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
import json
from typing import Annotated, Any, Literal, get_args
from urllib.parse import urlparse
from uuid import UUID

from kait_os_main.core.corpus.utils.vfs_paths import normalize_vfs_path
from kait_os_main.utils.json_utils import OwnedSnapshotCloneError, clone_owned_snapshot
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator

ASSET_CONTRACT_KEY = "asset_contract"
ASSET_CONTRACT_SCHEMA = "kait.corpus.asset_contract.v1"

AssetLifecycle = Literal["active", "quarantined", "superseded", "archived"]
AssetVerification = Literal["unverified", "verified", "rejected"]
AssetFreshness = Literal["unknown", "current", "stale", "expired"]
AssetAuthority = Literal["informational", "advisory", "authoritative"]
AssetReferenceType = Literal[
    "corpus_imprint",
    "corpus_path",
    "revision_event",
    "url",
    "repository_path",
    "test_command",
    "live_audit",
    "external",
]

_ALLOWED_LIFECYCLE_TRANSITIONS: dict[str, frozenset[str]] = {
    "active": frozenset({"quarantined", "superseded", "archived"}),
    "quarantined": frozenset({"active", "superseded", "archived"}),
    "superseded": frozenset(),
    "archived": frozenset({"active", "quarantined"}),
}
_BLOCKED_CONTEXT_LIFECYCLES = frozenset({"quarantined", "superseded", "archived"})


_ASSET_CONTRACT_ALLOWED_VALUES: dict[str, list[str]] = {
    "schema": [ASSET_CONTRACT_SCHEMA],
    "lifecycle": list(get_args(AssetLifecycle)),
    "verification": list(get_args(AssetVerification)),
    "freshness": list(get_args(AssetFreshness)),
    "authority": list(get_args(AssetAuthority)),
    "reference.type": list(get_args(AssetReferenceType)),
}
_ASSET_CONTRACT_ERROR_SCHEMA = "kait.corpus.asset_contract_error.v1"
_ASSET_CONTRACT_MAX_ISSUES = 20
_ASSET_CONTRACT_MAX_FIELD_CHARS = 240
_ASSET_CONTRACT_MAX_ISSUE_MESSAGE_CHARS = 320
_ASSET_CONTRACT_MAX_ERROR_MESSAGE_CHARS = 2000
_ASSET_CONTRACT_CONDITIONAL_RULES = [
    "lifecycle transitions: "
    + "; ".join(
        f"{source}->{('|'.join(sorted(targets)) if targets else '(terminal)')}"
        for source, targets in _ALLOWED_LIFECYCLE_TRANSITIONS.items()
    ),
    "non-active creation or any lifecycle transition requires lifecycle_reason supplied by that mutation",
    "lifecycle=superseded requires superseded_by; active/quarantined cannot carry superseded_by",
    "superseded_by is immutable once recorded; supersession history cannot return to active/quarantined",
    "verification=verified|rejected requires verification_references; verified_at defaults to mutation time when omitted",
    "verification=unverified cannot claim verified_at or verification_references",
    "authority=authoritative requires verification=verified",
    "freshness=expired requires expires_at",
    "lifecycle_changed_at is runtime-managed and callers must omit it",
]
_ASSET_CONTRACT_HINT = (
    "Omit asset_contract unless lifecycle/evidence/freshness/authority metadata is needed. "
    "Otherwise retry with only the declared fields and allowed values. Use source_references for source evidence "
    "and verification_references for verification evidence; each reference requires type+locator. "
    "revision_event locators are UUIDs; use type=external for Owner or human statements. "
    "Repository files, test runs, and live audit receipts have dedicated reference types."
)


def _clone_mapping(
    value: dict[str, Any],
    *,
    field: str = "imprint_metadata",
) -> dict[str, Any]:
    """Clone caller-owned metadata or reject values that cannot be isolated."""
    try:
        cloned = clone_owned_snapshot(value, path=field)
    except OwnedSnapshotCloneError as exc:
        raise _direct_asset_contract_error(
            f"Invalid Corpus Asset Contract v1: {field} cannot be safely isolated: {exc}",
            field=field,
            issue_type="unsupported_owned_snapshot_value",
            allowed=["JSON-shaped values and byte buffers"],
        ) from exc
    return cloned


def _bounded_text(value: Any, max_chars: int) -> str:
    text = str(value or "")
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1] + "…"


def _normalize_asset_contract_issue(issue: dict[str, Any]) -> dict[str, Any]:
    normalized: dict[str, Any] = {
        "field": _bounded_text(issue.get("field") or "asset_contract", _ASSET_CONTRACT_MAX_FIELD_CHARS),
        "message": _bounded_text(
            issue.get("message") or "Invalid Corpus Asset Contract value",
            _ASSET_CONTRACT_MAX_ISSUE_MESSAGE_CHARS,
        ),
        "type": _bounded_text(issue.get("type") or "asset_contract_error", 160),
    }
    allowed = issue.get("allowed")
    if isinstance(allowed, (list, tuple, set)):
        normalized["allowed"] = [
            _bounded_text(item, 160) for item in list(allowed)[:20]
        ]
    return normalized


def _asset_contract_issue_priority(issue: dict[str, Any]) -> tuple[int, str, str]:
    issue_type = str(issue.get("type") or "")
    field = str(issue.get("field") or "")
    if issue.get("allowed"):
        rank = 0
    elif issue_type != "extra_forbidden" and field != "asset_contract":
        rank = 1
    elif issue_type == "extra_forbidden":
        rank = 3
    else:
        rank = 2
    return rank, field, issue_type


def _bounded_asset_contract_issues(
    issues: list[dict[str, Any]] | None,
    *,
    fallback_message: str,
) -> tuple[list[dict[str, Any]], int, int]:
    raw_issues = list(issues or [])
    if not raw_issues:
        raw_issues = [
            {
                "field": "asset_contract",
                "message": fallback_message,
                "type": "asset_contract_error",
            }
        ]
    normalized = [_normalize_asset_contract_issue(issue) for issue in raw_issues]
    normalized.sort(key=_asset_contract_issue_priority)
    selected = normalized[:_ASSET_CONTRACT_MAX_ISSUES]
    return selected, len(normalized), max(len(normalized) - len(selected), 0)


def _direct_asset_contract_error(
    message: str,
    *,
    field: str,
    issue_type: str,
    allowed: list[str] | tuple[str, ...] | set[str] | None = None,
) -> "AssetContractError":
    issue: dict[str, Any] = {
        "field": field,
        "message": message.removeprefix("Invalid Corpus Asset Contract v1: ").strip(),
        "type": issue_type,
    }
    if allowed is not None:
        issue["allowed"] = list(allowed)
    return AssetContractError(message, issues=[issue])


class AssetContractError(ValueError):
    """Raised with bounded correction evidence for malformed Asset Contract input."""

    def __init__(
        self,
        message: str,
        *,
        issues: list[dict[str, Any]] | None = None,
    ) -> None:
        bounded_message = _bounded_text(message, _ASSET_CONTRACT_MAX_ERROR_MESSAGE_CHARS)
        selected, issue_count, omitted_issue_count = _bounded_asset_contract_issues(
            issues,
            fallback_message=bounded_message,
        )
        super().__init__(bounded_message)
        self.hint = _ASSET_CONTRACT_HINT
        self.details: dict[str, Any] = {
            "schema": _ASSET_CONTRACT_ERROR_SCHEMA,
            "issues": selected,
            "issue_count": issue_count,
            "omitted_issue_count": omitted_issue_count,
            "truncated": omitted_issue_count > 0 or len(str(message)) > len(bounded_message),
            "allowed_values": _clone_mapping(_ASSET_CONTRACT_ALLOWED_VALUES),
            "conditional_rules": list(_ASSET_CONTRACT_CONDITIONAL_RULES),
            "minimal_valid_contract": _minimal_valid_asset_contract(),
        }


class AssetReference(BaseModel):
    """Typed evidence or durable Corpus locator used by Asset Contract v1."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    type: AssetReferenceType
    locator: str = Field(min_length=1, max_length=2048)
    label: str | None = Field(default=None, min_length=1, max_length=240)
    version: str | None = Field(default=None, min_length=1, max_length=160)

    @model_validator(mode="after")
    def _validate_locator(self) -> "AssetReference":
        locator = self.locator
        if self.type == "corpus_imprint":
            parts = locator.split("/")
            if len(parts) != 4 or parts[0] != "corpus:" or parts[1] != "":
                raise ValueError(
                    "corpus_imprint locator must be corpus://<processor_uuid>/<imprint_uuid>"
                )
            try:
                UUID(parts[2])
                UUID(parts[3])
            except (TypeError, ValueError, AttributeError) as exc:
                raise ValueError(
                    "corpus_imprint locator must contain processor and imprint UUIDs"
                ) from exc
        elif self.type == "corpus_path":
            if not locator.startswith(("/knowledge/", "/memory/", "/other/")):
                raise ValueError("corpus_path locator must use a canonical Corpus VFS root")
            if "\\" in locator or normalize_vfs_path(locator) != locator:
                raise ValueError("corpus_path locator must be a canonical normalized Corpus VFS path")
        elif self.type == "revision_event":
            try:
                UUID(locator)
            except (TypeError, ValueError, AttributeError) as exc:
                raise ValueError(
                    "revision_event locator must be a UUID; use type=external for Owner or human input"
                ) from exc
        elif self.type == "url":
            parsed = urlparse(locator)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError("url locator must be an absolute HTTP(S) URL")
        return self


class TaskRouteObservation(BaseModel):
    """Scoped observation only; evidence stays in verification_references."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    outcome: Literal["pass", "fail", "inconclusive", "invalid"]
    scope: str = Field(min_length=1, max_length=600)
    failure_kind: Literal[
        "capability", "tool_permission", "transient_infra", "missing_input",
        "evaluator_limit", "unclear_goal", "unknown",
    ] | None = None
    cause_hypothesis: str | None = Field(default=None, min_length=1, max_length=600)


RouteCondition = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240, pattern=r"\S")]

class TaskRoute(BaseModel):
    """Explicit bounded route data, not instructions extracted from a document.

    Selection is not verification. Lifecycle, freshness, replacement, and evidence
    reuse the enclosing Asset Contract instead of creating another state ledger.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    selection: Literal["candidate", "selected"] = "candidate"
    applies_when: list[RouteCondition] = Field(min_length=1, max_length=6)
    default_route: str = Field(min_length=1, max_length=600)
    switch_when: list[RouteCondition] = Field(min_length=1, max_length=6)
    assumptions: list[RouteCondition] = Field(default_factory=list, max_length=6)
    review_when: list[RouteCondition] = Field(min_length=1, max_length=6)
    exclusions: list[RouteCondition] = Field(default_factory=list, max_length=6)
    observation: TaskRouteObservation | None = None


class CorpusAssetContractV1(BaseModel):
    """Canonical strict object stored in ``imprint_metadata.asset_contract``."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        populate_by_name=True,
    )

    schema_id: Literal[ASSET_CONTRACT_SCHEMA] = Field(
        default=ASSET_CONTRACT_SCHEMA,
        alias="schema",
    )
    lifecycle: AssetLifecycle = "active"
    verification: AssetVerification = "unverified"
    freshness: AssetFreshness = "unknown"
    authority: AssetAuthority = "informational"

    lifecycle_reason: str | None = Field(default=None, min_length=1, max_length=1000)
    lifecycle_changed_at: AwareDatetime | None = None
    verified_at: AwareDatetime | None = None
    review_due_at: AwareDatetime | None = None
    expires_at: AwareDatetime | None = None

    superseded_by: AssetReference | None = None
    source_references: list[AssetReference] = Field(default_factory=list, max_length=100)
    verification_references: list[AssetReference] = Field(default_factory=list, max_length=100)

    task_route: TaskRoute | None = Field(default=None, exclude_if=lambda value: value is None)
    # Runtime-owned evidence/subject binding, retained across downgrade.
    route_evidence_bindings: dict[str, str] = Field(default_factory=dict, max_length=256, exclude_if=lambda value: not value)

    @field_validator("source_references", "verification_references")
    @classmethod
    def _deduplicate_references(cls, value: list[AssetReference]) -> list[AssetReference]:
        seen: set[tuple[str, str, str | None]] = set()
        result: list[AssetReference] = []
        for reference in value:
            key = (reference.type, reference.locator, reference.version)
            if key in seen:
                continue
            seen.add(key)
            result.append(reference)
        return result

    @model_validator(mode="after")
    def _validate_cross_field_contract(self) -> "CorpusAssetContractV1":
        if self.task_route is not None:
            observation = self.task_route.observation
            if observation is not None and not (self.source_references or self.verification_references):
                raise ValueError("task_route observation requires source or verification evidence references")
            if self.verification == "verified" and (observation is None or observation.outcome != "pass"):
                raise ValueError("verified task_route requires a scoped pass observation, not selection")
        if self.lifecycle == "superseded" and self.superseded_by is None:
            raise ValueError("superseded lifecycle requires superseded_by")
        if self.lifecycle in {"active", "quarantined"} and self.superseded_by is not None:
            raise ValueError("superseded_by is only valid for superseded or archived assets")

        if self.verification in {"verified", "rejected"}:
            if self.verified_at is None:
                raise ValueError(f"{self.verification} verification requires verified_at")
            if not self.verification_references:
                raise ValueError(
                    f"{self.verification} verification requires verification_references"
                )
        elif self.verified_at is not None or self.verification_references:
            raise ValueError(
                "unverified assets cannot claim verified_at or verification_references"
            )

        if self.authority == "authoritative" and self.verification != "verified":
            raise ValueError("authoritative assets must be verified")
        if self.freshness == "expired" and self.expires_at is None:
            raise ValueError("expired freshness requires expires_at")
        return self


def _minimal_valid_asset_contract() -> dict[str, Any]:
    canonical = CorpusAssetContractV1().model_dump(mode="json", by_alias=True)
    return {
        key: canonical[key]
        for key in ("schema", "lifecycle", "verification", "freshness", "authority")
    }



def _now_utc(now: datetime | None = None) -> datetime:
    value = now or datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _contract_error(exc: Exception, *, value: Any | None = None) -> AssetContractError:
    if isinstance(exc, ValidationError):
        issues: list[dict[str, Any]] = []
        for error in exc.errors():
            raw_loc = ["schema" if str(part) == "schema_id" else str(part) for part in error["loc"]]
            field = ".".join(raw_loc) or "asset_contract"
            message = str(error["msg"])
            issue_type = str(error.get("type") or "validation_error")
            if field == "asset_contract":
                if "superseded lifecycle requires superseded_by" in message:
                    field = "superseded_by"
                elif "superseded_by is only valid" in message:
                    field = "superseded_by"
                elif "requires verified_at" in message:
                    field = "verified_at"
                elif "requires verification_references" in message:
                    field = "verification_references"
                elif "unverified assets cannot claim" in message:
                    field = "verification"
                elif "authoritative assets must be verified" in message:
                    field = "authority"
                elif "expired freshness requires expires_at" in message:
                    field = "expires_at"
            if (
                " locator must " in message
                and field.rsplit(".", 1)[-1].isdigit()
            ):
                field = f"{field}.locator"

            issue: dict[str, Any] = {
                "field": field,
                "message": message,
                "type": issue_type,
            }
            allowed_key = field if field in _ASSET_CONTRACT_ALLOWED_VALUES else None
            if field.endswith(".type"):
                allowed_key = "reference.type"
            if allowed_key is not None:
                issue["allowed"] = list(_ASSET_CONTRACT_ALLOWED_VALUES[allowed_key])
            elif "revision_event locator must be a UUID" in message:
                issue["allowed"] = [
                    "UUID revision_event locator",
                    "type=external for Owner or human input",
                ]
            issues.append(issue)

        if isinstance(value, dict) and value.get("verification") in {"verified", "rejected"}:
            if not value.get("verification_references") and not any(
                issue.get("field") == "verification_references" for issue in issues
            ):
                issues.append(
                    {
                        "field": "verification_references",
                        "message": f"{value['verification']} verification requires verification_references",
                        "type": "value_error",
                    }
                )

        selected, _, omitted_issue_count = _bounded_asset_contract_issues(
            issues,
            fallback_message="Asset Contract validation failed",
        )
        summary = "; ".join(
            f"{issue['field']}: {issue['message']}" for issue in selected
        )
        if omitted_issue_count:
            summary += f"; … {omitted_issue_count} additional issue(s) omitted"
        return AssetContractError(
            f"Invalid Corpus Asset Contract v1: {summary}",
            issues=issues,
        )
    return _direct_asset_contract_error(
        f"Invalid Corpus Asset Contract v1: {exc}",
        field="asset_contract",
        issue_type="validation_error",
    )


def asset_contract_tool_schema() -> dict[str, Any]:
    """Compact model-facing projection of the canonical strict contract."""

    reference_item_schema = {
        "type": "object",
        "properties": {
            "type": {"type": "string", "enum": list(_ASSET_CONTRACT_ALLOWED_VALUES["reference.type"])},
            "locator": {"type": "string"},
            "label": {"type": "string"},
            "version": {"type": "string"},
        },
        "required": ["type", "locator"],
        "additionalProperties": False,
    }
    reference_array_schema = {
        "type": "array",
        "items": reference_item_schema,
        "maxItems": 100,
    }
    timestamp_schema = {"type": "string", "format": "date-time"}

    return {
        "type": "object",
        "properties": {
            "schema": {"type": "string", "enum": list(_ASSET_CONTRACT_ALLOWED_VALUES["schema"])},
            "lifecycle": {"type": "string", "enum": list(_ASSET_CONTRACT_ALLOWED_VALUES["lifecycle"])},
            "verification": {"type": "string", "enum": list(_ASSET_CONTRACT_ALLOWED_VALUES["verification"])},
            "freshness": {"type": "string", "enum": list(_ASSET_CONTRACT_ALLOWED_VALUES["freshness"])},
            "authority": {"type": "string", "enum": list(_ASSET_CONTRACT_ALLOWED_VALUES["authority"])},
            "lifecycle_reason": {"type": "string"},
            "verified_at": timestamp_schema,
            "review_due_at": timestamp_schema,
            "expires_at": timestamp_schema,
            "task_route": task_route_tool_schema(),
            "superseded_by": reference_item_schema,
            "source_references": reference_array_schema,
            "verification_references": reference_array_schema,
        },
        "additionalProperties": False,
        "description": (
            "References require type+locator; label/version optional. Locators: revision_event UUID; "
            "external Owner/human input; corpus_imprint corpus://UUID/UUID; corpus_path canonical; "
            "url HTTP(S); repository_path/test_command/live_audit literal. verified/rejected needs "
            "verification_references. Omit verified_at (auto) and lifecycle_changed_at (runtime)."
        ),
    }


def task_route_tool_schema() -> dict[str, Any]:
    """Inline bounded model input; no new tool or source-reference vocabulary."""
    schema = TaskRoute.model_json_schema()
    schema["properties"]["observation"] = {"anyOf": [TaskRouteObservation.model_json_schema(), {"type": "null"}]}
    schema.pop("$defs", None)
    def strip_defaults(value: Any) -> None:
        if isinstance(value, dict):
            value.pop("default", None)
            value.pop("title", None)
            for child in value.values():
                strip_defaults(child)
        elif isinstance(value, list):
            for child in value:
                strip_defaults(child)
    strip_defaults(schema)
    schema["properties"]["observation"]["anyOf"][0].pop("description", None)
    schema["description"] = (
        "No authority grant. Observations: source_references; decisions: verification_references."
    )
    return schema


def _reject_reference_value_aliases(value: dict[str, Any]) -> None:
    """Reject the plausible-but-invalid ``value`` key with one direct correction."""

    for field in ("superseded_by", "source_references", "verification_references"):
        raw = value.get(field)
        references = [raw] if field == "superseded_by" else raw
        if not isinstance(references, list):
            continue
        for index, reference in enumerate(references):
            if not isinstance(reference, dict) or "value" not in reference:
                continue
            issue_field = f"{field}.value" if field == "superseded_by" else f"{field}.{index}.value"
            raise _direct_asset_contract_error(
                "Invalid Corpus Asset Contract v1: reference objects use locator, not value",
                field=issue_field,
                issue_type="reference_locator_key",
                allowed=["locator"],
            )


def _validate_contract(value: Any) -> CorpusAssetContractV1:
    try:
        return CorpusAssetContractV1.model_validate(value)
    except (ValidationError, TypeError, ValueError) as exc:
        raise _contract_error(exc, value=value) from exc


def normalize_asset_contract(
    value: Any,
    *,
    previous: Any | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Merge a partial contract, enforce transitions, and return canonical JSON data.

    ``previous`` is used only when it is already a valid v1 contract. If a legacy
    malformed value exists, an explicit incoming contract is treated as a replacement
    so the caller can repair it without an out-of-band migration.
    """

    if not isinstance(value, dict):
        raise _direct_asset_contract_error(
            "Invalid Corpus Asset Contract v1: asset_contract must be an object",
            field="asset_contract",
            issue_type="object_type",
            allowed=["object"],
        )

    incoming = _clone_mapping(value, field="asset_contract")
    if "route_evidence_bindings" in incoming:
        previous_bindings = previous.get("route_evidence_bindings") if isinstance(previous, dict) else None
        if previous_bindings is None or incoming["route_evidence_bindings"] != previous_bindings:
            raise _direct_asset_contract_error(
                "route_evidence_bindings is runtime-managed",
                field="route_evidence_bindings", issue_type="runtime_managed_field", allowed=["omit field"],
            )
        incoming.pop("route_evidence_bindings")
    _reject_reference_value_aliases(incoming)
    if "references" in incoming:
        if (
            "source_references" in incoming
            and incoming["source_references"] != incoming["references"]
        ):
            raise _direct_asset_contract_error(
                "Invalid Corpus Asset Contract v1: references and source_references conflict; use source_references only",
                field="references",
                issue_type="alias_conflict",
                allowed=["source_references"],
            )
        incoming.setdefault("source_references", incoming["references"])
        incoming.pop("references", None)

    if "lifecycle_changed_at" in incoming:
        raise _direct_asset_contract_error(
            "Invalid Corpus Asset Contract v1: lifecycle_changed_at is runtime-managed and must be omitted",
            field="lifecycle_changed_at",
            issue_type="runtime_managed_field",
            allowed=["omit field"],
        )

    previous_model: CorpusAssetContractV1 | None = None
    if previous is not None:
        try:
            previous_model = _validate_contract(previous)
        except AssetContractError:
            previous_model = None

    merged = (
        previous_model.model_dump(mode="json", by_alias=True)
        if previous_model is not None
        else {}
    )
    if "task_route" in incoming and incoming["task_route"] is None:
        raise _direct_asset_contract_error(
            "task_route cannot be erased; quarantine/archive it or link a replacement",
            field="task_route", issue_type="route_erasure_not_allowed",
            allowed=["task_route object", "lifecycle quarantine/archive/superseded"],
        )
    merged.update(incoming)

    previous_lifecycle = previous_model.lifecycle if previous_model is not None else None
    requested_lifecycle = merged.get("lifecycle", "active")
    lifecycle_changed = previous_lifecycle is not None and requested_lifecycle != previous_lifecycle
    non_active_creation = previous_model is None and requested_lifecycle != "active"

    if lifecycle_changed:
        allowed = _ALLOWED_LIFECYCLE_TRANSITIONS.get(previous_lifecycle, frozenset())
        historically_superseded = (
            previous_model is not None
            and previous_model.superseded_by is not None
            and requested_lifecycle in {"active", "quarantined"}
        )
        if requested_lifecycle not in allowed or historically_superseded:
            raise _direct_asset_contract_error(
                "Invalid Corpus Asset Contract v1: lifecycle transition "
                f"{previous_lifecycle!r} -> {requested_lifecycle!r} is not allowed",
                field="lifecycle",
                issue_type="lifecycle_transition_not_allowed",
                allowed=sorted(allowed),
            )
    if lifecycle_changed or non_active_creation:
        reason = incoming.get("lifecycle_reason")
        if not isinstance(reason, str) or not reason.strip():
            raise _direct_asset_contract_error(
                "Invalid Corpus Asset Contract v1: lifecycle transition requires lifecycle_reason explicitly supplied by this mutation",
                field="lifecycle_reason",
                issue_type="required_for_lifecycle_transition",
                allowed=["non-empty string"],
            )
        merged["lifecycle_reason"] = reason.strip()
        merged["lifecycle_changed_at"] = _now_utc(now)

    requested_verification = merged.get("verification", "unverified")
    if requested_verification in {"verified", "rejected"} and merged.get("verified_at") is None:
        merged["verified_at"] = _now_utc(now)

    model = _validate_contract(merged)
    if previous_model is not None and model.task_route is not None:
        # Evidence belongs to the route AND its observed scope, not its display label.
        old_route = previous_model.task_route.model_dump(exclude={"selection"}) if previous_model.task_route else None
        new_route = model.task_route.model_dump(exclude={"selection"})
        if old_route != new_route and model.verification == "verified":
            old_evidence = {(ref.type, ref.locator, ref.version) for ref in previous_model.verification_references}
            new_evidence = {(ref.type, ref.locator, ref.version) for ref in model.verification_references}
            incoming_route = incoming.get("task_route")
            if (not isinstance(incoming_route, dict) or not incoming_route.get("observation")
                or "verification_references" not in incoming
                or not new_evidence or old_evidence.intersection(new_evidence)):
                raise _direct_asset_contract_error(
                    "changed task_route/scope cannot inherit verified evidence; supply explicit new observation and disjoint evidence or downgrade",
                    field="verification_references", issue_type="route_evidence_reuse",
                    allowed=["explicit new observation and disjoint verification_references", "verification=unverified"],
                )
            # A renewed verification must not retain the previous observation time.
            model = model.model_copy(update={"verified_at": _now_utc(now)})
    if model.task_route is not None or (previous_model is not None and (previous_model.verification_references or previous_model.route_evidence_bindings)):
        def subject(contract: CorpusAssetContractV1) -> str:
            if contract.task_route is None:
                return "non-route"
            value = contract.task_route.model_dump(exclude={"selection"})
            return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

        def reference_key(ref: AssetReference) -> str:
            return sha256(json.dumps([ref.type, ref.locator, ref.version], ensure_ascii=False).encode()).hexdigest()

        bindings = dict(previous_model.route_evidence_bindings) if previous_model else {}
        if previous_model:
            for ref in previous_model.verification_references:
                bindings.setdefault(reference_key(ref), subject(previous_model))
        if model.task_route is not None and model.verification == "verified":
            current_subject = subject(model)
            for ref in model.verification_references:
                key = reference_key(ref)
                if key in bindings and bindings[key] != current_subject:
                    raise _direct_asset_contract_error(
                        "evidence is bound to a different route/scope, including before downgrade",
                        field="verification_references", issue_type="route_evidence_rebinding",
                        allowed=["new scoped evidence", "verification=unverified"],
                    )
                bindings[key] = current_subject
        if len(bindings) > 256:
            raise _direct_asset_contract_error(
                "route evidence history full; create a replacement route",
                field="task_route", issue_type="route_evidence_history_limit", allowed=["replacement route"],
            )
        model = model.model_copy(update={"route_evidence_bindings": bindings})
    if (
        previous_model is not None
        and previous_model.superseded_by is not None
        and model.superseded_by != previous_model.superseded_by
    ):
        raise _direct_asset_contract_error(
            "Invalid Corpus Asset Contract v1: superseded_by is immutable once recorded",
            field="superseded_by",
            issue_type="immutable_field",
            allowed=["existing persisted reference"],
        )
    return model.model_dump(mode="json", by_alias=True)


def normalize_asset_contract_metadata(
    metadata: Any,
    *,
    previous_metadata: Any | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Canonicalize one metadata payload without rewriting contract-less legacy rows.

    If an update payload omits ``asset_contract``, an existing value is preserved
    byte-for-byte. This prevents unrelated path/tag metadata writes from dropping or
    opportunistically repairing epistemic state.
    """

    if not isinstance(metadata, dict):
        raise _direct_asset_contract_error(
            "Invalid Corpus Asset Contract v1: Corpus imprint_metadata must be an object",
            field="imprint_metadata",
            issue_type="object_type",
            allowed=["object"],
        )
    result = _clone_mapping(metadata)
    previous_dict = previous_metadata if isinstance(previous_metadata, dict) else {}

    if ASSET_CONTRACT_KEY not in result:
        if ASSET_CONTRACT_KEY in previous_dict:
            result[ASSET_CONTRACT_KEY] = _clone_mapping(
                {ASSET_CONTRACT_KEY: previous_dict[ASSET_CONTRACT_KEY]},
                field="previous_metadata",
            )[ASSET_CONTRACT_KEY]
        return result

    result[ASSET_CONTRACT_KEY] = normalize_asset_contract(
        result[ASSET_CONTRACT_KEY],
        previous=previous_dict.get(ASSET_CONTRACT_KEY),
        now=now,
    )
    return result


def prepare_create_imprint_data(imprint_data: Any, *, now: datetime | None = None) -> Any:
    """Return create schema data with canonical Asset Contract metadata."""

    metadata = normalize_asset_contract_metadata(
        getattr(imprint_data, "imprint_metadata", {}) or {},
        now=now,
    )
    return imprint_data.model_copy(update={"imprint_metadata": metadata})


def prepare_update_imprint_data(
    existing_imprint: Any,
    imprint_data: Any,
    *,
    asset_contract_explicit: bool | None = None,
    now: datetime | None = None,
) -> Any:
    """Canonicalize explicit Asset Contract input and preserve omitted legacy state.

    ``asset_contract_explicit=False`` is used by adapters that must carry a full
    metadata object for unrelated path/tag changes. In that case, a copied contract
    is treated as omitted and the persisted value is restored byte-for-byte.
    ``None`` retains the default schema behavior: presence inside incoming metadata
    means the caller explicitly supplied the contract.
    """

    if "imprint_metadata" not in getattr(imprint_data, "model_fields_set", set()):
        return imprint_data
    incoming_metadata = getattr(imprint_data, "imprint_metadata", None)
    if incoming_metadata is None:
        previous_metadata = getattr(existing_imprint, "imprint_metadata", None)
        if isinstance(previous_metadata, dict) and ASSET_CONTRACT_KEY in previous_metadata:
            return imprint_data.model_copy(update={"imprint_metadata": _clone_mapping(previous_metadata)})
        return imprint_data
    if not isinstance(incoming_metadata, dict):
        raise _direct_asset_contract_error(
            "Invalid Corpus Asset Contract v1: Corpus imprint_metadata must be an object",
            field="imprint_metadata",
            issue_type="object_type",
            allowed=["object"],
        )
    metadata_input = _clone_mapping(incoming_metadata)
    if asset_contract_explicit is False:
        metadata_input.pop(ASSET_CONTRACT_KEY, None)
    metadata = normalize_asset_contract_metadata(
        metadata_input,
        previous_metadata=getattr(existing_imprint, "imprint_metadata", {}) or {},
        now=now,
    )
    return imprint_data.model_copy(update={"imprint_metadata": metadata})


def read_asset_contract(metadata: Any) -> dict[str, Any] | None:
    """Return a canonical contract, ``None`` for missing, and fail on malformed data."""

    if not isinstance(metadata, dict) or ASSET_CONTRACT_KEY not in metadata:
        return None
    return _validate_contract(metadata[ASSET_CONTRACT_KEY]).model_dump(mode="json", by_alias=True)


def project_asset_contract(
    metadata: Any,
    *,
    include_references: bool = False,
) -> dict[str, Any] | None:
    """Return a bounded explicit-recall projection without hiding malformed state."""

    if not isinstance(metadata, dict) or ASSET_CONTRACT_KEY not in metadata:
        return None
    try:
        model = _validate_contract(metadata[ASSET_CONTRACT_KEY])
    except AssetContractError as exc:
        return {
            "status": "malformed",
            "schema": ASSET_CONTRACT_SCHEMA,
            "error": str(exc)[:1000],
        }

    canonical = model.model_dump(mode="json", by_alias=True)
    projected: dict[str, Any] = {
        "status": "valid",
        "schema": canonical.get("schema"),
        "lifecycle": canonical.get("lifecycle"),
        "verification": canonical.get("verification"),
        "freshness": canonical.get("freshness"),
        "authority": canonical.get("authority"),
    }
    if model.task_route is not None:
        projected["task_route"] = canonical["task_route"]
    for key in (
        "lifecycle_reason",
        "lifecycle_changed_at",
        "verified_at",
        "review_due_at",
        "expires_at",
        "superseded_by",
    ):
        if canonical.get(key) is not None:
            projected[key] = canonical[key]
    projected["source_reference_count"] = len(canonical.get("source_references") or [])
    projected["verification_reference_count"] = len(
        canonical.get("verification_references") or []
    )
    if include_references:
        projected["source_references"] = canonical.get("source_references") or []
        projected["verification_references"] = canonical.get("verification_references") or []
    return projected


def project_task_route(
    metadata: Any, *, now: datetime | None = None,
) -> dict[str, Any] | None:
    """Canonical route receipt for context consumers; VFS path stays caller-owned.

    Missing route returns None. Historical/malformed routes remain explicit recall
    data, but only admitted receipts may be used as defaults. No grants or body parsing.
    ``next_review_at`` is a cache deadline, not a substitute for content revision.
    """
    raw = metadata.get(ASSET_CONTRACT_KEY) if isinstance(metadata, dict) else None
    if not isinstance(raw, dict) or "task_route" not in raw:
        return None
    try:
        contract = _validate_contract(raw)
    except AssetContractError:
        return {"status": "malformed", "admitted": False}
    if contract.task_route is None:
        return None
    route = contract.task_route.model_dump(mode="json")
    deadlines = [value for value in (contract.review_due_at, contract.expires_at) if value is not None]
    return {
        "status": contract.task_route.selection,
        "admitted": is_asset_context_admitted(metadata, now=now),
        "route": route,
        "lifecycle": contract.lifecycle,
        "verification": contract.verification,
        "freshness": contract.freshness,
        "source_references": [ref.model_dump(mode="json") for ref in contract.source_references],
        "verification_references": [ref.model_dump(mode="json") for ref in contract.verification_references],
        "next_review_at": min(deadlines).isoformat() if deadlines else None,
        "grants_tools_or_spend": False,
    }


def is_asset_context_admitted(metadata: Any, *, now: datetime | None = None) -> bool:
    """Apply default-prompt admission without restricting deliberate search/read.

    Contract-less legacy rows retain existing behavior. Malformed contracts fail
    closed because ambiguous lifecycle state must not leak into default perception.
    """

    if not isinstance(metadata, dict) or ASSET_CONTRACT_KEY not in metadata:
        return True
    try:
        contract = _validate_contract(metadata[ASSET_CONTRACT_KEY])
    except AssetContractError:
        return False
    if contract.task_route is not None:
        # Strict method/default admission is opt-in, never a gate on personal memory.
        if contract.task_route.selection != "selected":
            return False
        if contract.verification == "rejected" or contract.freshness != "current":
            return False
        if contract.review_due_at is not None and contract.review_due_at <= _now_utc(now):
            return False
    if contract.lifecycle in _BLOCKED_CONTEXT_LIFECYCLES:
        return False
    if contract.freshness == "expired":
        return False
    if contract.expires_at is not None and contract.expires_at <= _now_utc(now):
        return False
    return True


__all__ = [
    "ASSET_CONTRACT_KEY",
    "ASSET_CONTRACT_SCHEMA",
    "AssetContractError",
    "AssetReference",
    "asset_contract_tool_schema",
    "CorpusAssetContractV1",
    "is_asset_context_admitted",
    "normalize_asset_contract",
    "normalize_asset_contract_metadata",
    "prepare_create_imprint_data",
    "prepare_update_imprint_data",
    "project_asset_contract",
    "project_task_route",
    "read_asset_contract",
]
