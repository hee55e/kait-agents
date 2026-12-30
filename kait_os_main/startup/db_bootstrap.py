from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any


def _resolve_alembic_config_path() -> Path:
    return Path(__file__).resolve().parents[1] / "alembic.ini"


def _build_alembic_config():
    from alembic.config import Config

    alembic_ini_path = _resolve_alembic_config_path()
    config = Config(str(alembic_ini_path))
    config.set_main_option("script_location", str(alembic_ini_path.parent.resolve() / "alembic"))
    return config


def _resolve_single_alembic_head() -> str:
    from alembic.script import ScriptDirectory

    heads = tuple(ScriptDirectory.from_config(_build_alembic_config()).get_heads())
    if len(heads) != 1:
        raise RuntimeError(f"managed database bootstrap requires exactly one Alembic head; observed={list(heads)}")
    return str(heads[0])


def _run_alembic_upgrade_head(*, logger, expected_head: str | None = None) -> str:
    from alembic import command

    alembic_ini_path = _resolve_alembic_config_path()
    target_head = expected_head or _resolve_single_alembic_head()
    logger.info("Running Alembic migrations to %s using %s", target_head, alembic_ini_path)
    command.upgrade(_build_alembic_config(), target_head)
    return target_head


def _engine_dialect_name(engine: Any, *, is_sqlite: bool) -> str:
    url = getattr(engine, "url", None)
    get_backend_name = getattr(url, "get_backend_name", None)
    if callable(get_backend_name):
        return str(get_backend_name() or "").strip().lower()
    dialect = str(getattr(getattr(engine, "dialect", None), "name", "") or "").strip().lower()
    if dialect:
        return dialect
    return "sqlite" if is_sqlite else "unknown"


async def _read_current_alembic_versions(engine: Any) -> tuple[str, ...]:
    from sqlalchemy import text

    async with engine.connect() as conn:
        result = await conn.execute(text("SELECT version_num FROM alembic_version ORDER BY version_num"))
    if result is None:
        raise RuntimeError("alembic_version query returned no result")
    scalars = getattr(result, "scalars", None)
    if callable(scalars):
        values = list(scalars().all())
    else:
        all_rows = getattr(result, "all", None)
        if not callable(all_rows):
            raise RuntimeError("alembic_version query result is unreadable")
        values = [row[0] for row in all_rows()]
    normalized = tuple(sorted(str(value).strip() for value in values if str(value).strip()))
    if not normalized:
        raise RuntimeError("alembic_version is empty after bootstrap")
    return normalized


async def bootstrap_database_schema(logger, *, managed_restart_binding: Any | None = None) -> dict[str, Any]:
    """Ensure DB connectivity, run the canonical bootstrap, and return revision evidence."""
    from sqlalchemy import text

    from kait_os_main.db_models.database import IS_SQLITE, engine, ensure_database_schema

    managed = managed_restart_binding is not None
    dialect = _engine_dialect_name(engine, is_sqlite=IS_SQLITE)
    if managed and dialect not in {"postgresql", "postgres"}:
        raise RuntimeError(
            f"managed restart database readiness requires PostgreSQL; observed dialect={dialect}"
        )

    max_retries = 5
    db_ok = False
    for attempt in range(max_retries):
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
                db_ok = True
                break
        except Exception:
            if attempt < max_retries - 1:
                logger.warning(
                    "Database not ready yet (attempt %s/%s). Waiting...",
                    attempt + 1,
                    max_retries,
                )
                await asyncio.sleep(2)

    if db_ok:
        logger.info("✅ Database connection established")
    elif managed:
        raise RuntimeError("managed restart database connection check failed")
    else:
        logger.warning("⚠️ Database connection check failed after retries, attempting to proceed anyway.")

    if IS_SQLITE:
        await ensure_database_schema()
        return {
            "managed": False,
            "dialect": "sqlite",
            "expected_revision": None,
            "current_revisions": [],
            "ready": True,
        }

    expected_head = await asyncio.to_thread(_resolve_single_alembic_head)
    await asyncio.to_thread(
        _run_alembic_upgrade_head,
        logger=logger,
        expected_head=expected_head,
    )
    current_revisions = await _read_current_alembic_versions(engine)
    logger.info("✅ Database migrations applied (revision=%s)", ",".join(current_revisions))

    if current_revisions != (expected_head,):
        raise RuntimeError(
            "database schema revision mismatch after bootstrap: "
            f"expected={[expected_head]} observed={list(current_revisions)}"
        )
    if managed:
        expected_revision = str(managed_restart_binding.expected_schema_revision)
        if expected_revision != expected_head:
            raise RuntimeError(
                "managed restart expected schema revision mismatch: "
                f"launcher={expected_revision} alembic_head={expected_head}"
            )

    return {
        "managed": managed,
        "dialect": dialect,
        "expected_revision": expected_head,
        "current_revisions": list(current_revisions),
        "ready": True,
    }
