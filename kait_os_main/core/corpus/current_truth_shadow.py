"""Non-authoritative shadow observation for Current Truth Resolver v1.

This module does not integrate with prompt assembly or answer selection.  It owns
only two read-only mechanics:

1. combine an explicit upstream claim projection with scoped durable-row identity
   and Asset Contract evidence without interpreting free-form content; and
2. run the resolver on cloned inputs and return a privacy-bounded observation
   receipt containing no claim text, raw values, paths, or identifiers.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from kait_os_main.core.corpus.asset_contract import (
    ASSET_CONTRACT_KEY,
    AssetContractError,
    CorpusAssetContractV1,
)
from kait_os_main.core.corpus.current_truth_resolver import resolve_current_truth
from kait_os_main.utils.json_utils import OwnedSnapshotCloneError, clone_owned_snapshot

CURRENT_TRUTH_CLAIM_SCHEMA = "kait.current_truth.claim_projection.v1"
SHADOW_RECEIPT_SCHEMA = "kait.current_truth_resolver.shadow_receipt.v1"
MAX_SHADOW_CLAIMS = 100
MAX_SHADOW_INPUT_IMPRINTS = 500
MAX_SHADOW_PROJECTIONS = 500
MAX_SHADOW_REASON_CODES = 32
MAX_CLAIM_VALUE_BYTES = 4096
MAX_SHADOW_INPUT_BYTES = 262_144
MAX_SHADOW_IDENTIFIER_LENGTH = 200
_SAFE_REASON_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,95}$")
_ALLOWED_REASON_CODES = frozenset(
    {
        "ASSERTION_MALFORMED",
        "CLAIM_NOT_YET_VALID",
        "CLAIM_NO_LONGER_VALID",
        "CLAIM_TIME_MALFORMED",
        "EQUAL_AUTHORITY_CURRENT_CONFLICT",
        "EXPIRES_AT_ELAPSED",
        "FRESHNESS_EXPIRED",
        "FRESHNESS_STALE",
        "FRESHNESS_UNKNOWN",
        "LIFECYCLE_ARCHIVED",
        "LIFECYCLE_QUARANTINED",
        "LIFECYCLE_SUPERSEDED",
        "LOWER_AUTHORITY_SHADOWED",
        "MALFORMED_ASSET_CONTRACT",
        "NO_ADMISSIBLE_CURRENT_EVIDENCE",
        "PREDICATE_MISMATCH",
        "SCOPE_MALFORMED",
        "SCOPE_MISMATCH",
        "SUBJECT_MISMATCH",
        "SUPERSESSION_ASSERTION_MALFORMED",
        "SUPERSESSION_CYCLE",
        "SUPERSESSION_PREDICATE_MISMATCH",
        "SUPERSESSION_REFERENCE_UNSUPPORTED",
        "SUPERSESSION_SCOPE_MISMATCH",
        "SUPERSESSION_SUBJECT_MISMATCH",
        "SUPERSESSION_TARGET_AMBIGUOUS",
        "SUPERSESSION_TARGET_MISSING",
        "SUPERSESSION_TERMINAL_NOT_CURRENT",
        "VALID_FROM_MALFORMED",
        "VALID_TO_MALFORMED",
        "VERIFICATION_REJECTED",
        "VERIFICATION_UNVERIFIED",
    }
)

CurrentTruthClaimKind = Literal[
    "fact",
    "decision",
    "hypothesis",
    "observation",
    "historical_record",
]
CurrentTruthLanguage = Literal["en", "ko", "mixed", "und"]
_TRUTH_BEARING_KINDS = frozenset({"fact", "decision"})


class CurrentTruthClaimMetadataV1(BaseModel):
    """Explicit structured claim metadata; free-form Corpus content is not parsed."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=True)

    schema_id: Literal[CURRENT_TRUTH_CLAIM_SCHEMA] = Field(
        default=CURRENT_TRUTH_CLAIM_SCHEMA,
        alias="schema",
    )
    claim_kind: CurrentTruthClaimKind
    subject: str = Field(min_length=1, max_length=500)
    predicate: str = Field(min_length=1, max_length=500)
    object_value: Any = Field(alias="object")
    canonical_object: Any | None = None
    language: CurrentTruthLanguage = "und"
    valid_from: AwareDatetime
    valid_to: AwareDatetime | None = None

    @field_validator("object_value", "canonical_object")
    @classmethod
    def validate_json_value(cls, value: Any) -> Any:
        if value is None:
            return value
        try:
            payload = _strict_json_bytes(value)
        except (TypeError, ValueError, OverflowError, RecursionError) as exc:
            raise ValueError("claim values must be finite JSON-compatible data") from exc
        if len(payload) > MAX_CLAIM_VALUE_BYTES:
            raise ValueError("claim value exceeds the bounded shadow projection limit")
        return value

    @model_validator(mode="after")
    def validate_interval(self) -> "CurrentTruthClaimMetadataV1":
        if self.valid_to is not None and self.valid_to <= self.valid_from:
            raise ValueError("valid_to must be later than valid_from")
        return self


def _strict_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8", errors="strict")


def _keyed_fingerprint(value: Any, *, key: bytes) -> str:
    return hmac.new(key, _strict_json_bytes(value), hashlib.sha256).hexdigest()


def _bounded_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _scoped_imprint_identity(
    imprint: Any,
    *,
    expected_user_id: str,
    expected_processor_id: str,
) -> tuple[tuple[str, str, str] | None, str]:
    """Validate the durable partition before touching claim or metadata semantics."""

    try:
        imprint_id = getattr(imprint, "imprint_id", None)
        processor_id = getattr(imprint, "processor_id", None)
        user_id = getattr(imprint, "user_id", None)
        if imprint_id is None or processor_id is None or user_id is None:
            return None, "scope_identity_missing"
        identity = (str(imprint_id), str(user_id), str(processor_id))
        if identity[1] != str(expected_user_id) or identity[2] != str(expected_processor_id):
            return None, "scope_mismatch"
        return identity, "scope_valid"
    except Exception:
        return None, "scope_identity_malformed"


def _clone_json_value(value: Any) -> Any:
    """Return a detached plain-JSON value or raise on unsupported input."""

    return json.loads(_strict_json_bytes(value))


def _safe_clock_value(clock: Callable[[], float]) -> float | None:
    try:
        value = clock()
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except Exception:
        return None


def _emergency_shadow_receipt(*, failure_code: str) -> dict[str, Any]:
    """Last-resort bounded receipt for failures before normal receipt construction."""

    return {
        "schema": SHADOW_RECEIPT_SCHEMA,
        "mode": "non_authoritative_shadow",
        "status": "failed",
        "effect_contract": {
            "authoritative": False,
            "prompt_mutated": False,
            "answer_selection_mutated": False,
            "retrieval_order_mutated": False,
            "durable_corpus_mutated": False,
            "search_or_vector_state_mutated": False,
        },
        "claim_count": 0,
        "ordered_claim_count": 0,
        "latency_budget_ms": 0,
        "latency_ms": 0.0,
        "latency_budget_exceeded": False,
        "task_fingerprint": None,
        "claim_set_fingerprint": None,
        "observation": None,
        "failure_code": failure_code,
        "limitations": [
            "structured_task_required",
            "explicit_upstream_claim_projection_required",
            "claim_projection_owner_not_implemented",
            "final_answer_not_observed",
            "no_prompt_or_answer_authority",
            "latency_budget_is_observational_not_cancellable_timeout",
        ],
    }


def _project_imprint_to_current_truth_claim_impl(
    imprint: Any,
    *,
    claim_projection: Mapping[str, Any] | None,
    expected_user_id: str,
    expected_processor_id: str,
) -> tuple[dict[str, Any] | None, str]:
    """Project one durable row only when explicit structured claim metadata exists.

    The projection never uses ``content``, ``name``, path, embeddings, retrieval
    scores, or LLM extraction.  Hypotheses, observations, and historical records
    remain available to future diagnostic lanes but are not sent to the current-
    truth selector as direct truth-bearing claims.
    """

    identity, scope_status = _scoped_imprint_identity(
        imprint,
        expected_user_id=expected_user_id,
        expected_processor_id=expected_processor_id,
    )
    if identity is None:
        return None, scope_status
    imprint_id, user_id, processor_id = identity

    metadata = getattr(imprint, "imprint_metadata", None)
    if type(metadata) is not dict:
        return None, "metadata_missing"
    if claim_projection is None:
        return None, "claim_projection_unavailable"
    if type(claim_projection) is not dict:
        return None, "claim_projection_malformed"
    try:
        claim = CurrentTruthClaimMetadataV1.model_validate(claim_projection)
    except ValidationError:
        return None, "claim_projection_malformed"
    if claim.claim_kind not in _TRUTH_BEARING_KINDS:
        return None, "claim_kind_not_truth_bearing"

    asset_contract = metadata.get(ASSET_CONTRACT_KEY)
    if type(asset_contract) is not dict:
        return None, "asset_contract_missing"
    try:
        canonical_asset_contract = CorpusAssetContractV1.model_validate(
            asset_contract
        ).model_dump(mode="json", by_alias=True)
    except (AssetContractError, TypeError, ValueError):
        return None, "asset_contract_malformed"

    try:
        object_value = _clone_json_value(claim.object_value)
        canonical_object = (
            _clone_json_value(claim.canonical_object)
            if claim.canonical_object is not None
            else None
        )
    except (TypeError, ValueError, OverflowError, RecursionError, UnicodeError):
        return None, "claim_projection_malformed"

    assertion: dict[str, Any] = {
        "subject": claim.subject,
        "predicate": claim.predicate,
        "object": object_value,
        "language": claim.language,
    }
    if canonical_object is not None:
        assertion["canonical_object"] = canonical_object

    return (
        {
            "claim_id": str(imprint_id),
            "imprint_locator": f"corpus://{processor_id}/{imprint_id}",
            "scope": {
                "user_id": str(user_id),
                "processor_id": str(processor_id),
            },
            "claim_kind": claim.claim_kind,
            "assertion": assertion,
            "claim_time": {
                "valid_from": claim.valid_from.isoformat(),
                "valid_to": claim.valid_to.isoformat() if claim.valid_to is not None else None,
            },
            "asset_contract": canonical_asset_contract,
        },
        "projected",
    )


def project_imprint_to_current_truth_claim(
    imprint: Any,
    *,
    claim_projection: Mapping[str, Any] | None,
    expected_user_id: str,
    expected_processor_id: str,
) -> tuple[dict[str, Any] | None, str]:
    """Total containment boundary for one explicit claim projection."""

    try:
        return _project_imprint_to_current_truth_claim_impl(
            imprint,
            claim_projection=claim_projection,
            expected_user_id=expected_user_id,
            expected_processor_id=expected_processor_id,
        )
    except Exception:
        return None, "projection_error"


def _project_imprints_for_current_truth_shadow_impl(
    imprints: list[Any],
    *,
    claim_projection_by_imprint_id: dict[str, dict[str, Any]] | None,
    expected_user_id: str,
    expected_processor_id: str,
    max_claims: int = MAX_SHADOW_CLAIMS,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return bounded structured claims plus aggregate projection diagnostics."""

    if type(imprints) is not list:
        raise TypeError("imprints must be a plain list")
    if claim_projection_by_imprint_id is not None and type(claim_projection_by_imprint_id) is not dict:
        raise TypeError("claim projections must be a plain dictionary")
    safe_limit = _bounded_int(
        max_claims,
        default=MAX_SHADOW_CLAIMS,
        minimum=1,
        maximum=MAX_SHADOW_CLAIMS,
    )
    input_count = len(imprints)
    input_scan_count = min(input_count, MAX_SHADOW_INPUT_IMPRINTS)
    input_truncated = input_count > input_scan_count
    projections: dict[str, dict[str, Any]] = claim_projection_by_imprint_id or {}
    projection_count = len(projections)
    if projection_count > MAX_SHADOW_PROJECTIONS:
        return [], {
            "input_imprint_count": input_count,
            "input_scanned_count": 0,
            "projected_claim_count": 0,
            "status_counts": {"projection_mapping_limit_exceeded": 1},
            "input_truncated": input_truncated,
            "claim_output_truncated": False,
            "input_exhaustive": False,
            "claim_limit": safe_limit,
            "input_limit": MAX_SHADOW_INPUT_IMPRINTS,
            "projection_limit": MAX_SHADOW_PROJECTIONS,
        }

    claims: list[dict[str, Any]] = []
    if any(type(key) is not str or type(value) is not dict for key, value in projections.items()):
        raise TypeError("claim projection entries must be string-to-dictionary pairs")

    statuses: Counter[str] = Counter()
    claim_output_truncated = False
    for imprint in imprints[:input_scan_count]:
        identity, scope_status = _scoped_imprint_identity(
            imprint,
            expected_user_id=expected_user_id,
            expected_processor_id=expected_processor_id,
        )
        if identity is None:
            statuses[scope_status] += 1
            continue
        imprint_id, _, _ = identity
        explicit_projection = projections.get(imprint_id)
        claim, status = project_imprint_to_current_truth_claim(
            imprint,
            claim_projection=explicit_projection,
            expected_user_id=expected_user_id,
            expected_processor_id=expected_processor_id,
        )
        statuses[status] += 1
        if claim is None:
            continue
        if len(claims) >= safe_limit:
            claim_output_truncated = True
            statuses["claim_limit_exceeded"] += 1
            continue
        claims.append(claim)
    if input_truncated:
        statuses["input_limit_exceeded"] += input_count - input_scan_count
    return claims, {
        "input_imprint_count": input_count,
        "input_scanned_count": input_scan_count,
        "projected_claim_count": len(claims),
        "status_counts": dict(sorted(statuses.items())),
        "input_truncated": input_truncated,
        "claim_output_truncated": claim_output_truncated,
        "input_exhaustive": not input_truncated,
        "claim_limit": safe_limit,
        "input_limit": MAX_SHADOW_INPUT_IMPRINTS,
        "projection_limit": MAX_SHADOW_PROJECTIONS,
    }


def project_imprints_for_current_truth_shadow(
    imprints: list[Any],
    *,
    claim_projection_by_imprint_id: dict[str, dict[str, Any]] | None,
    expected_user_id: str,
    expected_processor_id: str,
    max_claims: int = MAX_SHADOW_CLAIMS,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Total containment boundary for bounded multi-row projection."""

    try:
        return _project_imprints_for_current_truth_shadow_impl(
            imprints,
            claim_projection_by_imprint_id=claim_projection_by_imprint_id,
            expected_user_id=expected_user_id,
            expected_processor_id=expected_processor_id,
            max_claims=max_claims,
        )
    except Exception:
        return [], {
            "input_imprint_count": 0,
            "input_scanned_count": 0,
            "projected_claim_count": 0,
            "status_counts": {"batch_projection_error": 1},
            "input_truncated": False,
            "claim_output_truncated": False,
            "input_exhaustive": False,
            "claim_limit": 0,
            "input_limit": MAX_SHADOW_INPUT_IMPRINTS,
            "projection_limit": MAX_SHADOW_PROJECTIONS,
        }


def _observe_current_truth_shadow_impl(
    *,
    task: dict[str, Any],
    claims: list[dict[str, Any]],
    ordered_claim_ids: list[str] | None = None,
    score_by_claim_id: dict[str, Any] | None = None,
    latency_budget_ms: int = 25,
    fingerprint_key: bytes,
    resolver: Callable[..., dict[str, Any]] = resolve_current_truth,
    monotonic_clock: Callable[[], float] = time.perf_counter,
) -> dict[str, Any]:
    """Run a cloned, no-authority observation and return a bounded receipt.

    The receipt intentionally excludes raw claims, values, subject/predicate text,
    Corpus paths, imprint IDs, retrieval scores, and exception messages. Fingerprints
    are HMAC-SHA256 values under a caller-owned secret key and are not linkable
    without that key. ``latency_budget_ms`` is an observation threshold, not an
    execution timeout; production insertion remains blocked until the caller owns
    cancellable isolation. A caller may aggregate the receipt, but must not place it
    in model context or use it to alter answer selection while the feature remains
    in shadow mode.
    """

    if type(task) is not dict:
        return _emergency_shadow_receipt(failure_code="task_input_type_invalid")
    if type(claims) is not list:
        return _emergency_shadow_receipt(failure_code="claims_input_type_invalid")
    if ordered_claim_ids is not None and type(ordered_claim_ids) is not list:
        return _emergency_shadow_receipt(failure_code="retrieval_trace_type_invalid")
    if score_by_claim_id is not None and type(score_by_claim_id) is not dict:
        return _emergency_shadow_receipt(failure_code="score_trace_type_invalid")

    safe_budget_ms = _bounded_int(latency_budget_ms, default=25, minimum=1, maximum=5000)
    effect_contract = {
        "authoritative": False,
        "prompt_mutated": False,
        "answer_selection_mutated": False,
        "retrieval_order_mutated": False,
        "durable_corpus_mutated": False,
        "search_or_vector_state_mutated": False,
    }
    base_receipt: dict[str, Any] = {
        "schema": SHADOW_RECEIPT_SCHEMA,
        "mode": "non_authoritative_shadow",
        "status": "failed",
        "effect_contract": effect_contract,
        "claim_count": len(claims),
        "ordered_claim_count": len(ordered_claim_ids or []),
        "latency_budget_ms": safe_budget_ms,
        "latency_ms": 0.0,
        "latency_budget_exceeded": False,
        "task_fingerprint": None,
        "claim_set_fingerprint": None,
        "observation": None,
        "failure_code": None,
        "limitations": [
            "structured_task_required",
            "explicit_upstream_claim_projection_required",
            "claim_projection_owner_not_implemented",
            "final_answer_not_observed",
            "no_prompt_or_answer_authority",
            "latency_budget_is_observational_not_cancellable_timeout",
        ],
    }

    if not isinstance(fingerprint_key, bytes) or len(fingerprint_key) < 16:
        base_receipt.update(status="skipped", failure_code="fingerprint_key_invalid")
        return base_receipt
    if len(claims) > MAX_SHADOW_CLAIMS:
        base_receipt.update(status="skipped", failure_code="claim_limit_exceeded")
        return base_receipt
    if len(ordered_claim_ids or []) > MAX_SHADOW_CLAIMS:
        base_receipt.update(status="skipped", failure_code="retrieval_trace_limit_exceeded")
        return base_receipt
    if len(score_by_claim_id or {}) > MAX_SHADOW_CLAIMS:
        base_receipt.update(status="skipped", failure_code="score_trace_limit_exceeded")
        return base_receipt

    task_scope = task.get("scope")
    if type(task_scope) is not dict:
        base_receipt.update(status="skipped", failure_code="task_scope_malformed")
        return base_receipt
    task_user_id = task_scope.get("user_id")
    task_processor_id = task_scope.get("processor_id")
    if type(task_user_id) is not str or not task_user_id or type(task_processor_id) is not str or not task_processor_id:
        base_receipt.update(status="skipped", failure_code="task_scope_malformed")
        return base_receipt
    for claim in claims:
        if type(claim) is not dict:
            base_receipt.update(status="skipped", failure_code="claim_scope_malformed")
            return base_receipt
        claim_scope = claim.get("scope")
        if type(claim_scope) is not dict:
            base_receipt.update(status="skipped", failure_code="claim_scope_malformed")
            return base_receipt
        claim_user_id = claim_scope.get("user_id")
        claim_processor_id = claim_scope.get("processor_id")
        if (
            type(claim_user_id) is not str
            or not claim_user_id
            or type(claim_processor_id) is not str
            or not claim_processor_id
        ):
            base_receipt.update(status="skipped", failure_code="claim_scope_malformed")
            return base_receipt
        if claim_user_id != task_user_id or claim_processor_id != task_processor_id:
            base_receipt.update(status="skipped", failure_code="scope_partition_mismatch")
            return base_receipt

    try:
        task_clone = clone_owned_snapshot(dict(task), path="shadow.task")
        claim_clones = clone_owned_snapshot(list(claims), path="shadow.claims")
        order_clone = clone_owned_snapshot(
            list(ordered_claim_ids) if ordered_claim_ids is not None else None,
            path="shadow.ordered_claim_ids",
        )
        scores_clone = clone_owned_snapshot(
            dict(score_by_claim_id) if score_by_claim_id is not None else None,
            path="shadow.score_by_claim_id",
        )
        input_payload = _strict_json_bytes(
            {
                "task": task_clone,
                "claims": claim_clones,
                "ordered_claim_ids": order_clone,
                "score_by_claim_id": scores_clone,
            }
        )
    except OwnedSnapshotCloneError:
        base_receipt.update(status="skipped", failure_code="input_clone_failed")
        return base_receipt
    except (TypeError, ValueError, OverflowError, RecursionError, UnicodeError):
        base_receipt.update(status="skipped", failure_code="input_not_bounded_json")
        return base_receipt
    if len(input_payload) > MAX_SHADOW_INPUT_BYTES:
        base_receipt.update(status="skipped", failure_code="input_size_limit_exceeded")
        return base_receipt

    if type(task_clone) is not dict or type(claim_clones) is not list:
        base_receipt.update(status="skipped", failure_code="input_clone_failed")
        return base_receipt
    if len(claim_clones) != len(claims) or len(claim_clones) > MAX_SHADOW_CLAIMS:
        base_receipt.update(status="skipped", failure_code="claim_limit_exceeded")
        return base_receipt

    base_receipt["task_fingerprint"] = _keyed_fingerprint(task_clone, key=fingerprint_key)
    base_receipt["claim_set_fingerprint"] = _keyed_fingerprint(
        claim_clones,
        key=fingerprint_key,
    )

    started = _safe_clock_value(monotonic_clock)
    if started is None:
        base_receipt.update(status="failed", failure_code="clock_error")
        return base_receipt
    try:
        result = resolver(
            task=task_clone,
            claims=claim_clones,
            ordered_claim_ids=order_clone,
            score_by_claim_id=scores_clone,
        )
    except Exception:
        ended = _safe_clock_value(monotonic_clock)
        if ended is None:
            base_receipt.update(status="failed", failure_code="clock_error")
            return base_receipt
        if ended < started:
            base_receipt.update(status="failed", failure_code="clock_error")
            return base_receipt
        elapsed_ms = (ended - started) * 1000.0
        if not math.isfinite(elapsed_ms):
            base_receipt.update(status="failed", failure_code="clock_error")
            return base_receipt
        base_receipt.update(
            status="failed",
            failure_code="resolver_error",
            latency_ms=round(elapsed_ms, 3),
            latency_budget_exceeded=elapsed_ms > safe_budget_ms,
        )
        return base_receipt

    ended = _safe_clock_value(monotonic_clock)
    if ended is None:
        base_receipt.update(status="failed", failure_code="clock_error")
        return base_receipt
    if ended < started:
        base_receipt.update(status="failed", failure_code="clock_error")
        return base_receipt
    elapsed_ms = (ended - started) * 1000.0
    if not math.isfinite(elapsed_ms):
        base_receipt.update(status="failed", failure_code="clock_error")
        return base_receipt
    try:
        if type(result) is not dict:
            raise ValueError("resolver result must be a plain dictionary")
        verdict = result.get("verdict")
        if verdict not in {"current", "superseded", "conflicted", "unknown"}:
            raise ValueError("resolver verdict is invalid")
        sequence_fields: dict[str, list[Any]] = {}
        for field_name in (
            "reason_codes",
            "selected_claim_ids",
            "conflict_claim_ids",
            "supersession_path",
        ):
            raw_sequence = result.get(field_name, []) or []
            if type(raw_sequence) is not list:
                raise ValueError(f"resolver {field_name} must be a plain list")
            sequence = list(raw_sequence)
            if len(sequence) > MAX_SHADOW_CLAIMS:
                raise ValueError(f"resolver {field_name} exceeds limit")
            sequence_fields[field_name] = sequence
        reason_codes = sorted(
            {
                code
                for code in sequence_fields["reason_codes"]
                if isinstance(code, str)
                and _SAFE_REASON_CODE.fullmatch(code)
                and code in _ALLOWED_REASON_CODES
            }
        )[:MAX_SHADOW_REASON_CODES]

        def _bounded_ids(field_name: str) -> list[str]:
            values: list[str] = []
            for item in sequence_fields[field_name]:
                if type(item) is not str or not item or len(item) > MAX_SHADOW_IDENTIFIER_LENGTH:
                    raise ValueError(f"resolver {field_name} identifier is invalid")
                values.append(item)
            return values

        selected_ids = set(_bounded_ids("selected_claim_ids"))
        conflict_ids = _bounded_ids("conflict_claim_ids")
        supersession_path = _bounded_ids("supersession_path")
    except (TypeError, ValueError, OverflowError, RecursionError):
        base_receipt.update(
            status="failed",
            failure_code="resolver_result_malformed",
            latency_ms=round(elapsed_ms, 3),
            latency_budget_exceeded=elapsed_ms > safe_budget_ms,
        )
        return base_receipt
    if order_clone is not None and (
        type(order_clone) is not list
        or any(type(item) is not str or not item for item in order_clone)
    ):
        base_receipt.update(
            status="failed",
            failure_code="resolver_result_malformed",
            latency_ms=round(elapsed_ms, 3),
            latency_budget_exceeded=elapsed_ms > safe_budget_ms,
        )
        return base_receipt
    ordered = list(order_clone or [])
    top_rank_selected = bool(ordered and ordered[0] in selected_ids)
    try:
        resolution_projection = {
            "verdict": verdict,
            "selected_claim_ids": sorted(selected_ids),
            "conflict_claim_ids": sorted(conflict_ids),
            "supersession_path": supersession_path,
            "replacement_value_canonical": result.get("replacement_value_canonical"),
            "selected_value_canonical": result.get("selected_value_canonical"),
            "conflict_values_canonical": result.get("conflict_values_canonical"),
        }
        resolution_payload = _strict_json_bytes(resolution_projection)
        if len(resolution_payload) > MAX_SHADOW_INPUT_BYTES:
            raise ValueError("resolver result projection exceeds limit")
        resolution_fingerprint = hmac.new(
            fingerprint_key,
            resolution_payload,
            hashlib.sha256,
        ).hexdigest()
    except (TypeError, ValueError, OverflowError, RecursionError, UnicodeError):
        base_receipt.update(
            status="failed",
            failure_code="resolver_result_malformed",
            latency_ms=round(elapsed_ms, 3),
            latency_budget_exceeded=elapsed_ms > safe_budget_ms,
        )
        return base_receipt

    observation = {
        "verdict": verdict,
        "selected_claim_count": len(selected_ids),
        "conflict_claim_count": len(conflict_ids),
        "supersession_hop_count": max(len(supersession_path) - 1, 0),
        "excluded_or_diagnostic_reason_codes": reason_codes,
        "top_rank_selected": top_rank_selected,
        "resolution_fingerprint": resolution_fingerprint,
    }
    base_receipt.update(
        status="observed",
        latency_ms=round(elapsed_ms, 3),
        latency_budget_exceeded=elapsed_ms > safe_budget_ms,
        observation=observation,
    )
    return base_receipt


def observe_current_truth_shadow(
    *,
    task: dict[str, Any],
    claims: list[dict[str, Any]],
    ordered_claim_ids: list[str] | None = None,
    score_by_claim_id: dict[str, Any] | None = None,
    latency_budget_ms: int = 25,
    fingerprint_key: bytes,
    resolver: Callable[..., dict[str, Any]] = resolve_current_truth,
    monotonic_clock: Callable[[], float] = time.perf_counter,
) -> dict[str, Any]:
    """Total containment boundary for the production-inactive shadow helper."""

    try:
        return _observe_current_truth_shadow_impl(
            task=task,
            claims=claims,
            ordered_claim_ids=ordered_claim_ids,
            score_by_claim_id=score_by_claim_id,
            latency_budget_ms=latency_budget_ms,
            fingerprint_key=fingerprint_key,
            resolver=resolver,
            monotonic_clock=monotonic_clock,
        )
    except Exception:
        return _emergency_shadow_receipt(failure_code="observer_error")


__all__ = [
    "CURRENT_TRUTH_CLAIM_SCHEMA",
    "MAX_CLAIM_VALUE_BYTES",
    "MAX_SHADOW_CLAIMS",
    "MAX_SHADOW_IDENTIFIER_LENGTH",
    "MAX_SHADOW_INPUT_BYTES",
    "SHADOW_RECEIPT_SCHEMA",
    "CurrentTruthClaimMetadataV1",
    "observe_current_truth_shadow",
    "project_imprint_to_current_truth_claim",
    "project_imprints_for_current_truth_shadow",
]
