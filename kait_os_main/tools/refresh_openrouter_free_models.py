"""Materialize the OpenRouter free-model catalog into the provider manifest.

Owner of the catalog is OpenRouter's live ``GET /api/v1/models``. This tool is the
only writer of ``providers/profiles/openrouter/manifest.json``'s ``supported_models``
block, so the free list cannot drift from reality by hand-editing.

Why a tool instead of a static list: ``:free`` endpoints rotate weekly. A manifest
that names a retired model makes a processor config unloadable and a silent
"model not found" at call time. Regeneration is cheap; a stale catalog is not.

Usage:
    python -m kait_os_main.tools.refresh_openrouter_free_models            # rewrite
    python -m kait_os_main.tools.refresh_openrouter_free_models --check    # exit 1 if stale
    python -m kait_os_main.tools.refresh_openrouter_free_models --dry-run  # show diff only

``--check`` is the CI/ops gate: it fails when the committed manifest no longer
matches the live free catalog, without touching the file.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path
from typing import Any

MANIFEST_PATH = (
    Path(__file__).resolve().parents[1]
    / "core"
    / "llm_direct"
    / "providers"
    / "profiles"
    / "openrouter"
    / "manifest.json"
)
MODELS_URL = "https://openrouter.ai/api/v1/models"
FREE_SUFFIX = ":free"

# A fallback entry must be able to finish an agent turn. Below this many output
# tokens a model can advertise ``tools`` and still truncate mid-turn.
CHAIN_MIN_MAX_OUTPUT_TOKENS = 16384
_TOOL_ONLY_PARAMS = {"tools", "tool_choice"}

# Hard server-side limit, measured against the live API: a longer ``models``
# array is rejected with 400 "'models' array must have 3 items or fewer."
# The docs do not state this for ``models``, so it is pinned here by evidence.
CHAIN_MAX_ENTRIES = 3

# Operator-owned chain order. The generator derives the eligible pool from the
# live catalog; this file says which of those to try first. It is deliberately
# separate from the manifest so a regeneration cannot erase measured knowledge.
CHAIN_PIN_PATH = MANIFEST_PATH.parent / "chain_pin.json"

# Capability words our runtime understands. Anything else in the upstream payload
# is not invented into the manifest.
_SUPPORTED_PARAM_CAPABILITIES = {
    "tools": "tools",
    "reasoning": "reasoning",
    "structured_outputs": "structured_outputs",
}
_INPUT_MODALITY_CAPABILITIES = {
    "image": "vision",
    "video": "video",
    "audio": "audio",
}


def fetch_models_payload(timeout: float = 30.0) -> dict[str, Any]:
    """Fetch the raw ``/models`` payload once for both catalog and chain."""
    with urllib.request.urlopen(MODELS_URL, timeout=timeout) as response:
        return json.load(response)


def fetch_free_models(timeout: float = 30.0) -> list[dict[str, Any]]:
    """Return the live free-model catalog, normalized to manifest model entries."""
    return normalize_free_models(fetch_models_payload(timeout=timeout))


def _is_alias_route(model: dict[str, Any]) -> bool:
    """True when a catalog entry redirects to another model rather than serving.

    ``~recursive/flint-latest:free`` advertises its own id, context window and
    capabilities but carries ``alias_target.slug = recursive/flint-v1.1``, and a
    live call is served by ``recursive/flint-v1.1:free``. Counting both would
    list one model twice and, worse, make a fallback chain whose "next model" is
    the same model -- a fallback that cannot fall back.

    The field is authoritative; matching the ``~`` prefix or a name pattern would
    be a guess that breaks the moment another alias appears.
    """
    target = model.get("alias_target")
    if isinstance(target, dict) and str(target.get("slug") or "").strip():
        return True
    return False


def _iter_free_raw_models(payload: dict[str, Any]):
    """Yield upstream model dicts that pass the free + zero-price gate."""
    models = payload.get("data")
    if not isinstance(models, list):
        raise RuntimeError("OpenRouter /models response has no 'data' array")

    for model in models:
        model_id = str(model.get("id") or "")
        if not model_id.endswith(FREE_SUFFIX):
            continue

        if _is_alias_route(model):
            continue

        pricing = model.get("pricing") or {}
        # Defensive: the suffix already implies zero, but a mislabeled paid route
        # must never enter a list we advertise as free.
        if str(pricing.get("prompt", "0")) not in {"0", "0.0"}:
            continue
        if str(pricing.get("completion", "0")) not in {"0", "0.0"}:
            continue

        yield model


def normalize_free_models(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize a raw ``/models`` payload into manifest entries.

    Split out from the fetch so the filter/sort contract is testable without
    network access.
    """
    entries: list[dict[str, Any]] = []
    for model in _iter_free_raw_models(payload):
        model_id = str(model.get("id") or "")
        params = set(model.get("supported_parameters") or [])
        architecture = model.get("architecture") or {}
        input_modalities = set(architecture.get("input_modalities") or [])
        top_provider = model.get("top_provider") or {}

        supports = ["text"]
        for modality, capability in _INPUT_MODALITY_CAPABILITIES.items():
            if modality in input_modalities:
                supports.append(capability)
        for param, capability in _SUPPORTED_PARAM_CAPABILITIES.items():
            if param in params:
                supports.append(capability)

        entry: dict[str, Any] = {
            "id": model_id,
            "display_name": str(model.get("name") or model_id),
            "supports": supports,
            "context_window": model.get("context_length"),
            "max_output_tokens": top_provider.get("max_completion_tokens"),
        }
        if not entry["context_window"]:
            entry.pop("context_window")
        if not entry["max_output_tokens"]:
            entry.pop("max_output_tokens")

        # A mandatory-reasoning model always spends completion tokens thinking
        # before it emits anything. Measured: ``meta/muse-ember-1.1:free`` at a
        # 512-token cap returned an empty visible answer with finish_reason
        # "length", and answered correctly once given 4096. Recording the flag
        # lets an operator see which models need headroom before blaming them.
        reasoning = model.get("reasoning")
        if isinstance(reasoning, dict) and reasoning.get("mandatory") is True:
            entry["reasoning_mandatory"] = True

        entries.append(entry)

    # Stable order: agent-capable first, then by context window, then by id.
    # A regenerated manifest must diff cleanly when nothing changed.
    entries.sort(
        key=lambda item: (
            "tools" not in item["supports"],
            -(item.get("context_window") or 0),
            item["id"],
        )
    )
    return entries


def build_free_chain(
    payload: dict[str, Any], limit: int | None = CHAIN_MAX_ENTRIES
) -> list[str]:
    """Derive the server-side fallback chain from the live free catalog.

    Only models that can actually carry an agent turn are eligible. Two shapes
    are excluded by evidence rather than by a hand-maintained blocklist:

    * tool-call-only endpoints (``supported_parameters`` is a subset of
      ``tools``/``tool_choice``) accept nothing else, so they cannot serve as a
      general fallback;
    * endpoints whose ``max_completion_tokens`` is below the chain floor cannot
      finish an agent turn even when they advertise ``tools``.

    Ordering deprioritises ``reasoning.mandatory`` models. A mandatory-reasoning
    model spends completion tokens thinking before it emits anything, so at a
    modest ``max_tokens`` it returns an empty visible answer with
    ``finish_reason: length`` -- measured on ``meta/muse-ember-1.1:free``, which
    answered correctly only once given 4096 tokens. Putting such a model first
    would make the default free path the one most likely to look broken.

    Wall-clock latency is deliberately *not* an input. Measured latency does not
    follow from any catalog field: ``nemotron-3.5-lightning`` reports
    ``mandatory: false`` and still spent 5215 reasoning characters and 14.8s
    where ``nemotron-3.5-super-vl`` took 1.88s. Encoding a speed guess here would
    be a hand-maintained blocklist wearing a rule's clothing, so candidates that
    tie on the fields above are ordered by id and their position is arbitrary.

    Every entry is ``:free`` by construction, so a fallback can never be billed
    at a paid model's price. The result is capped at ``CHAIN_MAX_ENTRIES``
    because the API rejects a longer ``models`` array outright.
    """
    eligible: list[tuple[int, int, str]] = []
    for model in _iter_free_raw_models(payload):
        model_id = str(model.get("id") or "")
        params = set(model.get("supported_parameters") or [])
        if "tools" not in params:
            continue
        if params and params <= _TOOL_ONLY_PARAMS:
            continue

        top_provider = model.get("top_provider") or {}
        max_output = top_provider.get("max_completion_tokens") or 0
        if max_output < CHAIN_MIN_MAX_OUTPUT_TOKENS:
            continue

        reasoning = model.get("reasoning")
        mandatory = 1 if isinstance(reasoning, dict) and reasoning.get("mandatory") is True else 0
        eligible.append((mandatory, model.get("context_length") or 0, model_id))

    eligible.sort(key=lambda item: (item[0], -item[1], item[2]))
    chain = [model_id for _, _, model_id in eligible]
    return chain[:limit] if limit else chain


def load_chain_pin() -> list[str]:
    """Read the operator-owned chain order, if one exists.

    The generator owns *which* models are eligible (free, tool-capable, enough
    output) because those follow from the live catalog. It does not own their
    *order*: measured latency decides that, and latency does not follow from any
    catalog field. Measured on 2026-12-11, ``nemotron-3.5-super-vl`` answered in
    1.88s while ``nemotron-3.5-lightning`` took 14.84s, yet the derived order put
    lightning ahead of it on an id tiebreak.

    Without this file a regeneration would silently discard that knowledge. The
    pin is a plain ordered list of model ids; membership is still validated
    against the live catalog, so a pin cannot smuggle in a retired or paid model.
    """
    if not CHAIN_PIN_PATH.exists():
        return []
    try:
        payload = json.loads(CHAIN_PIN_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"chain pin unreadable, ignoring it: {exc}", file=sys.stderr)
        return []
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        return []
    return [str(item) for item in models if isinstance(item, str) and item.strip()]


def apply_chain_pin(
    derived: list[str], pinned: list[str], *, limit: int = CHAIN_MAX_ENTRIES
) -> list[str]:
    """Put pinned models first, then fill remaining slots from the derived order.

    A pinned id that is no longer eligible is dropped with a warning rather than
    kept: the pin expresses preference among usable models, not a way to force an
    unusable one. Keeping it would put a retired or truncated model back on the
    wire, which is the failure this whole generator exists to prevent.
    """
    eligible = set(derived)
    ordered: list[str] = []
    for model_id in pinned:
        if model_id in ordered:
            continue
        if model_id not in eligible:
            print(
                f"  !chain pin dropped {model_id}: no longer an eligible free model",
                file=sys.stderr,
            )
            continue
        ordered.append(model_id)

    for model_id in derived:
        if len(ordered) >= limit:
            break
        if model_id not in ordered:
            ordered.append(model_id)

    return ordered[:limit]


def load_manifest() -> dict[str, Any]:
    with open(MANIFEST_PATH, encoding="utf-8") as handle:
        return json.load(handle)


def write_manifest(manifest: dict[str, Any]) -> None:
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(MANIFEST_PATH, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def _summarize(entries: list[dict[str, Any]]) -> list[str]:
    return [entry["id"] for entry in entries]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the manifest is stale")
    parser.add_argument("--dry-run", action="store_true", help="print the diff without writing")
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args(argv)

    raw_payload = fetch_models_payload(timeout=args.timeout)
    live = normalize_free_models(raw_payload)
    manifest = load_manifest()
    committed = manifest.get("supported_models") or []

    # The free-only fallback chain is derived from the same live payload, so it
    # cannot drift from the catalog it is drawn from. The operator's measured
    # order is applied on top of the derived pool, never instead of it.
    derived_pool = build_free_chain(raw_payload, limit=None)
    live_chain = apply_chain_pin(derived_pool, load_chain_pin())
    committed_chain = list(
        ((manifest.get("extra_body_defaults") or {}).get("extra_body") or {}).get("models")
        or []
    )

    live_ids = _summarize(live)
    committed_ids = [str(item.get("id")) for item in committed if isinstance(item, dict)]

    added = [model_id for model_id in live_ids if model_id not in committed_ids]
    removed = [model_id for model_id in committed_ids if model_id not in live_ids]

    print(f"live free models: {len(live_ids)}")
    print(f"manifest models:  {len(committed_ids)}")
    for model_id in added:
        print(f"  + {model_id}")
    for model_id in removed:
        print(f"  - {model_id}")

    # The chain is a subset of the catalog with agent-usability constraints, so a
    # catalog change can leave it stale even when no id was added or removed.
    chain_added = [model_id for model_id in live_chain if model_id not in committed_chain]
    chain_removed = [model_id for model_id in committed_chain if model_id not in live_chain]
    print(f"live free chain:   {len(live_chain)}")
    print(f"manifest chain:    {len(committed_chain)}")
    for model_id in chain_added:
        print(f"  +chain {model_id}")
    for model_id in chain_removed:
        print(f"  -chain {model_id}")

    # A capability change on an unchanged id is also drift: a model that loses
    # ``tools`` must stop being offered to tool-bound processors.
    changed: list[str] = []
    committed_by_id = {
        str(item.get("id")): item for item in committed if isinstance(item, dict)
    }
    for entry in live:
        prior = committed_by_id.get(entry["id"])
        if prior is None:
            continue
        if list(prior.get("supports") or []) != entry["supports"]:
            changed.append(entry["id"])
            print(
                f"  ~ {entry['id']}: {prior.get('supports')} -> {entry['supports']}"
            )

    stale = bool(added or removed or changed or chain_added or chain_removed)
    if not stale:
        print("manifest is current")
        return 0

    if args.check:
        print("STALE: run without --check to regenerate")
        return 1
    if args.dry_run:
        print("dry-run: manifest not written")
        return 0

    manifest["supported_models"] = live
    defaults = manifest.get("extra_body_defaults")
    if not isinstance(defaults, dict):
        defaults = {}
    extra_body = defaults.get("extra_body")
    if not isinstance(extra_body, dict):
        extra_body = {}
    # Only the chain is owned here. ``provider`` policy (data_collection/zdr) is
    # left to the operator: forcing it would silently shrink the usable pool.
    extra_body["models"] = live_chain
    defaults["extra_body"] = extra_body
    manifest["extra_body_defaults"] = defaults
    write_manifest(manifest)
    print(f"wrote {MANIFEST_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
