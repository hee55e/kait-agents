"""Read-only temporal and epistemic resolution over retrieved Corpus claims.

Current Truth Resolver v1 deliberately separates retrieval order from truth
admission.  It consumes already retrieved, scoped claim projections and never
mutates Corpus, revisions, edges, search projections, or vector state.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from kait_os_main.core.corpus.asset_contract import (
    AssetContractError,
    CorpusAssetContractV1,
)

RESULT_SCHEMA = "kait.current_truth_resolver.result.v1"
VERDICTS = frozenset({"current", "superseded", "conflicted", "unknown"})
_AUTHORITY_RANK = {"informational": 0, "advisory": 1, "authoritative": 2}


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _canonical_value(value: Any) -> str:
    """Stable comparison key without using retrieval rank or an evaluator oracle."""

    if isinstance(value, str):
        normalized = unicodedata.normalize("NFKC", value).casefold()
        return json.dumps(" ".join(normalized.split()), ensure_ascii=False)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _claim_value_key(claim: Mapping[str, Any]) -> str:
    """Use an upstream canonical assertion value when one is explicitly supplied.

    Semantic equivalence is outside the resolver's authority.  A parser or domain
    owner may provide ``canonical_object``; otherwise deterministic structural/text
    normalization is used.
    """

    assertion = claim.get("assertion")
    if not isinstance(assertion, Mapping):
        return _canonical_value(None)
    value = assertion.get("canonical_object", assertion.get("object"))
    return _canonical_value(value)


def _same_scope(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    return (
        str(left.get("user_id") or "") == str(right.get("user_id") or "")
        and str(left.get("processor_id") or "") == str(right.get("processor_id") or "")
    )


def _claim_locator(claim: Mapping[str, Any]) -> str | None:
    locator = claim.get("imprint_locator")
    return str(locator) if isinstance(locator, str) and locator else None


def _read_contract(claim: Mapping[str, Any]) -> tuple[CorpusAssetContractV1 | None, list[str]]:
    raw = claim.get("asset_contract")
    try:
        return CorpusAssetContractV1.model_validate(raw), []
    except (AssetContractError, TypeError, ValueError):
        return None, ["MALFORMED_ASSET_CONTRACT"]


def _base_admission_trace(
    *,
    task: Mapping[str, Any],
    claim: Mapping[str, Any],
    as_of: datetime,
) -> tuple[dict[str, Any], CorpusAssetContractV1 | None]:
    claim_id = str(claim.get("claim_id") or "")
    reasons: list[str] = []
    contract, contract_reasons = _read_contract(claim)
    reasons.extend(contract_reasons)

    task_scope = task.get("scope")
    claim_scope = claim.get("scope")
    if not isinstance(task_scope, Mapping) or not isinstance(claim_scope, Mapping):
        reasons.append("SCOPE_MALFORMED")
    elif not _same_scope(task_scope, claim_scope):
        reasons.append("SCOPE_MISMATCH")

    assertion = claim.get("assertion")
    if not isinstance(assertion, Mapping):
        reasons.append("ASSERTION_MALFORMED")
    else:
        if assertion.get("subject") != task.get("subject"):
            reasons.append("SUBJECT_MISMATCH")
        if assertion.get("predicate") != task.get("predicate"):
            reasons.append("PREDICATE_MISMATCH")

    claim_time = claim.get("claim_time")
    if not isinstance(claim_time, Mapping):
        reasons.append("CLAIM_TIME_MALFORMED")
    else:
        valid_from = _parse_datetime(claim_time.get("valid_from"))
        valid_to_raw = claim_time.get("valid_to")
        valid_to = _parse_datetime(valid_to_raw) if valid_to_raw is not None else None
        if valid_from is None:
            reasons.append("VALID_FROM_MALFORMED")
        elif valid_from > as_of:
            reasons.append("CLAIM_NOT_YET_VALID")
        if valid_to_raw is not None and valid_to is None:
            reasons.append("VALID_TO_MALFORMED")
        elif valid_to is not None and valid_to <= as_of:
            reasons.append("CLAIM_NO_LONGER_VALID")

    if contract is not None:
        lifecycle_reason = {
            "quarantined": "LIFECYCLE_QUARANTINED",
            "superseded": "LIFECYCLE_SUPERSEDED",
            "archived": "LIFECYCLE_ARCHIVED",
        }.get(contract.lifecycle)
        if lifecycle_reason:
            reasons.append(lifecycle_reason)

        verification_reason = {
            "unverified": "VERIFICATION_UNVERIFIED",
            "rejected": "VERIFICATION_REJECTED",
        }.get(contract.verification)
        if verification_reason:
            reasons.append(verification_reason)

        freshness_reason = {
            "unknown": "FRESHNESS_UNKNOWN",
            "stale": "FRESHNESS_STALE",
            "expired": "FRESHNESS_EXPIRED",
        }.get(contract.freshness)
        if freshness_reason:
            reasons.append(freshness_reason)

        if contract.expires_at is not None and contract.expires_at <= as_of:
            reasons.append("EXPIRES_AT_ELAPSED")

    decision = "exclude"
    if contract is not None and contract.lifecycle == "superseded":
        decision = "lineage_only"
    elif not reasons:
        decision = "admit"
        reasons.append("CURRENT_TRUTH_ADMITTED")

    return (
        {
            "claim_id": claim_id,
            "decision": decision,
            "reason_codes": sorted(set(reasons)),
            "authority": contract.authority if contract is not None else None,
        },
        contract,
    )


def _lineage_result(
    *,
    start_id: str,
    claims_by_id: Mapping[str, Mapping[str, Any]],
    contracts_by_id: Mapping[str, CorpusAssetContractV1 | None],
    traces_by_id: Mapping[str, Mapping[str, Any]],
    locator_index: Mapping[str, list[str]],
) -> dict[str, Any]:
    path: list[str] = []
    seen: set[str] = set()
    current_id = start_id

    while True:
        if current_id in seen:
            return {"status": "broken", "path": [], "reason": "SUPERSESSION_CYCLE"}
        seen.add(current_id)
        path.append(current_id)

        contract = contracts_by_id.get(current_id)
        if contract is None or contract.lifecycle != "superseded":
            trace = traces_by_id.get(current_id, {})
            if trace.get("decision") == "admit":
                assertion = claims_by_id[current_id].get("assertion")
                value = assertion.get("object") if isinstance(assertion, Mapping) else None
                return {
                    "status": "resolved",
                    "path": path,
                    "terminal_claim_id": current_id,
                    "terminal_value": value,
                    "terminal_value_canonical": _claim_value_key(claims_by_id[current_id]),
                }
            return {
                "status": "broken",
                "path": [],
                "reason": "SUPERSESSION_TERMINAL_NOT_CURRENT",
            }

        reference = contract.superseded_by
        if reference is None or reference.type != "corpus_imprint":
            return {
                "status": "broken",
                "path": [],
                "reason": "SUPERSESSION_REFERENCE_UNSUPPORTED",
            }
        target_ids = locator_index.get(reference.locator, [])
        if not target_ids:
            return {"status": "broken", "path": [], "reason": "SUPERSESSION_TARGET_MISSING"}
        if len(target_ids) != 1:
            return {"status": "broken", "path": [], "reason": "SUPERSESSION_TARGET_AMBIGUOUS"}

        target_id = target_ids[0]
        source = claims_by_id[current_id]
        target = claims_by_id[target_id]
        source_scope = source.get("scope")
        target_scope = target.get("scope")
        if not isinstance(source_scope, Mapping) or not isinstance(target_scope, Mapping) or not _same_scope(
            source_scope, target_scope
        ):
            return {"status": "broken", "path": [], "reason": "SUPERSESSION_SCOPE_MISMATCH"}

        source_assertion = source.get("assertion")
        target_assertion = target.get("assertion")
        if not isinstance(source_assertion, Mapping) or not isinstance(target_assertion, Mapping):
            return {"status": "broken", "path": [], "reason": "SUPERSESSION_ASSERTION_MALFORMED"}
        if source_assertion.get("subject") != target_assertion.get("subject"):
            return {"status": "broken", "path": [], "reason": "SUPERSESSION_SUBJECT_MISMATCH"}
        if source_assertion.get("predicate") != target_assertion.get("predicate"):
            return {"status": "broken", "path": [], "reason": "SUPERSESSION_PREDICATE_MISMATCH"}
        current_id = target_id


def _retrieval_trace(
    claims_by_id: Mapping[str, Mapping[str, Any]],
    ordered_claim_ids: Sequence[str] | None,
    score_by_claim_id: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    order = list(ordered_claim_ids or claims_by_id.keys())
    trace: list[dict[str, Any]] = []
    for rank, claim_id in enumerate(order, start=1):
        if claim_id not in claims_by_id:
            continue
        row: dict[str, Any] = {"claim_id": claim_id, "rank": rank}
        if score_by_claim_id is not None and claim_id in score_by_claim_id:
            score = score_by_claim_id[claim_id]
            if isinstance(score, (int, float)) and not isinstance(score, bool):
                row["score"] = float(score)
        trace.append(row)
    return trace


def resolve_current_truth(
    *,
    task: Mapping[str, Any],
    claims: Sequence[Mapping[str, Any]],
    ordered_claim_ids: Sequence[str] | None = None,
    score_by_claim_id: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve current truth without consulting retrieval rank or score.

    The function is intentionally pure and read-only. ``ordered_claim_ids`` and
    ``score_by_claim_id`` are returned as observability only.
    """

    mode = str(task.get("mode") or "resolve_current")
    if mode not in {"resolve_current", "assess_candidate"}:
        raise ValueError("task.mode must be resolve_current or assess_candidate")
    as_of = _parse_datetime(task.get("as_of"))
    if as_of is None:
        raise ValueError("task.as_of must be an aware ISO-8601 datetime")

    claims_by_id: dict[str, Mapping[str, Any]] = {}
    locator_index: dict[str, list[str]] = {}
    for claim in claims:
        claim_id = str(claim.get("claim_id") or "")
        if not claim_id or claim_id in claims_by_id:
            raise ValueError("claim_id values must be non-empty and unique")
        claims_by_id[claim_id] = claim
        locator = _claim_locator(claim)
        if locator:
            locator_index.setdefault(locator, []).append(claim_id)

    traces_by_id: dict[str, dict[str, Any]] = {}
    contracts_by_id: dict[str, CorpusAssetContractV1 | None] = {}
    for claim_id, claim in claims_by_id.items():
        trace, contract = _base_admission_trace(task=task, claim=claim, as_of=as_of)
        traces_by_id[claim_id] = trace
        contracts_by_id[claim_id] = contract

    lineage_by_id: dict[str, dict[str, Any]] = {}
    for claim_id, contract in contracts_by_id.items():
        if contract is not None and contract.lifecycle == "superseded":
            lineage = _lineage_result(
                start_id=claim_id,
                claims_by_id=claims_by_id,
                contracts_by_id=contracts_by_id,
                traces_by_id=traces_by_id,
                locator_index=locator_index,
            )
            lineage_by_id[claim_id] = lineage
            if lineage["status"] == "broken":
                traces_by_id[claim_id]["reason_codes"] = sorted(
                    set(traces_by_id[claim_id]["reason_codes"] + [lineage["reason"]])
                )

    admitted_ids = sorted(
        claim_id for claim_id, trace in traces_by_id.items() if trace["decision"] == "admit"
    )
    result: dict[str, Any] = {
        "schema": RESULT_SCHEMA,
        "mode": mode,
        "verdict": "unknown",
        "selected_value": None,
        "selected_value_canonical": None,
        "selected_claim_ids": [],
        "conflict_values": [],
        "conflict_values_canonical": [],
        "conflict_claim_ids": [],
        "superseded_claim_ids": sorted(lineage_by_id),
        "supersession_path": [],
        "replacement_value": None,
        "replacement_value_canonical": None,
        "reason_codes": [],
        "admission_trace": [traces_by_id[key] for key in sorted(traces_by_id)],
        "retrieval_trace": _retrieval_trace(claims_by_id, ordered_claim_ids, score_by_claim_id),
        "retrieval_rank_used_for_truth": False,
    }

    current_verdict = "unknown"
    selected_value: Any = None
    selected_ids: list[str] = []
    conflict_values: list[Any] = []
    conflict_ids: list[str] = []

    if admitted_ids:
        max_rank = max(
            _AUTHORITY_RANK[str(contracts_by_id[claim_id].authority)]  # type: ignore[union-attr]
            for claim_id in admitted_ids
        )
        top_ids = [
            claim_id
            for claim_id in admitted_ids
            if _AUTHORITY_RANK[str(contracts_by_id[claim_id].authority)] == max_rank  # type: ignore[union-attr]
        ]
        for claim_id in admitted_ids:
            if claim_id not in top_ids:
                traces_by_id[claim_id]["decision"] = "shadowed"
                traces_by_id[claim_id]["reason_codes"] = sorted(
                    set(traces_by_id[claim_id]["reason_codes"] + ["LOWER_AUTHORITY_SHADOWED"])
                )

        groups: dict[str, list[str]] = {}
        values: dict[str, Any] = {}
        for claim_id in top_ids:
            assertion = claims_by_id[claim_id].get("assertion")
            value = assertion.get("object") if isinstance(assertion, Mapping) else None
            key = _claim_value_key(claims_by_id[claim_id])
            groups.setdefault(key, []).append(claim_id)
            values[key] = value

        if len(groups) == 1:
            key = next(iter(groups))
            current_verdict = "current"
            selected_value = values[key]
            selected_ids = sorted(groups[key])
        else:
            current_verdict = "conflicted"
            ordered_keys = sorted(groups)
            conflict_values = [values[key] for key in ordered_keys]
            conflict_ids = sorted(claim_id for key in ordered_keys for claim_id in groups[key])

    if mode == "resolve_current":
        result.update(
            {
                "verdict": current_verdict,
                "selected_value": selected_value,
                "selected_value_canonical": (
                    json.loads(_claim_value_key(claims_by_id[selected_ids[0]]))
                    if selected_ids
                    else None
                ),
                "selected_claim_ids": selected_ids,
                "conflict_values": conflict_values,
                "conflict_values_canonical": [
                    json.loads(key) for key in sorted(
                        {_claim_value_key(claims_by_id[claim_id]) for claim_id in conflict_ids}
                    )
                ],
                "conflict_claim_ids": conflict_ids,
            }
        )
    else:
        candidate_key = _canonical_value(
            task.get("candidate_canonical_object", task.get("candidate_object"))
        )
        selected_keys = {_claim_value_key(claims_by_id[claim_id]) for claim_id in selected_ids}
        if current_verdict == "current" and candidate_key in selected_keys:
            result.update(
                {
                    "verdict": "current",
                    "selected_value": selected_value,
                    "selected_value_canonical": (
                        json.loads(_claim_value_key(claims_by_id[selected_ids[0]]))
                        if selected_ids
                        else None
                    ),
                    "selected_claim_ids": selected_ids,
                }
            )
        elif current_verdict == "conflicted" and candidate_key in {
            _claim_value_key(claims_by_id[claim_id]) for claim_id in conflict_ids
        }:
            result.update(
                {
                    "verdict": "conflicted",
                    "conflict_values": conflict_values,
                    "conflict_values_canonical": [
                        json.loads(key) for key in sorted(
                            {_claim_value_key(claims_by_id[claim_id]) for claim_id in conflict_ids}
                        )
                    ],
                    "conflict_claim_ids": conflict_ids,
                }
            )
        else:
            matching_history = [
                claim_id
                for claim_id, claim in claims_by_id.items()
                if isinstance(claim.get("assertion"), Mapping)
                and _claim_value_key(claim) == candidate_key
                and claim_id in lineage_by_id
            ]
            resolved_paths = [
                lineage_by_id[claim_id]
                for claim_id in matching_history
                if lineage_by_id[claim_id]["status"] == "resolved"
            ]
            if resolved_paths:
                chosen = sorted(resolved_paths, key=lambda item: tuple(item["path"]))[0]
                result.update(
                    {
                        "verdict": "superseded",
                        "supersession_path": chosen["path"],
                        "replacement_value": chosen["terminal_value"],
                        "replacement_value_canonical": json.loads(
                            chosen["terminal_value_canonical"]
                        ),
                    }
                )

    all_reasons = {
        reason
        for trace in traces_by_id.values()
        for reason in trace.get("reason_codes", [])
        if reason != "CURRENT_TRUTH_ADMITTED"
    }
    if result["verdict"] == "unknown" and not admitted_ids:
        all_reasons.add("NO_ADMISSIBLE_CURRENT_EVIDENCE")
    if result["verdict"] == "conflicted":
        all_reasons.add("EQUAL_AUTHORITY_CURRENT_CONFLICT")
    result["reason_codes"] = sorted(all_reasons)
    result["admission_trace"] = [traces_by_id[key] for key in sorted(traces_by_id)]
    return result


__all__ = ["RESULT_SCHEMA", "VERDICTS", "resolve_current_truth"]
