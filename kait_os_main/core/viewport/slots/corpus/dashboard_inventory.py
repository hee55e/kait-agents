from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.config import config
from kait_os_main.crud.ai import crud_cognitive_architecture, crud_context_filter


def _normalize_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, str):
        return value.strip()
    return ""


def _normalize_filter_reference(value: str) -> str:
    return value.strip().lower().replace("-", "_").replace(" ", "_")


def _infer_corpus_filter_type_from_reference(value: str) -> str | None:
    normalized = _normalize_filter_reference(value)
    if not normalized:
        return None
    if "user_corpus" in normalized:
        return "user_corpus"
    if normalized == "corpus" or "corpus_filter" in normalized:
        return "corpus"
    return None


def _read_filter_reference_tokens(value: Any) -> list[str]:
    direct = _normalize_text(value)
    if direct:
        return [direct]
    if not isinstance(value, dict):
        return []

    tokens: list[str] = []
    for key in ("filter_id", "filterId", "id", "filter_type", "filterType", "type", "name", "key", "slug"):
        token = _normalize_text(value.get(key))
        if token:
            tokens.append(token)

    config = value.get("config")
    if isinstance(config, dict):
        for key in ("filter_id", "filterId", "filter_type", "filterType", "source_filter", "name"):
            token = _normalize_text(config.get(key))
            if token:
                tokens.append(token)

    return list(dict.fromkeys(tokens))


def _uses_default_context_filter_order(processor: Any) -> bool:
    processor_type = _normalize_text(getattr(processor, "processor_type", None)).lower()
    return processor_type in {"", "llm"}


def _read_default_filter_order_refs(processor: Any) -> list[str]:
    if not _uses_default_context_filter_order(processor):
        return []
    raw_order = getattr(config, "DEFAULT_FILTER_ORDER", [])
    if isinstance(raw_order, str):
        raw_order = raw_order.split(",")
    if not isinstance(raw_order, (list, tuple)):
        return []
    return [_normalize_text(item) for item in raw_order if _normalize_text(item)]


def _read_processor_pipeline_filter_refs(processor: Any) -> list[str]:
    raw = getattr(processor, "perception_pipeline", None)
    if raw is None:
        return _read_default_filter_order_refs(processor)
    if not isinstance(raw, list):
        return []
    if len(raw) == 0:
        return _read_default_filter_order_refs(processor)

    refs: list[str] = []
    for item in raw:
        refs.extend(_read_filter_reference_tokens(item))
    return list(dict.fromkeys(refs))


def _read_processor_config(processor: Any) -> dict[str, Any]:
    raw = getattr(processor, "config", None)
    return raw if isinstance(raw, dict) else {}


def _is_enabled_config(config_value: Any) -> bool:
    return not isinstance(config_value, dict) or config_value.get("enabled", True) is not False


def _classify_corpus_filters(processor: Any, filter_type_by_id: dict[str, str]) -> dict[str, Any] | None:
    filter_types: set[str] = set()
    processor_config = _read_processor_config(processor)

    for filter_ref in _read_processor_pipeline_filter_refs(processor):
        filter_type = filter_type_by_id.get(filter_ref) or _infer_corpus_filter_type_from_reference(filter_ref)
        if filter_type in {"corpus", "user_corpus"}:
            filter_types.add(filter_type)

    if processor_config.get("corpus_filter") is not None:
        filter_types.add("corpus")
    if processor_config.get("user_corpus_filter") is not None:
        filter_types.add("user_corpus")

    if not filter_types:
        return None

    enabled_states: list[bool] = []
    if "corpus" in filter_types:
        enabled_states.append(_is_enabled_config(processor_config.get("corpus_filter")))
    if "user_corpus" in filter_types:
        enabled_states.append(_is_enabled_config(processor_config.get("user_corpus_filter")))

    return {
        "filterTypes": sorted(filter_types),
        "corpusStatus": "active" if any(state is not False for state in enabled_states) else "disabled",
    }


def _sort_linked_processors(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        items,
        key=lambda item: (
            0 if item.get("corpusStatus") == "active" else 1,
            (_normalize_text(item.get("name")) or "untitled processor").lower(),
        ),
    )


async def build_corpus_dashboard_inventory(
    *,
    db: AsyncSession,
    user_id: UUID,
    corpora: list[dict[str, Any]] | None,
    current_ai_id: str | UUID | None = None,
    self_name: str = "You",
    self_profile_image_url: str | None = None,
) -> dict[str, Any]:
    normalized_corpora = corpora if isinstance(corpora, list) else []
    current_ai_id_text = _normalize_text(current_ai_id)

    filters = await crud_context_filter.list_filters(db=db, user_id=user_id)
    filter_type_by_id: dict[str, str] = {}
    for filter_obj in filters:
        raw_record = {
            "filter_id": getattr(filter_obj, "filter_id", None),
            "id": getattr(filter_obj, "filter_id", None),
            "filter_type": getattr(filter_obj, "filter_type", None),
            "name": getattr(filter_obj, "name", None),
            "description": getattr(filter_obj, "description", None),
            "config": getattr(filter_obj, "config", None),
        }
        inferred_type = None
        for token in _read_filter_reference_tokens(raw_record):
            inferred_type = inferred_type or _infer_corpus_filter_type_from_reference(token)
        filter_type = inferred_type or _normalize_text(getattr(filter_obj, "filter_type", None))
        if not filter_type:
            continue
        for token in _read_filter_reference_tokens(raw_record):
            filter_type_by_id[token] = filter_type

    ai_instances = list(await crud_cognitive_architecture.list_ai_instances(db=db, user_id=user_id))
    if current_ai_id_text:
        try:
            current_ai = await crud_cognitive_architecture.get_ai_instance(
                db=db,
                ai_instance_id=UUID(current_ai_id_text),
            )
        except Exception:
            current_ai = None
        if current_ai is not None:
            current_ai_resolved_id = _normalize_text(getattr(current_ai, "ai_instance_id", None))
            if current_ai_resolved_id and all(_normalize_text(getattr(ai, "ai_instance_id", None)) != current_ai_resolved_id for ai in ai_instances):
                ai_instances.insert(0, current_ai)

    linked_processors_by_lens_id: dict[str, list[dict[str, Any]]] = {}
    ai_lenses: list[dict[str, Any]] = []

    for ai in ai_instances:
        ai_id = _normalize_text(getattr(ai, "ai_instance_id", None))
        if not ai_id:
            continue

        linked_processors: list[dict[str, Any]] = []
        processors = await crud_cognitive_architecture.get_processors_by_ai_instance(db=db, ai_instance_id=getattr(ai, "ai_instance_id"))
        seen_processor_ids: set[str] = set()

        for processor in processors:
            processor_id = _normalize_text(getattr(processor, "processor_id", None))
            if not processor_id or processor_id in seen_processor_ids:
                continue
            seen_processor_ids.add(processor_id)

            corpus_filters = _classify_corpus_filters(processor, filter_type_by_id)
            if not corpus_filters:
                continue

            linked_processors.append(
                {
                    "id": processor_id,
                    "name": _normalize_text(getattr(processor, "name", None)) or "Untitled Processor",
                    "description": _normalize_text(getattr(processor, "description", None)) or None,
                    "processorType": _normalize_text(getattr(processor, "processor_type", None)) or None,
                    "corpusStatus": corpus_filters["corpusStatus"],
                    "filterTypes": corpus_filters["filterTypes"],
                }
            )

        sorted_processors = _sort_linked_processors(linked_processors)
        linked_processors_by_lens_id[ai_id] = sorted_processors
        ai_lenses.append(
            {
                "id": ai_id,
                "kind": "ai",
                "name": _normalize_text(getattr(ai, "name", None)) or "Untitled AI",
                "subtitle": _normalize_text(getattr(ai, "category", None)) or None,
                "profileImageUrl": _normalize_text(getattr(ai, "profile_image_url", None)) or None,
                "linkedCount": len(sorted_processors),
                "linkedKind": "processor",
                "isCurrentAI": ai_id == current_ai_id_text,
            }
        )

    ai_lenses.sort(
        key=lambda item: (
            0 if item.get("isCurrentAI") else 1,
            -(int(item.get("linkedCount") or 0)),
            (_normalize_text(item.get("name")) or "untitled ai").lower(),
        )
    )

    self_lens = {
        "id": "self",
        "kind": "self",
        "name": self_name or "You",
        "subtitle": "Self workspace",
        "profileImageUrl": self_profile_image_url,
        "linkedCount": len(normalized_corpora),
        "linkedKind": "corpus",
        "isCurrentAI": False,
    }

    return {
        "lenses": [self_lens, *ai_lenses],
        "linked_processors_by_lens_id": linked_processors_by_lens_id,
    }
