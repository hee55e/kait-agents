"""Validated, owner-scoped plan persistence for the native AI Manager.

This service deliberately reuses ``PlanningScope`` instead of introducing a
second planning table.  It owns the manager transaction boundary: planning may
persist an immutable proposal, but only ``apply`` may invoke a target mutator.
"""

from __future__ import annotations

import inspect
import logging
import math
from dataclasses import asdict, dataclass, is_dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any, Awaitable, Callable, Mapping
from uuid import UUID, uuid4

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from kait_os_main.core.common.canonical_json import CanonicalJsonError, canonical_json_bytes
from kait_os_main.core.common.content_digest import digest_hex, sha256_digest_of_bytes
from kait_os_main.core.common.secret_classifier import SecretClassifierError, first_secret_hit
from kait_os_main.db_models.planning_scope import PlanningScope

AI_MANAGER_PLAN_SCHEMA = "kait.ai-manager-plan.v1"
AI_MANAGER_PLAN_STORE_SCHEMA = "kait.ai-manager-plan-store.v1"
AI_MANAGER_RECEIPT_SCHEMA = "kait.ai-manager-apply-receipt.v1"
AI_MANAGER_WORKFLOW_SCHEMA = "kait.ai-manager-provision-workflow.v1"
AI_MANAGER_SCOPE_VERSION = "v1"
MAX_AI_MANAGER_WORKFLOWS = 50


logger = logging.getLogger(__name__)

StateLoader = Callable[[dict[str, Any]], Any | Awaitable[Any]]
ReadinessChecker = Callable[[dict[str, Any], Any], Any | Awaitable[Any]]
PlanMutator = Callable[[dict[str, Any]], Any | Awaitable[Any]]
OperationValidator = Callable[[dict[str, Any]], Any | Awaitable[Any]]
PostCommitProjection = Callable[[dict[str, Any]], Any | Awaitable[Any]]
RollbackCompensation = Callable[[], Any | Awaitable[Any]]
CommitCallback = Callable[[], Any | Awaitable[Any]]


class AIManagerPlanError(ValueError):
    """Base error for rejected manager plan operations."""


class AIManagerPlanNotFoundError(AIManagerPlanError):
    """The requested owner-scoped plan does not exist."""


class AIManagerPlanIdentityError(AIManagerPlanError):
    """The supplied identity/version/digest does not match stored authority."""


class AIManagerPlanOwnershipError(AIManagerPlanError):
    """The plan or target is outside the authenticated user's authority."""


class AIManagerPlanStaleError(AIManagerPlanError):
    """The authoritative state changed after planning."""


class AIManagerPlanReadinessError(AIManagerPlanError):
    """The operation is not ready to apply."""

    def __init__(self, issues: list[str]):
        self.issues = list(issues)
        super().__init__("AI Manager plan is not ready: " + "; ".join(self.issues))


class AIManagerWorkflowNotFoundError(AIManagerPlanError):
    """The requested owner-scoped workflow continuation does not exist."""


class AIManagerWorkflowIdentityError(AIManagerPlanIdentityError):
    """The workflow key was reused for a different canonical request."""


@dataclass(frozen=True)
class AIManagerApplyResult:
    """Apply response with the exact durable receipt and non-authoritative warnings."""

    receipt: dict[str, Any]
    replayed: bool
    warnings: tuple[str, ...] = ()



def _safe_post_commit_warning(value: Any) -> str | None:
    """Project callback diagnostics to a public-safe warning code only."""

    text = str(value or "").strip()
    if not text:
        return None
    code = text.split(":", 1)[0].strip().lower()
    if code.startswith("post_commit_") and all(
        character.isalnum() or character == "_" for character in code
    ):
        return code[:120]
    return "post_commit_projection_warning"


def ai_manager_scope_key(user_id: UUID | str) -> str:
    """Return the authenticated user-only AI Manager planning namespace."""

    return f"user:{_normalize_uuid_text(user_id)}::ai_manager::{AI_MANAGER_SCOPE_VERSION}"


def _normalize_uuid_text(value: UUID | str) -> str:
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError, AttributeError) as exc:
        raise AIManagerPlanOwnershipError("A valid authenticated user_id is required") from exc


def _canonical_value(value: Any) -> Any:
    """Convert supported values into a deterministic JSON-compatible tree."""

    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Enum):
        return _canonical_value(value.value)
    if isinstance(value, datetime):
        normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return normalized.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise AIManagerPlanError("Non-finite floats are not valid plan values")
        return value
    if isinstance(value, BaseModel):
        return _canonical_value(value.model_dump(mode="json", exclude_none=False))
    if is_dataclass(value):
        return _canonical_value(asdict(value))
    if isinstance(value, Mapping):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            text_key = str(key)
            if text_key in normalized:
                raise AIManagerPlanError(f"Canonical key collision: {text_key!r}")
            normalized[text_key] = _canonical_value(item)
        return {key: normalized[key] for key in sorted(normalized)}
    if isinstance(value, (list, tuple)):
        return [_canonical_value(item) for item in value]
    if isinstance(value, (set, frozenset)):
        items = [_canonical_value(item) for item in value]
        return sorted(items, key=canonical_json)
    raise AIManagerPlanError(f"Unsupported plan value type: {type(value).__name__}")


def _plan_canonical_bytes(value: object) -> bytes:
    """Plan values converted by ``_canonical_value``, serialized by the shared owner."""

    try:
        return canonical_json_bytes(_canonical_value(value))
    except CanonicalJsonError as exc:
        raise AIManagerPlanError(f"Plan value is not canonical JSON: {exc}") from exc


def canonical_json(value: Any) -> str:
    """Serialize a value with stable ordering and representation."""

    return _plan_canonical_bytes(value).decode("utf-8")


def canonical_digest(value: Any) -> str:
    """Return the bare-hex SHA-256 digest stored in plans, receipts and workflows."""

    return digest_hex(sha256_digest_of_bytes(_plan_canonical_bytes(value)))


def state_fingerprint(state: Any) -> str:
    """Return the stable fingerprint stored and revalidated by apply."""

    return canonical_digest({"state": state})


def credential_mutation_path(value: object) -> str | None:
    """Dotted path of the first credential in a manager payload, else ``None``.

    The decision belongs to ``core.common.secret_classifier``: a secret-named key
    (placeholder values included), a credential-shaped string, a URL carrying
    userinfo or credential parameters, or a raw string under an opaque
    pass-through key such as ``headers``. List indices appear as numbers.
    A payload the classifier cannot walk (nesting deeper than its limit) cannot
    be shown credential-free, so it fails closed: the path where the walk
    stopped is returned with the reason.
    """

    try:
        hit = first_secret_hit(value)
    except SecretClassifierError as exc:
        where = ".".join(token.replace("~1", "/").replace("~0", "~") for token in exc.pointer.split("/")[1:])
        return f"{where or '<root>'} ({exc.code})"
    return ".".join(str(token) for token in hit.path) if hit is not None else None


def validate_manager_operation(user_id: UUID | str, operation: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize manager intent and enforce non-negotiable authority rules.

    Delete and credential mutation are intentionally outside this workstream.
    Processor updates are single-target operations; a batch must contain one
    explicit ``processor_id`` on every child operation.
    """

    owner_user_id = _normalize_uuid_text(user_id)
    normalized = _canonical_value(operation)
    if not isinstance(normalized, dict):
        raise AIManagerPlanError("operation must be an object")

    action = str(normalized.get("action") or "").strip().lower()
    if not action:
        raise AIManagerPlanError("operation.action is required")
    if action == "delete" or action.startswith("delete_") or action.endswith("_delete"):
        raise AIManagerPlanError("Delete operations are excluded from the native AI Manager")

    requested_owner = normalized.get("target_user_id", owner_user_id)
    if _normalize_uuid_text(requested_owner) != owner_user_id:
        raise AIManagerPlanOwnershipError("AI Manager targets must belong to the authenticated user")
    normalized["target_user_id"] = owner_user_id

    credential_path = credential_mutation_path(normalized)
    if credential_path:
        raise AIManagerPlanError(f"Credential mutation is excluded: {credential_path}")

    children = normalized.get("operations")
    if children is not None:
        if not isinstance(children, list) or not children:
            raise AIManagerPlanError("operations must be a non-empty list")
        normalized["operations"] = [validate_manager_operation(owner_user_id, child) for child in children]

    is_processor_update = action in {"update_processor", "processor_update"}
    if is_processor_update:
        if normalized.get("processor_ids") is not None:
            raise AIManagerPlanError("Use one explicit processor_id per processor update operation")
        target = normalized.get("target") if isinstance(normalized.get("target"), dict) else {}
        processor_id = normalized.get("processor_id") or target.get("processor_id")
        if not processor_id:
            raise AIManagerPlanError("processor_id is required for processor updates")
        try:
            normalized["processor_id"] = str(UUID(str(processor_id)))
        except (TypeError, ValueError, AttributeError) as exc:
            raise AIManagerPlanError("processor_id must be a valid UUID") from exc

    return _canonical_value(normalized)


def build_scope_lock_statement(user_id: UUID | str):
    """Build the mandatory owner-filtered SQLAlchemy row-lock statement."""

    owner_uuid = UUID(_normalize_uuid_text(user_id))
    scope_key = ai_manager_scope_key(owner_uuid)
    return (
        select(PlanningScope)
        .where(PlanningScope.scope_key == scope_key, PlanningScope.user_id == owner_uuid)
        .with_for_update()
    )


def _empty_store() -> dict[str, Any]:
    return {
        "schema": AI_MANAGER_PLAN_STORE_SCHEMA,
        "next_version": 0,
        "active_plan": None,
        "plans": {},
        "receipts": {},
        "workflows": {},
    }


def _normalize_store(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("schema") != AI_MANAGER_PLAN_STORE_SCHEMA:
        return _empty_store()
    receipts = value.get("receipts") if isinstance(value.get("receipts"), dict) else {}
    workflows = value.get("workflows") if isinstance(value.get("workflows"), dict) else {}
    active_plan = value.get("active_plan") if isinstance(value.get("active_plan"), dict) else None
    plans = dict(value.get("plans") or {}) if isinstance(value.get("plans"), dict) else {}
    # Migrate existing singleton scopes without invalidating issued plan handles.
    if active_plan and active_plan.get("status") == "planned":
        plans[str(active_plan.get("plan_id"))] = active_plan
    try:
        next_version = max(0, int(value.get("next_version", 0)))
    except (TypeError, ValueError):
        next_version = 0
    return {
        "schema": AI_MANAGER_PLAN_STORE_SCHEMA,
        "next_version": next_version,
        "active_plan": _canonical_value(active_plan) if active_plan else None,
        "plans": _canonical_value(plans),
        "receipts": _canonical_value(receipts),
        "workflows": _canonical_value(workflows),
    }


def _plan_unsigned_fields(plan: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema": plan.get("schema"),
        "plan_id": plan.get("plan_id"),
        "version": plan.get("version"),
        "scope_key": plan.get("scope_key"),
        "owner_user_id": plan.get("owner_user_id"),
        "operation": plan.get("operation"),
        "state_fingerprint": plan.get("state_fingerprint"),
        "readiness": plan.get("readiness"),
    }


def _verify_stored_plan_digest(plan: Mapping[str, Any]) -> None:
    stored_digest = str(plan.get("digest") or "")
    if not stored_digest or stored_digest != canonical_digest(_plan_unsigned_fields(plan)):
        raise AIManagerPlanIdentityError("Stored plan digest does not match its signed content")


def _normalize_readiness(value: Any) -> dict[str, Any]:
    if value is None or value is True:
        return {"ready": True, "issues": []}
    if value is False:
        return {"ready": False, "issues": ["readiness check returned false"]}
    if isinstance(value, str):
        return {"ready": False, "issues": [value]}
    if isinstance(value, (list, tuple, set, frozenset)):
        issues = [str(item) for item in value if str(item).strip()]
        return {"ready": not issues, "issues": issues}
    if isinstance(value, Mapping):
        issues_value = value.get("issues", [])
        if isinstance(issues_value, str):
            issues = [issues_value]
        elif isinstance(issues_value, (list, tuple, set, frozenset)):
            issues = [str(item) for item in issues_value if str(item).strip()]
        else:
            issues = []
        ready = bool(value.get("ready", not issues))
        normalized = _canonical_value(value)
        normalized["ready"] = ready
        normalized["issues"] = issues
        return normalized
    raise AIManagerPlanError("Unsupported readiness result")


async def _resolve(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


class AIManagerPlanStore:
    """Owner-scoped validated plan store and apply-once transaction coordinator."""

    def __init__(self, db: Any):
        self.db = db

    async def _lock_scope(self, user_id: UUID | str, *, create: bool) -> PlanningScope | None:
        owner_uuid = UUID(_normalize_uuid_text(user_id))
        statement = build_scope_lock_statement(owner_uuid)
        result = await self.db.execute(statement)
        scope = result.scalar_one_or_none()
        if scope is not None or not create:
            return scope

        scope = PlanningScope(
            scope_key=ai_manager_scope_key(owner_uuid),
            user_id=owner_uuid,
            session_id=None,
            ai_instance_id=None,
            execution_id=None,
            plan_data=_empty_store(),
        )
        self.db.add(scope)
        try:
            await self.db.flush()
            return scope
        except IntegrityError:
            # This service owns its transaction.  A concurrent first writer may
            # have inserted the namespace; restart and acquire that row lock.
            await self.db.rollback()
            result = await self.db.execute(statement)
            return result.scalar_one_or_none()

    @staticmethod
    def _assign_store(scope: PlanningScope, store: dict[str, Any]) -> None:
        scope.plan_data = _canonical_value(store)

    async def plan(
        self,
        *,
        user_id: UUID | str,
        operation: Mapping[str, Any],
        load_state: StateLoader,
        check_readiness: ReadinessChecker,
    ) -> dict[str, Any]:
        """Validate and persist a proposal without invoking any target mutation."""

        owner_user_id = _normalize_uuid_text(user_id)
        normalized_operation = validate_manager_operation(owner_user_id, operation)
        current_state = await _resolve(load_state(_canonical_value(normalized_operation)))
        fingerprint = state_fingerprint(current_state)
        readiness = _normalize_readiness(await _resolve(check_readiness(normalized_operation, current_state)))
        if not readiness.get("ready"):
            raise AIManagerPlanReadinessError(list(readiness.get("issues") or []))

        try:
            scope = await self._lock_scope(owner_user_id, create=True)
            if scope is None:
                raise AIManagerPlanOwnershipError("Unable to acquire the authenticated user's manager scope")
            store = _normalize_store(scope.plan_data)
            for active in store["plans"].values():
                if not isinstance(active, dict) or active.get("status") != "planned":
                    continue
                _verify_stored_plan_digest(active)
                if (
                    active.get("owner_user_id") == owner_user_id
                    and active.get("scope_key") == ai_manager_scope_key(owner_user_id)
                    and active.get("operation") == normalized_operation
                    and active.get("state_fingerprint") == fingerprint
                    and active.get("readiness") == readiness
                ):
                    await self.db.commit()
                    return _canonical_value(active)
            # Never silently evict a still-valid issued handle under concurrency.
            if len(store["plans"]) >= 100:
                raise AIManagerPlanError("Pending AI Manager plan capacity reached; apply existing plans first")

            version = int(store.get("next_version", 0)) + 1
            plan: dict[str, Any] = {
                "schema": AI_MANAGER_PLAN_SCHEMA,
                "plan_id": str(uuid4()),
                "version": version,
                "scope_key": ai_manager_scope_key(owner_user_id),
                "owner_user_id": owner_user_id,
                "operation": normalized_operation,
                "state_fingerprint": fingerprint,
                "readiness": readiness,
                "status": "planned",
                "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            }
            plan["digest"] = canonical_digest(_plan_unsigned_fields(plan))
            store["next_version"] = version
            store["plans"][plan["plan_id"]] = plan
            store["active_plan"] = plan
            self._assign_store(scope, store)
            await self.db.flush()
            await self.db.commit()
            return _canonical_value(plan)
        except Exception:
            await self.db.rollback()
            raise

    async def read_applied_receipt(
        self, *, user_id: UUID | str, plan_id: UUID | str, version: int, digest: str,
    ) -> dict[str, Any]:
        """Read one owner-scoped committed receipt without claiming or applying a plan."""
        owner = _normalize_uuid_text(user_id)
        requested_id = str(UUID(str(plan_id)))
        result = await self.db.execute(select(PlanningScope).where(
            PlanningScope.scope_key == ai_manager_scope_key(owner),
            PlanningScope.user_id == UUID(owner),
        ))
        scope = result.scalar_one_or_none()
        receipt = _normalize_store(scope.plan_data)["receipts"].get(requested_id) if scope is not None else None
        if not isinstance(receipt, dict):
            raise AIManagerPlanNotFoundError("The requested AI Manager plan has no applied receipt")
        self._validate_receipt_identity(receipt, owner_user_id=owner, plan_id=requested_id,
                                        version=version, digest=digest)
        return _canonical_value(receipt)

    async def apply(
        self,
        *,
        user_id: UUID | str,
        plan_id: UUID | str,
        version: int,
        digest: str,
        load_state: StateLoader,
        check_readiness: ReadinessChecker,
        mutate: PlanMutator,
        validate_operation: OperationValidator | None = None,
        post_commit: PostCommitProjection | None = None,
        compensate_rollback: RollbackCompensation | None = None,
        mark_committed: CommitCallback | None = None,
    ) -> AIManagerApplyResult:
        """Apply once under a row lock; persist the receipt with target mutation."""

        owner_user_id = _normalize_uuid_text(user_id)
        requested_plan_id = str(UUID(str(plan_id)))
        requested_version = int(version)
        requested_digest = str(digest)

        try:
            scope = await self._lock_scope(owner_user_id, create=False)
            if scope is None:
                raise AIManagerPlanNotFoundError("No AI Manager plan exists for this user")
            if _normalize_uuid_text(scope.user_id) != owner_user_id:
                raise AIManagerPlanOwnershipError("Planning scope is owned by another user")

            store = _normalize_store(scope.plan_data)
            receipts = store.get("receipts", {})
            replay = receipts.get(requested_plan_id) if isinstance(receipts, dict) else None
            if isinstance(replay, dict):
                self._validate_receipt_identity(
                    replay,
                    owner_user_id=owner_user_id,
                    plan_id=requested_plan_id,
                    version=requested_version,
                    digest=requested_digest,
                )
                replay_operation = replay.get("operation")
                if validate_operation is not None:
                    if not isinstance(replay_operation, dict):
                        raise AIManagerPlanIdentityError(
                            "Stored receipt does not contain the persisted operation required for policy revalidation"
                        )
                    await _resolve(validate_operation(_canonical_value(replay_operation)))
                await self.db.commit()
                return AIManagerApplyResult(receipt=_canonical_value(replay), replayed=True)

            plan = store["plans"].get(requested_plan_id)
            if not isinstance(plan, dict):
                raise AIManagerPlanNotFoundError("The requested AI Manager plan is not active")
            self._validate_plan_identity(
                plan,
                owner_user_id=owner_user_id,
                plan_id=requested_plan_id,
                version=requested_version,
                digest=requested_digest,
            )
            if validate_operation is not None:
                await _resolve(validate_operation(_canonical_value(plan["operation"])))

            current_state = await _resolve(load_state(_canonical_value(plan["operation"])))
            current_fingerprint = state_fingerprint(current_state)
            if current_fingerprint != plan.get("state_fingerprint"):
                raise AIManagerPlanStaleError("Authoritative state changed after this plan was validated")

            readiness = _normalize_readiness(await _resolve(check_readiness(plan["operation"], current_state)))
            if not readiness.get("ready"):
                raise AIManagerPlanReadinessError(list(readiness.get("issues") or []))

            mutation_result = _canonical_value(await _resolve(mutate(_canonical_value(plan["operation"]))))
            receipt = {
                "schema": AI_MANAGER_RECEIPT_SCHEMA,
                "plan_id": requested_plan_id,
                "version": requested_version,
                "digest": requested_digest,
                "owner_user_id": owner_user_id,
                "scope_key": ai_manager_scope_key(owner_user_id),
                "applied_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "operation": _canonical_value(plan["operation"]),
                "result": mutation_result,
            }
            store["receipts"][requested_plan_id] = receipt
            store["plans"].pop(requested_plan_id, None)
            plan["status"] = "applied"
            plan["receipt_plan_id"] = requested_plan_id
            if (store.get("active_plan") or {}).get("plan_id") == requested_plan_id:
                store["active_plan"] = plan
            self._assign_store(scope, store)
            await self.db.flush()
            await self.db.commit()
        except Exception as original_error:
            await self.db.rollback()
            if compensate_rollback is not None:
                try:
                    await _resolve(compensate_rollback())
                except Exception:
                    raise AIManagerPlanError(
                        "AI Manager apply failed and rollback compensation could not be completed"
                    ) from original_error
            raise

        if mark_committed is not None:
            try:
                await _resolve(mark_committed())
            except Exception:
                # This callback only releases compensation bookkeeping after the
                # authoritative commit. It must not change mutation truth.
                logger.warning(
                    "AI Manager committed-mutation bookkeeping cleanup failed",
                    exc_info=True,
                )

        warnings: list[str] = []
        if post_commit is not None:
            try:
                projection_result = await _resolve(post_commit(_canonical_value(receipt)))
                raw_warnings = (
                    [projection_result]
                    if isinstance(projection_result, str)
                    else list(projection_result)
                    if isinstance(projection_result, (list, tuple, set, frozenset))
                    else []
                )
                warnings.extend(
                    warning
                    for warning in (_safe_post_commit_warning(item) for item in raw_warnings)
                    if warning is not None
                )
            except Exception:  # authoritative commit must not be rolled back
                logger.warning(
                    "AI Manager post-commit projection failed after authoritative commit",
                    exc_info=True,
                )
                warnings.append("post_commit_projection_failed")

        return AIManagerApplyResult(
            receipt=_canonical_value(receipt),
            replayed=False,
            warnings=tuple(dict.fromkeys(warnings))[:20],
        )

    async def get_or_create_workflow(
        self,
        *,
        user_id: UUID | str,
        idempotency_key: str,
        request_digest: str,
        operation: Mapping[str, Any],
        verification: Mapping[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        """Persist or replay one bounded provision workflow identity."""

        owner_user_id = _normalize_uuid_text(user_id)
        normalized_key = str(idempotency_key or "").strip()
        if not normalized_key or len(normalized_key) > 160:
            raise AIManagerWorkflowIdentityError("idempotency_key must contain 1 to 160 characters")
        normalized_digest = str(request_digest or "").strip()
        if not normalized_digest:
            raise AIManagerWorkflowIdentityError("request_digest is required")
        normalized_operation = validate_manager_operation(owner_user_id, operation)
        normalized_verification = _canonical_value(verification)

        try:
            scope = await self._lock_scope(owner_user_id, create=True)
            if scope is None:
                raise AIManagerPlanOwnershipError("Unable to acquire the authenticated user's manager scope")
            store = _normalize_store(scope.plan_data)
            workflows = store.setdefault("workflows", {})
            existing = workflows.get(normalized_key)
            if isinstance(existing, dict):
                if existing.get("request_digest") != normalized_digest:
                    raise AIManagerWorkflowIdentityError(
                        "idempotency_key is already bound to a different canonical provision request"
                    )
                await self.db.commit()
                return _canonical_value(existing), True

            created_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            workflow = {
                "schema": AI_MANAGER_WORKFLOW_SCHEMA,
                "idempotency_key": normalized_key,
                "request_digest": normalized_digest,
                "owner_user_id": owner_user_id,
                "scope_key": ai_manager_scope_key(owner_user_id),
                "operation": normalized_operation,
                "verification": normalized_verification,
                "stage": "accepted",
                "mutation_state": "not_applied",
                "verification_state": "not_started",
                "apply_replayed": False,
                "smoke_identities": [],
                "created_at": created_at,
                "updated_at": created_at,
            }
            workflows[normalized_key] = workflow
            if len(workflows) > MAX_AI_MANAGER_WORKFLOWS:
                evictable = sorted(
                    (
                        (str(item.get("updated_at") or ""), key)
                        for key, item in workflows.items()
                        if key != normalized_key
                        and isinstance(item, dict)
                        and item.get("stage") == "verified"
                    )
                )
                while len(workflows) > MAX_AI_MANAGER_WORKFLOWS and evictable:
                    _updated_at, key = evictable.pop(0)
                    workflows.pop(key, None)
                if len(workflows) > MAX_AI_MANAGER_WORKFLOWS:
                    workflows.pop(normalized_key, None)
                    raise AIManagerWorkflowIdentityError(
                        "AI Manager workflow capacity is occupied by active continuations"
                    )
            self._assign_store(scope, store)
            await self.db.flush()
            await self.db.commit()
            return _canonical_value(workflow), False
        except Exception:
            await self.db.rollback()
            raise

    async def load_workflow(
        self,
        *,
        user_id: UUID | str,
        idempotency_key: str,
        request_digest: str,
    ) -> dict[str, Any]:
        """Load an owner-scoped workflow continuation with a required digest guard."""

        owner_user_id = _normalize_uuid_text(user_id)
        normalized_key = str(idempotency_key or "").strip()
        normalized_digest = str(request_digest or "").strip()
        if not normalized_digest:
            raise AIManagerWorkflowIdentityError("request_digest is required")
        try:
            scope = await self._lock_scope(owner_user_id, create=False)
            if scope is None:
                raise AIManagerWorkflowNotFoundError("No AI Manager workflow exists for this user")
            store = _normalize_store(scope.plan_data)
            workflow = store.get("workflows", {}).get(normalized_key)
            if not isinstance(workflow, dict):
                raise AIManagerWorkflowNotFoundError("The requested AI Manager workflow does not exist")
            if workflow.get("request_digest") != normalized_digest:
                raise AIManagerWorkflowIdentityError(
                    "idempotency_key is bound to a different canonical provision request"
                )
            await self.db.commit()
            return _canonical_value(workflow)
        except Exception:
            await self.db.rollback()
            raise

    async def claim_workflow_verification(
        self,
        *,
        user_id: UUID | str,
        idempotency_key: str,
        request_digest: str,
        lease_seconds: int = 300,
    ) -> tuple[dict[str, Any], bool]:
        """Claim one verification attempt without duplicating concurrent smokes."""

        owner_user_id = _normalize_uuid_text(user_id)
        normalized_key = str(idempotency_key or "").strip()
        now = datetime.now(UTC)
        try:
            scope = await self._lock_scope(owner_user_id, create=False)
            if scope is None:
                raise AIManagerWorkflowNotFoundError("No AI Manager workflow exists for this user")
            store = _normalize_store(scope.plan_data)
            workflows = store.get("workflows", {})
            workflow = workflows.get(normalized_key) if isinstance(workflows, dict) else None
            if not isinstance(workflow, dict):
                raise AIManagerWorkflowNotFoundError("The requested AI Manager workflow does not exist")
            if workflow.get("request_digest") != str(request_digest):
                raise AIManagerWorkflowIdentityError(
                    "idempotency_key is bound to a different canonical provision request"
                )
            if workflow.get("mutation_state") != "applied":
                raise AIManagerWorkflowIdentityError(
                    "Verification cannot start before the canonical mutation is applied"
                )
            state = str(workflow.get("verification_state") or "not_started")
            if state == "passed":
                await self.db.commit()
                return _canonical_value(workflow), False
            if state == "running":
                raw_started = str(workflow.get("verification_started_at") or workflow.get("updated_at") or "")
                try:
                    started = datetime.fromisoformat(raw_started.replace("Z", "+00:00"))
                except ValueError:
                    started = now - timedelta(seconds=max(1, int(lease_seconds)) + 1)
                if now - started < timedelta(seconds=max(1, int(lease_seconds))):
                    await self.db.commit()
                    return _canonical_value(workflow), False

            updated = dict(workflow)
            timestamp = now.isoformat().replace("+00:00", "Z")
            updated.update(
                {
                    "stage": "verifying",
                    "verification_state": "running",
                    "verification_started_at": timestamp,
                    "verification_attempt": int(workflow.get("verification_attempt") or 0) + 1,
                    "updated_at": timestamp,
                }
            )
            workflows[normalized_key] = updated
            store["workflows"] = workflows
            self._assign_store(scope, store)
            await self.db.flush()
            await self.db.commit()
            return _canonical_value(updated), True
        except Exception:
            await self.db.rollback()
            raise

    async def update_workflow(
        self,
        *,
        user_id: UUID | str,
        idempotency_key: str,
        request_digest: str,
        patch: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Apply one fail-closed durable stage patch to a provision workflow."""

        owner_user_id = _normalize_uuid_text(user_id)
        normalized_key = str(idempotency_key or "").strip()
        allowed_fields = {
            "stage",
            "mutation_state",
            "verification_state",
            "plan",
            "receipt",
            "verification_result",
            "failure",
            "warnings",
            "apply_replayed",
            "smoke_identities",
        }
        unexpected = sorted(set(patch) - allowed_fields)
        if unexpected:
            raise AIManagerWorkflowIdentityError(
                "Unexpected workflow patch fields: " + ", ".join(str(item) for item in unexpected)
            )

        try:
            scope = await self._lock_scope(owner_user_id, create=False)
            if scope is None:
                raise AIManagerWorkflowNotFoundError("No AI Manager workflow exists for this user")
            store = _normalize_store(scope.plan_data)
            workflows = store.get("workflows", {})
            workflow = workflows.get(normalized_key) if isinstance(workflows, dict) else None
            if not isinstance(workflow, dict):
                raise AIManagerWorkflowNotFoundError("The requested AI Manager workflow does not exist")
            if workflow.get("request_digest") != str(request_digest):
                raise AIManagerWorkflowIdentityError(
                    "idempotency_key is bound to a different canonical provision request"
                )
            updated = dict(workflow)
            updated.update(_canonical_value(patch))
            updated["updated_at"] = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            workflows[normalized_key] = updated
            store["workflows"] = workflows
            self._assign_store(scope, store)
            await self.db.flush()
            await self.db.commit()
            return _canonical_value(updated)
        except Exception:
            await self.db.rollback()
            raise

    @staticmethod
    def _validate_plan_identity(
        plan: Mapping[str, Any],
        *,
        owner_user_id: str,
        plan_id: str,
        version: int,
        digest: str,
    ) -> None:
        if plan.get("owner_user_id") != owner_user_id or plan.get("scope_key") != ai_manager_scope_key(owner_user_id):
            raise AIManagerPlanOwnershipError("Plan ownership does not match the authenticated user")
        _verify_stored_plan_digest(plan)
        if str(plan.get("plan_id")) != plan_id:
            raise AIManagerPlanIdentityError("plan_id does not match the active plan")
        if int(plan.get("version", -1)) != version:
            raise AIManagerPlanIdentityError("plan version does not match the active plan")
        if str(plan.get("digest") or "") != digest:
            raise AIManagerPlanIdentityError("plan digest does not match the active plan")

    @staticmethod
    def _validate_receipt_identity(
        receipt: Mapping[str, Any],
        *,
        owner_user_id: str,
        plan_id: str,
        version: int,
        digest: str,
    ) -> None:
        if receipt.get("owner_user_id") != owner_user_id or receipt.get("scope_key") != ai_manager_scope_key(owner_user_id):
            raise AIManagerPlanOwnershipError("Receipt ownership does not match the authenticated user")
        if str(receipt.get("plan_id")) != plan_id:
            raise AIManagerPlanIdentityError("receipt plan_id mismatch")
        if int(receipt.get("version", -1)) != version:
            raise AIManagerPlanIdentityError("receipt version mismatch")
        if str(receipt.get("digest") or "") != digest:
            raise AIManagerPlanIdentityError("receipt digest mismatch")


__all__ = [
    "AI_MANAGER_PLAN_SCHEMA",
    "AI_MANAGER_PLAN_STORE_SCHEMA",
    "AI_MANAGER_RECEIPT_SCHEMA",
    "AI_MANAGER_WORKFLOW_SCHEMA",
    "AIManagerApplyResult",
    "AIManagerPlanError",
    "AIManagerPlanIdentityError",
    "AIManagerPlanNotFoundError",
    "AIManagerPlanOwnershipError",
    "AIManagerPlanReadinessError",
    "AIManagerPlanStaleError",
    "AIManagerPlanStore",
    "AIManagerWorkflowIdentityError",
    "AIManagerWorkflowNotFoundError",
    "ai_manager_scope_key",
    "build_scope_lock_statement",
    "canonical_digest",
    "canonical_json",
    "state_fingerprint",
    "validate_manager_operation",
]
