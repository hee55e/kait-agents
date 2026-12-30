"""Finalized Tool Fold admission and ordinal-bound call/result projection.

One batch owns its shallow call snapshot and proposed executable/virtual results.
The caller owns DB scope, rejection publication, task settlement and activation
commit. Authority and envelope policy remain in the canonical Tool Fold module.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TypedDict

from kait_os_main.core.execution.processor_types.llm.tool_fold import (
    CanonicalToolAuthority, ToolFoldError, ToolFoldPlan, ToolFoldPrincipal,
    build_activation_public_result, parse_fold_envelope, parse_fold_tool_arguments,
    replace_tool_call_arguments, revalidate_fresh_tool_authority,
    tool_call_arguments, tool_call_id, tool_call_name, validate_canonical_arguments,
)
from kait_os_main.core.common.tool_events import TOOL_EVENT_RESULT
from kait_os_main.utils.json_utils import clone_json_value


class ParsedFoldCall(TypedDict):
    ordinal: int
    raw_call: dict[str, object]
    tool_name: str
    envelope: dict[str, object]


@dataclass(frozen=True)
class AdmissionOutcome:
    execution_by_ordinal: dict[int, dict[str, object]]
    virtual_results: list[dict[str, object]]
    same_batch_activation_names: set[str]


@dataclass
class FinalizedToolFoldBatch:
    original_calls: list[dict[str, object]]
    bound_plan: ToolFoldPlan
    parsed_folded: list[ParsedFoldCall]
    execution_by_ordinal: dict[int, dict[str, object]]
    virtual_results: list[dict[str, object]]
    ordered_folded_names: list[str]
    authority_by_name: dict[str, CanonicalToolAuthority]
    rejected_entry: ParsedFoldCall | None = None

    async def revalidate(
        self,
        processor_db: object,
        *,
        principal: ToolFoldPrincipal,
        narrowing: object = None,
    ) -> None:
        """Use the borrowed open DB; preserve the original authority exception.

        The caller catches it while still in its DB scope, before __aexit__.
        Keeping it active also preserves exception context if publication fails.
        """
        for name in self.ordered_folded_names:
            first_entry = next(
                entry for entry in self.parsed_folded if entry["tool_name"] == name
            )
            revalidate_kwargs: dict[str, object] = {}
            if narrowing is not None:
                # Only worker runs carry a narrowing; ordinary runs keep the
                # original call shape.
                revalidate_kwargs["narrowing"] = narrowing
            try:
                self.authority_by_name[name] = await revalidate_fresh_tool_authority(
                    processor_db,
                    principal=principal,
                    bound_plan=self.bound_plan,
                    tool_name=name,
                    **revalidate_kwargs,
                )
            except ToolFoldError:
                self.rejected_entry = first_entry
                raise

    def materialize(self, *, activated_names: set[str]) -> AdmissionOutcome:
        """Build only a proposal after the caller's normal DB exit; commit nothing."""
        parsed_folded = self.parsed_folded
        authority_by_name = self.authority_by_name
        virtual_results = self.virtual_results
        execution_by_ordinal = self.execution_by_ordinal
        same_batch_activation_names = {
            entry["tool_name"]
            for entry in parsed_folded
            if entry["envelope"]["operation"] == "activate"
        }
        admitted_activation_names = set(activated_names) | same_batch_activation_names

        for entry in parsed_folded:
            ordinal = int(entry["ordinal"])
            raw_call = entry["raw_call"]
            name = entry["tool_name"]
            envelope = entry["envelope"]
            authority = authority_by_name[name]

            if envelope["operation"] == "activate":
                virtual_results.append(
                    build_virtual_result_entry(
                        ordinal=ordinal,
                        tool_name=name,
                        result=build_activation_public_result(authority),
                        is_error=False,
                        message_metadata={"tool_fold_activation": True},
                    )
                )
                continue

            if name not in admitted_activation_names:
                virtual_results.append(
                    build_protocol_error_entry(
                        ordinal=ordinal,
                        tool_name=name,
                        error_code="tool_fold_activation_required",
                        message=(
                            f"Folded tool '{name}' must be activated in the current execution before execute. "
                            "Call this tool with operation='activate', then retry with operation='execute'."
                        ),
                        retryable=True,
                    )
                )
                continue

            canonical_arguments = envelope["arguments"]
            try:
                validate_canonical_arguments(authority, canonical_arguments)
            except ToolFoldError as exc:
                virtual_results.append(
                    build_protocol_error_entry(
                        ordinal=ordinal,
                        tool_name=name,
                        error_code="tool_fold_arguments_invalid",
                        message=str(exc),
                        retryable=True,
                    )
                )
                continue
            execution_by_ordinal[ordinal] = replace_tool_call_arguments(
                raw_call,
                canonical_arguments,
            )

        return AdmissionOutcome(
            execution_by_ordinal=execution_by_ordinal,
            virtual_results=virtual_results,
            same_batch_activation_names=same_batch_activation_names,
        )


def build_virtual_result_entry(
    *,
    ordinal: int,
    tool_name: str,
    result: dict[str, object],
    is_error: bool,
    message_metadata: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "ordinal": ordinal,
        "tool_name": tool_name,
        "result": clone_json_value(result),
        "is_error": bool(is_error),
        "message_metadata": clone_json_value(message_metadata or {}),
    }



def build_protocol_error_entry(
    *,
    ordinal: int,
    tool_name: str,
    error_code: str,
    message: str,
    retryable: bool,
) -> dict[str, object]:
    result = {
        "success": False,
        "status": "rejected",
        "error_code": str(error_code or "tool_fold_protocol_rejected"),
        "message": str(message or "Tool Fold protocol rejected this call."),
        "retryable": bool(retryable),
    }
    return build_virtual_result_entry(
        ordinal=ordinal,
        tool_name=tool_name,
        result=result,
        is_error=True,
        message_metadata={
            "tool_fold_protocol_rejection": True,
            "tool_fold_error_code": result["error_code"],
            "tool_fold_retryable": bool(retryable),
        },
    )


def prepare_finalized_tool_fold_batch(
    *, original_calls: list[dict[str, object]], bound_plan: ToolFoldPlan,
    authorities: dict[str, CanonicalToolAuthority],
) -> FinalizedToolFoldBatch | None:
    """Parse the already-admitted nonempty plan/calls without runtime access."""
    original_calls = list(original_calls)
    execution_by_ordinal: dict[int, dict[str, object]] = {}
    parsed_folded: list[ParsedFoldCall] = []
    virtual_results: list[dict[str, object]] = []
    folded_occurrence_observed = False

    for ordinal, raw_call in enumerate(original_calls):
        name = tool_call_name(raw_call)
        if name not in authorities:
            execution_by_ordinal[ordinal] = raw_call
            continue

        folded_occurrence_observed = True
        try:
            parsed_args = parse_fold_tool_arguments(tool_call_arguments(raw_call))
            envelope = parse_fold_envelope(parsed_args)
        except ToolFoldError as exc:
            virtual_results.append(
                build_protocol_error_entry(
                    ordinal=ordinal,
                    tool_name=name or "unknown",
                    error_code="tool_fold_invalid_envelope",
                    message=str(exc),
                    retryable=True,
                )
            )
            continue
        parsed_folded.append(
            {
                "ordinal": ordinal,
                "raw_call": raw_call,
                "tool_name": name,
                "envelope": envelope,
            }
        )

    if not folded_occurrence_observed:
        return None

    authority_by_name: dict[str, CanonicalToolAuthority] = {}
    ordered_folded_names = list(
        dict.fromkeys(entry["tool_name"] for entry in parsed_folded)
    )
    return FinalizedToolFoldBatch(
        original_calls=original_calls, bound_plan=bound_plan,
        parsed_folded=parsed_folded, execution_by_ordinal=execution_by_ordinal,
        virtual_results=virtual_results, ordered_folded_names=ordered_folded_names,
        authority_by_name=authority_by_name,
    )



def materialize_virtual_result_events(
    *, calls: list[dict[str, object]], entries: list[dict[str, object]],
) -> list[dict[str, object]]:
    materialized: list[dict[str, object]] = []
    for entry in entries:
        ordinal = entry.get("ordinal")
        if isinstance(ordinal, bool) or not isinstance(ordinal, int):
            raise ToolFoldError("Tool Fold virtual result requires an ordinal")
        if ordinal < 0 or ordinal >= len(calls):
            raise ToolFoldError("Tool Fold virtual result ordinal is outside the finalized batch")
        call = calls[ordinal]
        call_id = tool_call_id(call)
        if not call_id:
            raise ToolFoldError("Tool Fold virtual result requires a stable call id")
        result = clone_json_value(entry.get("result") or {})
        is_error = bool(entry.get("is_error"))
        event_data: dict[str, object] = {
            "tool_name": tool_call_name(call) or str(entry.get("tool_name") or "unknown"),
            "tool_call_id": call_id,
            "tool_args": clone_json_value(tool_call_arguments(call)),
            "result": result,
            "status": str(result.get("status") or ("error" if is_error else "completed")),
            "is_error": is_error,
            "tool_fold_virtual_result": True,
            "message_metadata": clone_json_value(entry.get("message_metadata") or {}),
        }
        if is_error:
            event_data["error_code"] = str(result.get("error_code") or "tool_fold_protocol_rejected")
            event_data["error"] = str(result.get("message") or "Tool Fold protocol rejected this call.")
        materialized.append(
            {
                "event": TOOL_EVENT_RESULT,
                "data": event_data,
                "_tool_fold_ordinal": ordinal,
            }
        )
    return materialized


def merge_events_by_original_ordinal(
    *, calls: list[dict[str, object]],
    actual_events: list[dict[str, object]],
    virtual_events: list[dict[str, object]],
) -> list[dict[str, object]]:
    ordinal_by_id = {
        tool_call_id(call): ordinal
        for ordinal, call in enumerate(calls)
        if tool_call_id(call)
    }
    buckets: dict[int, list[dict[str, object]]] = {
        ordinal: [] for ordinal in range(len(calls))
    }
    unanchored: list[dict[str, object]] = []
    for event in [*actual_events, *virtual_events]:
        explicit_ordinal = event.pop("_tool_fold_ordinal", None)
        if isinstance(explicit_ordinal, int) and not isinstance(explicit_ordinal, bool):
            ordinal = explicit_ordinal
        else:
            data = event.get("data") if isinstance(event.get("data"), dict) else {}
            event_id = str(
                data.get("tool_call_id") or data.get("tool_use_id") or data.get("id") or ""
            ).strip()
            ordinal = ordinal_by_id.get(event_id)
        if isinstance(ordinal, int) and ordinal in buckets:
            buckets[ordinal].append(event)
        else:
            unanchored.append(event)
    return [event for ordinal in range(len(calls)) for event in buckets[ordinal]] + unanchored


def synchronize_execution_tool_call_ids(
    execution_tool_calls: list[dict[str, object]],
    provider_history_tool_calls: list[dict[str, object]],
    executable_ordinals: list[int] | None = None,
) -> None:
    resolved_ordinals = (
        list(executable_ordinals)
        if isinstance(executable_ordinals, list)
        else list(range(len(provider_history_tool_calls)))
    )
    if len(execution_tool_calls) != len(resolved_ordinals):
        raise ToolFoldError(
            "Tool Fold provider-history and execution call counts diverged"
        )
    identity_keys = ("id", "call_id", "tool_call_id", "tool_use_id")
    for execution_call, ordinal in zip(execution_tool_calls, resolved_ordinals):
        if isinstance(ordinal, bool) or not isinstance(ordinal, int):
            raise ToolFoldError("Tool Fold executable ordinal is invalid")
        if ordinal < 0 or ordinal >= len(provider_history_tool_calls):
            raise ToolFoldError("Tool Fold executable ordinal is outside provider history")
        provider_call = provider_history_tool_calls[ordinal]
        provider_call_id = tool_call_id(provider_call)
        if not provider_call_id:
            raise ToolFoldError(
                "Tool Fold provider-history call requires a stable call id"
            )
        if tool_call_name(execution_call) != tool_call_name(provider_call):
            raise ToolFoldError(
                "Tool Fold provider-history and execution call identities diverged"
            )
        replaced = False
        for key in identity_keys:
            if key in execution_call:
                execution_call[key] = provider_call_id
                replaced = True
        if not replaced:
            execution_call["id"] = provider_call_id
