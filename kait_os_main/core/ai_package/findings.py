"""Finding model and finding-code registry for AI packages.

A Finding is one reportable fact about a package operation (export, inspect,
preflight, import): something excluded, renamed, normalized, missing or unsafe.
Every code comes from ``FINDING_CODES``: the registry owns the code, its default
severity and its English message template. ``finding_codes.json`` next to this
module is generated from the registry (``python -m
kait_os_main.core.ai_package.findings --write``) so other surfaces (Studio
locales, docs) can check their coverage without importing Python.

Findings declared by a package publisher (the manifest's ``omitted`` list) are
untrusted: ``publisher_declared_findings`` keeps only registered codes, never
lowers a registry severity, never uses the publisher's message text, reduces
details to bounded plain-text primitives, and caps the count.
"""

from __future__ import annotations

import argparse
import itertools
import math
import re
import string
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from kait_os_main.core.common.archive_policy import ArchivePolicyError
from kait_os_main.core.common.canonical_json import (
    StrictJsonError,
    canonical_json_bytes,
    is_json_pointer,
)
from kait_os_main.core.common.safe_yaml import SafeYamlError
from kait_os_main.core.common.unicode_safety import escape_unsafe_text, strip_unsafe_text

Severity = Literal["info", "warning", "blocking"]
FindingOrigin = Literal["engine", "publisher_declared"]

SEVERITY_RANK: Mapping[str, int] = MappingProxyType({"info": 0, "warning": 1, "blocking": 2})
FINDING_CODE_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
FINDING_CODES_SCHEMA = "kait.ai_package.finding_codes.v1"
FINDING_CODES_JSON_PATH = Path(__file__).with_name("finding_codes.json")

MAX_PUBLISHER_FINDINGS = 1000
MAX_PUBLISHER_DETAIL_KEYS = 32
MAX_PUBLISHER_KEY_CHARS = 64
MAX_PUBLISHER_STRING_CHARS = 512
MAX_PUBLISHER_LIST_ITEMS = 32
MAX_PUBLISHER_PATH_CHARS = 1024
MAX_MESSAGE_VALUE_CHARS = 256
_MAX_SAFE_INTEGER = 2**53 - 1
_UNSUPPORTED_DETAIL_VALUE = "[unsupported value]"
# Codes the engine emits about publisher declarations; a publisher cannot declare them.
_ENGINE_ONLY_CODES = frozenset({"unknown_publisher_finding", "publisher_findings_truncated"})


@dataclass(frozen=True)
class FindingCode:
    """One registry entry. ``message_template`` uses ``str.format`` named fields."""

    code: str
    default_severity: Severity
    message_template: str

    @property
    def fields(self) -> tuple[str, ...]:
        return _template_fields(self.code, self.message_template)


def _template_fields(code: str, template: str) -> tuple[str, ...]:
    fields: list[str] = []
    for _literal, field_name, format_spec, conversion in string.Formatter().parse(template):
        if field_name is None:
            continue
        if not field_name.isidentifier() or format_spec or conversion:
            raise ValueError(f"finding {code}: template fields must be plain names, got {field_name!r}")
        if field_name not in fields:
            fields.append(field_name)
    return tuple(fields)


_ENTRIES: tuple[FindingCode, ...] = (
    # --- publisher declarations -------------------------------------------------
    FindingCode(
        "unknown_publisher_finding",
        "warning",
        "The package declares a finding code this KAIT version does not recognize: {declared_code}.",
    ),
    FindingCode(
        "publisher_findings_truncated",
        "warning",
        "The package declares {declared_count} findings; only the first {kept_count} are reported.",
    ),
    # --- package identity and format --------------------------------------------
    FindingCode("package_id_reserved", "blocking", "Package id {package_id} uses a reserved prefix."),
    FindingCode("publisher_unverified", "warning", "The package publisher is not verified."),
    FindingCode(
        "package_already_installed",
        "warning",
        "Package {package_id} {version} is already installed; this install is added side by side.",
    ),
    FindingCode(
        "package_version_digest_conflict",
        "warning",
        "Package {package_id} {version} is already known with different contents.",
    ),
    FindingCode(
        "signature_present_unverified",
        "info",
        "The package carries a signature file that KAIT does not verify.",
    ),
    FindingCode("plugin_manifest_mismatch", "blocking", "plugin.json does not match the package manifest."),
    FindingCode("unknown_field", "blocking", "The document contains a field this format version does not define."),
    FindingCode(
        "format_feature_unsupported",
        "blocking",
        "The package uses a format feature this KAIT version does not support.",
    ),
    FindingCode(
        "backup_package_not_promotable",
        "blocking",
        "A backup package cannot be promoted to a shared template.",
    ),
    # --- secrets ----------------------------------------------------------------
    FindingCode("secret_value_detected", "blocking", "A value that looks like a secret ({kind}) was found."),
    FindingCode(
        "secret_value_present_in_package",
        "warning",
        "The package contains a value that looks like a secret ({kind}).",
    ),
    FindingCode(
        "legacy_placeholder_value",
        "warning",
        "A sensitive field holds a legacy ${{KEY}} placeholder instead of a value reference.",
    ),
    # --- export selection and portability ----------------------------------------
    FindingCode("excluded_by_author", "info", "The author excluded {count} item(s) from the package."),
    FindingCode(
        "subgraph_target_not_packaged",
        "blocking",
        "A subgraph node targets an AI outside the package; export those AIs together as a team.",
    ),
    FindingCode(
        "subgraph_target_dynamic",
        "warning",
        "A subgraph node target is computed at run time and cannot be packaged.",
    ),
    FindingCode(
        "skill_selection_all_materialized",
        "warning",
        "The processor used every visible skill; the package binds the {count} skill(s) visible at export.",
    ),
    FindingCode("skill_license_unknown", "warning", "Skill {skill} declares no license."),
    FindingCode("skill_license_restrictive", "warning", "Skill {skill} has a restrictive license ({license})."),
    FindingCode(
        "skill_renamed_on_import",
        "warning",
        "Skill {original_name} was installed as {new_name} because that name is already in use.",
    ),
    FindingCode(
        "system_skill_version_differs",
        "info",
        "System skill {skill} differs from the version the package was built with.",
    ),
    FindingCode("corpus_edge_merged", "info", "{count} duplicate corpus edge(s) were merged."),
    FindingCode(
        "corpus_edge_deduplicated",
        "info",
        "{count} corpus edge(s) already existed and were not created again.",
    ),
    FindingCode(
        "corpus_revision_ref_converted",
        "info",
        "{count} corpus revision reference(s) were converted to external labels.",
    ),
    FindingCode(
        "user_corpus_binding_reset",
        "warning",
        "A user corpus binding was removed; bind it again after install.",
    ),
    FindingCode("user_memory_not_packaged", "warning", "User memory is not included in the package."),
    FindingCode(
        "unmapped_uuid_reference",
        "warning",
        "A reference to an object outside the package was found.",
    ),
    FindingCode(
        "worker_memory_project_key_unresolved",
        "warning",
        "Worker memory is keyed to a host project path and must be re-keyed after install.",
    ),
    FindingCode(
        "modification_history_not_packaged",
        "warning",
        "Graph modification history is not included in the package.",
    ),
    FindingCode(
        "governance_assignments_not_packaged",
        "info",
        "Governance assignments are not included in the package.",
    ),
    FindingCode(
        "delegation_boundary_not_packaged",
        "warning",
        "The team's delegation boundary is not included in the package.",
    ),
    # --- import ------------------------------------------------------------------
    FindingCode("value_normalized_on_import", "info", "A value was normalized during import."),
    FindingCode("model_unavailable", "warning", "Model {model} from provider {provider} is not available."),
    FindingCode(
        "model_availability_unknown",
        "info",
        "Availability of model {model} from provider {provider} could not be checked.",
    ),
    FindingCode(
        "tool_unavailable_in_profile",
        "warning",
        "Tool {tool} is not available under the active capability profile.",
    ),
    FindingCode(
        "sandbox_node_shadowed_by_existing",
        "warning",
        "Sandbox node type {node_type} already exists; the existing definition is used.",
    ),
    FindingCode(
        "existing_binding_affected",
        "warning",
        "Installing the package changes the tools or skills resolved by {count} existing processor(s).",
    ),
    # --- strict JSON (core.common.canonical_json) --------------------------------
    FindingCode("json_bom_present", "blocking", "The JSON document starts with a byte order mark."),
    FindingCode("json_duplicate_key", "blocking", "The JSON document repeats an object key."),
    FindingCode("json_invalid", "blocking", "The JSON document is not valid JSON."),
    FindingCode("json_invalid_utf8", "blocking", "The JSON document is not valid UTF-8."),
    FindingCode("json_non_finite_number", "blocking", "The JSON document contains NaN or Infinity."),
    FindingCode("json_too_deep", "blocking", "The JSON document is nested too deeply."),
    FindingCode("json_too_large", "blocking", "The JSON document is too large."),
    # --- strict YAML (core.common.safe_yaml) -------------------------------------
    FindingCode("yaml_alias_forbidden", "blocking", "The YAML document uses anchors or aliases."),
    FindingCode("yaml_duplicate_key", "blocking", "The YAML document repeats a mapping key."),
    FindingCode("yaml_invalid", "blocking", "The YAML document is not valid YAML."),
    FindingCode("yaml_merge_key_forbidden", "blocking", "The YAML document uses merge keys."),
    FindingCode("yaml_too_deep", "blocking", "The YAML document is nested too deeply."),
    FindingCode("yaml_too_large", "blocking", "The YAML document is too large."),
    # --- archive policy (core.common.archive_policy) -----------------------------
    FindingCode(
        "archive_bomb_suspected",
        "blocking",
        "Archive member {member} looks like a decompression bomb.",
    ),
    FindingCode("archive_invalid", "blocking", "The package is not a readable archive."),
    FindingCode(
        "archive_member_compression_unsupported",
        "blocking",
        "Archive member {member} uses an unsupported compression method.",
    ),
    FindingCode("archive_member_corrupt", "blocking", "Archive member {member} is corrupt."),
    FindingCode(
        "archive_member_duplicate",
        "blocking",
        "Archive member {member} collides with another member.",
    ),
    FindingCode("archive_member_encrypted", "blocking", "Archive member {member} is encrypted."),
    FindingCode(
        "archive_member_name_invalid",
        "blocking",
        "Archive member {member} has an unsafe name ({reason}).",
    ),
    FindingCode(
        "archive_member_name_not_utf8",
        "blocking",
        "Archive member {member} has a non-ASCII name without the UTF-8 flag.",
    ),
    FindingCode("archive_member_not_regular", "blocking", "Archive member {member} is not a regular file."),
    FindingCode(
        "archive_member_outside_root",
        "blocking",
        "Package entry {member} resolves outside the package root.",
    ),
    FindingCode(
        "archive_member_symlink",
        "blocking",
        "Archive member {member} is a symbolic link, junction or reparse point.",
    ),
    FindingCode("archive_too_large", "blocking", "The archive exceeds its {limit} limit."),
)


def _build_registry(entries: tuple[FindingCode, ...]) -> Mapping[str, FindingCode]:
    pattern = re.compile(FINDING_CODE_PATTERN)
    registry: dict[str, FindingCode] = {}
    for entry in entries:
        if not pattern.fullmatch(entry.code):
            raise ValueError(f"invalid finding code: {entry.code!r}")
        if entry.default_severity not in SEVERITY_RANK:
            raise ValueError(f"finding {entry.code}: invalid severity {entry.default_severity!r}")
        if entry.code in registry:
            raise ValueError(f"duplicate finding code: {entry.code}")
        _template_fields(entry.code, entry.message_template)
        registry[entry.code] = entry
    return MappingProxyType(registry)


FINDING_CODES: Mapping[str, FindingCode] = _build_registry(_ENTRIES)


def registry_codes() -> tuple[str, ...]:
    """All registered finding codes, sorted."""

    return tuple(sorted(FINDING_CODES))


def finding_code(code: str) -> FindingCode:
    """Return a registry entry; unknown codes raise ``KeyError``."""

    try:
        return FINDING_CODES[code]
    except KeyError:
        raise KeyError(f"unregistered finding code: {code!r}") from None


class Finding(BaseModel):
    """One reportable fact. ``path`` is an RFC 6901 JSON Pointer ("" = document root)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    code: str = Field(pattern=FINDING_CODE_PATTERN)
    severity: Severity
    path: str = ""
    message: str = Field(min_length=1)
    details: dict[str, JsonValue] = Field(default_factory=dict)
    origin: FindingOrigin = "engine"

    @field_validator("path")
    @classmethod
    def _path_is_json_pointer(cls, value: str) -> str:
        if not is_json_pointer(value):
            raise ValueError("path must be an RFC 6901 JSON Pointer")
        return value

    @field_validator("path", "message")
    @classmethod
    def _text_is_strict_utf8(cls, value: str) -> str:
        # Same rule as details: a Finding must always serialize as canonical JSON.
        canonical_json_bytes(value)
        return value

    @field_validator("details")
    @classmethod
    def _details_are_canonical_json(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        canonical_json_bytes(value)
        return value


def _message_value(value: JsonValue) -> str:
    if isinstance(value, str):
        return strip_unsafe_text(value, max_length=MAX_MESSAGE_VALUE_CHARS)
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return strip_unsafe_text(", ".join(_message_value(item) for item in value), max_length=MAX_MESSAGE_VALUE_CHARS)
    text = canonical_json_bytes(value).decode("utf-8")
    return strip_unsafe_text(text, max_length=MAX_MESSAGE_VALUE_CHARS)


def render_message(code: str, details: Mapping[str, JsonValue]) -> str:
    """Render a registry template with plain-text detail values."""

    entry = finding_code(code)
    missing = [field for field in entry.fields if field not in details]
    if missing:
        raise ValueError(f"finding {code} requires detail field(s): {', '.join(missing)}")
    return entry.message_template.format_map({field: _message_value(details[field]) for field in entry.fields})


def registry_message(code: str) -> str:
    """The template with each field shown as ``<field>`` (no caller-supplied text)."""

    entry = finding_code(code)
    parts: list[str] = []
    for literal, field_name, _spec, _conversion in string.Formatter().parse(entry.message_template):
        parts.append(literal)
        if field_name is not None:
            parts.append(f"<{field_name}>")
    return "".join(parts)


def make_finding(code: str, /, *, path: str = "", severity: Severity | None = None, **details: JsonValue) -> Finding:
    """Build an engine finding from a registered code.

    ``severity`` overrides the registry default for context-dependent codes
    (for example a secret finding that blocks a share export but only warns in a
    private backup). Detail names ``path`` and ``severity`` are reserved.
    """

    entry = finding_code(code)
    return Finding(
        code=code,
        severity=severity or entry.default_severity,
        path=path,
        message=render_message(code, details),
        details=dict(details),
        origin="engine",
    )


def _escaped_detail(value: JsonValue) -> JsonValue:
    if isinstance(value, str):
        return escape_unsafe_text(value)
    if isinstance(value, list):
        return [_escaped_detail(item) for item in value]
    if isinstance(value, dict):
        return {key: _escaped_detail(item) for key, item in value.items()}
    return value


def finding_from_policy_error(
    error: StrictJsonError | ArchivePolicyError | SafeYamlError,
    *,
    path: str = "",
    **details: JsonValue,
) -> Finding:
    """Turn a strict-JSON, archive-policy or safe-YAML rejection into a finding.

    A rejection's details carry the hostile input itself (the member name, the
    JSON key in the pointer), which may hold lone surrogates, bidi overrides or
    control characters. Every string detail -- the error's and the caller's -- is
    written through ``escape_unsafe_text``, so the finding is always valid
    canonical JSON and shows exactly which characters were rejected. ``path`` is
    the engine's location of the rejected document; the location inside it is
    ``details["pointer"]``.
    """

    merged: dict[str, JsonValue] = dict(error.details)
    merged.update(details)
    return make_finding(error.code, path=path, **{key: _escaped_detail(value) for key, value in merged.items()})


# ---------------------------------------------------------------------------
# Publisher-declared findings
# ---------------------------------------------------------------------------


def _plain_primitive(value: object) -> JsonValue:
    """A bounded plain-text JSON primitive; containers become a marker string."""

    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return strip_unsafe_text(value, max_length=MAX_PUBLISHER_STRING_CHARS)
    if isinstance(value, int):
        if -_MAX_SAFE_INTEGER <= value <= _MAX_SAFE_INTEGER:
            return value
        return strip_unsafe_text(str(value), max_length=64)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return _UNSUPPORTED_DETAIL_VALUE


def _plain_details(raw: object) -> dict[str, JsonValue]:
    """Publisher details as at most N keys of primitives or flat primitive lists."""

    if not isinstance(raw, Mapping):
        return {}
    details: dict[str, JsonValue] = {}
    for raw_key in itertools.islice(raw, MAX_PUBLISHER_DETAIL_KEYS):
        if not isinstance(raw_key, str):
            continue
        key = strip_unsafe_text(raw_key, max_length=MAX_PUBLISHER_KEY_CHARS)
        if not key or key in details:
            continue
        value = raw[raw_key]
        if isinstance(value, (list, tuple)):
            details[key] = [_plain_primitive(item) for item in value[:MAX_PUBLISHER_LIST_ITEMS]]
        else:
            details[key] = _plain_primitive(value)
    return details


def _declared_path(raw: object) -> str:
    if not isinstance(raw, str) or len(raw) > MAX_PUBLISHER_PATH_CHARS:
        return ""
    cleaned = strip_unsafe_text(raw)
    if cleaned != raw or not is_json_pointer(cleaned):
        return ""
    return cleaned


_SEVERITY_BY_NAME: Mapping[str, Severity] = MappingProxyType(
    {"info": "info", "warning": "warning", "blocking": "blocking"}
)


def _declared_severity(raw: object) -> Severity | None:
    return _SEVERITY_BY_NAME.get(raw) if isinstance(raw, str) else None


def _publisher_finding(
    code: str, *, declared_severity: Severity | None, path: str, details: dict[str, JsonValue]
) -> Finding:
    entry = finding_code(code)
    severity: Severity = entry.default_severity
    if declared_severity is not None and SEVERITY_RANK[declared_severity] > SEVERITY_RANK[severity]:
        severity = declared_severity
    return Finding(
        code=code,
        severity=severity,
        path=path,
        message=registry_message(code),
        details=details,
        origin="publisher_declared",
    )


def publisher_declared_findings(raw_list: object) -> list[Finding]:
    """Coerce a publisher's declared findings (manifest ``omitted``) into registry findings.

    Registered codes keep their registry message; the effective severity is the
    higher of the registry default and the declared one. Unknown or engine-only
    codes, malformed items and a non-list value become ``unknown_publisher_finding``.
    Only the first ``MAX_PUBLISHER_FINDINGS`` items are read; the rest are
    counted in one ``publisher_findings_truncated`` finding.
    """

    if not isinstance(raw_list, list):
        return [
            _publisher_finding(
                "unknown_publisher_finding",
                declared_severity=None,
                path="",
                details={"declared_code": "", "declared_type": type(raw_list).__name__},
            )
        ]
    findings: list[Finding] = []
    for item in raw_list[:MAX_PUBLISHER_FINDINGS]:
        if not isinstance(item, Mapping):
            findings.append(
                _publisher_finding(
                    "unknown_publisher_finding",
                    declared_severity=None,
                    path="",
                    details={"declared_code": "", "declared_type": type(item).__name__},
                )
            )
            continue
        raw_code = item.get("code")
        declared_severity = _declared_severity(item.get("severity"))
        path = _declared_path(item.get("path"))
        if isinstance(raw_code, str) and raw_code in FINDING_CODES and raw_code not in _ENGINE_ONLY_CODES:
            findings.append(
                _publisher_finding(
                    raw_code,
                    declared_severity=declared_severity,
                    path=path,
                    details=_plain_details(item.get("details")),
                )
            )
            continue
        declared_code = (
            strip_unsafe_text(raw_code, max_length=MAX_PUBLISHER_KEY_CHARS) if isinstance(raw_code, str) else ""
        )
        findings.append(
            _publisher_finding(
                "unknown_publisher_finding",
                declared_severity=declared_severity,
                path=path,
                details={"declared_code": declared_code},
            )
        )
    if len(raw_list) > MAX_PUBLISHER_FINDINGS:
        findings.append(
            make_finding(
                "publisher_findings_truncated",
                declared_count=len(raw_list),
                kept_count=MAX_PUBLISHER_FINDINGS,
            )
        )
    return findings


# ---------------------------------------------------------------------------
# Generated finding_codes.json
# ---------------------------------------------------------------------------


def finding_codes_document() -> dict[str, JsonValue]:
    return {
        "schema": FINDING_CODES_SCHEMA,
        "codes": [
            {
                "code": entry.code,
                "default_severity": entry.default_severity,
                "message_template": entry.message_template,
                "fields": list(entry.fields),
            }
            for entry in (FINDING_CODES[code] for code in registry_codes())
        ],
    }


def render_finding_codes_json() -> bytes:
    """The exact bytes of ``finding_codes.json`` (canonical JSON plus a newline)."""

    return canonical_json_bytes(finding_codes_document()) + b"\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate or check finding_codes.json.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="write finding_codes.json")
    mode.add_argument("--check", action="store_true", help="fail when finding_codes.json is stale")
    args = parser.parse_args(argv)
    expected = render_finding_codes_json()
    if args.write:
        FINDING_CODES_JSON_PATH.write_bytes(expected)
        print(f"wrote {FINDING_CODES_JSON_PATH} ({len(FINDING_CODES)} codes)")
        return 0
    current = FINDING_CODES_JSON_PATH.read_bytes() if FINDING_CODES_JSON_PATH.exists() else b""
    if current != expected:
        print(
            f"{FINDING_CODES_JSON_PATH} is stale; run python -m kait_os_main.core.ai_package.findings --write",
            file=sys.stderr,
        )
        return 1
    print(f"{FINDING_CODES_JSON_PATH} is current ({len(FINDING_CODES)} codes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
