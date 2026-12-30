from __future__ import annotations

from copy import deepcopy
from typing import Any

_VERIFIED_AT = "2026-07-31"

_RATE_CARD_SOURCES: tuple[dict[str, Any], ...] = (
    {
        "provider": "openai",
        "models": ["gpt-6.3-astra"],
        "source_name": "OpenAI GPT-6.3 Astra model card",
        "source_ref": "https://developers.openai.com/api/docs/models/gpt-6.3-astra.md",
        "verified_at": "2026-12-12",
        "snapshot_file": "workbench/reports/dashboard-control-plane/official-rate-card-provenance-20261212/openai_gpt-6.3-astra.md",
        "sha256": "7589e60720ede6414e2bd41992c65ad3dcaffd1eb187bd08d5818e5c9ae832eb",
        # GPT-6.3 Astra has no Ultrafast mode, so the Pacific cutover condition that
        # GPT-6.2 carries is deliberately absent rather than inherited.
        "pricing_conditions": ["input_over_272k", "cache_ttl", "service_tier", "regional_uplift_10pct", "cache_write_lifetimes", "background_completion_window"],
    },
    {
        "provider": "openai",
        "models": ["gpt-6.2-astra"],
        "source_name": "OpenAI GPT-6.2 Astra model card",
        "source_ref": "https://developers.openai.com/api/docs/models/gpt-6.2-astra.md",
        "verified_at": "2026-11-18",
        "snapshot_file": "workbench/reports/dashboard-control-plane/official-rate-card-provenance-20261118/openai_gpt-6.2-astra.md",
        "sha256": "89611cfc6a48262e6e73d2bca8e9aed9c6694b9ae2955a12d16f0d949081d639",
        "pricing_conditions": ["input_over_272k", "cache_ttl", "service_tier", "regional_uplift_10pct", "cache_write_lifetimes", "background_completion_window", "ultrafast_pacific_effective_date"],
    },
    {
        "provider": "openai",
        "models": ["gpt-6.2-sol"],
        "source_name": "OpenAI GPT-6.2 Sol model card",
        "source_ref": "https://developers.openai.com/api/docs/models/gpt-6.2-sol.md",
        "verified_at": "2026-11-18",
        "snapshot_file": "workbench/reports/dashboard-control-plane/official-rate-card-provenance-20261118/openai_gpt-6.2-sol.md",
        "sha256": "3c1aa626387fc854be2560f16620f0c913f4a2aa97e8208d4239efd3279fe913",
        "pricing_conditions": ["input_over_272k", "cache_ttl", "service_tier", "regional_uplift_10pct", "cache_write_lifetimes", "background_completion_window", "ultrafast_pacific_effective_date"],
    },
    {
        "provider": "openai",
        "models": ["gpt-6.1-terra"],
        "source_name": "OpenAI GPT-6.1 Terra model card",
        "source_ref": "https://developers.openai.com/api/docs/models/gpt-6.1-terra.md",
        "verified_at": "2026-10-28",
        "snapshot_file": "workbench/reports/dashboard-control-plane/official-rate-card-provenance-20261028/openai_gpt-6.1-terra.md",
        "sha256": "cd34faa8904d85961ab5fe270f079b8be45a9c876af6c809b38b2c069f687a7a",
        "pricing_conditions": ["input_over_272k", "cache_ttl", "service_tier", "regional_uplift_10pct"],
    },
    # 2026-12-12: the four GPT-6 rows below had no card entry at all, so every request
    # resolved to `none` and rendered UNPRICED. Rates are now in
    # constants.py::_DEFAULT_RATE_CARD; this entry is what makes them CERTIFIED rather
    # than merely populated, because `pricing.py` requires `default_exact` AND a
    # provenance record before it will say `exact`.
    #
    # All four come from ONE document — the full pricing page, not a per-model card —
    # so they share a snapshot. `ultrafast_pacific_effective_date` is deliberately
    # ABSENT: the page attaches that dated cutover to gpt-6.2-astra and gpt-6.2-sol
    # only. gpt-6-astra and gpt-6.1-sol do have Ultrafast rows, but as plain listed
    # prices with no promotion end date, so inheriting 6.2's condition would invent a
    # cutover these models do not have.
    {
        "provider": "openai",
        "models": ["gpt-6-astra", "gpt-6.1-sol", "gpt-6-sol", "gpt-6-luna"],
        "source_name": "OpenAI API pricing (full page, ko-KR)",
        "source_ref": "https://developers.openai.com/ko-KR/api/docs/pricing.md",
        "verified_at": "2026-12-12",
        "snapshot_file": "workbench/reports/dashboard-control-plane/official-rate-card-provenance-20261212/openai_pricing_ko-KR.md",
        "sha256": "56b0cc8d80b93cae39803813d9ce2f5592645d6c24abd99d295332f43f5419b1",
        "pricing_conditions": ["input_over_272k", "cache_ttl", "service_tier", "regional_uplift_10pct", "cache_write_lifetimes", "background_completion_window"],
    },
    {
        "provider": "openai",
        "models": ["gpt-5.6-sol"],
        "source_name": "OpenAI GPT-5.6 Sol model card",
        "source_ref": "https://developers.openai.com/api/docs/models/gpt-5.6-sol.md",
        "verified_at": _VERIFIED_AT,
        "snapshot_file": "openai_gpt-5.6-sol.md",
        "sha256": "f8f6e15bd49b7f633bf15505a7c29b89d62b707f1fcc2d89e6cbdaca918b2dab",
        "pricing_conditions": ["input_over_272k", "cache_write_1.25x"],
    },
    {
        "provider": "openai",
        "models": ["gpt-5.6-terra"],
        "source_name": "OpenAI GPT-5.6 Terra model card",
        "source_ref": "https://developers.openai.com/api/docs/models/gpt-5.6-terra.md",
        "verified_at": _VERIFIED_AT,
        "snapshot_file": "openai_gpt-5.6-terra.md",
        "sha256": "ae457ff287074c2872046fbb330047cce9aecae2b356c8a3d007832325282432",
        "pricing_conditions": ["input_over_272k", "cache_write_1.25x"],
    },
    {
        "provider": "openai",
        "models": ["gpt-5.6-luna"],
        "source_name": "OpenAI GPT-5.6 Luna model card",
        "source_ref": "https://developers.openai.com/api/docs/models/gpt-5.6-luna.md",
        "verified_at": _VERIFIED_AT,
        "snapshot_file": "openai_gpt-5.6-luna.md",
        "sha256": "2936932a747dea148910179c316d4efebbdc638fad76db0074e39e433e93ab01",
        "pricing_conditions": ["input_over_272k", "cache_write_1.25x"],
    },
    {
        "provider": "openai",
        "models": ["gpt-5.5"],
        "source_name": "OpenAI GPT-5.5 model card",
        "source_ref": "https://developers.openai.com/api/docs/models/gpt-5.5.md",
        "verified_at": "2026-08-01",
        "snapshot_file": "openai_gpt-5.5.md",
        "sha256": "c08e6cde02d059b7f337e134bfe8f78f830e39c25671800d5283e83673aec60b",
        "pricing_conditions": ["input_over_272k", "regional_uplift_10pct"],
    },
    # 2026-12-12: these rows were reaching the card through family fallback. Adding the
    # rows fixed the AMOUNT (gpt-5.4-pro was 24x under-billed, gpt-5.4-nano 6.25x
    # over-billed); this entry fixes the CERTIFICATION.
    #
    # They are split by what the page actually documents, because declaring a condition
    # a row does not have is as wrong as omitting one it does:
    #   * gpt-5.5-pro / gpt-5.4-pro publish no cache-write column (shown as "-") and no
    #     Fast row, so only long context, batch and regional uplift apply.
    #   * gpt-5.4 publishes cached input AND a Fast row.
    #   * gpt-5.4-mini / gpt-5.4-nano are single-row models: NO long-context column at
    #     all, so `input_over_272k` must not be declared for them.
    #   * gpt-5.3-codex has Fast and Batch but no long-context column.
    #   * gpt-5-search-api is a single flat row with nothing conditional.
    {
        "provider": "openai",
        "models": ["gpt-5.5-pro", "gpt-5.4-pro"],
        "source_name": "OpenAI API pricing (full page, ko-KR)",
        "source_ref": "https://developers.openai.com/ko-KR/api/docs/pricing.md",
        "verified_at": "2026-12-12",
        "snapshot_file": "workbench/reports/dashboard-control-plane/official-rate-card-provenance-20261212/openai_pricing_ko-KR.md",
        "sha256": "56b0cc8d80b93cae39803813d9ce2f5592645d6c24abd99d295332f43f5419b1",
        "pricing_conditions": ["input_over_272k", "regional_uplift_10pct", "batch"],
    },
    {
        "provider": "openai",
        "models": ["gpt-5.4"],
        "source_name": "OpenAI API pricing (full page, ko-KR)",
        "source_ref": "https://developers.openai.com/ko-KR/api/docs/pricing.md",
        "verified_at": "2026-12-12",
        "snapshot_file": "workbench/reports/dashboard-control-plane/official-rate-card-provenance-20261212/openai_pricing_ko-KR.md",
        "sha256": "56b0cc8d80b93cae39803813d9ce2f5592645d6c24abd99d295332f43f5419b1",
        "pricing_conditions": ["input_over_272k", "cache_ttl", "service_tier", "regional_uplift_10pct", "batch"],
    },
    {
        "provider": "openai",
        "models": ["gpt-5.4-mini", "gpt-5.4-nano"],
        "source_name": "OpenAI API pricing (full page, ko-KR)",
        "source_ref": "https://developers.openai.com/ko-KR/api/docs/pricing.md",
        "verified_at": "2026-12-12",
        "snapshot_file": "workbench/reports/dashboard-control-plane/official-rate-card-provenance-20261212/openai_pricing_ko-KR.md",
        "sha256": "56b0cc8d80b93cae39803813d9ce2f5592645d6c24abd99d295332f43f5419b1",
        "pricing_conditions": ["cache_ttl", "service_tier", "regional_uplift_10pct", "batch"],
    },
    {
        "provider": "openai",
        "models": ["gpt-5.3-codex"],
        "source_name": "OpenAI API pricing (full page, ko-KR)",
        "source_ref": "https://developers.openai.com/ko-KR/api/docs/pricing.md",
        "verified_at": "2026-12-12",
        "snapshot_file": "workbench/reports/dashboard-control-plane/official-rate-card-provenance-20261212/openai_pricing_ko-KR.md",
        "sha256": "56b0cc8d80b93cae39803813d9ce2f5592645d6c24abd99d295332f43f5419b1",
        "pricing_conditions": ["service_tier", "regional_uplift_10pct", "batch"],
    },
    {
        "provider": "openai",
        "models": ["gpt-5-search-api"],
        "source_name": "OpenAI API pricing (full page, ko-KR)",
        "source_ref": "https://developers.openai.com/ko-KR/api/docs/pricing.md",
        "verified_at": "2026-12-12",
        "snapshot_file": "workbench/reports/dashboard-control-plane/official-rate-card-provenance-20261212/openai_pricing_ko-KR.md",
        "sha256": "56b0cc8d80b93cae39803813d9ce2f5592645d6c24abd99d295332f43f5419b1",
        "pricing_conditions": [],
    },
    {
        "provider": "kimi",
        "models": ["kimi-k3"],
        "source_name": "Kimi (Moonshot) K3 pricing",
        "source_ref": "https://platform.kimi.ai/docs/pricing/chat-k3",
        "verified_at": "2026-08-01",
        "snapshot_file": "kimi_k3_pricing.html",
        "sha256": "39fc82fca1aca1b9406e56f97b2c50bb54c623db409008fdf9548fb97bef4ab2",
        "pricing_conditions": [],
    },
    {
        "provider": "anthropic",
        "models": [
            "claude-fable-5",
            "claude-mythos-5",
            "claude-opus-5",
            "claude-opus-4.8",
            "claude-opus-4.7",
            "claude-opus-4.6",
            "claude-opus-4.5",
            "claude-opus-4.1",
            "claude-opus-4",
            "claude-sonnet-5",
            "claude-sonnet-4.6",
            "claude-sonnet-4.5",
            "claude-sonnet-4",
            "claude-haiku-4.5",
            "claude-haiku-4-5",
            "claude-haiku-3.5",
        ],
        "source_name": "Anthropic Claude pricing",
        "source_ref": "https://platform.claude.com/docs/en/about-claude/pricing.md",
        "verified_at": _VERIFIED_AT,
        "snapshot_file": "anthropic_pricing.md",
        "sha256": "0769b253017dc3552f02cd2181eb69599370c68bc32c2e7d3742f3a47f768088",
        "pricing_conditions": ["cache_ttl", "batch", "fast_mode", "inference_geo", "effective_date"],
    },
    {
        "provider": "grok",
        "models": ["grok-4.7"],
        "source_name": "xAI Grok 4.7 API pricing",
        "source_ref": "https://docs.x.ai/developers/pricing.md",
        "verified_at": "2026-09-29",
        "snapshot_file": "workbench/reports/dashboard-control-plane/official-rate-card-provenance-20260929/xai_pricing.md",
        "sha256": "8dc104c1f2470082fc92a57a546018975d94a463239322218aa279174885b5af",
        "pricing_conditions": ["prompt_at_least_200k", "priority", "server_side_tools"],
    },
    {
        "provider": "grok",
        "models": ["grok-4.6"],
        "source_name": "xAI Grok 4.6 API pricing",
        "source_ref": "https://docs.x.ai/developers/pricing.md",
        "verified_at": "2026-08-12",
        "snapshot_file": "workbench/reports/dashboard-control-plane/official-rate-card-provenance-20260812/xai_pricing.md",
        "sha256": "3831b01c56a130591a7da514d8878e9cf3948e57e4387267718b44059dbe806d",
        "pricing_conditions": ["prompt_at_least_200k", "priority", "server_side_tools"],
    },
    {
        "provider": "grok",
        "models": [
            "grok-4.5",
            "grok-4.3",
            "grok-build-0.1",
            "grok-4.20-0309-reasoning",
            "grok-4.20-0309-non-reasoning",
            "grok-4.20-multi-agent-0309",
        ],
        "source_name": "xAI API pricing",
        "source_ref": "https://docs.x.ai/developers/pricing.md",
        "verified_at": _VERIFIED_AT,
        "snapshot_file": "xai_pricing.md",
        "sha256": "b46c4b49e56c208e0cc5799b877fd374a1c9f761159e8d3788fd19b7dbe0b7e9",
        "pricing_conditions": ["prompt_at_least_200k", "batch", "priority", "server_side_tools"],
    },
    {
        "provider": "deepseek",
        # The 2026-12-11 card rows. `deepseek-flash` IS DeepSeek-V4.1-Flash-1017, and
        # the provider's own footnote bills the two retired legacy aliases at the
        # Flash price, so all three share this one verified row. The previous entry
        # pinned a 2026-07-31 snapshot whose rates ($0.14/$0.28) matched no published
        # DeepSeek price and were below even the off-peak rate; keeping it would have
        # certified the corrected rows with evidence that contradicted them.
        "models": [
            "deepseek-flash",
            "deepseek-v4-flash",
            "deepseek-v4-flash-vision-exp",
            "deepseek-v4-pro",
        ],
        "source_name": "DeepSeek API pricing",
        "source_ref": "https://api-docs.deepseek.com/quick_start/pricing/",
        "verified_at": "2026-12-11",
        "snapshot_file": "workbench/reports/dashboard-control-plane/official-rate-card-provenance-20261211/deepseek_pricing.md",
        "sha256": "564a678f24952ddf3bfd58f3c9b3cc77fd47cab16f7b0d64ad9219928be239df",
        "pricing_conditions": [],
    },
)

_RATE_CARD_PROVENANCE_BY_MODEL: dict[tuple[str, str], dict[str, Any]] = {}
for _source in _RATE_CARD_SOURCES:
    for _model in _source["models"]:
        _RATE_CARD_PROVENANCE_BY_MODEL[(str(_source["provider"]), str(_model))] = {
            key: deepcopy(value)
            for key, value in _source.items()
            if key != "models"
        }


def get_rate_card_provenance(provider: str | None, model_key: str | None) -> dict[str, Any] | None:
    key = (str(provider or "").strip().lower(), str(model_key or "").strip().lower())
    value = _RATE_CARD_PROVENANCE_BY_MODEL.get(key)
    return deepcopy(value) if value is not None else None


def get_rate_card_sources() -> list[dict[str, Any]]:
    return deepcopy(list(_RATE_CARD_SOURCES))


__all__ = ["get_rate_card_provenance", "get_rate_card_sources"]
