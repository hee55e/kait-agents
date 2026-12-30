"""Migrate legacy node-local routing fields to canonical edges[] contract.

Usage:
    python -m kait_os_main.scripts.migrate_graph_edges_only_contract
    python -m kait_os_main.scripts.migrate_graph_edges_only_contract --apply
"""

from __future__ import annotations

import argparse
import asyncio
import copy
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from kait_os_main.core.orchestration.graph.graph_normalizer import (
    find_disallowed_graph_contract_issues,
    normalize_cognitive_graph,
)
from kait_os_main.core.orchestration.graph.pipeline_validator import PipelineValidator
from kait_os_main.db_models.cognitive_architecture import AIInstance
from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.db_models.template import AITemplate


@dataclass
class MigrationStats:
    scanned: int = 0
    non_dict: int = 0
    unchanged: int = 0
    changed: int = 0
    updated: int = 0
    disallowed_before: int = 0
    disallowed_after: int = 0
    regression_blocked: int = 0


@dataclass
class EntityResult:
    changed: bool
    normalized: dict[str, Any]
    disallowed_before: list[str]
    disallowed_after: list[str]
    valid_before: bool
    valid_after: bool
    migration_messages: list[str]
    validator_messages_after: list[str]


def _analyze_pipeline(pipeline: dict[str, Any]) -> EntityResult:
    original_graph = copy.deepcopy(pipeline)
    disallowed_before = find_disallowed_graph_contract_issues(original_graph)
    valid_before, _messages_before, _ = PipelineValidator.validate_pipeline_graph(original_graph)

    normalized, migration_messages = normalize_cognitive_graph(copy.deepcopy(pipeline))
    disallowed_after = find_disallowed_graph_contract_issues(normalized)
    valid_after, validator_messages_after, _ = PipelineValidator.validate_pipeline_graph(normalized)

    return EntityResult(
        changed=normalized != pipeline,
        normalized=normalized,
        disallowed_before=disallowed_before,
        disallowed_after=disallowed_after,
        valid_before=valid_before,
        valid_after=valid_after,
        migration_messages=migration_messages,
        validator_messages_after=validator_messages_after,
    )


def _entity_identifier(entity: Any, *, id_attr: str, name_attr: str) -> str:
    raw_id = getattr(entity, id_attr, None)
    raw_name = getattr(entity, name_attr, None)
    return f"{raw_id} ({raw_name})"


async def _migrate_entities(
    *,
    session,
    model: Any,
    pipeline_attr: str,
    id_attr: str,
    name_attr: str,
    apply: bool,
    limit: int | None,
    verbose: bool,
) -> tuple[MigrationStats, list[str]]:
    stats = MigrationStats()
    blocked_entities: list[str] = []

    query = select(model)
    if isinstance(limit, int) and limit > 0:
        query = query.limit(limit)

    entities = (await session.execute(query)).scalars().all()

    for entity in entities:
        stats.scanned += 1
        pipeline = getattr(entity, pipeline_attr, None)
        if not isinstance(pipeline, dict):
            stats.non_dict += 1
            continue

        analysis = _analyze_pipeline(pipeline)

        if analysis.disallowed_before:
            stats.disallowed_before += 1
        if analysis.disallowed_after:
            stats.disallowed_after += 1

        if analysis.changed:
            stats.changed += 1
        else:
            stats.unchanged += 1

        entity_label = _entity_identifier(entity, id_attr=id_attr, name_attr=name_attr)

        regression = analysis.valid_before and not analysis.valid_after
        blocked = bool(analysis.disallowed_after) or regression
        if blocked:
            stats.regression_blocked += 1
            blocked_entities.append(entity_label)
            if verbose:
                print(f"[BLOCKED] {entity_label}")
                if analysis.disallowed_after:
                    print(f"  - disallowed_after: {analysis.disallowed_after}")
                if regression:
                    print(f"  - validator_after: {analysis.validator_messages_after}")
            continue

        if analysis.changed and apply:
            setattr(entity, pipeline_attr, analysis.normalized)
            stats.updated += 1

        if verbose and analysis.changed:
            print(f"[MIGRATED] {entity_label}")
            for message in analysis.migration_messages:
                print(f"  - {message}")

    return stats, blocked_entities


def _merge_stats(left: MigrationStats, right: MigrationStats) -> MigrationStats:
    return MigrationStats(
        scanned=left.scanned + right.scanned,
        non_dict=left.non_dict + right.non_dict,
        unchanged=left.unchanged + right.unchanged,
        changed=left.changed + right.changed,
        updated=left.updated + right.updated,
        disallowed_before=left.disallowed_before + right.disallowed_before,
        disallowed_after=left.disallowed_after + right.disallowed_after,
        regression_blocked=left.regression_blocked + right.regression_blocked,
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Migrate legacy graph routing fields(next_node_id/edge/paths) into canonical edges[] contract.",
    )
    parser.add_argument("--apply", action="store_true", help="Persist changes to database. Default: dry-run")
    parser.add_argument("--skip-templates", action="store_true", help="Skip ai_templates migration")
    parser.add_argument("--limit", type=int, default=0, help="Limit rows per table for staged rollout")
    parser.add_argument("--verbose", action="store_true", help="Print per-entity migration details")
    return parser.parse_args(argv)


async def _async_main(args: argparse.Namespace) -> int:
    limit = args.limit if args.limit > 0 else None
    apply = bool(args.apply)

    async with AsyncSessionLocal() as session:
        ai_stats, ai_blocked = await _migrate_entities(
            session=session,
            model=AIInstance,
            pipeline_attr="cognitive_pipeline",
            id_attr="ai_instance_id",
            name_attr="name",
            apply=apply,
            limit=limit,
            verbose=args.verbose,
        )

        template_stats = MigrationStats()
        template_blocked: list[str] = []
        if not args.skip_templates:
            template_stats, template_blocked = await _migrate_entities(
                session=session,
                model=AITemplate,
                pipeline_attr="cognitive_pipeline",
                id_attr="template_id",
                name_attr="name",
                apply=apply,
                limit=limit,
                verbose=args.verbose,
            )

        total_stats = _merge_stats(ai_stats, template_stats)
        blocked_entities = ai_blocked + template_blocked

        if apply:
            await session.commit()
        else:
            await session.rollback()

    mode = "APPLY" if apply else "DRY-RUN"
    print(f"[{mode}] Graph migration summary")
    print(f"  scanned={total_stats.scanned}")
    print(f"  non_dict={total_stats.non_dict}")
    print(f"  changed={total_stats.changed}")
    print(f"  unchanged={total_stats.unchanged}")
    print(f"  updated={total_stats.updated}")
    print(f"  disallowed_before={total_stats.disallowed_before}")
    print(f"  disallowed_after={total_stats.disallowed_after}")
    print(f"  regression_blocked={total_stats.regression_blocked}")

    if blocked_entities:
        print("[BLOCKED_ENTITIES]")
        for entity_label in blocked_entities:
            print(f"  - {entity_label}")

    return 0 if total_stats.disallowed_after == 0 else 2


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    return asyncio.run(_async_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
