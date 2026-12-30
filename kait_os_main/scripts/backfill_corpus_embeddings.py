"""Backfill Chroma corpus vectors for NeuralImprints that opted into embedding.

Why this exists: `embed_enabled` imprints can sit at `embedding_status='raw'`
indefinitely because indexing only runs on the per-processor reindex route. When
the Chroma collection is empty, `corpus(action='search', mode='hybrid')` silently
degrades to lexical-only — semantic recall is gone with no error surfaced.

The block shape, ids, and metadata come from `_index_imprint_blocks` in the
corpus indexing router so this stays a driver, not a second implementation.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime
from uuid import UUID

# Operator-tool config authority.
#
# load_env() protects non-empty process env, so an EMBEDDING_* value inherited
# from an older backend generation silently beats the .env that declares the
# current provider. Real failure: the shell inherited
# EMBEDDING_MODEL=text-embedding-3-small / EMBEDDING_DIMENSION=1536 while .env
# said voyage-4/1024, so Voyage was called with an OpenAI model name and every
# request returned 400 Bad Request.
#
# A maintenance script's config SSOT is the .env file, not the launching shell.
# Apply the declared values before any kait_os_main import evaluates Config.
_EMBEDDING_CONFIG_KEYS = (
    "EMBEDDING_PROVIDER",
    "EMBEDDING_MODEL",
    "EMBEDDING_DIMENSION",
    "MEMORY_ENABLED",
    "VOYAGE_API_KEY",
    "VOYAGE_RPM_LIMIT",
    "VOYAGE_TPM_LIMIT",
    "AIEEV_API_KEY",
    "AIEEV_EMBEDDING_QUERY_INSTRUCTION",
    "AIEEV_EMBEDDING_RPM_LIMIT",
)


def _apply_env_file_authority() -> None:
    """Force .env embedding config over inherited process env, reporting overrides."""
    from pathlib import Path

    from dotenv import dotenv_values

    package_root = Path(__file__).resolve().parents[1]
    env_paths = [p for p in (package_root / ".env", package_root.parent / ".env") if p.exists()]
    overridden: dict[str, dict[str, str | None]] = {}
    for env_path in env_paths:
        for key, value in dotenv_values(env_path).items():
            if key not in _EMBEDDING_CONFIG_KEYS or value in (None, ""):
                continue
            inherited = os.environ.get(key)
            if inherited != value:
                overridden[key] = {"inherited": inherited, "applied": value}
            os.environ[key] = value
    if overridden:
        # stderr keeps stdout a single machine-readable JSON report.
        print(
            json.dumps({"env_authority": "dotenv", "overridden": overridden}, ensure_ascii=False),
            file=sys.stderr,
        )


_apply_env_file_authority()

from sqlalchemy import select  # noqa: E402 -- env file authority must load before DB URL import
from sqlalchemy.ext.asyncio import (  # noqa: E402 -- env file authority must load before DB URL import
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from kait_os_main.db_models.database import (  # noqa: E402 -- env file authority must load before DB URL import
    DATABASE_URL,
)

EMBEDDABLE_STATUSES = {"raw", "failed", "embedded"}


def _resolve_database_url(explicit_url: str | None) -> str:
    candidate = (explicit_url or os.getenv("DATABASE_URL") or DATABASE_URL or "").strip()
    if not candidate:
        raise RuntimeError("DATABASE_URL is required for corpus embedding backfill")
    return candidate


async def _select_targets(
    db: AsyncSession,
    *,
    user_id: UUID | None,
    processor_id: UUID | None,
    statuses: set[str],
    limit: int | None,
):
    from kait_os_main.db_models.corpus import NeuralImprint

    # Mirrors crud_corpus.list_enabled_imprints (embed_enabled, no folder/tag
    # nodes) but scoped by embedding_status so a rerun skips finished rows.
    query = select(NeuralImprint).where(
        NeuralImprint.embed_enabled == True,  # noqa: E712 - SQLAlchemy column comparison
        ~NeuralImprint.node_type.in_(["folder", "tag"]),
        NeuralImprint.embedding_status.in_(sorted(statuses)),
    )
    if user_id is not None:
        query = query.where(NeuralImprint.user_id == user_id)
    if processor_id is not None:
        query = query.where(NeuralImprint.processor_id == processor_id)
    query = query.order_by(NeuralImprint.processor_id, NeuralImprint.imprint_id)
    if limit is not None:
        query = query.limit(limit)

    result = await db.execute(query)
    return list(result.scalars().all())


async def _run(args: argparse.Namespace) -> int:
    from kait_os_main.core.config import Config

    if not Config.MEMORY_ENABLED:
        print(json.dumps({"status": "skipped", "reason": "MEMORY_ENABLED=false"}, ensure_ascii=False))
        return 1

    # Fail closed before touching any row. Without this, a missing provider key
    # turns a backfill into a mass status flip: every imprint is marked
    # embedding_status='failed' for a reason that has nothing to do with the row.
    from kait_os_main.core.memory.embedding.vector_service import resolve_embedding_provider_readiness

    ready, readiness_reason = resolve_embedding_provider_readiness(Config)
    if not ready:
        print(
            json.dumps(
                {
                    "status": "blocked",
                    "reason": readiness_reason or "embedding provider is not configured",
                    "provider": getattr(Config, "EMBEDDING_PROVIDER", "openai"),
                },
                ensure_ascii=False,
            )
        )
        return 1

    statuses = EMBEDDABLE_STATUSES if args.status == "all" else {args.status}
    dry_run = not bool(args.write)

    database_url = _resolve_database_url(args.database_url)
    engine = create_async_engine(database_url, echo=False)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    report: dict[str, object] = {
        "mode": "dry_run" if dry_run else "write",
        "status_filter": sorted(statuses),
        "targets": 0,
        "processed": 0,
        "failed": 0,
        "blocks_indexed": 0,
        "by_processor": {},
    }

    async with session_factory() as db:
        targets = await _select_targets(
            db,
            user_id=UUID(args.user_id) if args.user_id else None,
            processor_id=UUID(args.processor_id) if args.processor_id else None,
            statuses=statuses,
            limit=args.limit,
        )
        report["targets"] = len(targets)

        if dry_run or not targets:
            per_processor: dict[str, int] = {}
            for imprint in targets:
                key = str(imprint.processor_id)
                per_processor[key] = per_processor.get(key, 0) + 1
            report["by_processor"] = per_processor
            await engine.dispose()
            print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
            return 0

        from kait_os_main.core.memory.embedding import TextGenerator, VectorService
        from kait_os_main.core.memory.store.chroma_store import get_corpus_store
        from kait_os_main.routers.data.corpus_routes.indexing import _index_imprint_blocks

        corpus_store = get_corpus_store(Config.CHROMA_PERSIST_DIR)
        text_generator = TextGenerator()
        vector_service = VectorService()

        semaphore = asyncio.Semaphore(max(1, args.concurrency))
        counters = {"processed": 0, "failed": 0, "blocks": 0, "done": 0}
        per_processor_counts: dict[str, dict[str, int]] = {}

        async def index_one(imprint) -> None:
            key = str(imprint.processor_id)
            bucket = per_processor_counts.setdefault(key, {"processed": 0, "failed": 0, "blocks": 0})
            async with semaphore:
                try:
                    indexed_count, total_blocks = await _index_imprint_blocks(
                        imprint,
                        corpus_store=corpus_store,
                        text_generator=text_generator,
                        vector_service=vector_service,
                    )
                    if indexed_count == 0:
                        imprint.embedding_status = "failed"
                        counters["failed"] += 1
                        bucket["failed"] += 1
                    else:
                        imprint.embedding_status = "embedded"
                        imprint.vector_id = str(imprint.imprint_id)
                        imprint.embedded_at = datetime.utcnow()
                        counters["processed"] += 1
                        counters["blocks"] += indexed_count
                        bucket["processed"] += 1
                        bucket["blocks"] += indexed_count
                    del total_blocks
                except Exception as exc:  # noqa: BLE001 - per-imprint isolation is the point
                    imprint.embedding_status = "failed"
                    counters["failed"] += 1
                    bucket["failed"] += 1
                    print(f"[backfill] FAILED {imprint.imprint_id} ({imprint.name}): {exc}", flush=True)
            counters["done"] += 1
            if counters["done"] % 25 == 0 or counters["done"] == len(targets):
                print(
                    f"[backfill] {counters['done']}/{len(targets)} "
                    f"ok={counters['processed']} failed={counters['failed']} blocks={counters['blocks']}",
                    flush=True,
                )

        # Checkpoint to the DB periodically so a long run is resumable.
        chunk = max(1, args.commit_every)
        for start in range(0, len(targets), chunk):
            await asyncio.gather(*(index_one(imprint) for imprint in targets[start : start + chunk]))
            await db.commit()

        report["processed"] = counters["processed"]
        report["failed"] = counters["failed"]
        report["blocks_indexed"] = counters["blocks"]
        report["by_processor"] = per_processor_counts

        try:
            report["chroma_vectors"] = await corpus_store.count(use_cache=False)
        except Exception as exc:  # noqa: BLE001
            report["chroma_vectors"] = f"error: {exc}"

    await engine.dispose()
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Backfill Chroma corpus vectors for embed_enabled NeuralImprints"
    )
    parser.add_argument("--database-url", dest="database_url", default=None)
    parser.add_argument("--user-id", dest="user_id", default=None)
    parser.add_argument("--processor-id", dest="processor_id", default=None)
    parser.add_argument(
        "--status",
        dest="status",
        choices=["raw", "failed", "embedded", "all"],
        default="raw",
        help="Which embedding_status rows to index (default: raw)",
    )
    parser.add_argument("--limit", dest="limit", type=int, default=None)
    parser.add_argument("--concurrency", dest="concurrency", type=int, default=4)
    parser.add_argument("--commit-every", dest="commit_every", type=int, default=40)
    parser.add_argument("--dry-run", dest="dry_run", action="store_true", help="Preview target counts (default)")
    parser.add_argument("--write", dest="write", action="store_true", help="Actually embed and upsert vectors")
    parser.add_argument("--all-users", dest="all_users", action="store_true", help="Allow an intentionally global run")
    args = parser.parse_args()
    if args.write and args.dry_run:
        parser.error("--write and --dry-run are mutually exclusive")
    if not args.user_id and not args.processor_id and not args.all_users:
        parser.error("provide --user-id/--processor-id or explicitly pass --all-users")

    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
