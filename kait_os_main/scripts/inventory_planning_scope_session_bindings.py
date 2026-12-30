#!/usr/bin/env python3
"""Read-only PlanningScope session identity migration inventory.

This command never mutates rows. It executes the SQL owned by the pending
Alembic revision and reports repairable legacy nulls, non-null typed/key
mismatches, blockers, target-key collisions, and whether the revision is
already present in ``alembic_version``.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from kait_os_main.db_models.database import AsyncSessionLocal, engine  # noqa: E402

MIGRATION_PATH = (
    REPO_ROOT
    / "kait_os_main"
    / "alembic"
    / "versions"
    / "20260903_repair_planning_scope_session_identity.py"
)


def _load_migration() -> Any:
    spec = importlib.util.spec_from_file_location(
        "migration_20260903_repair_planning_scope_session_identity",
        MIGRATION_PATH,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"unable to load migration: {MIGRATION_PATH}")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


async def collect_inventory(*, sample_limit: int = 20) -> dict[str, Any]:
    migration = _load_migration()
    if engine.dialect.name != "postgresql":
        return {
            "ok": False,
            "dry_run": True,
            "error": "PlanningScope binding inventory requires PostgreSQL",
            "dialect": engine.dialect.name,
            "migration_revision": migration.revision,
        }

    async with AsyncSessionLocal() as db:
        inventory_rows = (
            await db.execute(text(migration.INVENTORY_SQL))
        ).mappings().all()
        samples = (
            await db.execute(
                text(migration.INVENTORY_SAMPLE_SQL),
                {"sample_limit": max(1, min(200, int(sample_limit)))},
            )
        ).mappings().all()
        blockers = (
            await db.execute(text(migration.BLOCKING_ROWS_SQL))
        ).mappings().all()
        collisions = (
            await db.execute(text(migration.COLLISIONS_SQL))
        ).mappings().all()
        revision_rows = (
            await db.execute(text("SELECT version_num FROM alembic_version ORDER BY version_num"))
        ).scalars().all()
        await db.rollback()

    counts = {str(row["classification"]): int(row["row_count"]) for row in inventory_rows}
    repairable = counts.get("legacy_null_repairable", 0) + counts.get("typed_scope_key_mismatch", 0)
    ai_repairs = counts.get("typed_ai_mismatch", 0)
    unresolved_legacy = sum(
        counts.get(name, 0)
        for name in (
            "legacy_null_invalid_key",
            "legacy_null_orphan_session",
            "legacy_null_owner_mismatch",
        )
    )
    current_revisions = [str(value) for value in revision_rows]
    return {
        "ok": not blockers and not collisions,
        "dry_run": True,
        "write_performed": False,
        "migration_revision": migration.revision,
        "current_alembic_revisions": current_revisions,
        "migration_pending": migration.revision not in current_revisions,
        "counts": counts,
        "repairable_binding_or_key_rows": repairable,
        "repairable_ai_projection_rows": ai_repairs,
        "unresolved_legacy_rows": unresolved_legacy,
        "blocking_rows": [dict(row) for row in blockers],
        "target_key_collisions": [dict(row) for row in collisions],
        "samples": [dict(row) for row in samples],
        "assumptions": [
            "PlanningScope.session_id is the sole session grouping identity.",
            "scope_key UUID parsing is allowed only for null legacy rows in this migration.",
            "non-null typed session_id is preserved; session key prefix is rewritten to it.",
            "typed missing/cross-user sessions and target-key collisions block migration.",
            "unresolved null legacy rows remain null and are excluded from active-work projection.",
        ],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read-only PlanningScope session binding migration inventory")
    parser.add_argument("--sample-limit", type=int, default=20)
    return parser


def main() -> None:
    args = build_parser().parse_args()

    async def _run() -> dict[str, Any]:
        try:
            return await collect_inventory(sample_limit=args.sample_limit)
        finally:
            await engine.dispose()

    print(json.dumps(asyncio.run(_run()), ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
