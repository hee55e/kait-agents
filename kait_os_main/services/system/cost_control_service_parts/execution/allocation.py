"""Managed-cost allocation of provider and operating costs onto explicit scopes."""
# quality-gate: allow-any because=audit/snapshot state is JSON-compatible untyped data at this boundary; code moved verbatim from cost_control_service.py (cost_control_service split), annotation-level Any count unchanged

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Any
from uuid import UUID

from kait_os_main.db_models.cost_control import OperatingCostEntry, ProviderBillingStatement
from kait_os_main.schemas.cost_control import CostBreakdownItem

from ..core.accounting import (
    _BREAKDOWN_ORDER,
    _as_decimal,
    _currency_to_krw,
    _money_float,
    _scope_identity,
    _UsageRecord,
)


class CostAllocationMixin:
    """Distribute complete invoices and scoped operating costs across breakdown items."""

    def _apply_cost_allocations(
        self,
        breakdowns: dict[str, list[CostBreakdownItem]],
        *,
        usage_records: list[_UsageRecord],
        complete_statement_krw: dict[str, Decimal],
        billing_rows: list[ProviderBillingStatement],
        operating_rows: list[OperatingCostEntry],
        user_id: UUID,
        fx_rate: Decimal | None,
    ) -> tuple[str, list[str]]:
        """Project provider and direct operating costs onto every explicit scope.

        Complete provider statements replace the same provider's substitute cost and
        are distributed only by priced ledger cost.  Missing/conditional weights stay
        visible as partial reasons.  Operating costs are projected only when an owner
        supplied an explicit scope; shared costs remain unallocated by design.
        """

        item_lookup: dict[tuple[str, str], CostBreakdownItem] = {}
        state: dict[tuple[str, str], dict[str, Any]] = {}

        def ensure_item(scope_type: str, scope_key: str, scope_label: str) -> CostBreakdownItem:
            identity = (scope_type, scope_key)
            item = item_lookup.get(identity)
            if item is None:
                item = CostBreakdownItem(
                    scope_type=scope_type,
                    scope_key=scope_key,
                    scope_label=scope_label or scope_key,
                    session_count=0,
                    substitute_cost_usd=0,
                    substitute_cost_krw=0,
                    priced_tokens=0,
                    unpriced_tokens=0,
                    status="measured",
                    pricing_accuracy_status="exact",
                )
                breakdowns.setdefault(scope_type, []).append(item)
                item_lookup[identity] = item
            state.setdefault(
                identity,
                {
                    "provider": Decimal("0"),
                    "operating": Decimal("0"),
                    "provider_known": False,
                    "operating_known": False,
                    "has_actual": False,
                    "has_substitute": False,
                    "provider_reasons": set(),
                    "operating_reasons": set(),
                },
            )
            return item

        for scope_type, items in breakdowns.items():
            for item in items:
                identity = (scope_type, item.scope_key)
                item_lookup[identity] = item
                state.setdefault(
                    identity,
                    {
                        "provider": Decimal("0"),
                        "operating": Decimal("0"),
                        "provider_known": False,
                        "operating_known": False,
                        "has_actual": False,
                        "has_substitute": False,
                        "provider_reasons": set(),
                        "operating_reasons": set(),
                    },
                )

        provider_priced_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        provider_has_unpriced: dict[str, bool] = defaultdict(bool)
        provider_has_conditional_weights: dict[str, bool] = defaultdict(bool)
        for record in usage_records:
            if record.cost_usd is None:
                provider_has_unpriced[record.provider] = True
            else:
                provider_priced_totals[record.provider] += record.cost_usd
                if record.accuracy_status != "exact":
                    provider_has_conditional_weights[record.provider] = True

        global_reasons: set[str] = set()
        if not operating_rows:
            global_reasons.add("operating_costs_not_connected")
        partial_statement_providers = {
            row.provider for row in billing_rows if row.coverage_status == "partial"
        }
        for provider in sorted(partial_statement_providers):
            global_reasons.add(f"provider_billing_partial:{provider}")

        usage_providers = {record.provider for record in usage_records}
        for provider in complete_statement_krw:
            if provider not in usage_providers:
                global_reasons.add(f"provider_invoice_without_usage:{provider}")
            elif provider_priced_totals.get(provider, Decimal("0")) <= 0:
                global_reasons.add(f"provider_invoice_without_priced_allocation_weight:{provider}")

        for record in usage_records:
            provider = record.provider
            actual_amount = complete_statement_krw.get(provider)
            priced_total = provider_priced_totals.get(provider, Decimal("0"))
            for scope_type in _BREAKDOWN_ORDER:
                scope_key, scope_label = _scope_identity(record, scope_type, user_id)
                item = ensure_item(scope_type, scope_key, scope_label)
                item_state = state[(scope_type, scope_key)]

                if actual_amount is not None:
                    if record.cost_usd is not None and priced_total > 0:
                        item_state["provider"] += actual_amount * record.cost_usd / priced_total
                        item_state["provider_known"] = True
                        item_state["has_actual"] = True
                    else:
                        item_state["provider_reasons"].add("provider_invoice_share_missing_priced_usage")
                    if provider_has_unpriced.get(provider):
                        item_state["provider_reasons"].add("provider_invoice_share_based_on_partial_priced_usage")
                        global_reasons.add(f"provider_invoice_partial_priced_usage:{provider}")
                    if provider_has_conditional_weights.get(provider):
                        item_state["provider_reasons"].add("provider_invoice_allocation_weight_conditional")
                        global_reasons.add(f"provider_invoice_conditional_allocation_weight:{provider}")
                    item_state["provider_reasons"].update(record.accuracy_reasons)
                    continue

                if record.cost_usd is None:
                    item_state["provider_reasons"].add("unpriced_usage_not_allocated")
                    global_reasons.add(f"unpriced_provider_usage:{provider}")
                    continue
                if fx_rate is None:
                    item_state["provider_reasons"].add("provider_cost_fx_missing")
                    global_reasons.add("provider_cost_fx_missing")
                    continue
                item_state["provider"] += record.cost_usd * fx_rate
                item_state["provider_known"] = True
                item_state["has_substitute"] = True
                if record.accuracy_status != "exact":
                    item_state["provider_reasons"].add("substitute_cost_conditional_estimate")
                    item_state["provider_reasons"].update(record.accuracy_reasons)
                    global_reasons.add(f"conditional_substitute_cost:{provider}")

        shared_operating_cost = False
        for row in operating_rows:
            amount_krw = _currency_to_krw(row.currency, _as_decimal(row.amount), fx_rate)
            if not row.allocation_scope_type or not row.allocation_scope_key:
                shared_operating_cost = True
                global_reasons.add("shared_operating_cost_unallocated")
                continue
            item = ensure_item(
                row.allocation_scope_type,
                row.allocation_scope_key,
                row.allocation_scope_label or row.allocation_scope_key,
            )
            item_state = state[(item.scope_type, item.scope_key)]
            if amount_krw is None:
                item_state["operating_reasons"].add("operating_cost_fx_missing")
                global_reasons.add("operating_cost_fx_missing")
            else:
                item_state["operating"] += amount_krw
                item_state["operating_known"] = True

        for identity, item_state in state.items():
            item = item_lookup[identity]
            has_usage = item.priced_tokens > 0 or item.unpriced_tokens > 0 or item.session_count > 0
            provider_reasons = set(item_state["provider_reasons"])
            operating_reasons = set(item_state["operating_reasons"])
            item_providers = {
                record.provider
                for record in usage_records
                if _scope_identity(record, item.scope_type, user_id)[0] == item.scope_key
            }
            if item_providers & partial_statement_providers:
                provider_reasons.add("provider_billing_partial_evidence_only")
            if not operating_rows:
                operating_reasons.add("operating_costs_not_connected")
            if shared_operating_cost:
                operating_reasons.add("shared_operating_cost_unallocated")

            provider_known = bool(item_state["provider_known"]) or not has_usage
            operating_known = bool(item_state["operating_known"]) or not operating_reasons
            provider_amount = item_state["provider"] if provider_known else None
            operating_amount = item_state["operating"] if operating_known else None

            item.provider_cost_krw = _money_float(provider_amount, places=2)
            item.operating_cost_krw = _money_float(operating_amount, places=2)
            if item_state["has_actual"] and item_state["has_substitute"]:
                item.provider_cost_basis = "mixed"
            elif item_state["has_actual"]:
                item.provider_cost_basis = "actual_invoice_share"
            elif item_state["has_substitute"]:
                item.provider_cost_basis = "substitute_usage"
            else:
                item.provider_cost_basis = "none"

            known_total = item_state["provider"] + item_state["operating"]
            has_known_component = provider_known or operating_known
            item.managed_cost_krw = _money_float(known_total, places=2) if has_known_component else None
            reasons = sorted(provider_reasons | operating_reasons)
            item.allocation_reasons = reasons
            if not reasons:
                item.allocation_status = "measured"
            elif "provider_cost_fx_missing" in reasons or "operating_cost_fx_missing" in reasons:
                item.allocation_status = "fx_missing" if not has_known_component else "partial"
            elif "unpriced_usage_not_allocated" in reasons and not item_state["provider_known"]:
                item.allocation_status = "unpriced" if not item_state["operating_known"] else "partial"
            else:
                item.allocation_status = "partial"

        for items in breakdowns.values():
            items.sort(
                key=lambda item: (
                    item.managed_cost_krw if item.managed_cost_krw is not None else -1,
                    item.priced_tokens + item.unpriced_tokens,
                    item.scope_label,
                ),
                reverse=True,
            )

        any_known_allocation = any(
            item.managed_cost_krw is not None
            for items in breakdowns.values()
            for item in items
        )
        if global_reasons:
            return ("partial" if any_known_allocation else "unavailable"), sorted(global_reasons)
        if not usage_records and not operating_rows and not complete_statement_krw:
            return "unavailable", ["no_cost_evidence"]
        return "complete", []
