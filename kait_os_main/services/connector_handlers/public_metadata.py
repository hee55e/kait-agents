"""Public connector metadata projection helpers.

Manifest metadata is an authoring surface. Strict REST connectors opt into an
allowlisted public projection so runtime provenance, secret-owner names, and
provider implementation details do not leak into catalog/detail responses.
Legacy connectors retain their existing projection until migrated.
"""

from __future__ import annotations

from typing import Any

from kait_os_main.utils.json_utils import clone_json_value

STRICT_REST_CONTRACT_VERSION = 1

STRICT_REST_PUBLIC_METADATA_FIELDS = frozenset(
    {
        # Provider grouping and presentation.
        "provider_group",
        "provider_group_id",
        "provider_group_name",
        "provider_surface",
        "credential_profile",
        "service_capabilities",
        # Official/help links.
        "official_url",
        "documentation_url",
        "api_reference_url",
        "service_home_url",
        "oauth_guide_url",
        # Human-facing connector facts.
        "api_family",
        "oauth_provider",
        "base_url",
        "capabilities",
        "capability_docs",
        "notes",
        "lifecycle",
        "api_compatibility",
        # Auth/setup UX contracts. Values are guidance only, never credentials.
        "oauth_setup",
        "token_label",
        "token_setup_guide_url",
        "token_setup_instructions",
        "credential_fields",
        # Existing typed Studio surfaces.
        "settings_panel",
        "settings_schema",
        "skill_surface",
        "capability_surface",
        "ui_group",
    }
)


def get_strict_rest_contract_version(config: dict[str, Any] | None) -> int | None:
    if not isinstance(config, dict) or str(config.get("connector_type") or "").lower() != "rest":
        return None
    metadata = config.get("metadata")
    if not isinstance(metadata, dict):
        return None
    contract = metadata.get("rest_api_contract")
    if not isinstance(contract, dict):
        return None
    raw_version = contract.get("contract_version")
    if isinstance(raw_version, bool):
        return None
    try:
        return int(raw_version)
    except (TypeError, ValueError):
        return None


def is_strict_rest_connector(config: dict[str, Any] | None) -> bool:
    return get_strict_rest_contract_version(config) == STRICT_REST_CONTRACT_VERSION


def project_public_connector_metadata(
    config: dict[str, Any] | None,
    *,
    connector_id: str | None = None,
) -> dict[str, Any]:
    """Project manifest metadata for catalog/detail responses.

    Only strict REST connectors are filtered in contract v1. This preserves
    compatibility for native/MCP/legacy REST surfaces while migrations proceed.
    Native connectors that opted in also get ``policy_config``: the runtime
    policy spec (action rows, stop/observe exclusions, typed fields) so the
    settings UI renders it instead of keeping its own copy.
    """

    if not isinstance(config, dict):
        return {}
    metadata = config.get("metadata")
    if not isinstance(metadata, dict):
        return {}
    if not is_strict_rest_connector(config):
        projected = clone_json_value(metadata)
        if connector_id and str(config.get("connector_type") or "").lower() == "native":
            from kait_os_main.services.system.config_provider import describe_native_connector_policy

            policy_config = describe_native_connector_policy(connector_id)
            if policy_config is not None:
                projected["policy_config"] = policy_config
        return projected
    return {
        key: clone_json_value(value)
        for key, value in metadata.items()
        if key in STRICT_REST_PUBLIC_METADATA_FIELDS
    }


__all__ = [
    "STRICT_REST_CONTRACT_VERSION",
    "STRICT_REST_PUBLIC_METADATA_FIELDS",
    "get_strict_rest_contract_version",
    "is_strict_rest_connector",
    "project_public_connector_metadata",
]
