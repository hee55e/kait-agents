from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping, Sequence
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.corpus_embedding_scope import corpus_write_skip_reason
from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.schemas.corpus import (
    CorpusAutoIndexRequest,
    CorpusAutoIndexResponse,
    CorpusEmbeddingModelInfo,
    CorpusEmbeddingProviderInfo,
    CorpusEmbeddingRuntimeResponse,
    EmbedStatsResponse,
    EmbedToggleRequest,
    NeuralImprint,
    RagScopeRuntime,
    RagScopeSettingUpdate,
    RagScopesRuntimeResponse,
)
from kait_os_main.services.system.authn import get_current_active_user

logger = logging.getLogger(__name__)
router = APIRouter()


@router.put("/{processor_id}/imprints/{imprint_id}/embed", response_model=NeuralImprint)
async def toggle_embed_enabled(
    processor_id: UUID,
    imprint_id: UUID,
    request: EmbedToggleRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await toggle_embed_enabled_impl(
        processor_id=processor_id,
        imprint_id=imprint_id,
        request=request,
        db=db,
        current_user=current_user,
    )


@router.post("/{processor_id}/imprints/{imprint_id}/enable", response_model=NeuralImprint)
async def enable_embedding_endpoint(
    processor_id: UUID,
    imprint_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await enable_embedding_endpoint_impl(
        processor_id=processor_id,
        imprint_id=imprint_id,
        db=db,
        current_user=current_user,
    )


@router.post("/{processor_id}/imprints/{imprint_id}/disable", response_model=NeuralImprint)
async def disable_embedding_endpoint(
    processor_id: UUID,
    imprint_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await disable_embedding_endpoint_impl(
        processor_id=processor_id,
        imprint_id=imprint_id,
        db=db,
        current_user=current_user,
    )


@router.get("/{processor_id}/embed-stats", response_model=EmbedStatsResponse)
async def get_embed_stats(
    processor_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    return await get_embed_stats_impl(processor_id=processor_id, db=db, current_user=current_user)


@router.get("/{processor_id}/embedding-runtime", response_model=CorpusEmbeddingRuntimeResponse)
async def get_embedding_runtime(
    processor_id: UUID,
    current_user: User = Depends(get_current_active_user),
):
    """Return the process-effective, read-only Embedding Direct configuration.

    ``processor_id`` keeps this projection colocated with Corpus management, but the
    returned provider/model is intentionally process-wide. This endpoint never
    persists settings, initializes a provider client, migrates vectors, or reindexes.
    """
    del processor_id, current_user
    return get_embedding_runtime_impl()


@router.get("/{processor_id}/rag-scopes", response_model=RagScopesRuntimeResponse)
async def get_rag_scopes_runtime(
    processor_id: UUID,
    ai_instance_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Return every RAG scope's vector layer as it actually is.

    ``processor_id`` is not decoration: the session scope is partitioned per AI
    instance, and the settings surface knows a processor rather than an instance.
    Resolving it here is what lets a row show the switch the Owner actually set
    for *this* graph instead of the global default.

    ``ai_instance_id`` overrides that resolution when the caller already knows it.
    When neither yields an instance, the global session row applies — the
    pre-existing behaviour.

    Read-only. Never persists settings, initializes a provider client, migrates
    vectors, or reindexes.
    """
    resolved_ai_instance_id = ai_instance_id
    if resolved_ai_instance_id is None:
        resolved_ai_instance_id = await _resolve_ai_instance_id_for_processor(
            processor_id=processor_id, db=db, user_id=current_user.user_id
        )
    return await get_rag_scopes_runtime_impl(
        user_id=current_user.user_id, ai_instance_id=resolved_ai_instance_id
    )


async def _resolve_ai_instance_id_for_processor(
    *, processor_id: UUID, db: AsyncSession, user_id: UUID
) -> UUID | None:
    """Which AI instance's session partition this processor's settings address.

    ``None`` means "no instance owns this processor", and callers must fall back
    to the global row. A lookup failure is also ``None``: the projection must
    still render, and a settings surface that 500s because a graph lookup failed
    is worse than one showing the global default.
    """
    try:
        from kait_os_main.crud.ai.crud_cognitive_architecture import (
            get_ai_instance_id_for_processor,
        )

        return await get_ai_instance_id_for_processor(
            db, processor_id=processor_id, user_id=user_id
        )
    except Exception as exc:  # noqa: BLE001 - the gauge must render, not raise
        logger.warning("[RagScopes] AI instance lookup skipped: %s", exc)
        return None


@router.put("/{processor_id}/rag-scopes/{scope}", response_model=RagScopesRuntimeResponse)
async def set_rag_scope_setting(
    processor_id: UUID,
    scope: Literal["corpus", "session", "repo"],
    request: RagScopeSettingUpdate,
    ai_instance_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Persist one RAG scope's settings and return the fresh projection.

    The ``session`` partition is resolved from ``processor_id`` when the caller
    does not name an instance, so a switch flipped from a processor's settings
    changes that instance rather than every instance.

    The response is the same projection the GET returns, so the surface never has
    to guess whether its write landed.
    """
    resolved_ai_instance_id = ai_instance_id
    if scope == "session" and resolved_ai_instance_id is None:
        resolved_ai_instance_id = await _resolve_ai_instance_id_for_processor(
            processor_id=processor_id, db=db, user_id=current_user.user_id
        )
    return await set_rag_scope_setting_impl(
        scope=scope,
        request=request,
        user_id=current_user.user_id,
        ai_instance_id=resolved_ai_instance_id,
        db=db,
    )


@router.get("/{processor_id}/auto-index", response_model=CorpusAutoIndexResponse)
async def get_corpus_auto_index(
    processor_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Return this processor's effective corpus auto-index switch."""
    return await get_corpus_auto_index_impl(processor_id=processor_id, db=db, current_user=current_user)


@router.put("/{processor_id}/auto-index", response_model=CorpusAutoIndexResponse)
async def set_corpus_auto_index(
    processor_id: UUID,
    request: CorpusAutoIndexRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Persist this processor's corpus auto-index switch."""
    return await set_corpus_auto_index_impl(
        processor_id=processor_id, request=request, db=db, current_user=current_user
    )


@router.post("/{processor_id}/reindex")
async def reindex_corpus(
    processor_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    return await reindex_corpus_impl(processor_id=processor_id, db=db, current_user=current_user)


@router.post("/{processor_id}/imprints/{imprint_id}/reindex")
async def reindex_single_imprint(
    processor_id: UUID,
    imprint_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    return await reindex_single_imprint_impl(
        processor_id=processor_id,
        imprint_id=imprint_id,
        db=db,
        current_user=current_user,
    )


@router.post("/{processor_id}/sync-chromadb")
async def sync_chromadb(
    processor_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    return await sync_chromadb_impl(processor_id=processor_id, db=db, current_user=current_user)


__all__ = [
    "router",
    "toggle_embed_enabled",
    "enable_embedding_endpoint",
    "disable_embedding_endpoint",
    "get_embed_stats",
    "get_embedding_runtime",
    "get_corpus_auto_index",
    "set_corpus_auto_index",
    "get_rag_scopes_runtime",
    "set_rag_scope_setting",
    "reindex_corpus",
    "reindex_single_imprint",
    "sync_chromadb",
    "toggle_embed_enabled_impl",
    "enable_embedding_endpoint_impl",
    "disable_embedding_endpoint_impl",
    "get_embed_stats_impl",
    "get_embedding_runtime_impl",
    "get_corpus_auto_index_impl",
    "set_corpus_auto_index_impl",
    "get_rag_scopes_runtime_impl",
    "set_rag_scope_setting_impl",
    "reindex_corpus_impl",
    "reindex_single_imprint_impl",
    "sync_chromadb_impl",
]


async def toggle_embed_enabled_impl(
    *,
    processor_id: UUID,
    imprint_id: UUID,
    request: EmbedToggleRequest,
    db: AsyncSession,
    current_user: User,
):
    try:
        corpus_store = None
        if not request.embed_enabled:
            from kait_os_main.core.config import Config
            from kait_os_main.core.memory.store.chroma_store import get_corpus_store

            corpus_store = get_corpus_store(Config.CHROMA_PERSIST_DIR)

        imprint = await crud_corpus.toggle_embed_enabled(
            db=db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
            embed_enabled=request.embed_enabled,
            cascade=request.cascade,
            corpus_store=corpus_store,
        )
        if not imprint:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="신경 각인을 찾을 수 없습니다.")
        await db.commit()
        return imprint
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"임베딩 설정 변경 실패: {str(e)}"
        )


async def enable_embedding_endpoint_impl(
    *,
    processor_id: UUID,
    imprint_id: UUID,
    db: AsyncSession,
    current_user: User,
):
    try:
        imprint = await crud_corpus.enable_embedding(
            db=db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
        )
        if not imprint:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="신경 각인을 찾을 수 없습니다.")
        await db.commit()
        return imprint
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"임베딩 활성화 실패: {str(e)}")


async def disable_embedding_endpoint_impl(
    *,
    processor_id: UUID,
    imprint_id: UUID,
    db: AsyncSession,
    current_user: User,
):
    try:
        from kait_os_main.core.config import Config
        from kait_os_main.core.memory.store.chroma_store import get_corpus_store

        corpus_store = get_corpus_store(Config.CHROMA_PERSIST_DIR)

        imprint = await crud_corpus.disable_embedding(
            db=db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
            corpus_store=corpus_store,
        )
        if not imprint:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="신경 각인을 찾을 수 없습니다.")
        await db.commit()
        return imprint
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"임베딩 비활성화 실패: {str(e)}")


async def get_embed_stats_impl(*, processor_id: UUID, db: AsyncSession, current_user: User):
    try:
        return await crud_corpus.get_embed_stats(db=db, user_id=current_user.user_id, processor_id=processor_id)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"임베딩 통계 조회 실패: {str(e)}"
        )


async def _load_owned_processor(*, processor_id: UUID, db: AsyncSession, current_user: User):
    from kait_os_main.core.common.resource_access import get_owned_resource
    from kait_os_main.crud.ai import crud_cognitive_architecture

    return await get_owned_resource(
        crud_cognitive_architecture.get_processor_unit,
        current_user.user_id,
        "처리 장치",
        db=db,
        processor_id=processor_id,
    )


def _auto_index_response(processor_config) -> CorpusAutoIndexResponse:
    from kait_os_main.core.corpus.auto_index import DEFAULT_AUTO_INDEX, resolve_corpus_auto_index

    setting = resolve_corpus_auto_index(processor_config)
    return CorpusAutoIndexResponse(
        enabled=setting.enabled,
        source=setting.source,
        default_enabled=DEFAULT_AUTO_INDEX,
    )


async def get_corpus_auto_index_impl(*, processor_id: UUID, db: AsyncSession, current_user: User):
    processor = await _load_owned_processor(processor_id=processor_id, db=db, current_user=current_user)
    return _auto_index_response(getattr(processor, "config", None))


async def set_corpus_auto_index_impl(
    *, processor_id: UUID, request: CorpusAutoIndexRequest, db: AsyncSession, current_user: User
):
    """Store the switch through the canonical processor update path.

    Only the ``corpus_indexing`` subtree is sent with PATCH merge semantics, so
    sibling corpus settings (for example ``corpus_filter``) are preserved rather
    than replaced.
    """
    from kait_os_main.core.corpus.auto_index import AUTO_INDEX_CONFIG_KEY, AUTO_INDEX_FIELD
    from kait_os_main.crud.ai import crud_cognitive_architecture
    from kait_os_main.schemas.cognitive_architecture import ProcessorUnitUpdate

    await _load_owned_processor(processor_id=processor_id, db=db, current_user=current_user)

    updated = await crud_cognitive_architecture.update_processor_unit(
        db=db,
        processor_id=processor_id,
        processor_data=ProcessorUnitUpdate(
            config={AUTO_INDEX_CONFIG_KEY: {AUTO_INDEX_FIELD: bool(request.enabled)}}
        ),
        merge_jsonb=True,
    )
    await db.commit()
    return _auto_index_response(getattr(updated, "config", None))


def _optional_positive_int(value) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _embedding_model_info(raw_model) -> CorpusEmbeddingModelInfo | None:
    if isinstance(raw_model, str):
        model_id = raw_model.strip()
        return CorpusEmbeddingModelInfo(id=model_id) if model_id else None
    if not isinstance(raw_model, dict):
        return None

    model_id = str(raw_model.get("id") or "").strip()
    if not model_id:
        return None
    raw_supports = raw_model.get("supports")
    supports = [str(item) for item in raw_supports] if isinstance(raw_supports, list) else []
    return CorpusEmbeddingModelInfo(
        id=model_id,
        dimensions=_optional_positive_int(raw_model.get("dimensions")),
        max_input_tokens=_optional_positive_int(raw_model.get("max_input_tokens")),
        supports=supports,
    )


def get_embedding_runtime_impl() -> CorpusEmbeddingRuntimeResponse:
    """Project live runtime identity plus registry-backed provider/model metadata.

    Inspecting ``VectorService._instance`` avoids creating the singleton as a side
    effect of opening the settings panel. Secrets are never included; readiness only
    reports the required environment variable when configuration is incomplete.
    """
    from kait_os_main.core.config import Config
    from kait_os_main.core.embedding_direct.registry import get_embedding_provider_registry
    from kait_os_main.core.memory.embedding.vector_service import (
        VectorService,
        resolve_embedding_provider_readiness,
    )

    active_service = VectorService._instance
    service_initialized = bool(active_service is not None and getattr(active_service, "_initialized", False))
    provider = str(
        getattr(active_service, "provider", None) if service_initialized else Config.EMBEDDING_PROVIDER
    ).strip().lower()
    model = str(
        getattr(active_service, "model", None) if service_initialized else Config.EMBEDDING_MODEL
    ).strip()
    batch_size = int(
        getattr(active_service, "batch_size", None) if service_initialized else Config.EMBEDDING_BATCH_SIZE
    )
    configured_dimensions = _optional_positive_int(
        getattr(active_service, "dimensions", None)
        if service_initialized
        else getattr(Config, "EMBEDDING_DIMENSION", None)
    )

    registry = get_embedding_provider_registry()
    provider_rows: list[CorpusEmbeddingProviderInfo] = []
    effective_manifest_dimensions: int | None = None

    for provider_id in sorted(registry.list_types()):
        manifest = registry.get_manifest(provider_id) or {}
        models = [
            model_info
            for raw_model in (manifest.get("supported_models") or [])
            if (model_info := _embedding_model_info(raw_model)) is not None
        ]
        if provider_id == provider and configured_dimensions is None:
            matching_model = next((item for item in models if item.id == model), None)
            if matching_model is not None:
                effective_manifest_dimensions = matching_model.dimensions

        provider_ready, provider_reason = resolve_embedding_provider_readiness(Config, provider_id)
        provider_rows.append(
            CorpusEmbeddingProviderInfo(
                id=provider_id,
                display_name=str(manifest.get("display_name") or provider_id),
                description=str(manifest.get("description")) if manifest.get("description") else None,
                operational_status=str(manifest.get("operational_status") or "registered"),
                ready=provider_ready,
                readiness_reason=provider_reason,
                models=models,
            )
        )

    ready, readiness_reason = resolve_embedding_provider_readiness(Config, provider)
    return CorpusEmbeddingRuntimeResponse(
        effective_source="initialized_vector_service" if service_initialized else "process_config",
        provider=provider,
        model=model,
        dimensions=configured_dimensions or effective_manifest_dimensions,
        batch_size=batch_size,
        memory_enabled=bool(Config.MEMORY_ENABLED),
        ready=ready,
        readiness_reason=readiness_reason,
        providers=provider_rows,
    )


async def get_rag_scopes_runtime_impl(
    *,
    user_id: UUID | str | None = None,
    ai_instance_id: UUID | str | None = None,
) -> RagScopesRuntimeResponse:
    """Project every RAG scope's vector layer as it actually is.

    Three scopes, three axes, three different units of embedding - which is why
    one response carries all of them. A reader looking at a single row cannot
    tell whether an empty count means "switched off", "never populated" or "this
    scope indexes something else"; the comparison between rows is what makes the
    number interpretable.

    Every count here is observed, never configured. ``ready`` is about the
    collection being openable, not about the provider being configured: a layer
    can be ready and empty, and saying so is the point.

    Read-only by construction. Nothing here initializes a provider client,
    writes a vector, or migrates anything.
    """
    from kait_os_main.core.common.corpus_embedding_scope import (
        corpus_embedding_enabled,
        corpus_embedding_search_enabled,
    )
    from kait_os_main.core.common.repo_code_search_embedding import (
        repo_code_collection_name,
        repo_code_embedding_stats,
    )
    from kait_os_main.core.common.session_turn_search_embedding import (
        session_turn_collection_name,
        session_turn_embedding_stats,
    )
    from kait_os_main.core.embedding_direct.scope import (
        EmbeddingScope,
        resolve_embedding_identity,
        scoped_collection_name,
    )

    runtime = get_embedding_runtime_impl()
    scopes: list[RagScopeRuntime] = []

    def _apply_identity(row: RagScopeRuntime, scope: EmbeddingScope) -> None:
        """Record the identity this row actually resolves to.

        Read from the same resolver the collection name came from, so the number
        the surface shows and the collection it names can never disagree.
        """
        identity = resolve_embedding_identity(scope)
        row.effective_provider = identity.provider or None
        row.effective_model = identity.model or None
        try:
            row.effective_dimensions = int(identity.dimension) if identity.dimension else None
        except (TypeError, ValueError):
            row.effective_dimensions = None
        row.identity_overridden = identity != resolve_embedding_identity()

    # Corpus: the ``process`` axis, one global collection.
    corpus_scope = EmbeddingScope(axis="process")
    corpus_collection = scoped_collection_name("kait_corpus", corpus_scope)
    corpus_row = RagScopeRuntime(
        scope="corpus",
        axis="process",
        label="Corpus",
        collection=corpus_collection,
        # Read the same resolver the write path reads. Reporting the config flag
        # here while the gate honours a stored override would make the switch
        # look flipped and change nothing.
        write_enabled=corpus_embedding_enabled(),
        search_enabled=corpus_embedding_search_enabled(),
        unit="imprint block",
    )
    _apply_identity(corpus_row, corpus_scope)
    try:
        from kait_os_main.core.config import Config
        from kait_os_main.core.memory.store.chroma_store import get_corpus_store

        corpus_store = get_corpus_store(Config.CHROMA_PERSIST_DIR)
        corpus_row.vector_count = int(await corpus_store.count(use_cache=False))
        corpus_row.ready = True
    except Exception as exc:  # noqa: BLE001 - the gauge must render, not raise
        corpus_row.readiness_reason = type(exc).__name__
    scopes.append(corpus_row)

    # Session: the ``ai`` axis, one collection filtered by user/AI instance.
    session_stats = await session_turn_embedding_stats(
        user_id=user_id, ai_instance_id=ai_instance_id
    )
    session_scope = EmbeddingScope(axis="ai", ai_instance_id=ai_instance_id)
    session_row = RagScopeRuntime(
        scope="session",
        axis="ai",
        label="Session history",
        collection=str(session_stats.get("collection") or session_turn_collection_name()),
        # Read the switches from the stats projection rather than calling the
        # accessors again: stats already resolved them against this scope's
        # partition, and a second unpartitioned call would overwrite the
        # answer with the global default.
        write_enabled=bool(session_stats.get("write_enabled")),
        search_enabled=bool(session_stats.get("search_enabled")),
        vector_count=int(session_stats.get("vector_count") or 0),
        ready=bool(session_stats.get("ready")),
        readiness_reason=session_stats.get("readiness_reason"),
        unit="conversation turn",
    )
    _apply_identity(session_row, session_scope)
    if ai_instance_id is None:
        # The numbers above are the global session row, because no instance owns
        # this processor. Writing that row from here would change every instance
        # that inherits it, which is not what a switch on this screen means, so
        # the server refuses the write. State that instead of letting the surface
        # offer a control that will fail.
        session_row.editable = False
        session_row.edit_blocked_reason = "no_ai_instance"
    scopes.append(session_row)

    # Repo: the ``user`` axis, one collection filtered by user.
    repo_stats = await repo_code_embedding_stats(user_id=user_id)
    repo_scope = EmbeddingScope(axis="user", user_id=user_id)
    repo_row = RagScopeRuntime(
        scope="repo",
        axis="user",
        label="Repository code",
        collection=str(repo_stats.get("collection") or repo_code_collection_name()),
        write_enabled=bool(repo_stats.get("write_enabled")),
        search_enabled=bool(repo_stats.get("search_enabled")),
        vector_count=int(repo_stats.get("vector_count") or 0),
        ready=bool(repo_stats.get("ready")),
        readiness_reason=repo_stats.get("readiness_reason"),
        unit="source file",
    )
    _apply_identity(repo_row, repo_scope)
    # The repo layer is built from the project-index snapshot, so its source
    # count is how many files a full pass would embed. Read from the snapshot
    # rather than guessed: a repo row claiming a count nobody can reproduce is
    # worse than a null.
    try:
        from kait_os_main.core.filesystem.workspace_index import get_workspace_index_service
        from kait_os_main.core.filesystem.workspace_index_project import project_status

        status = await asyncio.to_thread(project_status, get_workspace_index_service())
        files = status.get("python_files")
        repo_row.source_count = int(files) if isinstance(files, int) else None
        if status.get("scope_warning"):
            repo_row.source_detail = str(status["scope_warning"].get("reason") or "")
        elif status.get("status") == "missing":
            repo_row.source_detail = "no project index built yet"
        else:
            age = status.get("age_seconds")
            if isinstance(age, (int, float)):
                repo_row.source_detail = f"snapshot {int(age // 86400)}d old"
    except Exception as exc:  # noqa: BLE001 - a missing index must not hide the vector count
        logger.debug("[RagScopes] project index snapshot detail skipped: %s", exc)
    scopes.append(repo_row)

    return RagScopesRuntimeResponse(
        provider=runtime.provider,
        model=runtime.model,
        dimensions=runtime.dimensions,
        ready=runtime.ready,
        readiness_reason=runtime.readiness_reason,
        scopes=scopes,
    )


async def set_rag_scope_setting_impl(
    *,
    scope: str,
    request: RagScopeSettingUpdate,
    user_id: UUID | str,
    ai_instance_id: UUID | str | None = None,
    db: AsyncSession,
) -> RagScopesRuntimeResponse:
    """Persist one RAG scope's settings, then return the fresh projection.

    The partition is derived from the scope, not from the caller's convenience:
    corpus is the one global row, session is the AI instance's row, repo is the
    caller's own account. A session write without ``ai_instance_id`` is refused
    rather than silently written to the global row, because a global write would
    change every AI instance's session scope instead of the one the caller meant.

    Only fields the caller actually sent are touched. ``None`` means "leave it",
    and the ``clear_*`` flags are how an override is removed and inheritance
    restored — the same ``NULL`` versus ``False`` distinction the store keeps.

    The cache is updated from the committed row rather than reloaded wholesale:
    a full refresh would evict other users' cached rows and silently drop their
    overrides until the TTL expired.
    """
    from sqlalchemy import select

    from kait_os_main.core.embedding_direct import scope_settings
    from kait_os_main.db_models.rag_scope_setting import RagScopeSetting

    if scope == "corpus":
        scope_key = scope_settings.PROCESS_SCOPE_KEY
    elif scope == "session":
        scope_key = scope_settings.ai_scope_key(ai_instance_id)
        if scope_key is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="session scope settings require ai_instance_id",
            )
    elif scope == "repo":
        scope_key = scope_settings.user_scope_key(user_id)
        if scope_key is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="repo scope settings require an authenticated user",
            )
    else:  # pragma: no cover - the route Literal already constrains this
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"unknown RAG scope: {scope}"
        )

    row = (
        await db.execute(
            select(RagScopeSetting).where(
                RagScopeSetting.scope == scope, RagScopeSetting.scope_key == scope_key
            )
        )
    ).scalars().first()

    if row is None:
        row = RagScopeSetting(
            owner_user_id=user_id,
            scope=scope,
            scope_key=scope_key,
            settings={},
        )
        db.add(row)

    if request.clear_write_enabled:
        row.write_enabled = None
    elif request.write_enabled is not None:
        row.write_enabled = bool(request.write_enabled)

    if request.clear_search_enabled:
        row.search_enabled = None
    elif request.search_enabled is not None:
        row.search_enabled = bool(request.search_enabled)

    if request.clear_identity:
        row.embedding_provider = None
        row.embedding_model = None
        row.embedding_dimension = None
    else:
        # The schema already rejects clear_identity combined with an identity
        # field, so these can be applied independently.
        if request.embedding_provider is not None:
            row.embedding_provider = request.embedding_provider.strip() or None
        if request.embedding_model is not None:
            row.embedding_model = request.embedding_model.strip() or None
        if request.embedding_dimension is not None:
            row.embedding_dimension = int(request.embedding_dimension)

    if request.clear_settings:
        row.settings = {}
    elif request.settings is not None:
        row.settings = dict(request.settings)

    await db.commit()
    await db.refresh(row)

    # Cache the committed row so this process sees its own write immediately.
    scope_settings.put(
        scope_settings.ScopeSettings(
            scope=row.scope,
            scope_key=row.scope_key,
            write_enabled=row.write_enabled,
            search_enabled=row.search_enabled,
            embedding_provider=row.embedding_provider,
            embedding_model=row.embedding_model,
            embedding_dimension=row.embedding_dimension,
            settings=dict(row.settings or {}),
        )
    )

    return await get_rag_scopes_runtime_impl(
        user_id=user_id, ai_instance_id=ai_instance_id
    )


async def _index_imprint_blocks(imprint, *, corpus_store, text_generator, vector_service):
    imprint_id = str(imprint.imprint_id)

    blocks = text_generator.generate_corpus_blocks(imprint)
    if not blocks:
        return 0, 0

    # Blocks are embedded as one batched call instead of one API round trip per
    # block: a single imprint routinely produces 10+ blocks, so the sequential
    # form made a full corpus reindex take hours. embed_texts already falls back
    # to per-text retries when a batch fails, and we fall back to the original
    # per-block path if the batch raises outright.
    batched_embeddings: list[list[float]] | None = None
    try:
        batched_embeddings = await vector_service.embed_texts(
            [block["text_for_embedding"] for block in blocks]
        )
    except Exception as batch_error:
        logger.warning(
            f"[Corpus] Batched embedding failed for {imprint.name}, falling back to per-block: {batch_error}"
        )

    pending_ids: list[str] = []
    pending_embeddings: list[list[float]] = []
    pending_metadatas: list[dict] = []
    pending_documents: list[str] = []

    indexed_count = 0
    for block_index, block in enumerate(blocks):
        try:
            block_id = f"{imprint_id}_{block['anchor_id']}"
            if batched_embeddings is not None:
                embedding = batched_embeddings[block_index]
                if not embedding:
                    raise ValueError("empty embedding returned for block")
            else:
                embedding = await vector_service.embed_text(block["text_for_embedding"])

            block_metadata = {
                "level": "corpus_block",
                "target_id": imprint_id,
                "block_id": block_id,
                "anchor_id": block["anchor_id"],
                "user_id": str(imprint.user_id),
                "processor_id": str(imprint.processor_id),
                "imprint_id": imprint_id,
                "name": imprint.name,
                "imprint_type": imprint.imprint_type,
                "node_type": imprint.node_type or "",
                "depth": block["metadata"].get("depth", 0),
                "block_index": block["metadata"].get("block_index", 0),
                "block_type": block["metadata"].get("block_type", "paragraph"),
            }

            header_path = block["metadata"].get("header_path", [])
            if header_path:
                block_metadata["header_path"] = json.dumps(header_path)

            tags = block["metadata"].get("tags", [])
            if tags:
                block_metadata["tags"] = json.dumps(tags)

            folder = block["metadata"].get("folder")
            if folder:
                block_metadata["folder"] = folder

            pending_ids.append(block_id)
            pending_embeddings.append(embedding)
            pending_metadatas.append(block_metadata)
            pending_documents.append(block["raw_text"])
            indexed_count += 1
        except Exception as block_error:
            logger.warning(f"[Corpus] Failed to index block {block.get('anchor_id')} for {imprint.name}: {block_error}")

    if pending_ids:
        # Upsert first, prune second.
        #
        # Deleting before the write destroyed the previous vectors whenever the
        # write failed: a 429 storm wiped a document's index and left it
        # unsearchable with no error surfaced. A duplicate block id made Chroma
        # reject the whole batch AFTER the delete had already run, which is the
        # same loss through a different door.
        #
        # `add` is an upsert, so writing first is safe: blocks that still exist
        # are overwritten in place, and only ids that the new block set no longer
        # produces are removed. A failed write now leaves the old index intact.
        existing_ids = await corpus_store.list_ids(where={"imprint_id": imprint_id})

        await corpus_store.add(
            ids=pending_ids,
            embeddings=pending_embeddings,
            metadatas=pending_metadatas,
            documents=pending_documents,
        )

        kept_ids = set(pending_ids)
        stale_ids = [existing_id for existing_id in existing_ids if existing_id not in kept_ids]
        if stale_ids:
            await corpus_store.delete(ids=stale_ids)

        # Legacy rows were keyed by the bare imprint id rather than a block id.
        # It is never part of the new block set, so it is always superseded.
        if imprint_id not in kept_ids:
            try:
                await corpus_store.delete(ids=[imprint_id])
            except Exception as exc:  # noqa: BLE001 - a legacy row that will not delete must not fail the whole index write
                logger.warning(
                    "legacy corpus imprint row %s could not be deleted; it stays alongside the new block rows: %s",
                    imprint_id,
                    exc,
                )

    return indexed_count, len(blocks)


async def reindex_corpus_impl(*, processor_id: UUID, db: AsyncSession, current_user: User):
    from datetime import datetime

    from kait_os_main.core.config import Config

    try:
        imprints = await crud_corpus.list_enabled_imprints(
            db=db, user_id=current_user.user_id, processor_id=processor_id
        )

        logger.info(f"[Corpus Reindex] 시작: processor={processor_id}, 대상 노드={len(imprints)}개 (폴더/태그 제외됨)")

        if not imprints:
            logger.info("[Corpus Reindex] 임베딩 대상 노드 없음")
            return {"status": "no_targets", "processed": 0}

        skip_reason = corpus_write_skip_reason()
        if skip_reason:
            logger.warning("[Corpus Reindex] %s, 건너뜀", skip_reason)
            return {"status": "skipped", "reason": skip_reason}

        from kait_os_main.core.memory.embedding import TextGenerator, VectorService
        from kait_os_main.core.memory.store.chroma_store import get_corpus_store

        corpus_store = get_corpus_store(Config.CHROMA_PERSIST_DIR)
        text_generator = TextGenerator()
        vector_service = VectorService()

        processed_count = 0
        failed_count = 0

        for idx, imprint in enumerate(imprints, 1):
            try:
                logger.debug(
                    f"[Corpus Reindex] [{idx}/{len(imprints)}] 처리 중: "
                    f"name='{imprint.name}', type={imprint.node_type}, "
                    f"content_len={len(imprint.content or '')}"
                )

                indexed_count, total_blocks = await _index_imprint_blocks(
                    imprint, corpus_store=corpus_store, text_generator=text_generator, vector_service=vector_service
                )

                if indexed_count == 0:
                    logger.warning(f"[Corpus] No blocks indexed for {imprint.name}")
                    imprint.embedding_status = "failed"
                    failed_count += 1
                    continue

                imprint.embedding_status = "embedded"
                imprint.vector_id = str(imprint.imprint_id)
                imprint.embedded_at = datetime.utcnow()

                processed_count += 1
                logger.debug(f"[Corpus] Indexed: {imprint.name} ({indexed_count}/{total_blocks} blocks)")

            except Exception as e:
                logger.error(f"[Corpus] Failed to index {imprint.name}: {e}")
                imprint.embedding_status = "failed"
                failed_count += 1

        await db.commit()

        logger.info(
            f"[Corpus] Reindex completed: {processed_count} processed, {failed_count} failed (processor: {processor_id})"
        )

        return {
            "status": "completed",
            "processed": processed_count,
            "failed": failed_count,
            "processor_id": str(processor_id),
        }
    except Exception as e:
        logger.error(f"[Corpus] Reindex failed: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"재임베딩 실패: {str(e)}")


async def reindex_single_imprint_impl(
    *,
    processor_id: UUID,
    imprint_id: UUID,
    db: AsyncSession,
    current_user: User,
):
    from datetime import datetime

    from kait_os_main.core.config import Config

    try:
        imprint = await crud_corpus.get_imprint_scoped(
            db,
            user_id=current_user.user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
        )

        if not imprint:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="신경 각인을 찾을 수 없습니다.")

        if not imprint.embed_enabled:
            return {"status": "skipped", "reason": "embed_enabled is False", "imprint_id": str(imprint_id)}

        skip_reason = corpus_write_skip_reason()
        if skip_reason:
            return {"status": "skipped", "reason": skip_reason, "imprint_id": str(imprint_id)}

        from kait_os_main.core.memory.embedding import TextGenerator, VectorService
        from kait_os_main.core.memory.store.chroma_store import get_corpus_store

        corpus_store = get_corpus_store(Config.CHROMA_PERSIST_DIR)
        text_generator = TextGenerator()
        vector_service = VectorService()

        try:
            indexed_count, total_blocks = await _index_imprint_blocks(
                imprint, corpus_store=corpus_store, text_generator=text_generator, vector_service=vector_service
            )

            if indexed_count == 0:
                imprint.embedding_status = "failed"
                await db.commit()
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="임베딩 실패: no blocks indexed"
                )

            imprint.embedding_status = "embedded"
            imprint.vector_id = str(imprint.imprint_id)
            imprint.embedded_at = datetime.utcnow()

            await db.commit()

            logger.info(f"[Corpus] Single imprint indexed: {imprint.name} (processor: {processor_id})")

            return {
                "status": "completed",
                "imprint_id": str(imprint_id),
                "processed": 1,
                "failed": 0,
                "blocks_indexed": indexed_count,
                "blocks_total": total_blocks,
            }

        except Exception as e:
            logger.error(f"[Corpus] Failed to index single imprint {imprint.name}: {e}")
            imprint.embedding_status = "failed"
            await db.commit()
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"임베딩 실패: {str(e)}")

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[Corpus] Reindex single failed: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"임베딩 실패: {str(e)}")


def _canonical_uuid_text(value: str) -> str | None:
    """Return a UUID only when its text is canonical lowercase-hyphenated form."""

    try:
        parsed = str(UUID(value))
    except (TypeError, ValueError, AttributeError):
        return None
    return parsed if value == parsed else None


def _normalize_chroma_imprint_id(
    *,
    vector_id: object,
    metadata: object,
    user_id: UUID,
    processor_id: UUID,
) -> str:
    """Resolve one Chroma vector to its owning durable imprint.

    Current corpus vectors are block records whose Chroma id is
    ``{imprint_id}_{anchor_id}`` and whose metadata carries ``imprint_id``.
    Older records may use the plain imprint UUID as their vector id.  Sync is
    destructive, so malformed or contradictory inventory must fail closed
    instead of guessing and deleting/resetting state.
    """

    normalized_vector_id = str(vector_id or "").strip()
    if not normalized_vector_id:
        raise ValueError("empty Chroma vector id")

    if not isinstance(metadata, Mapping):
        raise ValueError(f"Chroma vector {normalized_vector_id!r} metadata is not a mapping")
    record_metadata = metadata
    metadata_user_id = record_metadata.get("user_id")
    if type(metadata_user_id) is not str or metadata_user_id != str(user_id):
        raise ValueError(
            f"Chroma vector {normalized_vector_id!r} has missing or foreign user ownership"
        )
    metadata_processor_id = record_metadata.get("processor_id")
    if (
        type(metadata_processor_id) is not str
        or metadata_processor_id != str(processor_id)
    ):
        raise ValueError(
            f"Chroma vector {normalized_vector_id!r} has missing or foreign processor ownership"
        )

    parsed_metadata_id: str | None = None
    if "imprint_id" in record_metadata:
        metadata_imprint_id = record_metadata["imprint_id"]
        if type(metadata_imprint_id) is not str:
            raise ValueError(
                f"Chroma vector {normalized_vector_id!r} has invalid imprint_id metadata"
            )
        parsed_metadata_id = _canonical_uuid_text(metadata_imprint_id)
        if parsed_metadata_id is None:
            raise ValueError(
                f"Chroma vector {normalized_vector_id!r} has invalid imprint_id metadata"
            )

    parsed_plain_vector_id = _canonical_uuid_text(normalized_vector_id)

    if parsed_metadata_id:
        if "_" not in normalized_vector_id:
            raise ValueError(f"Chroma vector {normalized_vector_id!r} has invalid block id")
        id_prefix, anchor_id = normalized_vector_id.split("_", 1)
        if not anchor_id:
            raise ValueError(f"Chroma vector {normalized_vector_id!r} has empty block anchor")
        parsed_prefix_id = _canonical_uuid_text(id_prefix)
        if parsed_prefix_id is None:
            raise ValueError(
                f"Chroma vector {normalized_vector_id!r} has invalid block owner prefix"
            )
        if parsed_metadata_id != parsed_prefix_id:
            raise ValueError(
                f"Chroma vector {normalized_vector_id!r} contradicts imprint_id metadata"
            )
        return parsed_metadata_id

    if parsed_plain_vector_id:
        return parsed_plain_vector_id
    raise ValueError(
        f"Chroma block vector {normalized_vector_id!r} has no canonical imprint_id metadata"
    )


async def sync_chromadb_impl(*, processor_id: UUID, db: AsyncSession, current_user: User):
    from kait_os_main.core.config import Config

    try:
        skip_reason = corpus_write_skip_reason()
        if skip_reason:
            return {"status": "skipped", "reason": skip_reason}

        from kait_os_main.core.memory.store.chroma_store import get_corpus_store

        corpus_store = get_corpus_store(Config.CHROMA_PERSIST_DIR)

        all_imprints = await crud_corpus.list_imprints(db=db, user_id=current_user.user_id, processor_id=processor_id)
        valid_pg_ids = {str(imp.imprint_id) for imp in all_imprints}
        embedded_pg_ids = {
            str(imp.imprint_id) for imp in all_imprints if imp.embedding_status == "embedded"
        }

        logger.info(f"[ChromaDB Sync] PostgreSQL: total={len(valid_pg_ids)}, embedded={len(embedded_pg_ids)}")

        try:
            await corpus_store._ensure_initialized_async()
            chroma_results = await corpus_store._run_in_executor(
                lambda: corpus_store._collection.get(
                    where={
                        "$and": [
                            {"user_id": str(current_user.user_id)},
                            {"processor_id": str(processor_id)},
                        ]
                    },
                    include=["metadatas"],
                )
            )
            if not isinstance(chroma_results, Mapping):
                raise ValueError("Chroma inventory is not a mapping")
            if "ids" not in chroma_results or "metadatas" not in chroma_results:
                raise ValueError("Chroma inventory is missing ids or metadatas")
            raw_vector_ids = chroma_results["ids"]
            raw_metadatas = chroma_results["metadatas"]
            if (
                not isinstance(raw_vector_ids, Sequence)
                or isinstance(raw_vector_ids, (str, bytes))
                or not isinstance(raw_metadatas, Sequence)
                or isinstance(raw_metadatas, (str, bytes))
            ):
                raise ValueError("Chroma inventory ids/metadatas must be sequences")
            if any(
                type(value) is not str
                or not value
                or value != value.strip()
                for value in raw_vector_ids
            ):
                raise ValueError("Chroma inventory vector ids must be exact non-empty strings")
            chroma_vector_ids = list(raw_vector_ids)
            if len(set(chroma_vector_ids)) != len(chroma_vector_ids):
                raise ValueError("Chroma inventory contains duplicate vector ids")
            chroma_metadatas = list(raw_metadatas)
            if len(chroma_metadatas) != len(chroma_vector_ids):
                raise ValueError(
                    "Chroma inventory returned mismatched ids/metadatas lengths"
                )
            imprint_id_by_vector_id = {
                vector_id: _normalize_chroma_imprint_id(
                    vector_id=vector_id,
                    metadata=chroma_metadatas[index],
                    user_id=current_user.user_id,
                    processor_id=processor_id,
                )
                for index, vector_id in enumerate(chroma_vector_ids)
            }
            chroma_ids = set(chroma_vector_ids)
            chroma_imprint_ids = set(imprint_id_by_vector_id.values())
            logger.info(
                "[ChromaDB Sync] ChromaDB vectors=%s, imprints=%s",
                len(chroma_ids),
                len(chroma_imprint_ids),
            )
        except Exception as error:
            logger.error(f"[ChromaDB Sync] ChromaDB inventory unavailable: {error}")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"ChromaDB inventory unavailable: {error}",
            ) from error

        orphan_ids = {
            vector_id
            for vector_id, imprint_id in imprint_id_by_vector_id.items()
            if imprint_id not in valid_pg_ids
        }
        logger.info(f"[ChromaDB Sync] Orphan vectors (ChromaDB only): {len(orphan_ids)}")

        missing_ids = embedded_pg_ids - chroma_imprint_ids
        logger.info(f"[ChromaDB Sync] Missing vectors (PG only): {len(missing_ids)}")

        deleted_count = 0
        if orphan_ids:
            try:
                await corpus_store.delete(ids=list(orphan_ids))
                deleted_count = len(orphan_ids)
                logger.info(f"[ChromaDB Sync] Deleted {deleted_count} orphan vectors")
            except Exception as error:
                logger.error(f"[ChromaDB Sync] Failed to delete orphan vectors: {error}")
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"ChromaDB orphan deletion failed: {error}",
                ) from error

        reset_count = 0
        if missing_ids:
            for imp in all_imprints:
                if str(imp.imprint_id) in missing_ids:
                    imp.embedding_status = "raw"
                    imp.vector_id = None
                    reset_count += 1
            try:
                await db.commit()
            except Exception as error:
                rollback_status = "completed"
                try:
                    await db.rollback()
                except Exception:
                    rollback_status = "failed"
                    logger.exception(
                        "[ChromaDB Sync] PostgreSQL rollback failed after reset commit failure"
                    )
                external_projection_changed = deleted_count > 0
                detail = {
                    "code": (
                        "corpus_chromadb_sync_partial_state"
                        if external_projection_changed
                        else "corpus_chromadb_sync_commit_failed"
                    ),
                    "message": (
                        "ChromaDB orphan deletion completed, but PostgreSQL reset commit failed."
                        if external_projection_changed
                        else "PostgreSQL missing-vector reset commit failed."
                    ),
                    "stage": "postgresql_reset_commit",
                    "retry_required": True,
                    "retry_action": "sync_chromadb",
                    "processor_id": str(processor_id),
                    "external_projection_changed": external_projection_changed,
                    "orphans_deleted": deleted_count,
                    "missing_reset_attempted": reset_count,
                    "postgresql_rollback": rollback_status,
                }
                logger.error(
                    "[ChromaDB Sync] Retryable reset commit failure after deleting %s orphan vectors: %s",
                    deleted_count,
                    error,
                    exc_info=True,
                )
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=detail,
                ) from error
            logger.info(f"[ChromaDB Sync] Reset {reset_count} items to 'raw' status")

        return {
            "status": "completed",
            "processor_id": str(processor_id),
            "stats": {
                "pg_total": len(valid_pg_ids),
                "pg_embedded": len(embedded_pg_ids),
                "chroma_total": len(chroma_ids),
                "chroma_imprints": len(chroma_imprint_ids),
                "orphans_deleted": deleted_count,
                "missing_reset": reset_count,
            },
            "message": f"동기화 완료: {deleted_count}개 고아 삭제, {reset_count}개 재임베딩 필요",
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[ChromaDB Sync] Failed: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"ChromaDB 동기화 실패: {str(e)}")
