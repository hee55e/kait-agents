"""Contract: starter blueprints use the provider manifest default and warn before first chat.

Measured 2027-01-02 on a clean clone: the six starter ai_blueprint templates pinned
provider=openai-codex, auth_mode=oauth. That pair is not the manifest default (the
openai manifest declares auth_default=device_code, "Sign in with ChatGPT"), and the
template materialize path never validated provider availability, so the very first
conversation failed with "OpenAI Codex OAuth access token is required".

Two contracts are pinned here:
1. every starter blueprint points at the openai manifest default auth mode and a
   model the manifest actually declares;
2. materialize reports a warning when a blueprint processor's provider is not
   connected for the current user, and stays silent when it is available.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from uuid import uuid4

from kait_os_main.services.templates import template_catalog_service as service_module
from kait_os_main.services.templates.template_catalog_service import (
    TemplateCatalogService,
    _blueprint_provider_targets,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
BLUEPRINT_DIR = REPO_ROOT / "kait_os_main" / "template_catalog" / "system" / "ai_blueprint"
OPENAI_MANIFEST = REPO_ROOT / "kait_os_main" / "core" / "llm_direct" / "providers" / "openai" / "manifest.json"

PAYLOAD = {
    "processors": [
        {
            "name": "Assistant AI Primary Processor",
            "processor_type": "llm",
            "config": {
                "provider": "openai",
                "model": "gpt-5.3-codex-spark",
                "auth_mode": "device_code",
            },
        }
    ]
}


def test_starter_blueprints_use_the_openai_manifest_default_auth_mode() -> None:
    manifest = json.loads(OPENAI_MANIFEST.read_text(encoding="utf-8"))
    declared_models = {str(item.get("id")) for item in manifest.get("supported_models") or []}
    files = sorted(BLUEPRINT_DIR.glob("starter_*.json"))
    assert files, "starter blueprints are missing"
    for path in files:
        payload = json.loads(path.read_text(encoding="utf-8"))["payload"]["export_data"]
        processors = [p for p in payload["processors"] if p.get("processor_type") == "llm"]
        assert processors, f"{path.name} has no llm processor"
        for processor in processors:
            config = processor["config"]
            assert config["provider"] == "openai", path.name
            assert config["auth_mode"] == manifest["auth_default"], path.name
            assert config["model"] in declared_models, f"{path.name}: {config['model']}"


def test_provider_targets_are_extracted_from_the_blueprint() -> None:
    assert _blueprint_provider_targets(PAYLOAD) == [
        ("Assistant AI Primary Processor", "openai", "device_code")
    ]
    assert _blueprint_provider_targets({"processors": [{"name": "x", "config": {}}]}) == []


def test_materialize_warns_when_the_provider_is_not_connected(monkeypatch) -> None:
    async def _availability(db, user_id, providers):
        return {"openai": {"status": "setup_required", "setup": ["OAuth", "OPENAI_API_KEY"]}}

    monkeypatch.setattr(service_module, "build_provider_availability_index", _availability)
    service = TemplateCatalogService(db=None, user_id=uuid4())
    warnings = asyncio.run(service._provider_connection_warnings(PAYLOAD))
    assert len(warnings) == 1
    text = warnings[0]
    assert "Assistant AI Primary Processor" in text
    assert "openai" in text
    assert "device_code" in text
    assert "not connected yet" in text
    assert "OPENAI_API_KEY" in text


def test_materialize_stays_silent_when_the_provider_is_available(monkeypatch) -> None:
    async def _availability(db, user_id, providers):
        return {"openai": {"status": "available", "auth": ["api_key"]}}

    monkeypatch.setattr(service_module, "build_provider_availability_index", _availability)
    service = TemplateCatalogService(db=None, user_id=uuid4())
    assert asyncio.run(service._provider_connection_warnings(PAYLOAD)) == []


def test_availability_lookup_failure_never_blocks_materialize(monkeypatch) -> None:
    async def _availability(db, user_id, providers):
        raise RuntimeError("projection unavailable")

    monkeypatch.setattr(service_module, "build_provider_availability_index", _availability)
    service = TemplateCatalogService(db=None, user_id=uuid4())
    assert asyncio.run(service._provider_connection_warnings(PAYLOAD)) == []
