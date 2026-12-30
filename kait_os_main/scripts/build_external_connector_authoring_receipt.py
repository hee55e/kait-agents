"""Build one fail-closed external connector authoring receipt.

This script is a release/authoring surface only. It validates catalog sources,
evidence references, type-specific design constraints, compiled catalog drift,
and a normalized smoke receipt. It does not import or execute connector runtime
handlers and therefore does not become a second connector execution owner.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

from kait_os_main.connectors.compile_manifest import (
    OUTPUT_PATH,
    SNAPSHOT_PATH,
    build_catalog_snapshot,
    compile_leaf_manifest,
    compile_manifest,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SMOKE_SCHEMA = "kait.external_connector_smoke.v1"
RECEIPT_SCHEMA = "kait.external_connector_authoring_receipt.v1"
_ALLOWED_SMOKE_ROOT_KEYS = {
    "schema",
    "connector_id",
    "status",
    "observed_at",
    "environment",
    "evidence_ref",
    "checks",
}
_ALLOWED_SMOKE_CHECK_KEYS = {"name", "status", "summary", "evidence_ref", "metrics"}
_SECRET_KEY_PATTERN = re.compile(
    r"(?:authorization|access[_-]?token|refresh[_-]?token|api[_-]?key|client[_-]?secret|password|cookie|credential)",
    re.IGNORECASE,
)
_SECRET_VALUE_PATTERN = re.compile(
    r"(?:\bBearer\s+[A-Za-z0-9._~+/=-]+|(?:access|refresh|id)[_-]?token\s*[:=]|api[_-]?key\s*[:=]|client[_-]?secret\s*[:=]|password\s*[:=])",
    re.IGNORECASE,
)
_SEMVER_PIN_PATTERN = re.compile(r"(?:==|@)\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?(?:$|\s)")


class AuthoringReceiptError(ValueError):
    """Raised when the authoring pipeline cannot produce a passing receipt."""


def _load_json(path: Path, *, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise AuthoringReceiptError(f"{label} was not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise AuthoringReceiptError(f"{label} is not valid JSON: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise AuthoringReceiptError(f"{label} must contain one JSON object: {path}")
    return value


def _repo_relative_path(repo_root: Path, raw_path: str, *, label: str) -> tuple[str, Path]:
    candidate = str(raw_path or "").strip().replace("\\", "/")
    if not candidate or "://" in candidate:
        raise AuthoringReceiptError(f"{label} must be a repository-relative file path: {raw_path!r}")
    relative = Path(candidate)
    if relative.is_absolute() or ".." in relative.parts:
        raise AuthoringReceiptError(f"{label} must stay inside the repository: {raw_path!r}")
    resolved = (repo_root / relative).resolve()
    try:
        normalized = resolved.relative_to(repo_root.resolve()).as_posix()
    except ValueError as exc:
        raise AuthoringReceiptError(f"{label} escapes the repository: {raw_path!r}") from exc
    if not resolved.is_file():
        raise AuthoringReceiptError(f"{label} does not exist: {normalized}")
    return normalized, resolved


def _file_evidence(repo_root: Path, raw_path: str) -> dict[str, Any]:
    normalized, resolved = _repo_relative_path(repo_root, raw_path, label="evidence reference")
    data = resolved.read_bytes()
    return {
        "path": normalized,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size_bytes": len(data),
    }


def _collect_manifest_evidence_refs(config: dict[str, Any]) -> list[str]:
    metadata = config.get("metadata")
    if not isinstance(metadata, dict):
        return []

    refs: list[str] = []

    def visit(value: Any, *, key: str = "") -> None:
        if isinstance(value, dict):
            for child_key, child_value in value.items():
                visit(child_value, key=str(child_key))
            return
        if isinstance(value, list):
            for child in value:
                visit(child, key=key)
            return
        if not isinstance(value, str):
            return
        normalized = value.strip().replace("\\", "/")
        if not normalized or "://" in normalized:
            return
        key_lower = key.lower()
        if not any(marker in key_lower for marker in ("research", "evidence", "receipt", "source_note")):
            return
        if Path(normalized).suffix.lower() not in {".md", ".json"}:
            return
        refs.append(normalized)

    visit(metadata)
    return list(dict.fromkeys(refs))


def _locate_external_leaf(repo_root: Path, connector_id: str) -> Path:
    external_root = repo_root / "kait_os_main" / "connectors" / "external"
    matches = [
        path
        for path in external_root.rglob("manifest.json")
        if path.parent.name == connector_id
    ]
    if len(matches) != 1:
        raise AuthoringReceiptError(
            f"Expected exactly one external leaf manifest for '{connector_id}', found {len(matches)}"
        )
    return matches[0]


def _validate_remote_https_url(value: Any, *, label: str) -> str:
    parsed = urlsplit(str(value or "").strip())
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise AuthoringReceiptError(f"{label} must be an absolute HTTPS URL")
    if parsed.username or parsed.password:
        raise AuthoringReceiptError(f"{label} must not contain URL credentials")
    return parsed.geturl()


def _validate_mcp_design(config: dict[str, Any]) -> dict[str, Any]:
    server_config = config.get("mcp_server_config")
    if not isinstance(server_config, dict):
        raise AuthoringReceiptError("MCP connector must declare mcp_server_config")
    transport = str(server_config.get("transport") or "").strip().lower()
    if transport not in {"stdio", "http", "sse"}:
        raise AuthoringReceiptError("MCP transport must be one of stdio/http/sse")

    checks = ["mcp_server_config_present", f"transport:{transport}"]
    if transport == "stdio":
        command = str(server_config.get("command") or "").strip()
        args = server_config.get("args")
        if not command or not isinstance(args, list) or any(not isinstance(item, str) for item in args):
            raise AuthoringReceiptError("stdio MCP connector must declare command and string args")
        runner = Path(command).stem.lower()
        if runner in {"npx", "uvx"}:
            joined = " ".join(args) + " "
            if not _SEMVER_PIN_PATTERN.search(joined):
                raise AuthoringReceiptError(
                    f"Package-backed stdio MCP connector using {runner} must pin an exact semantic version"
                )
            checks.append("package_version_pinned")
    else:
        _validate_remote_https_url(server_config.get("url"), label="remote MCP server URL")
        checks.append("remote_https_endpoint")

    metadata = config.get("metadata")
    capability_surface = metadata.get("capability_surface") if isinstance(metadata, dict) else None
    if not isinstance(capability_surface, dict) or not capability_surface:
        raise AuthoringReceiptError("MCP connector must declare metadata.capability_surface")
    checks.append("capability_surface_declared")
    return {"status": "passed", "mode": "mcp", "checks": checks}


def _validate_rest_design(leaf_path: Path, config: dict[str, Any]) -> dict[str, Any]:
    template_path = leaf_path.with_name("template.json")
    if config.get("is_ready") is False and not template_path.exists():
        return {
            "status": "passed",
            "mode": "rest_disabled_catalog_guidance",
            "checks": ["explicit_is_ready_false", "no_runtime_template"],
        }
    template = _load_json(template_path, label="REST template")
    metadata = config.get("metadata")
    rest_contract = metadata.get("rest_api_contract") if isinstance(metadata, dict) else None
    if not isinstance(rest_contract, dict) or rest_contract.get("contract_version") != 1:
        raise AuthoringReceiptError("Ready REST connector must declare metadata.rest_api_contract.contract_version=1")
    if template.get("contract_version") != 1:
        raise AuthoringReceiptError("Ready REST template must declare contract_version=1")
    if template.get("connector_id") != config.get("connector_id"):
        raise AuthoringReceiptError("REST template connector_id must match the manifest")
    allowed_origins = template.get("allowed_origins")
    if not isinstance(allowed_origins, list) or not allowed_origins:
        raise AuthoringReceiptError("Ready REST template must declare allowed_origins")
    for origin in allowed_origins:
        _validate_remote_https_url(origin, label="REST allowed origin")
    tools = template.get("tools")
    if not isinstance(tools, list) or not tools:
        raise AuthoringReceiptError("Ready REST template must declare at least one tool")
    return {
        "status": "passed",
        "mode": "rest_strict_v1",
        "checks": [
            "two_sided_contract_version",
            "allowed_origins_declared",
            "tool_contracts_compiled",
        ],
    }


def _validate_oauth1_design(leaf_path: Path, config: dict[str, Any]) -> dict[str, Any]:
    if str(config.get("auth_type") or "").strip().lower() != "oauth1_manual":
        raise AuthoringReceiptError("OAuth1 connector must declare auth_type=oauth1_manual")
    template_path = leaf_path.with_name("template.json")
    if not template_path.is_file():
        raise AuthoringReceiptError("OAuth1 connector must declare a template.json")
    return {
        "status": "passed",
        "mode": "oauth1_manual",
        "checks": ["oauth1_manual_auth", "template_present"],
    }


def _validate_design(leaf_path: Path, config: dict[str, Any]) -> dict[str, Any]:
    connector_type = str(config.get("connector_type") or "").strip().lower()
    if connector_type == "mcp":
        return _validate_mcp_design(config)
    if connector_type == "rest":
        return _validate_rest_design(leaf_path, config)
    if connector_type == "oauth1":
        return _validate_oauth1_design(leaf_path, config)
    raise AuthoringReceiptError(f"External authoring pipeline does not support connector_type={connector_type!r}")


def _assert_safe_smoke_value(value: Any, *, path: str = "smoke") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if _SECRET_KEY_PATTERN.search(str(key)):
                raise AuthoringReceiptError(f"Smoke receipt contains a secret-bearing key at {path}.{key}")
            _assert_safe_smoke_value(child, path=f"{path}.{key}")
        return
    if isinstance(value, list):
        for index, child in enumerate(value):
            _assert_safe_smoke_value(child, path=f"{path}[{index}]")
        return
    if isinstance(value, str) and _SECRET_VALUE_PATTERN.search(value):
        raise AuthoringReceiptError(f"Smoke receipt contains secret-like material at {path}")


def _validate_smoke_receipt(path: Path, *, connector_id: str) -> dict[str, Any]:
    smoke = _load_json(path, label="smoke receipt")
    unknown_root = sorted(set(smoke) - _ALLOWED_SMOKE_ROOT_KEYS)
    if unknown_root:
        raise AuthoringReceiptError(f"Smoke receipt contains unsupported root keys: {unknown_root}")
    if smoke.get("schema") != SMOKE_SCHEMA:
        raise AuthoringReceiptError(f"Smoke receipt schema must be {SMOKE_SCHEMA}")
    if smoke.get("connector_id") != connector_id:
        raise AuthoringReceiptError("Smoke receipt connector_id does not match the requested connector")
    if smoke.get("status") != "passed":
        raise AuthoringReceiptError("Smoke receipt status must be passed")

    checks = smoke.get("checks")
    if not isinstance(checks, list) or not checks:
        raise AuthoringReceiptError("Smoke receipt must contain at least one check")
    normalized_checks: list[dict[str, Any]] = []
    for index, check in enumerate(checks):
        if not isinstance(check, dict):
            raise AuthoringReceiptError(f"Smoke check[{index}] must be an object")
        unknown = sorted(set(check) - _ALLOWED_SMOKE_CHECK_KEYS)
        if unknown:
            raise AuthoringReceiptError(f"Smoke check[{index}] contains unsupported keys: {unknown}")
        name = str(check.get("name") or "").strip()
        summary = str(check.get("summary") or "").strip()
        if not name or not summary or check.get("status") != "passed":
            raise AuthoringReceiptError(f"Smoke check[{index}] must have name, summary, and status=passed")
        metrics = check.get("metrics")
        if metrics is not None:
            if not isinstance(metrics, dict) or any(
                not isinstance(key, str)
                or not key.strip()
                or isinstance(value, bool)
                or not isinstance(value, (int, float))
                for key, value in metrics.items()
            ):
                raise AuthoringReceiptError(f"Smoke check[{index}].metrics must contain numeric values only")
        normalized_checks.append(dict(check))

    _assert_safe_smoke_value(smoke)
    return {
        "status": "passed",
        "source": path.as_posix(),
        "observed_at": smoke.get("observed_at"),
        "environment": smoke.get("environment"),
        "evidence_ref": smoke.get("evidence_ref"),
        "checks": normalized_checks,
    }


def _validate_compile_state(repo_root: Path, connector_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    if repo_root.resolve() != REPO_ROOT.resolve():
        raise AuthoringReceiptError("compile-check currently requires the active KAIT repository root")
    compiled = compile_manifest()
    if connector_id not in compiled:
        raise AuthoringReceiptError(f"Connector '{connector_id}' is missing from compiled leaf manifests")

    root_manifest = _load_json(OUTPUT_PATH, label="compiled root manifest")
    expected_root = {key: compiled[key] for key in sorted(compiled)}
    if root_manifest != expected_root:
        raise AuthoringReceiptError("Compiled root manifest is stale; run compile_manifest.py")

    snapshot = _load_json(SNAPSHOT_PATH, label="catalog snapshot")
    expected_snapshot = build_catalog_snapshot(expected_root)
    if snapshot != expected_snapshot:
        raise AuthoringReceiptError("Generated catalog snapshot is stale; run compile_manifest.py")

    return compiled[connector_id], {
        "status": "passed",
        "checks": [
            "leaf_schema_and_semantics",
            "compiled_root_matches_leafs",
            "catalog_snapshot_matches_compiled_root",
        ],
        "connector_count": len(compiled),
    }


def build_external_connector_authoring_receipt(
    *,
    connector_id: str,
    smoke_receipt_path: Path,
    repo_root: Path = REPO_ROOT,
    evidence_refs: Iterable[str] = (),
    generated_at: str | None = None,
) -> dict[str, Any]:
    normalized_connector_id = str(connector_id or "").strip()
    if not normalized_connector_id:
        raise AuthoringReceiptError("connector_id must not be empty")
    repo_root = repo_root.resolve()
    leaf_path = _locate_external_leaf(repo_root, normalized_connector_id)
    compiled_config, compile_check = _validate_compile_state(repo_root, normalized_connector_id)
    leaf_config = _load_json(leaf_path, label="external connector leaf manifest")
    authored_connector_id = str(leaf_config.get("connector_id") or "").strip()
    try:
        canonical_leafs = compile_leaf_manifest(leaf_path)
    except (OSError, ValueError) as exc:
        raise AuthoringReceiptError(f"External connector leaf compilation failed: {exc}") from exc
    canonical_leaf_config = canonical_leafs.get(normalized_connector_id)
    if authored_connector_id != normalized_connector_id or canonical_leaf_config != compiled_config:
        raise AuthoringReceiptError("Compiled connector definition differs from its canonical leaf projection")

    all_evidence_refs = list(evidence_refs) + _collect_manifest_evidence_refs(compiled_config)
    deduplicated_refs = list(dict.fromkeys(str(item).strip() for item in all_evidence_refs if str(item).strip()))
    if not deduplicated_refs:
        raise AuthoringReceiptError("At least one repository evidence reference is required")
    evidence = [_file_evidence(repo_root, item) for item in deduplicated_refs]

    design_gate = _validate_design(leaf_path, compiled_config)
    smoke = _validate_smoke_receipt(smoke_receipt_path, connector_id=normalized_connector_id)
    leaf_relative = leaf_path.relative_to(repo_root).as_posix()
    timestamp = generated_at or datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    return {
        "schema": RECEIPT_SCHEMA,
        "status": "passed",
        "generated_at": timestamp,
        "connector_id": normalized_connector_id,
        "connector_type": compiled_config.get("connector_type"),
        "auth_type": compiled_config.get("auth_type"),
        "authoring_owner": leaf_relative,
        "runtime_owner_unchanged": True,
        "evidence": evidence,
        "design_gate": design_gate,
        "compile_check": compile_check,
        "smoke": smoke,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--connector-id", required=True)
    parser.add_argument("--smoke-receipt", type=Path, required=True)
    parser.add_argument("--evidence-ref", action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--generated-at")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    receipt = build_external_connector_authoring_receipt(
        connector_id=args.connector_id,
        smoke_receipt_path=args.smoke_receipt,
        evidence_refs=args.evidence_ref,
        generated_at=args.generated_at,
    )
    output = args.output
    if not output.is_absolute():
        output = REPO_ROOT / output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": "passed", "connector_id": args.connector_id, "output": str(output)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
