from __future__ import annotations

import logging
from uuid import UUID

logger = logging.getLogger(__name__)


async def cleanup_imprint_vectors(
    corpus_store,
    imprint_id: UUID | str,
    context: str,
    *,
    include_ids: bool = True,
) -> None:
    """Safely cleanup imprint vectors in external vector store."""
    if corpus_store is None:
        return

    imprint_id_str = str(imprint_id)
    delete_specs: list[dict[str, object]] = []
    if include_ids:
        delete_specs.append({"ids": [imprint_id_str]})
    delete_specs.extend(
        [
            {"where": {"imprint_id": imprint_id_str}},
            {"where": {"target_id": imprint_id_str}},
        ]
    )

    for spec in delete_specs:
        try:
            await corpus_store.delete(**spec)
        except Exception as exc:
            logger.warning(
                "ChromaDB 임베딩 정리 실패 (%s, imprint_id=%s, spec=%s): %s",
                context,
                imprint_id_str,
                spec,
                exc,
            )
