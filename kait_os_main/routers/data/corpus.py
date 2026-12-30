# 파일명: routers/corpus.py
"""Corpus router facade.

Public compatibility contract:
- expose module-level `router`
- preserve commonly monkeypatched compatibility exports (`crud_corpus`, `RelationManager`)
- preserve public route function names by re-exporting submodule wrappers
"""

from fastapi import APIRouter

# Keep facade-level symbol exports for compatibility with existing tests / monkeypatch surfaces.
from kait_os_main.core.corpus.infrastructure.relation_manager import RelationManager
from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.routers.data.corpus_routes.graph_edges import (
    create_corpus_edge,
    delete_corpus_edge,
    get_corpus_graph,
    list_corpus_edges,
    router as graph_edges_router,
    update_node_position,
)
from kait_os_main.routers.data.corpus_routes.imprints import (
    create_imprint,
    delete_imprint_by_processor,
    get_imprint_by_processor,
    list_content_projection_imprints,
    list_processor_imprints,
    router as imprints_router,
    update_imprint_by_processor,
)
from kait_os_main.routers.data.corpus_routes.indexing import (
    disable_embedding_endpoint,
    enable_embedding_endpoint,
    get_embed_stats,
    get_embedding_runtime,
    reindex_corpus,
    reindex_single_imprint,
    router as indexing_router,
    sync_chromadb,
    toggle_embed_enabled,
)
from kait_os_main.routers.data.corpus_routes.move_upload import (
    move_imprints,
    router as move_upload_router,
    upload_corpus_file,
)

router = APIRouter()
router.include_router(graph_edges_router)
router.include_router(indexing_router)
router.include_router(imprints_router)
router.include_router(move_upload_router)

__all__ = [
    "router",
    "crud_corpus",
    "RelationManager",
    "get_corpus_graph",
    "list_corpus_edges",
    "create_corpus_edge",
    "delete_corpus_edge",
    "update_node_position",
    "toggle_embed_enabled",
    "enable_embedding_endpoint",
    "disable_embedding_endpoint",
    "get_embed_stats",
    "get_embedding_runtime",
    "reindex_corpus",
    "reindex_single_imprint",
    "sync_chromadb",
    "list_processor_imprints",
    "list_content_projection_imprints",
    "move_imprints",
    "create_imprint",
    "get_imprint_by_processor",
    "update_imprint_by_processor",
    "delete_imprint_by_processor",
    "upload_corpus_file",
]
