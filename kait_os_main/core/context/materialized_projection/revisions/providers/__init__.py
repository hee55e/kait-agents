"""Opt-in revision providers for materialized context projections.

Providers in this package are not registered globally by import side effect. A
future ContextBuilder integration layer must explicitly register the providers it
wants to consume.
"""

from .corpus import (
    CorpusContentRevisionProvider,
    CorpusEmbeddingIndexRevisionProvider,
    compute_corpus_rows_revision,
)
from .workspace import (
    WorkspaceSnapshotRevisionProvider,
    compute_workspace_focus_revision,
    compute_workspace_projection_config_fingerprint,
)

__all__ = [
    "CorpusContentRevisionProvider",
    "CorpusEmbeddingIndexRevisionProvider",
    "WorkspaceSnapshotRevisionProvider",
    "compute_corpus_rows_revision",
    "compute_workspace_focus_revision",
    "compute_workspace_projection_config_fingerprint",
]
