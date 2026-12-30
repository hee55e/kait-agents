"""Internal implementation facade for cost-control service parts."""

from __future__ import annotations

from importlib import import_module

_EXPORT_MAP: dict[str, tuple[str, str]] = {
    "CostControlConflictError": ("core.errors", "CostControlConflictError"),
    "CostControlNotFoundError": ("core.errors", "CostControlNotFoundError"),
    "_FX_REFRESH_COOLDOWN_SECONDS": ("execution.fx", "_FX_REFRESH_COOLDOWN_SECONDS"),
    "_import_batch_view": ("core.accounting", "_import_batch_view"),
    "_month_window": ("core.accounting", "_month_window"),
    "CostAllocationMixin": ("execution.allocation", "CostAllocationMixin"),
    "CostEvidenceImportMixin": ("execution.evidence_import", "CostEvidenceImportMixin"),
    "CostFxRateMixin": ("execution.fx", "CostFxRateMixin"),
    "CostMutationMixin": ("execution.mutations", "CostMutationMixin"),
    "CostSummaryBuilderMixin": ("execution.summary", "CostSummaryBuilderMixin"),
    "CostUsageLoaderMixin": ("execution.usage_loader", "CostUsageLoaderMixin"),
}

__all__ = [
    "CostAllocationMixin",
    "CostControlConflictError",
    "CostControlNotFoundError",
    "CostEvidenceImportMixin",
    "CostFxRateMixin",
    "CostMutationMixin",
    "CostSummaryBuilderMixin",
    "CostUsageLoaderMixin",
    "_FX_REFRESH_COOLDOWN_SECONDS",
    "_import_batch_view",
    "_month_window",
]


def __getattr__(name: str) -> object:
    if name not in _EXPORT_MAP:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    module_rel, attr = _EXPORT_MAP[name]
    module = import_module(f"{__name__}.{module_rel}")
    value = getattr(module, attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(list(globals().keys()) + __all__)
