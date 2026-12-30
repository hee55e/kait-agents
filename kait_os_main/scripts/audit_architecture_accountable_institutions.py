#!/usr/bin/env python3
"""Read-only runtime audit for architecture accountable institutions."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping
from uuid import UUID

from sqlalchemy import select, text

from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.db_models.database import AsyncSessionLocal, dispose_database_engine
from kait_os_main.scripts.architecture_docs_contract import (
    AccountableInstitutionJoin,
    load_manifest,
    parse_accountable_institution_join,
    validate_accountable_institution_join,
)

_AUDIT_SCHEMA = "kait.architecture.accountable_institution_audit.v1"


def _row_value(row: Mapping[str, Any] | Any, key: str) -> Any:
    if isinstance(row, Mapping):
        return row.get(key)
    return getattr(row, key, None)


def _normalize_uuid(value: Any) -> str | None:
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        return None


async def load_accountable_actor_rows(
    db: Any,
    ai_instance_ids: Iterable[UUID],
) -> list[Mapping[str, Any]]:
    """Load only the exact actor identities named by the manifest join."""

    requested_ids = tuple(dict.fromkeys(ai_instance_ids))
    if not requested_ids:
        return []

    await db.execute(text("SET TRANSACTION READ ONLY"))
    result = await db.execute(
        select(
            AIInstance.ai_instance_id,
            AIInstance.user_id,
            AIInstance.name,
            AIInstance.is_active,
        ).where(AIInstance.ai_instance_id.in_(requested_ids))
    )
    return list(result.mappings().all())


def evaluate_accountable_institution_runtime(
    join: AccountableInstitutionJoin,
    rows: Iterable[Mapping[str, Any] | Any],
    *,
    expected_user_id: UUID | None = None,
) -> dict[str, Any]:
    """Evaluate exact identity, lifecycle, and single-owner consistency."""

    expected_ids = tuple(dict.fromkeys(binding.ai_instance_id for binding in join.bindings))
    expected_id_set = set(expected_ids)
    row_by_id: dict[str, Mapping[str, Any] | Any] = {}
    findings: list[dict[str, Any]] = []

    for row in rows:
        normalized_id = _normalize_uuid(_row_value(row, "ai_instance_id"))
        if normalized_id is None or normalized_id not in expected_id_set:
            continue
        if normalized_id in row_by_id:
            findings.append(
                {
                    "code": "runtime.actor_state_unknown",
                    "ai_instance_id": normalized_id,
                    "reason": "duplicate_exact_id_rows",
                }
            )
            continue
        row_by_id[normalized_id] = row

    institutions: list[dict[str, Any]] = []
    resolved_user_ids: set[str] = set()

    for binding in join.bindings:
        row = row_by_id.get(binding.ai_instance_id)
        runtime_state = "MISSING"
        resolved = row is not None
        if row is None:
            findings.append(
                {
                    "code": "runtime.actor_missing",
                    "institution_id": binding.institution_id,
                    "ai_instance_id": binding.ai_instance_id,
                }
            )
        else:
            active_value = _row_value(row, "is_active")
            if active_value is True:
                runtime_state = "ON"
            elif active_value is False:
                runtime_state = "OFF"
                findings.append(
                    {
                        "code": "runtime.actor_off",
                        "institution_id": binding.institution_id,
                        "ai_instance_id": binding.ai_instance_id,
                    }
                )
            else:
                runtime_state = "UNKNOWN"
                findings.append(
                    {
                        "code": "runtime.actor_state_unknown",
                        "institution_id": binding.institution_id,
                        "ai_instance_id": binding.ai_instance_id,
                    }
                )

            normalized_user_id = _normalize_uuid(_row_value(row, "user_id"))
            if normalized_user_id is None:
                findings.append(
                    {
                        "code": "runtime.actor_account_scope_conflict",
                        "institution_id": binding.institution_id,
                        "ai_instance_id": binding.ai_instance_id,
                        "reason": "missing_or_invalid_user_id",
                    }
                )
            else:
                resolved_user_ids.add(normalized_user_id)

        institutions.append(
            {
                "institution_id": binding.institution_id,
                "scope_id": binding.scope_id,
                "ai_instance_id": binding.ai_instance_id,
                "runtime_state": runtime_state,
                "resolved": resolved,
            }
        )

    if join.account_scope == "single_owner" and len(resolved_user_ids) > 1:
        findings.append(
            {
                "code": "runtime.actor_account_scope_conflict",
                "account_count": len(resolved_user_ids),
            }
        )

    if expected_user_id is not None and resolved_user_ids:
        expected = str(expected_user_id)
        if resolved_user_ids != {expected}:
            findings.append(
                {
                    "code": "runtime.expected_account_mismatch",
                    "account_match": False,
                }
            )

    return {
        "schema": _AUDIT_SCHEMA,
        "status": "FAIL" if findings else "PASS",
        "authority_effect": join.authority_effect,
        "schema_version": join.schema_version,
        "account_scope": join.account_scope,
        "institution_count": len(join.bindings),
        "actor_count": len(row_by_id),
        "findings": findings,
        "institutions": institutions,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest",
        default="KAIT DOCS/0. 아키텍처/ARCHITECTURE_DOCS_MANIFEST.json",
    )
    parser.add_argument("--expected-user-id", type=UUID)
    parser.add_argument("--json", action="store_true")
    return parser


async def _run(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    repo_root = Path(__file__).resolve().parents[2]
    manifest_path = Path(args.manifest)
    if not manifest_path.is_absolute():
        manifest_path = repo_root / manifest_path

    manifest = load_manifest(manifest_path)
    static_errors = validate_accountable_institution_join(repo_root, manifest)
    if static_errors:
        return 1, {
            "schema": _AUDIT_SCHEMA,
            "status": "FAIL",
            "authority_effect": "none",
            "manifest_path": str(manifest_path),
            "findings": [{"code": "manifest.join_invalid", "detail": error} for error in static_errors],
            "institutions": [],
        }

    join = parse_accountable_institution_join(manifest)
    if join is None:
        return 0, {
            "schema": _AUDIT_SCHEMA,
            "status": "NOT_CONFIGURED",
            "authority_effect": "none",
            "manifest_path": str(manifest_path),
            "findings": [],
            "institutions": [],
        }

    try:
        async with AsyncSessionLocal(purpose="maintenance") as db:
            rows = await load_accountable_actor_rows(
                db,
                [UUID(binding.ai_instance_id) for binding in join.bindings],
            )
            receipt = evaluate_accountable_institution_runtime(
                join,
                rows,
                expected_user_id=args.expected_user_id,
            )
    except Exception as exc:
        receipt = {
            "schema": _AUDIT_SCHEMA,
            "status": "FAIL",
            "authority_effect": "none",
            "manifest_path": str(manifest_path),
            "findings": [
                {
                    "code": "runtime.database_unavailable",
                    "exception_type": type(exc).__name__,
                }
            ],
            "institutions": [],
        }

    receipt["manifest_path"] = str(manifest_path)
    return (0 if receipt["status"] == "PASS" else 1), receipt


async def _main_async() -> int:
    args = _parser().parse_args()
    try:
        exit_code, receipt = await _run(args)
        print(json.dumps(receipt, ensure_ascii=False, indent=2 if args.json else None))
        return exit_code
    finally:
        await dispose_database_engine()


def main() -> int:
    return asyncio.run(_main_async())


if __name__ == "__main__":
    sys.exit(main())
