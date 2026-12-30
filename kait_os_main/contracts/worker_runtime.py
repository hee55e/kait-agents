from __future__ import annotations

import re
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from typing import Literal, NotRequired, TypedDict

WorkerKind = Literal["generic"]
WorkerExecutionMode = Literal["async", "sync"]
WorkerTaskIntent = Literal[
    "general",
    "mapping",
    "forensics",
    "code_mutation",
    "verification",
    "tool_review",
    "design",
]
WorkerDelegationMode = Literal["standard"]
WorkerIsolationMode = Literal["shared_workspace"]
WorkerResultContract = Literal[
    "compact_summary",
    "evidence_map",
    "implementation_report",
    "machine_verdict",
]
MachineVerdict = Literal["PASS", "FAIL", "PARTIAL"]
RegressionRisk = Literal["none", "low", "medium", "high"]


class WorkerMachineVerdictMetadata(TypedDict):
    verdict: MachineVerdict
    regression_risk: RegressionRisk
    evidence: list[str]
    blockers: list[str]
    required_fix: list[str]


class WorkerDefinitionMetadata(TypedDict):
    worker_kind: WorkerKind
    source: Literal["ai_instance"]
    name: str | None
    category: str | None
    default_execution_mode: WorkerExecutionMode
    default_result_contract: WorkerResultContract


class WorkerLifecycleMetadata(TypedDict):
    execution_mode: WorkerExecutionMode
    await_notification: bool
    task_intent: WorkerTaskIntent
    delegation_mode: WorkerDelegationMode
    isolation: WorkerIsolationMode
    result_contract: WorkerResultContract
    error_code: NotRequired[str]
    error_message: NotRequired[str]


_UNSUPPORTED_DELEGATION_MODES: frozenset[str] = frozenset({"context_fork"})
_UNSUPPORTED_ISOLATION_MODES: frozenset[str] = frozenset({"worktree"})

_RESULT_CONTRACT_BY_TASK_INTENT: dict[WorkerTaskIntent, WorkerResultContract] = {
    "general": "compact_summary",
    "mapping": "evidence_map",
    "forensics": "evidence_map",
    "code_mutation": "implementation_report",
    "verification": "machine_verdict",
    "tool_review": "evidence_map",
    "design": "compact_summary",
}


@dataclass(frozen=True)
class WorkerMachineVerdict:
    """Machine-readable projection of an explicitly requested verdict block.

    This is a projection over worker final output, not a second result owner.
    The original worker output remains the durability truth in final_output /
    worker_fact.result.
    """

    verdict: MachineVerdict
    regression_risk: RegressionRisk
    evidence: tuple[str, ...]
    blockers: tuple[str, ...]
    required_fix: tuple[str, ...]

    def as_metadata(self) -> WorkerMachineVerdictMetadata:
        return {
            "verdict": self.verdict,
            "regression_risk": self.regression_risk,
            "evidence": list(self.evidence),
            "blockers": list(self.blockers),
            "required_fix": list(self.required_fix),
        }


@dataclass(frozen=True)
class WorkerDefinition:
    """Derived neutral contract view over an AIInstance.

    AIInstance remains the storage/runtime owner. This contract deliberately does
    not infer behavior from AI names/categories such as Veritas/Forge/Clio:
    account-local AIs are assembled artifacts, not hardcoded runtime classes.
    Runtime behavior is driven only by explicit WorkerLifecycleResolution inputs
    such as task_intent/result_contract/isolation/delegation_mode.
    """

    worker_kind: WorkerKind
    source: Literal["ai_instance"]
    name: str | None
    category: str | None
    default_execution_mode: WorkerExecutionMode
    default_result_contract: WorkerResultContract

    def as_metadata(self) -> WorkerDefinitionMetadata:
        return {
            "worker_kind": self.worker_kind,
            "source": self.source,
            "name": self.name,
            "category": self.category,
            "default_execution_mode": self.default_execution_mode,
            "default_result_contract": self.default_result_contract,
        }


@dataclass(frozen=True)
class WorkerLifecycleResolution:
    execution_mode: WorkerExecutionMode
    await_notification: bool
    task_intent: WorkerTaskIntent
    delegation_mode: WorkerDelegationMode
    isolation: WorkerIsolationMode
    result_contract: WorkerResultContract
    error_code: str | None = None
    error_message: str | None = None

    @property
    def allowed(self) -> bool:
        return self.error_code is None

    def as_metadata(self) -> WorkerLifecycleMetadata:
        payload: WorkerLifecycleMetadata = {
            "execution_mode": self.execution_mode,
            "await_notification": self.await_notification,
            "task_intent": self.task_intent,
            "delegation_mode": self.delegation_mode,
            "isolation": self.isolation,
            "result_contract": self.result_contract,
        }
        if self.error_code:
            payload["error_code"] = self.error_code
        if self.error_message:
            payload["error_message"] = self.error_message
        return payload


def _normalize_text(value: object) -> str:
    return " ".join(str(value or "").split()).strip()


def _normalize_execution_mode(value: object, *, default: WorkerExecutionMode) -> WorkerExecutionMode | None:
    normalized = _normalize_text(value).lower()
    if not normalized:
        return default
    if normalized == "async":
        return "async"
    if normalized == "sync":
        return "sync"
    return None


def _normalize_task_intent(value: object) -> WorkerTaskIntent | None:
    normalized = _normalize_text(value).lower()
    if not normalized:
        return "general"
    if normalized == "general":
        return "general"
    if normalized == "mapping":
        return "mapping"
    if normalized == "forensics":
        return "forensics"
    if normalized == "code_mutation":
        return "code_mutation"
    if normalized == "verification":
        return "verification"
    if normalized == "tool_review":
        return "tool_review"
    if normalized == "design":
        return "design"
    return None


def _normalize_delegation_mode(value: object) -> WorkerDelegationMode | None:
    normalized = _normalize_text(value).lower()
    if not normalized or normalized == "standard":
        return "standard"
    return None


def _normalize_isolation_mode(value: object) -> WorkerIsolationMode | None:
    normalized = _normalize_text(value).lower()
    if not normalized or normalized == "shared_workspace":
        return "shared_workspace"
    return None


def _normalize_result_contract(value: object) -> WorkerResultContract | None:
    normalized = _normalize_text(value).lower()
    if normalized == "compact_summary":
        return "compact_summary"
    if normalized == "evidence_map":
        return "evidence_map"
    if normalized == "implementation_report":
        return "implementation_report"
    if normalized == "machine_verdict":
        return "machine_verdict"
    return None


def _normalize_machine_verdict(value: object) -> MachineVerdict | None:
    normalized = _normalize_text(value).upper()
    if normalized == "PASS":
        return "PASS"
    if normalized == "FAIL":
        return "FAIL"
    if normalized == "PARTIAL":
        return "PARTIAL"
    return None


def _normalize_regression_risk(value: object) -> RegressionRisk | None:
    normalized = _normalize_text(value).lower()
    if normalized == "none":
        return "none"
    if normalized == "low":
        return "low"
    if normalized == "medium":
        return "medium"
    if normalized == "high":
        return "high"
    return None


def infer_worker_kind(*, name: object = None, category: object = None) -> WorkerKind:
    del name, category
    return "generic"


def resolve_worker_definition(*, name: object = None, category: object = None) -> WorkerDefinition:
    return WorkerDefinition(
        worker_kind="generic",
        source="ai_instance",
        name=_normalize_text(name) or None,
        category=_normalize_text(category) or None,
        default_execution_mode="sync",
        default_result_contract="compact_summary",
    )


def _resolve_result_contract(
    *,
    task_intent: WorkerTaskIntent,
    requested_result_contract: object,
) -> WorkerResultContract | None:
    normalized = _normalize_text(requested_result_contract).lower()
    if normalized:
        return _normalize_result_contract(normalized)
    return _RESULT_CONTRACT_BY_TASK_INTENT[task_intent]


def resolve_worker_lifecycle(
    *,
    worker_definition: WorkerDefinition,
    requested_execution_mode: object = None,
    await_notification: bool = False,
    task_intent: object = None,
    delegation_mode: object = None,
    isolation: object = None,
    result_contract: object = None,
) -> WorkerLifecycleResolution:
    normalized_requested_execution_mode = _normalize_execution_mode(
        requested_execution_mode,
        default=worker_definition.default_execution_mode,
    )
    if normalized_requested_execution_mode is None:
        return WorkerLifecycleResolution(
            execution_mode=worker_definition.default_execution_mode,
            await_notification=bool(await_notification),
            task_intent="general",
            delegation_mode="standard",
            isolation="shared_workspace",
            result_contract=worker_definition.default_result_contract,
            error_code="invalid_execution_mode",
            error_message="execution_mode must be async or sync.",
        )
    normalized_execution_mode = normalized_requested_execution_mode

    normalized_task_intent = _normalize_task_intent(task_intent)
    if normalized_task_intent is None:
        return WorkerLifecycleResolution(
            execution_mode=normalized_execution_mode,
            await_notification=bool(await_notification),
            task_intent="general",
            delegation_mode="standard",
            isolation="shared_workspace",
            result_contract=worker_definition.default_result_contract,
            error_code="invalid_task_intent",
            error_message="task_intent is invalid.",
        )

    resolved_result_contract = _resolve_result_contract(
        task_intent=normalized_task_intent,
        requested_result_contract=result_contract,
    )
    if resolved_result_contract is None:
        return WorkerLifecycleResolution(
            execution_mode=normalized_execution_mode,
            await_notification=bool(await_notification),
            task_intent=normalized_task_intent,
            delegation_mode="standard",
            isolation="shared_workspace",
            result_contract=worker_definition.default_result_contract,
            error_code="invalid_result_contract",
            error_message="result_contract is invalid.",
        )

    requested_delegation_mode = _normalize_text(delegation_mode).lower()
    if requested_delegation_mode in _UNSUPPORTED_DELEGATION_MODES:
        return WorkerLifecycleResolution(
            execution_mode=normalized_execution_mode,
            await_notification=bool(await_notification),
            task_intent=normalized_task_intent,
            delegation_mode="standard",
            isolation="shared_workspace",
            result_contract=resolved_result_contract,
            error_code="unsupported_delegation_mode",
            error_message=(
                "delegation_mode=context_fork is not implemented. "
                "KAIT will not silently downgrade a requested context fork to standard delegation."
            ),
        )
    normalized_delegation_mode = _normalize_delegation_mode(delegation_mode)
    if normalized_delegation_mode is None:
        return WorkerLifecycleResolution(
            execution_mode=normalized_execution_mode,
            await_notification=bool(await_notification),
            task_intent=normalized_task_intent,
            delegation_mode="standard",
            isolation="shared_workspace",
            result_contract=resolved_result_contract,
            error_code="invalid_delegation_mode",
            error_message="delegation_mode must be standard. context_fork is not currently supported.",
        )

    requested_isolation = _normalize_text(isolation).lower()
    if requested_isolation in _UNSUPPORTED_ISOLATION_MODES:
        return WorkerLifecycleResolution(
            execution_mode=normalized_execution_mode,
            await_notification=bool(await_notification),
            task_intent=normalized_task_intent,
            delegation_mode=normalized_delegation_mode,
            isolation="shared_workspace",
            result_contract=resolved_result_contract,
            error_code="unsupported_isolation",
            error_message=(
                "isolation=worktree is not implemented for AI Network delegation. "
                "KAIT will not silently downgrade requested worktree isolation to shared_workspace."
            ),
        )
    normalized_isolation = _normalize_isolation_mode(isolation)
    if normalized_isolation is None:
        return WorkerLifecycleResolution(
            execution_mode=normalized_execution_mode,
            await_notification=bool(await_notification),
            task_intent=normalized_task_intent,
            delegation_mode=normalized_delegation_mode,
            isolation="shared_workspace",
            result_contract=resolved_result_contract,
            error_code="invalid_isolation",
            error_message="isolation must be shared_workspace. worktree is not currently supported.",
        )

    resolution = WorkerLifecycleResolution(
        execution_mode=normalized_execution_mode,
        await_notification=bool(await_notification),
        task_intent=normalized_task_intent,
        delegation_mode=normalized_delegation_mode,
        isolation=normalized_isolation,
        result_contract=resolved_result_contract,
    )

    return resolution


def _extract_text_from_worker_output(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        parts: list[str] = []
        for key in ("text", "content", "output_text", "summary"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                parts.append(item.strip())
        if not parts and all(key in value for key in ("verdict", "regression_risk")):
            lines = [f"VERDICT: {value.get('verdict')}", f"REGRESSION_RISK: {value.get('regression_risk')}"]
            for section_key, title in (("evidence", "EVIDENCE"), ("blockers", "BLOCKERS"), ("required_fix", "REQUIRED_FIX")):
                section_value = value.get(section_key)
                if isinstance(section_value, list):
                    lines.append(f"{title}:")
                    lines.extend(f"- {entry}" for entry in section_value)
            parts.append("\n".join(lines))
        return "\n".join(parts)
    if isinstance(value, list):
        return "\n".join(
            text for text in (_extract_text_from_worker_output(item) for item in value) if text.strip()
        )
    return ""


def _normalize_section_item(line: str) -> str:
    return re.sub(r"^\s*[-*•]\s*", "", str(line or "").strip()).strip()


def _parse_structured_machine_verdict(value: object) -> WorkerMachineVerdict | None:
    if not isinstance(value, Mapping):
        return None
    if "verdict" not in value or "regression_risk" not in value:
        return None

    verdict = _normalize_machine_verdict(value.get("verdict"))
    regression_risk = _normalize_regression_risk(value.get("regression_risk"))
    if verdict is None or regression_risk is None:
        return None

    normalized_sections: dict[str, tuple[str, ...]] = {}
    for key in ("evidence", "blockers", "required_fix"):
        raw_items = value.get(key, [])
        if raw_items is None:
            raw_items = []
        if not isinstance(raw_items, (list, tuple)):
            return None
        normalized_sections[key] = tuple(
            item
            for item in (_normalize_section_item(str(raw_item)) for raw_item in raw_items)
            if item
        )

    return WorkerMachineVerdict(
        verdict=verdict,
        regression_risk=regression_risk,
        evidence=normalized_sections["evidence"],
        blockers=normalized_sections["blockers"],
        required_fix=normalized_sections["required_fix"],
    )


def _normalize_machine_contract_line(line: str) -> str:
    stripped = str(line or "").strip()
    candidate = stripped.replace("**", "").replace("__", "")
    if re.match(
        r"(?i)^(VERDICT|REGRESSION_RISK|EVIDENCE|BLOCKERS|REQUIRED_FIX)\s*:",
        candidate,
    ):
        return candidate
    return stripped


def parse_worker_machine_verdict(worker_output: object) -> WorkerMachineVerdict | None:
    structured_verdict = _parse_structured_machine_verdict(worker_output)
    if structured_verdict is not None:
        return structured_verdict

    text = _extract_text_from_worker_output(worker_output)
    if not text.strip():
        return None
    normalized_text = "\n".join(_normalize_machine_contract_line(line) for line in text.splitlines())

    verdict_match = re.search(r"(?im)^\s*VERDICT\s*:\s*(PASS|FAIL|PARTIAL)\s*$", normalized_text)
    risk_match = re.search(r"(?im)^\s*REGRESSION_RISK\s*:\s*(none|low|medium|high)\s*$", normalized_text)
    if not verdict_match or not risk_match:
        return None

    section_names = {"EVIDENCE", "BLOCKERS", "REQUIRED_FIX"}
    sections: dict[str, list[str]] = {name: [] for name in section_names}
    current_section: str | None = None
    for raw_line in normalized_text.splitlines():
        stripped = raw_line.strip()
        header = stripped.rstrip(":").upper()
        if header in section_names and stripped.endswith(":"):
            current_section = header
            continue
        if current_section is None:
            continue
        if re.match(r"^[A-Z_]+\s*:", stripped):
            current_section = None
            continue
        item = _normalize_section_item(stripped)
        if item:
            sections[current_section].append(item)

    verdict = _normalize_machine_verdict(verdict_match.group(1))
    regression_risk = _normalize_regression_risk(risk_match.group(1))
    if verdict is None or regression_risk is None:
        return None

    return WorkerMachineVerdict(
        verdict=verdict,
        regression_risk=regression_risk,
        evidence=tuple(sections["EVIDENCE"]),
        blockers=tuple(sections["BLOCKERS"]),
        required_fix=tuple(sections["REQUIRED_FIX"]),
    )


def worker_machine_verdict_expected(input_data: object) -> bool:
    if not isinstance(input_data, Mapping):
        return False
    metadata = input_data.get("metadata")
    if not isinstance(metadata, Mapping):
        return False
    delegation = metadata.get("delegation")
    if not isinstance(delegation, Mapping):
        return False

    lifecycle = delegation.get("worker_lifecycle")
    if isinstance(lifecycle, Mapping):
        if str(lifecycle.get("result_contract") or "").strip().lower() == "machine_verdict":
            return True
        if str(lifecycle.get("task_intent") or "").strip().lower() == "verification":
            return True
    return False


def attach_worker_machine_verdict(payload: MutableMapping[str, object], *, expected: bool) -> None:
    if not expected or not isinstance(payload, MutableMapping) or isinstance(payload.get("worker_verdict"), Mapping):
        return
    verdict = parse_worker_machine_verdict(payload.get("final_output"))
    if verdict is None:
        verdict = parse_worker_machine_verdict(payload.get("output_text"))
    if verdict is not None:
        payload["worker_verdict"] = verdict.as_metadata()


def append_worker_result_contract_to_instruction(
    *,
    instruction: str,
    worker_definition: WorkerDefinition,
    lifecycle: WorkerLifecycleResolution,
) -> str:
    del worker_definition
    # Validate/format control fields elsewhere; the caller's text is verbatim data.
    base = str(instruction or "")
    additions: list[str] = []

    if lifecycle.result_contract == "machine_verdict":
        additions.append(
            "Machine-readable verification contract: finish the response with exactly one verdict block containing "
            "VERDICT: PASS|FAIL|PARTIAL, REGRESSION_RISK: none|low|medium|high, EVIDENCE:, BLOCKERS:, and REQUIRED_FIX:. "
            "Do not omit the verdict block even when the review is partial."
        )
    elif lifecycle.result_contract == "implementation_report":
        additions.append(
            "Implementation result contract: return changed files, tests/commands executed, remaining risks, and any merge/diff notes."
        )
    elif lifecycle.result_contract == "evidence_map":
        additions.append(
            "Evidence-map result contract: cite concrete files/symbols inspected and separate observed facts from recommendations."
        )

    if not additions:
        return base
    return base + "\n\n[Worker Runtime Contract]\n" + "\n".join(f"- {item}" for item in additions)
