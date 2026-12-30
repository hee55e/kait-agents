from __future__ import annotations

from typing import Any


def _extract_model_from_token_usage(token_usage: dict[str, Any] | None) -> str | None:
    if not isinstance(token_usage, dict):
        return None
    prompt = token_usage.get("prompt")
    if isinstance(prompt, dict):
        model = prompt.get("model")
        if isinstance(model, str) and model.strip():
            return model.strip()
    model = token_usage.get("model")
    if isinstance(model, str) and model.strip():
        return model.strip()
    return None


def _infer_provider_from_model(model_name: str | None) -> str | None:
    if not model_name:
        return None
    model = model_name.strip().lower()
    # Aggregator IDs arrive namespaced as "<org>/<model>" (openrouter's
    # "deepseek/deepseek-v4.1-flash") or with a vendor org prefix
    # ("deepseek-ai/DeepSeek-V4.1-Flash-1017"). The VENDOR is named by the model
    # segment, so match that first and fall back to the whole string. Without this a
    # routed model looks provider-less and prices as unpriced even though its rate is
    # in the card.
    for candidate in (model.rsplit("/", 1)[-1], model):
        if candidate.startswith(("gpt-", "o1", "o3")):
            return "openai"
        if candidate.startswith("claude-"):
            return "anthropic"
        if candidate.startswith("gemini-"):
            return "google"
        if candidate.startswith("deepseek-"):
            return "deepseek"
        if candidate.startswith("grok-"):
            return "grok"
        if candidate.startswith("kimi-"):
            return "kimi"
    return None


def _canonical_model_key(provider: str | None, model_name: str | None) -> tuple[str | None, str]:
    """
    Return (canonical_key, resolution_mode).

    resolution_mode:
    - exact: exact model key match
    - family: family/fallback mapping
    - none: cannot resolve
    """
    if not model_name:
        return None, "none"

    provider_key = (provider or "").strip().lower()
    model = model_name.strip().lower()
    if not provider_key:
        provider_key = _infer_provider_from_model(model) or ""

    if provider_key == "openai":
        # Only published exact GPT-6 IDs are priced; never infer future/snapshot rates.
        if model in {
            "gpt-6.3-astra",
            "gpt-6.2-astra",
            "gpt-6.2-sol",
            "gpt-6.1-terra",
            "gpt-6.1-sol",
            "gpt-6-sol",
            "gpt-6-astra",
            "gpt-6-luna",
        }:
            return model, "exact"
        # gpt-5.5 / gpt-5.6-* must resolve before the generic "gpt-5" prefix, which
        # would otherwise swallow them into the (much cheaper) gpt-5 family rate.
        # Unlisted gpt-5.6-* variants deliberately keep falling through to gpt-5:
        # we have no verified rate for them, and a family estimate is honest where
        # an invented exact rate would not be.
        # gpt-5.5-pro must precede gpt-5.5: startswith("gpt-5.5") also matches the
        # pro row, which costs 6x more.
        for exact_openai in ("gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna", "gpt-5.5-pro", "gpt-5.5"):
            if model.startswith(exact_openai):
                return exact_openai, "family" if model != exact_openai else "exact"
        if model == "gpt-5.6":
            # KAIT's own OpenAI manifest declares bare "gpt-5.6" as the official
            # alias that routes to gpt-5.6-sol (core/llm_direct/providers/openai/
            # manifest.json), so it bills at sol's verified rate and must inherit
            # sol's long-context condition — falling through to the gpt-5 family
            # would misprice it 7.5x AND skip the 272K adjudication.
            return "gpt-5.6-sol", "exact"
        # gpt-5.3-codex-spark has NO published rate we verified, so it must stay
        # unpriced rather than inherit codex's row through the prefix below.
        if model.startswith("gpt-5.3-codex-spark"):
            return None, "none"
        if model.startswith("gpt-5.3-codex"):
            return "gpt-5.3-codex", "family" if model != "gpt-5.3-codex" else "exact"
        if model.startswith("gpt-5-search-api"):
            return "gpt-5-search-api", "family" if model != "gpt-5-search-api" else "exact"
        # The pro/mini/nano rows must resolve before the bare gpt-5.4 prefix, which
        # would otherwise swallow them into the base row (pro is 12x its input rate).
        if model.startswith("gpt-5.4-pro"):
            return "gpt-5.4-pro", "exact"
        if model.startswith("gpt-5.4-mini"):
            return "gpt-5.4-mini", "family" if model != "gpt-5.4-mini" else "exact"
        if model.startswith("gpt-5.4-nano"):
            return "gpt-5.4-nano", "family" if model != "gpt-5.4-nano" else "exact"
        if model.startswith("gpt-5.4"):
            return "gpt-5.4", "family" if model != "gpt-5.4" else "exact"
        if model.startswith("gpt-5.2-pro"):
            return "gpt-5.2-pro", "exact"
        if model.startswith("gpt-5.2"):
            return "gpt-5.2", "family" if model != "gpt-5.2" else "exact"
        if model.startswith("gpt-5-mini"):
            return "gpt-5-mini", "family" if model != "gpt-5-mini" else "exact"
        if model.startswith("gpt-5-nano"):
            return "gpt-5-nano", "family" if model != "gpt-5-nano" else "exact"
        if model.startswith("gpt-5.1"):
            return "gpt-5.1", "family" if model != "gpt-5.1" else "exact"
        if model.startswith("gpt-5"):
            return "gpt-5", "family" if model != "gpt-5" else "exact"
        if model.startswith("gpt-4.1-mini"):
            return "gpt-4.1-mini", "family" if model != "gpt-4.1-mini" else "exact"
        if model.startswith("gpt-4.1-nano"):
            return "gpt-4.1-nano", "family" if model != "gpt-4.1-nano" else "exact"
        if model.startswith("gpt-4.1"):
            return "gpt-4.1", "family" if model != "gpt-4.1" else "exact"
        if model.startswith("gpt-4o-mini"):
            return "gpt-4o-mini", "family" if model != "gpt-4o-mini" else "exact"
        if model.startswith("gpt-4o"):
            return "gpt-4o", "family" if model != "gpt-4o" else "exact"
        return None, "none"

    if provider_key == "anthropic":
        # Dotted keys mirror the verified snapshot's model table; ledger ids arrive
        # in dashed form ("claude-opus-4-8"), so both spellings resolve. Versioned
        # generations (5, 4.8..4.5, 4.1) must resolve before the bare "claude-opus-4"
        # / "claude-sonnet-4" prefixes, which carry the RETIRED generation's rate —
        # 3x higher for Opus — and would silently swallow them.
        if model.startswith("claude-mythos-5"):
            return "claude-mythos-5", "family" if model != "claude-mythos-5" else "exact"
        if model.startswith("claude-fable-5"):
            return "claude-fable-5", "family" if model != "claude-fable-5" else "exact"
        if model.startswith("claude-opus-5"):
            return "claude-opus-5", "family" if model != "claude-opus-5" else "exact"
        for opus_version in ("4.8", "4.7", "4.6", "4.5", "4.1"):
            dashed = f"claude-opus-{opus_version.replace('.', '-')}"
            dotted = f"claude-opus-{opus_version}"
            if model.startswith((dotted, dashed)):
                return dotted, "exact" if model in (dotted, dashed) else "family"
        if model.startswith(("claude-opus-4", "claude-opus-4-")):
            return "claude-opus-4", "family"
        if model.startswith("claude-sonnet-5"):
            return "claude-sonnet-5", "family" if model != "claude-sonnet-5" else "exact"
        for sonnet_version in ("4.6", "4.5"):
            dashed = f"claude-sonnet-{sonnet_version.replace('.', '-')}"
            dotted = f"claude-sonnet-{sonnet_version}"
            if model.startswith((dotted, dashed)):
                return dotted, "exact" if model in (dotted, dashed) else "family"
        if model.startswith(("claude-sonnet-4", "claude-sonnet-4-")):
            return "claude-sonnet-4", "family"
        if model.startswith("claude-haiku-4"):
            return "claude-haiku-4-5", "family" if model != "claude-haiku-4-5" else "exact"
        if model.startswith("claude-3-7-sonnet"):
            return "claude-sonnet-3.7", "family"
        if model.startswith("claude-3-5-haiku"):
            return "claude-haiku-3.5", "family"
        if model.startswith("claude-3-haiku"):
            return "claude-haiku-3", "family"
        return None, "none"

    if provider_key == "deepseek":
        # Card keys are DeepSeek's official model names. Anything carrying a V4.1
        # Flash identity resolves to the `deepseek-flash` row: that row IS
        # DeepSeek-V4.1-Flash-1017, and the official page states the retired legacy
        # aliases are served by it and billed at the Flash price. A spelling
        # difference must not drop the model that KAIT actually runs to unpriced.
        # The exact set is checked against the model segment too: an aggregator
        # namespace ("deepseek/deepseek-v4-flash") names the same model as the bare
        # spelling and must not price differently from it.
        bare = model.rsplit("/", 1)[-1]
        if model in {
            "deepseek-flash",
            "deepseek-v4-flash",
            "deepseek-v4-flash-vision-exp",
            "deepseek-v4-pro",
        }:
            return model, "exact"
        if bare in {
            "deepseek-flash",
            "deepseek-v4-flash",
            "deepseek-v4-flash-vision-exp",
            "deepseek-v4-pro",
        }:
            return bare, "exact"
        if bare.startswith("deepseek-"):
            bare = bare[len("deepseek-") :]
        # v4.1 / v4-1 / v4_1 name the same generation; normalize the separator so the
        # three spellings cannot price differently.
        generation = bare.replace("_", "-")
        if generation.startswith("v4.1") and "flash" in generation:
            return "deepseek-flash", "exact"
        # DeepSeek-V4.1-1214 is the 2026-12-14 snapshot of V4.1-Flash: the aggregator
        # endpoint that serves it is named `deepseek-v4-1-flash-1214`, and its
        # tokenizer token IDs match V4.1-Flash-1017 exactly. The snapshot suffix drops
        # the word "flash" from the model id, so the substring test above misses it and
        # the model KAIT actually runs recorded cost_usd=None on every call.
        # It is priced on the Flash row, but as a FAMILY match: DeepSeek's official
        # page names V4.1-Flash-1017 and no published row names the 1214 snapshot, so
        # the rate stays a disclosed family estimate instead of an exact row.
        if generation == "v4.1-1214":
            return "deepseek-flash", "family"
        # Everything else stays unpriced on purpose: `deepseek-chat` and other
        # broad names have no published rate we verified, and guessing one would
        # fabricate a number the provider never quoted.
        return None, "none"

    if provider_key == "kimi":
        if model.startswith("kimi-k3"):
            return "kimi-k3", "family" if model != "kimi-k3" else "exact"
        return None, "none"

    if provider_key == "grok":
        if model.startswith("grok-4.7"):
            return "grok-4.7", "family" if model != "grok-4.7" else "exact"
        if model.startswith("grok-4.6"):
            return "grok-4.6", "family" if model != "grok-4.6" else "exact"
        if model.startswith("grok-4.5"):
            return "grok-4.5", "family" if model != "grok-4.5" else "exact"
        if model.startswith("grok-build-0.1") or model.startswith("grok-code-fast"):
            return "grok-build-0.1", "family" if model != "grok-build-0.1" else "exact"
        if model.startswith("grok-4.3") or model.startswith("grok-latest"):
            return "grok-4.3", "family" if model != "grok-4.3" else "exact"
        for active_420 in (
            "grok-4.20-0309-reasoning",
            "grok-4.20-0309-non-reasoning",
            "grok-4.20-multi-agent-0309",
        ):
            if model.startswith(active_420):
                return active_420, "family" if model != active_420 else "exact"
        if model.startswith("grok-4.20"):
            return "grok-4.3", "family"
        if model.startswith("grok-4-") or model.startswith("grok-3") or model == "grok-4":
            return "grok-4.3", "family"
        return None, "none"

    return None, "none"


__all__ = [
    "_extract_model_from_token_usage",
    "_infer_provider_from_model",
    "_canonical_model_key",
]
