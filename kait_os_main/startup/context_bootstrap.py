from __future__ import annotations

import time
from collections.abc import Callable


async def bootstrap_context_builder(app, logger, startup_policy, mark_startup: Callable[..., None]) -> None:
    """Initialize context builder runtime and optional DEV filter sync."""
    context_builder_start = time.perf_counter()
    try:
        from kait_os_main.db_models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            await app.state.context_builder.initialize(db)
            logger.info(
                "ContextBuilder 초기화 완료. 총 %s개의 필터 발견.",
                len(app.state.context_builder.available_filters),
            )

            from kait_os_main.core.corpus.factory import setup_corpus_handlers
            from kait_os_main.services.system.app_paths import get_app_data_root

            setup_corpus_handlers(storage_root=str(get_app_data_root()))
            logger.info("✅ Corpus Trinity handlers initialized")
        mark_startup("context_builder", True, started_at=context_builder_start)

        if startup_policy.dev_mode:
            from kait_os_main.services.bootstrap.system_context_filters import (
                cleanup_obsolete_filters,
                seed_filters_programmatically,
            )

            logger.info("DEV_MODE: 자동으로 필터 동기화를 시작합니다...")
            try:
                filter_sync_start = time.perf_counter()
                async with AsyncSessionLocal() as db:
                    seed_result = await seed_filters_programmatically(db, app.state.context_builder.available_filters)
                    if seed_result["created_count"] > 0:
                        logger.info(
                            "필터 시딩 완료: %s개 생성, %s개 스킵됨.",
                            seed_result["created_count"],
                            seed_result["skipped_count"],
                        )

                    if seed_result.get("cleaned_count", 0) > 0:
                        logger.info("🧹 중복 필터 자동 정리 완료: %s개 삭제됨.", seed_result["cleaned_count"])

                    cleanup_result = await cleanup_obsolete_filters(db, app.state.context_builder.available_filters)
                    if cleanup_result["deleted_count"] > 0:
                        logger.info(
                            "오래된 필터 정리 완료: %s개 삭제됨 - %s",
                            cleanup_result["deleted_count"],
                            cleanup_result["deleted_names"],
                        )
                mark_startup("context_filter_sync", True, started_at=filter_sync_start)

            except Exception as exc:
                mark_startup("context_filter_sync", False, error=exc)
                logger.error("자동 필터 동기화 중 오류 발생: %s", exc)

    except Exception as exc:
        if "context_builder" not in app.state.startup_results:
            mark_startup("context_builder", False, error=exc, started_at=context_builder_start)
        logger.error("❌ Database connection or filter synchronization failed: %s", exc)
        logger.warning("Continuing without full filter synchronization.")
