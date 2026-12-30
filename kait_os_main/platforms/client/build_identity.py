from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from kait_os_main.startup.runtime_contracts import APP_NAME, APP_VERSION, APP_VERSION_LABEL


BUILD_IDENTITY_SCHEMA_VERSION = "1.0.0"
BUILD_IDENTITY_FILENAME = "build_identity.resolved.json"


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _load_json_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def resolve_build_identity_file() -> Path | None:
    explicit = os.getenv("KAIT_BUILD_IDENTITY_FILE")
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    candidates.append(Path(__file__).resolve().with_name(BUILD_IDENTITY_FILENAME))
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def get_build_identity() -> dict[str, Any]:
    identity_file = resolve_build_identity_file()
    file_payload = _load_json_file(identity_file) if identity_file else {}

    source_payload = file_payload.get("source") if isinstance(file_payload.get("source"), dict) else {}
    compatibility_payload = file_payload.get("compatibility") if isinstance(file_payload.get("compatibility"), dict) else {}
    build_payload = file_payload.get("build") if isinstance(file_payload.get("build"), dict) else {}
    release_payload = file_payload.get("release") if isinstance(file_payload.get("release"), dict) else {}
    target_detail_payload = file_payload.get("target_detail") if isinstance(file_payload.get("target_detail"), dict) else {}

    product = os.getenv("KAIT_BUILD_PRODUCT") or str(file_payload.get("product") or "KAIT Client")
    version = os.getenv("KAIT_BUILD_VERSION") or str(file_payload.get("version") or APP_VERSION)
    version_label = os.getenv("KAIT_BUILD_VERSION_LABEL") or str(
        file_payload.get("version_label") or f"{APP_NAME} v{version} - MCP Master Pipeline Enabled"
    )
    channel = os.getenv("KAIT_BUILD_CHANNEL") or str(file_payload.get("channel") or "dev")
    target = os.getenv("KAIT_BUILD_TARGET") or str(file_payload.get("target") or "")
    created_at = os.getenv("KAIT_BUILD_CREATED_AT") or str(file_payload.get("created_at") or "")
    commit = os.getenv("KAIT_BUILD_COMMIT") or str(source_payload.get("commit") or "")
    branch = os.getenv("KAIT_BUILD_BRANCH") or str(source_payload.get("branch") or "")
    tag = os.getenv("KAIT_BUILD_TAG") or str(source_payload.get("tag") or "")
    dirty = _parse_bool(os.getenv("KAIT_BUILD_DIRTY") if os.getenv("KAIT_BUILD_DIRTY") is not None else source_payload.get("dirty"))
    dirty_reason = os.getenv("KAIT_BUILD_DIRTY_REASON") or str(source_payload.get("dirty_reason") or "")

    return {
        "schema_version": str(file_payload.get("schema_version") or BUILD_IDENTITY_SCHEMA_VERSION),
        "product": product,
        "runtime_app_name": APP_NAME,
        "version": version,
        "version_label": version_label,
        "app_version": APP_VERSION,
        "app_version_label": APP_VERSION_LABEL,
        "channel": channel,
        "target": target,
        "target_detail": target_detail_payload,
        "created_at": created_at,
        "source": {
            "repository": str(source_payload.get("repository") or ""),
            "commit": commit,
            "branch": branch,
            "tag": tag,
            "dirty": dirty,
            "dirty_reason": dirty_reason,
        },
        "build": build_payload,
        "release": release_payload,
        "compatibility": compatibility_payload,
        "identity_file": str(identity_file) if identity_file else "",
    }


def get_version_label() -> str:
    return str(get_build_identity().get("version_label") or APP_VERSION_LABEL)


def format_build_identity_json() -> str:
    return json.dumps(get_build_identity(), ensure_ascii=False, indent=2, sort_keys=True)
