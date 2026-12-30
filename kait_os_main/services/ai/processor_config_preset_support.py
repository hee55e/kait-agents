"""Pure helpers for Processor-owned config preset comparison and activation.

A preset is a credential-free config snapshot. What counts as a credential is
decided by ``core.common.secret_classifier`` (the single secret owner); this
module keeps only the preset policy on top of it:

- root ``tools``/``allowed_tools`` mirrors are not part of a preset;
- OAuth account bindings (``oauth_profile``, ``oauth_profile_id``,
  ``oauth_account_policy``) stay on the processor like credentials;
- opaque maps such as ``headers``/``extra_body`` keep their non-credential
  entries, and placeholder values under secret keys are dropped like any
  secret-keyed value, so activation always takes credentials from the
  processor's current config;
- ``api_key_env`` and other environment-variable names are references, kept;
- System-One (``provider="typesafe"``) ``questions``/``state`` are evaluation
  data and are kept verbatim.

Activation within the same provider puts back what the sanitizer removed from
the processor's current config: values under secret keys always, and
credential-shaped values under ordinary keys, URLs and list items only where
the preset holds nothing else at that place.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

from kait_os_main.core.common.secret_classifier import (
    PathToken,
    SecretClassifierError,
    SecretHit,
    WalkPolicy,
    walk_and_classify,
)
from kait_os_main.core.execution.processor_type_normalizer import CONTEXT_FREE_PROCESSOR_TYPES

_PRESET_EXCLUDED_ROOT_CONFIG_KEYS = frozenset({"tools", "allowed_tools"})
_ROOT_KEY_SEPARATOR_PATTERN = re.compile(r"[^a-z0-9]+")
_TYPESAFE_DATA_FIELDS = ("questions", "state")
_PRESET_WALK_POLICY = WalkPolicy(
    opaque_maps="classify",
    keep_placeholders=False,
    extra_secret_keys=frozenset({"oauth_profile", "oauth_profile_id", "oauth_account_policy"}),
)
_MISSING = object()


class PresetConfigUnverifiableError(ValueError):
    """A config cannot be walked (nesting beyond the classifier limit), so it cannot be shown credential-free."""

    def __init__(self, error: SecretClassifierError) -> None:
        super().__init__(f"Processor config cannot be checked for credentials: {error}")
        self.code = error.code
        self.pointer = error.pointer


def _normalize_root_key(key: object) -> str:
    return _ROOT_KEY_SEPARATOR_PATTERN.sub("_", str(key).strip().lower()).strip("_")


def _excluded_root_keys(processor_type: str | None) -> frozenset[str]:
    """Root keys that are Processor-owned mirrors rather than preset content.

    For LLM/UTCP processors ``config.tools`` mirrors ``ProcessorUnit.allowed_tools``
    (UTCP bindings) and must not travel in a preset. Context-free processors own
    their tool list in config itself — for a harness those are Claude Code tool
    names, not UTCP bindings — so nothing is excluded for them.
    """

    if processor_type in CONTEXT_FREE_PROCESSOR_TYPES:
        return frozenset()
    return _PRESET_EXCLUDED_ROOT_CONFIG_KEYS


def _scan_preset_config(
    config: object, *, processor_type: str | None = None
) -> tuple[dict[str, object], list[SecretHit]]:
    """Return the credential-free snapshot of ``config`` and the classifier hits behind it."""

    if not isinstance(config, dict):
        return {}, []
    data_fields: dict[str, object] = {}
    if config.get("provider") == "typesafe" and isinstance(config.get("questions"), dict):
        # Question IDs, rubrics and state fields are evaluation data, not auth
        # configuration. Do not silently delete labels like "password"/"token".
        data_fields = {key: deepcopy(config[key]) for key in _TYPESAFE_DATA_FIELDS if key in config}
    excluded = _excluded_root_keys(processor_type)
    walkable = {
        key: value
        for key, value in config.items()
        if key not in data_fields and _normalize_root_key(key) not in excluded
    }
    try:
        sanitized, hits = walk_and_classify(walkable, mode="remove", policy=_PRESET_WALK_POLICY)
    except SecretClassifierError as exc:
        raise PresetConfigUnverifiableError(exc) from exc
    snapshot = dict(sanitized) if isinstance(sanitized, dict) else {}
    return {**snapshot, **data_fields}, hits


def sanitize_preset_config(config: Any, *, processor_type: str | None = None) -> dict[str, Any]:
    """Return a config-only snapshot with tool mirrors and credentials removed.

    Raises ``PresetConfigUnverifiableError`` for a config too deeply nested to walk.
    """

    return _scan_preset_config(config, processor_type=processor_type)[0]


def _provider_id(config: Any) -> str:
    if not isinstance(config, dict):
        return ""
    provider = str(config.get("provider") or "").strip().lower()
    if provider:
        return provider
    legacy = config.get("llm_provider")
    if isinstance(legacy, dict):
        return str(legacy.get("provider") or "").strip().lower()
    return ""


def _child(node: object, token: PathToken) -> object:
    if isinstance(node, dict):
        return node.get(str(token), _MISSING)
    if isinstance(node, list) and isinstance(token, int) and 0 <= token < len(node):
        return node[token]
    return _MISSING


def _lookup(node: object, path: tuple[PathToken, ...]) -> object:
    for token in path:
        node = _child(node, token)
        if node is _MISSING:
            return _MISSING
    return node


def _restore_value(target: dict[str, object], source: object, path: tuple[PathToken, ...]) -> None:
    """Copy ``source`` at ``path`` into ``target``, creating missing objects on the way.

    Lists are never created: a credential inside a list is restored only where
    the preset has the same list position.
    """

    target_node: object = target
    source_node = source
    for token in path[:-1]:
        source_child = _child(source_node, token)
        target_child = _child(target_node, token)
        if isinstance(source_child, dict) and not isinstance(target_child, dict):
            if isinstance(target_node, dict):
                target_child = {}
                target_node[str(token)] = target_child
            elif isinstance(target_node, list) and isinstance(token, int) and target_child is not _MISSING:
                target_child = {}
                target_node[token] = target_child
            else:
                return
        elif not isinstance(source_child, dict) and not (
            isinstance(source_child, list) and isinstance(target_child, list)
        ):
            return
        target_node, source_node = target_child, source_child
    value = deepcopy(_child(source_node, path[-1]))
    last = path[-1]
    if isinstance(target_node, dict):
        target_node[str(last)] = value
    elif isinstance(target_node, list) and isinstance(last, int) and 0 <= last < len(target_node):
        target_node[last] = value


def _restore_hit(
    target: dict[str, object],
    current: object,
    sanitized_current: dict[str, object],
    hit: SecretHit,
) -> None:
    path = hit.path
    if not path:
        return
    if hit.action == "sanitized":
        # URL credentials: restore the current URL only where the preset holds
        # the same URL without them.
        if _lookup(target, path) == _lookup(sanitized_current, path):
            _restore_value(target, current, path)
        return
    if isinstance(path[-1], int):
        # A credential list item was dropped: restore the whole current list when
        # the preset kept that list exactly as the sanitizer produced it.
        parent = path[:-1]
        if parent and _lookup(target, parent) == _lookup(sanitized_current, parent):
            _restore_value(target, current, parent)
        return
    if hit.kind != "key" and _lookup(target, path) is not _MISSING:
        # A credential-shaped value under an ordinary key: the preset's own value
        # at that path wins; only a path the preset left empty is refilled.
        return
    _restore_value(target, current, path)


def preserve_same_provider_credentials(
    preset_config: Any,
    current_config: Any,
) -> dict[str, Any]:
    """Rehydrate current credentials only when activating within the same provider.

    Raises ``PresetConfigUnverifiableError`` when the current config is too deep to walk.
    """

    target = deepcopy(preset_config) if isinstance(preset_config, dict) else {}
    target_provider = _provider_id(target)
    current_provider = _provider_id(current_config)
    if not target_provider or target_provider != current_provider:
        return target
    sanitized_current, hits = _scan_preset_config(current_config)
    for hit in hits:
        if hit.action in {"removed", "sanitized"}:
            _restore_hit(target, current_config, sanitized_current, hit)
    return target


def active_preset_matches_config(
    presets: Any,
    active_preset_id: Any,
    config: Any,
    *,
    processor_type: str | None = None,
) -> bool:
    """Whether canonical config still matches the active credential-free snapshot."""
    active_id = str(active_preset_id or "").strip()
    if not active_id or not isinstance(presets, list):
        return False
    try:
        candidate = sanitize_preset_config(config, processor_type=processor_type)
    except PresetConfigUnverifiableError:
        return False
    for preset in presets:
        if not isinstance(preset, dict):
            continue
        if str(preset.get("preset_id") or "").strip() != active_id:
            continue
        try:
            return sanitize_preset_config(preset.get("config"), processor_type=processor_type) == candidate
        except PresetConfigUnverifiableError:
            return False
    return False
