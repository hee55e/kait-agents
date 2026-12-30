"""Bounded composite verification for the canonical AI Manager.

This module composes the existing owner-safe inspection projection and Layer 2
smoke lifecycle. It does not mutate AI resources, bypass policy, or introduce a
second execution backend. Provision orchestration may call it only after the
canonical plan/apply transaction has committed.
"""

from __future__ import annotations

import inspect
from typing import Any, Mapping
from uuid import UUID, uuid4

from kait_os_main.services.ai.ai_manager_projection import inspect_owned_ai
from kait_os_main.services.ai.ai_manager_runtime import (
    AIManagerRuntimeError,
    adapt_inspection_projection,
    adapt_smoke_execution_receipt,
    check_processor_requirements,
)
from kait_os_main.services.ai.ai_manager_tokens import TOKEN_FIELDS, normalize_token_setting
from kait_os_main.services.execution.ai_manager_smoke import (
    AIManagerSmokeRequest,
    DEFAULT_SMOKE_MESSAGE,
    run_ai_manager_smoke_execution,
)

AI_MANAGER_VERIFICATION_SCHEMA = "kait.ai-manager-verification.v1"
AI_MANAGER_VERIFICATION_VIEWS = (
    "summary",
    "profile",
    "processor",
    "graph",
    "tools",
    "skills",
    "readiness",
)
MAX_VERIFICATION_SMOKE_CASES = 3
MAX_VERIFICATION_CHECKS = 10
MAX_VERIFICATION_OBSERVATION_BUDGET_SECONDS = 180
MAX_VERIFICATION_CASE_TIMEOUT_SECONDS = 120
MAX_VERIFICATION_OUTPUT_CHARS = 20_000
MAX_VERIFICATION_RESPONSE_CHARS = 28_000


def _text(value: Any, *, limit: int | None = None) -> str:
    normalized = str(value or "").strip()
    return normalized[:limit] if limit is not None else normalized


def _normalize_requirements(value: Any) -> dict[str, Any]:
    keys = {"tool_names", "native_tool_names", "skill_names", "auth_ready", *TOKEN_FIELDS}
    if not isinstance(value, Mapping) or not value or set(value) - keys:
        raise AIManagerRuntimeError("Invalid verification.requires.", code="ai_manager_verification_invalid")
    result: dict[str, Any] = {}
    for key, names in value.items():
        if key in TOKEN_FIELDS:
            try:
                result[key] = normalize_token_setting(key, names)
            except ValueError as exc:
                raise AIManagerRuntimeError(str(exc), code="ai_manager_verification_invalid") from exc
        elif key == "auth_ready" and names is True:
            result[key] = True
        elif (key != "auth_ready" and isinstance(names, list) and 1 <= len(names) <= 32
              and all(isinstance(s, str) and s.strip() == s and 1 <= len(s) <= 120 for s in names)
              and len(set(names)) == len(names)):
            result[key] = sorted(names)
        else:
            raise AIManagerRuntimeError(f"Invalid verification.requires.{key}.", code="ai_manager_verification_invalid")
    return result


def normalize_verification_spec(
    value: Any,
    *,
    require_smoke: bool = False,
) -> dict[str, Any]:
    """Normalize one bounded verification request."""

    if value is None:
        source: Mapping[str, Any] = {}
    elif isinstance(value, Mapping):
        source = value
    else:
        raise AIManagerRuntimeError(
            "verification must be an object.",
            code="ai_manager_verification_invalid",
        )

    unexpected = sorted(
        set(source) - {"views", "requires", "smoke_cases", "stop_on_failure", "max_total_timeout_seconds"}
    )
    if unexpected:
        raise AIManagerRuntimeError(
            "Unexpected verification fields: " + ", ".join(str(item) for item in unexpected),
            code="ai_manager_verification_invalid",
        )

    requires = _normalize_requirements(source["requires"]) if "requires" in source else None
    raw_views = source.get("views")
    if raw_views is None:
        views = [] if requires else ["summary", "readiness"]
    elif not isinstance(raw_views, list):
        raise AIManagerRuntimeError(
            "verification.views must be a list.",
            code="ai_manager_verification_invalid",
        )
    else:
        views = []
        for raw_view in raw_views:
            view = _text(raw_view).lower()
            if view not in AI_MANAGER_VERIFICATION_VIEWS:
                raise AIManagerRuntimeError(
                    f"Unsupported verification view: {view or '<empty>'}",
                    code="ai_manager_view_invalid",
                )
            if view in views:
                raise AIManagerRuntimeError(
                    f"verification.views contains a duplicate: {view}",
                    code="ai_manager_verification_invalid",
                )
            views.append(view)

    raw_cases = source.get("smoke_cases")
    if raw_cases is None:
        smoke_cases: list[dict[str, Any]] = []
    elif not isinstance(raw_cases, list):
        raise AIManagerRuntimeError(
            "verification.smoke_cases must be a list.",
            code="ai_manager_verification_invalid",
        )
    else:
        smoke_cases = []
        for index, raw_case in enumerate(raw_cases):
            if not isinstance(raw_case, Mapping):
                raise AIManagerRuntimeError(
                    f"verification.smoke_cases[{index}] must be an object.",
                    code="ai_manager_verification_invalid",
                )
            unexpected_case = sorted(
                set(raw_case) - {"name", "input", "timeout_seconds", "max_output_chars"}
            )
            if unexpected_case:
                raise AIManagerRuntimeError(
                    f"Unexpected smoke case fields at index {index}: "
                    + ", ".join(str(item) for item in unexpected_case),
                    code="ai_manager_verification_invalid",
                )
            message = _text(raw_case.get("input"))
            if not message:
                raise AIManagerRuntimeError(
                    f"verification.smoke_cases[{index}].input is required.",
                    code="ai_manager_verification_invalid",
                )
            timeout_seconds = int(raw_case.get("timeout_seconds") or 30)
            if timeout_seconds < 1 or timeout_seconds > MAX_VERIFICATION_CASE_TIMEOUT_SECONDS:
                raise AIManagerRuntimeError(
                    f"verification.smoke_cases[{index}].timeout_seconds is out of bounds.",
                    code="ai_manager_verification_invalid",
                )
            max_output_chars = int(raw_case.get("max_output_chars") or 2_000)
            if max_output_chars < 256 or max_output_chars > MAX_VERIFICATION_OUTPUT_CHARS:
                raise AIManagerRuntimeError(
                    f"verification.smoke_cases[{index}].max_output_chars is out of bounds.",
                    code="ai_manager_verification_invalid",
                )
            smoke_cases.append(
                {
                    "name": _text(raw_case.get("name"), limit=120) or f"smoke-{index + 1}",
                    "input": message[:8_000],
                    "timeout_seconds": timeout_seconds,
                    "max_output_chars": max_output_chars,
                }
            )

    if require_smoke and not smoke_cases:
        smoke_cases = [
            {
                "name": "default-smoke",
                "input": DEFAULT_SMOKE_MESSAGE,
                "timeout_seconds": 30,
                "max_output_chars": 2_000,
            }
        ]
    if len(smoke_cases) > MAX_VERIFICATION_SMOKE_CASES:
        raise AIManagerRuntimeError(
            f"verification.smoke_cases supports at most {MAX_VERIFICATION_SMOKE_CASES} cases.",
            code="ai_manager_verification_invalid",
        )
    check_count = len(views) + len(smoke_cases) + int(bool(requires))
    if check_count == 0:
        raise AIManagerRuntimeError(
            "verification requires an inspection view, requirements or a smoke case.",
            code="ai_manager_verification_invalid",
        )
    if check_count > MAX_VERIFICATION_CHECKS:
        raise AIManagerRuntimeError(
            f"verification supports at most {MAX_VERIFICATION_CHECKS} total checks.",
            code="ai_manager_verification_invalid",
        )

    max_total = int(
        source.get("max_total_timeout_seconds") or MAX_VERIFICATION_OBSERVATION_BUDGET_SECONDS
    )
    if max_total < 1 or max_total > MAX_VERIFICATION_OBSERVATION_BUDGET_SECONDS:
        raise AIManagerRuntimeError(
            "verification.max_total_timeout_seconds is out of bounds.",
            code="ai_manager_verification_invalid",
        )
    requested_observation_seconds = sum(int(item["timeout_seconds"]) for item in smoke_cases)
    if requested_observation_seconds > max_total:
        raise AIManagerRuntimeError(
            "The requested smoke observation budget exceeds verification.max_total_timeout_seconds.",
            code="ai_manager_verification_budget_exceeded",
        )

    return {
        **({"requires": requires} if requires else {}),  # preserve legacy workflow digests
        "views": views,
        "smoke_cases": smoke_cases,
        "stop_on_failure": bool(source.get("stop_on_failure", False)),
        "max_total_timeout_seconds": max_total,
    }


async def run_ai_manager_verification(
    *,
    db: Any,
    user_id: UUID,
    current_ai_id: UUID | None,
    target_ai_id: UUID,
    processor_id: UUID | str | None,
    verification: Mapping[str, Any],
    smoke_identities: list[Mapping[str, Any]] | None = None,
    on_smoke_identity: Any | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Run composite owner-scoped inspection and sequential bounded smokes."""

    normalized = normalize_verification_spec(verification)
    projection = await inspect_owned_ai(
        db=db,
        user_id=user_id,
        current_ai_id=current_ai_id,
        target_ai_id=target_ai_id,
        target_scope="user_owned",
        include_processors=True,
    )

    checks: list[dict[str, Any]] = []
    warnings: list[str] = []
    stop_on_failure = bool(normalized["stop_on_failure"])

    requirements_failed = False
    if requires := normalized.get("requires"):
        try:
            check = check_processor_requirements(
                projection, processor_id=str(processor_id) if processor_id is not None else None, requires=requires,
            )
        except AIManagerRuntimeError as exc:
            check = {"kind": "inspect", "name": "requirements", "status": "failed", "failure_reason": str(exc)[:2000]}
        checks.append(check)
        requirements_failed = check["status"] == "failed"
        if requirements_failed and normalized["smoke_cases"]:
            warnings.append("Smoke execution skipped: processor requirements failed.")

    for view in normalized["views"]:
        if requirements_failed and stop_on_failure:
            break
        try:
            inspection = adapt_inspection_projection(
                projection,
                view=view,
                processor_id=str(processor_id) if processor_id is not None else None,
            )
            checks.append(
                {
                    "kind": "inspect",
                    "name": view,
                    "status": "passed",
                    "inspection": inspection,
                }
            )
        except AIManagerRuntimeError as exc:
            checks.append(
                {
                    "kind": "inspect",
                    "name": view,
                    "status": "failed",
                    "failure_reason": str(exc)[:2_000],
                }
            )
            if stop_on_failure:
                break

    normalized_identities = [dict(item) for item in (smoke_identities or []) if isinstance(item, Mapping)]
    if not requirements_failed and not (stop_on_failure and any(item["status"] == "failed" for item in checks)):
        for index, case in enumerate(normalized["smoke_cases"]):
            if index < len(normalized_identities):
                identity = normalized_identities[index]
                session_id = UUID(str(identity.get("session_id")))
                execution_id = UUID(str(identity.get("execution_id")))
            else:
                session_id = uuid4()
                execution_id = uuid4()
                identity = {
                    "case_index": index,
                    "case_name": str(case["name"]),
                    "session_id": str(session_id),
                    "execution_id": str(execution_id),
                }
                normalized_identities.append(identity)
                if on_smoke_identity is not None:
                    callback_result = on_smoke_identity(index, dict(identity), list(normalized_identities))
                    if inspect.isawaitable(callback_result):
                        await callback_result
            receipt = await run_ai_manager_smoke_execution(
                AIManagerSmokeRequest(
                    owner_user_id=user_id,
                    target_ai_instance_id=target_ai_id,
                    user_message=str(case["input"]),
                    observation_timeout_seconds=float(case["timeout_seconds"]),
                    stable_session_id=session_id,
                    stable_execution_id=execution_id,
                )
            )
            test_result, case_warnings = adapt_smoke_execution_receipt(
                receipt,
                max_output_chars=int(case["max_output_chars"]),
            )
            warnings.extend(case_warnings)
            passed = test_result.get("status") == "completed"
            row: dict[str, Any] = {
                "kind": "smoke",
                "name": str(case["name"]),
                "status": "passed" if passed else "failed",
                "test": test_result,
            }
            if not passed:
                row["failure_reason"] = (
                    _text(test_result.get("failure_reason"), limit=2_000)
                    or str(test_result.get("status") or "smoke failed")
                )
            checks.append(row)
            if not passed and stop_on_failure:
                break

    passed_count = sum(1 for item in checks if item.get("status") == "passed")
    failed_count = sum(1 for item in checks if item.get("status") == "failed")
    result = {
        "schema": AI_MANAGER_VERIFICATION_SCHEMA,
        "status": "passed" if failed_count == 0 else "failed",
        "total": len(checks),
        "passed": passed_count,
        "failed": failed_count,
        "checks": checks,
        "observation_budget_seconds": sum(
            int(item["timeout_seconds"]) for item in normalized["smoke_cases"]
        ),
        "smoke_identities_reserved": len(normalized_identities),
    }
    deduplicated_warnings = list(
        dict.fromkeys(str(item)[:1_000] for item in warnings if _text(item))
    )
    return result, deduplicated_warnings[:20]


__all__ = [
    "AI_MANAGER_VERIFICATION_SCHEMA",
    "AI_MANAGER_VERIFICATION_VIEWS",
    "MAX_VERIFICATION_CHECKS",
    "MAX_VERIFICATION_OBSERVATION_BUDGET_SECONDS",
    "MAX_VERIFICATION_RESPONSE_CHARS",
    "MAX_VERIFICATION_SMOKE_CASES",
    "normalize_verification_spec",
    "run_ai_manager_verification",
]
