"""Corpus local-search projection helpers.

Build and maintain a derived PostgreSQL FTS/trigram read model from durable
NeuralImprint rows. This module is intentionally embedding-free; semantic/vector
indexes stay optional projections and corpus truth remains NeuralImprint/CorpusEdge.
"""

from __future__ import annotations

import logging
import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypedDict, cast
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.corpus.asset_contract import project_asset_contract
from kait_os_main.core.corpus.context_projection import (
    is_on_from_context_projection,
    normalize_context_projection,
)
from kait_os_main.core.corpus.revision_events import canonical_imprint_version
from kait_os_main.core.corpus.revision_state import try_bump_corpus_search_projection_revision
from kait_os_main.core.corpus.utils.vfs_paths import (
    coerce_vfs_path_with_kind,
    infer_kind_from_imprint_type,
    normalize_vfs_path,
)

from kait_os_main.db_models.models import CorpusSearchDocument, NeuralImprint
from kait_os_main.utils.json_utils import JSONValue, clone_json_value, safe_json_dumps, to_json_compatible
from kait_os_main.utils.text_truncation import truncate_text_middle

logger = logging.getLogger(__name__)

SOURCE_VERSION = "v1"
CORPUS_SEARCH_PROJECTION_CHAR_LIMITS = {
    "content_text": 32000,
    "metadata_text": 12000,
    "search_text": 48000,
}
_MAX_CONTENT_CHARS = CORPUS_SEARCH_PROJECTION_CHAR_LIMITS["content_text"]
_MAX_METADATA_CHARS = CORPUS_SEARCH_PROJECTION_CHAR_LIMITS["metadata_text"]
_MAX_SEARCH_CHARS = CORPUS_SEARCH_PROJECTION_CHAR_LIMITS["search_text"]
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*$")


class CorpusSearchMetadata(TypedDict):
    source: str
    source_version: str
    imprint_version: str | None
    embedding_status: JSONValue
    embed_enabled: bool
    context_projection: str
    asset_contract: JSONValue
    bounded: bool
    text_complete: bool
    truncated_fields: list[str]
    char_limits: dict[str, int]


@dataclass(slots=True)
class CorpusSearchProjection:
    document_key: str
    user_id: UUID
    processor_id: UUID
    imprint_id: UUID
    path: str
    folder: str
    name: str
    kind: str
    imprint_type: str
    node_type: str
    is_on: bool
    context_projection: str
    is_dir: bool
    search_text: str
    content_text: str
    metadata_text: str
    heading_text: str
    tags: list[str]
    search_metadata: CorpusSearchMetadata


def _metadata(imprint: object) -> dict[str, JSONValue]:
    metadata = getattr(imprint, "imprint_metadata", None)
    if not isinstance(metadata, Mapping):
        return {}
    normalized = to_json_compatible({key: value for key, value in metadata.items()})
    return normalized if isinstance(normalized, dict) else {}


def _normalize_text(value: object) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, str):
        return value.strip()
    try:
        return cast(str, safe_json_dumps(value, ensure_ascii=False))
    except Exception:
        return cast(str, safe_json_dumps({"_non_serializable_type": type(value).__name__}, ensure_ascii=False))


def _truncate(value: str, limit: int) -> str:
    text = value or ""
    if len(text) <= limit:
        return text
    return truncate_text_middle(text, max_chars=limit)


def _extract_tags(metadata: Mapping[str, JSONValue]) -> list[str]:
    raw = metadata.get("tags") or metadata.get("tag_names") or metadata.get("hashtags") or []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    tags: list[str] = []
    for item in raw:
        if isinstance(item, (dict, list)) or item is None:
            continue
        token = str(item).strip()
        if token and token not in tags:
            tags.append(token)
    return tags


def _extract_headings(content: str, *, limit: int = 80) -> list[str]:
    headings: list[str] = []
    for line in str(content or "").splitlines():
        match = _HEADING_RE.match(line)
        if match is None:
            continue
        headings.append(line.strip())
        if len(headings) >= limit:
            break
    return headings


def _resolve_path(imprint: NeuralImprint, *, kind: str, metadata: Mapping[str, JSONValue]) -> str:
    for key in ("path", "vfs_path"):
        raw = metadata.get(key)
        if isinstance(raw, str) and raw.strip():
            return cast(str, coerce_vfs_path_with_kind(raw, kind))
    folder = metadata.get("folder")
    name = getattr(imprint, "name", None) or "untitled"
    if isinstance(folder, str) and folder.strip():
        return cast(str, normalize_vfs_path(f"{coerce_vfs_path_with_kind(folder, kind).rstrip('/')}/{name}"))
    return cast(str, normalize_vfs_path(f"/{kind}/{name}"))


def _folder_from_path(path: str, *, kind: str, metadata: Mapping[str, JSONValue]) -> str:
    raw_folder = metadata.get("folder")
    if isinstance(raw_folder, str) and raw_folder.strip():
        return cast(str, coerce_vfs_path_with_kind(raw_folder, kind))
    folder = posixpath.dirname(path)
    if folder in {"", "."}:
        return f"/{kind}"
    return cast(str, normalize_vfs_path(folder))


def build_corpus_search_projection(imprint: NeuralImprint) -> CorpusSearchProjection | None:
    user_id = getattr(imprint, "user_id", None)
    processor_id = getattr(imprint, "processor_id", None)
    imprint_id = getattr(imprint, "imprint_id", None)
    if not isinstance(user_id, UUID) or not isinstance(processor_id, UUID) or not isinstance(imprint_id, UUID):
        return None

    imprint_type = str(getattr(imprint, "imprint_type", None) or "module").strip() or "module"
    kind = infer_kind_from_imprint_type(imprint_type)
    metadata = _metadata(imprint)
    path = _resolve_path(imprint, kind=kind, metadata=metadata)
    folder = _folder_from_path(path, kind=kind, metadata=metadata)
    name = str(getattr(imprint, "name", None) or posixpath.basename(path) or "untitled")
    node_type = str(getattr(imprint, "node_type", None) or "concept").strip().lower() or "concept"
    is_dir = bool(metadata.get("is_dir") or node_type == "folder" or path.endswith("/"))
    context_projection = normalize_context_projection(
        getattr(imprint, "context_projection", None),
        is_on=getattr(imprint, "is_on", False),
    )
    is_on = is_on_from_context_projection(context_projection)
    raw_content_text = _normalize_text(getattr(imprint, "content", ""))
    content_text = _truncate(raw_content_text, _MAX_CONTENT_CHARS)
    headings = _extract_headings(content_text)
    heading_text = "\n".join(headings)
    tags = _extract_tags(metadata)

    embedding_status = to_json_compatible(getattr(imprint, "embedding_status", None))
    vector_id = to_json_compatible(getattr(imprint, "vector_id", None))
    asset_contract = to_json_compatible(project_asset_contract(metadata))
    metadata_projection: dict[str, JSONValue] = {
        "path": path,
        "folder": folder,
        "kind": kind,
        "name": name,
        "node_type": node_type,
        "imprint_type": imprint_type,
        "is_on": is_on,
        "context_projection": context_projection,
        "is_dir": is_dir,
        "tags": to_json_compatible(tags),
        "embedding_status": embedding_status,
        "embed_enabled": bool(getattr(imprint, "embed_enabled", False)),
        "vector_id": vector_id,
        "asset_contract": asset_contract,
    }
    raw_metadata_text = _normalize_text(metadata_projection)
    metadata_text = _truncate(raw_metadata_text, _MAX_METADATA_CHARS)
    search_sections = [path, folder, name, kind, node_type, imprint_type, heading_text, ", ".join(tags), metadata_text]
    if content_text:
        search_sections.append(content_text)
    raw_search_text = "\n".join(section for section in search_sections if section)
    search_text = _truncate(raw_search_text, _MAX_SEARCH_CHARS)
    if not search_text:
        return None

    truncated_fields = []
    if len(raw_content_text) > _MAX_CONTENT_CHARS:
        truncated_fields.append("content_text")
    if len(raw_metadata_text) > _MAX_METADATA_CHARS:
        truncated_fields.append("metadata_text")
    if len(raw_search_text) > _MAX_SEARCH_CHARS:
        truncated_fields.append("search_text")

    return CorpusSearchProjection(
        document_key=f"processor:{processor_id}:imprint:{imprint_id}",
        user_id=user_id,
        processor_id=processor_id,
        imprint_id=imprint_id,
        path=path,
        folder=folder,
        name=name,
        kind=kind,
        imprint_type=imprint_type,
        node_type=node_type,
        is_on=is_on,
        context_projection=context_projection,
        is_dir=is_dir,
        search_text=search_text,
        content_text=content_text,
        metadata_text=metadata_text,
        heading_text=heading_text,
        tags=tags,
        search_metadata={
            "source": "neural_imprint",
            "source_version": SOURCE_VERSION,
            "imprint_version": canonical_imprint_version(imprint),
            "embedding_status": embedding_status,
            "embed_enabled": bool(getattr(imprint, "embed_enabled", False)),
            "context_projection": context_projection,
            "asset_contract": asset_contract,
            "bounded": True,
            "text_complete": not truncated_fields,
            "truncated_fields": truncated_fields,
            "char_limits": {
                "content_text": _MAX_CONTENT_CHARS,
                "metadata_text": _MAX_METADATA_CHARS,
                "search_text": _MAX_SEARCH_CHARS,
            },
        },
    )


async def upsert_corpus_search_projection(db: AsyncSession, *, imprint: NeuralImprint) -> CorpusSearchProjection | None:
    """Upsert one corpus_search_documents row. Caller owns commit."""
    projection = build_corpus_search_projection(imprint)
    if projection is None:
        return None

    result = await db.execute(
        select(CorpusSearchDocument).where(
            CorpusSearchDocument.user_id == projection.user_id,
            CorpusSearchDocument.processor_id == projection.processor_id,
            CorpusSearchDocument.imprint_id == projection.imprint_id,
        )
    )
    existing = result.scalar_one_or_none()
    values = {
        "document_key": projection.document_key,
        "path": projection.path,
        "folder": projection.folder,
        "name": projection.name,
        "kind": projection.kind,
        "imprint_type": projection.imprint_type,
        "node_type": projection.node_type,
        "is_on": projection.is_on,
        "context_projection": projection.context_projection,
        "is_dir": projection.is_dir,
        "search_text": projection.search_text,
        "content_text": projection.content_text,
        "metadata_text": projection.metadata_text,
        "heading_text": projection.heading_text,
        "tags": clone_json_value(projection.tags),
        "search_metadata": clone_json_value(projection.search_metadata),
        "source_version": SOURCE_VERSION,
    }
    if existing is None:
        db.add(
            CorpusSearchDocument(
                user_id=projection.user_id,
                processor_id=projection.processor_id,
                imprint_id=projection.imprint_id,
                **values,
            )
        )
    else:
        for key, value in values.items():
            setattr(existing, key, value)
    await db.flush()
    await try_bump_corpus_search_projection_revision(
        db,
        user_id=projection.user_id,
        processor_id=projection.processor_id,
        event_id=projection.imprint_id,
        context="upsert_corpus_search_projection",
    )
    return projection


async def delete_corpus_search_projection(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    imprint_ids: list[UUID] | tuple[UUID, ...] | set[UUID],
) -> int:
    ids = [imprint_id for imprint_id in imprint_ids if isinstance(imprint_id, UUID)]
    if not ids:
        return 0
    result = await db.execute(
        delete(CorpusSearchDocument).where(
            CorpusSearchDocument.user_id == user_id,
            CorpusSearchDocument.processor_id == processor_id,
            CorpusSearchDocument.imprint_id.in_(ids),
        )
    )
    await db.flush()
    await try_bump_corpus_search_projection_revision(
        db,
        user_id=user_id,
        processor_id=processor_id,
        context="delete_corpus_search_projection",
    )
    rowcount = getattr(result, "rowcount", None)
    return int(rowcount) if isinstance(rowcount, int) else 0


__all__ = [
    "CorpusSearchMetadata",
    "CorpusSearchProjection",
    "CORPUS_SEARCH_PROJECTION_CHAR_LIMITS",
    "build_corpus_search_projection",
    "upsert_corpus_search_projection",
    "delete_corpus_search_projection",
]
