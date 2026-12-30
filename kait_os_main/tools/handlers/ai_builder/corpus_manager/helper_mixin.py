from __future__ import annotations

import hashlib
import json
import logging
import posixpath
import re
from datetime import datetime, timezone
from difflib import get_close_matches
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.corpus.command_service import CorpusCommandService, CorpusVersionMismatchError
from kait_os_main.core.corpus.context_projection import CONTEXT_PROJECTION_INDEX, coerce_context_projection, normalize_context_projection
from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.corpus.revision_events import (
    build_corpus_mutation_diff,
    build_unified_text_diff,
    canonical_imprint_version,
    capture_imprint_revision_state,
)
from kait_os_main.core.corpus.utils.vfs_paths import (
    fallback_imprint_vfs_path,
    normalize_vfs_path,
    path_is_within_root,
    repair_imprint_vfs_metadata_from_structure,
)
from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.schemas.corpus import NeuralImprintCreate
from kait_os_main.utils.json_utils import safe_json_dumps

from .constants import (
    ACTION_ALIASES,
    CANONICAL_ACTIONS,
    INCLUDE_IMPRINT_VALUES,
    IMPRINT_TYPE_TO_KIND,
    KIND_TO_IMPRINT_TYPE,
    MARKDOWN_HEADING_RE,
    NEW_PATH_ARG_CANDIDATES,
    PATCH_MATCH_MODES,
    PATCH_OPERATION_ALIASES,
    PATH_ARG_CANDIDATES,
    PUBLIC_FIELD_PROJECTION_FIELDS,

    PUBLIC_AUDIT_FINDING_FIELD_PROJECTION_FIELDS,
    PUBLIC_LIST_FIELD_PROJECTION_FIELDS,
    PUBLIC_READ_FIELD_PROJECTION_FIELDS,
    PUBLIC_SEARCH_FIELD_PROJECTION_FIELDS,
    RESPONSE_MODE_VALUES,
    UNIFIED_ALLOWED_KEYS_BY_ACTION,
    UNIFIED_REQUIRED_KEYS_BY_ACTION,
    VFS_ROOT_KINDS,
    WHOLE_CONTENT_TARGET_TOKENS,
)

logger = logging.getLogger(__name__)


class CorpusManagerHelperMixin:
    _PUBLIC_OCC_VERSION_ATTR = "_corpus_public_occ_version"

    @staticmethod
    def _is_tag_imprint(imprint: Any) -> bool:
        return str(getattr(imprint, "node_type", "") or "").strip().lower() == "tag"

    def _preserve_public_occ_version(self, imprint: Any) -> None:
        """Capture the durable OCC token before path-only public projection mutates metadata."""
        if getattr(imprint, self._PUBLIC_OCC_VERSION_ATTR, None) is not None:
            return
        version = canonical_imprint_version(imprint)
        try:
            setattr(imprint, self._PUBLIC_OCC_VERSION_ATTR, version)
        except Exception:
            return


    def _refresh_public_occ_version(self, imprint: Any) -> None:
        """Replace a projection-era token after a mutation service returns refreshed durable state."""
        version = canonical_imprint_version(imprint)
        try:
            setattr(imprint, self._PUBLIC_OCC_VERSION_ATTR, version)
        except Exception:
            return


    async def _get_imprint_in_active_processor(
        self, db, user_id: UUID, processor_id: UUID, imprint_id: UUID
    ) -> tuple[Any | None, str | None]:
        imprint = await crud_corpus.get_imprint_scoped(
            db=db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
        )
        if not imprint:
            return None, "현재 활성 프로세서의 코퍼스 항목을 찾을 수 없습니다."
        return imprint, None

    async def _resolve_imprint_from_path_or_id(
        self,
        *,
        args: dict[str, Any],
        db,
        user_id: UUID,
        processor_id: UUID,
    ) -> tuple[Any | None, str | None, str | None, dict[str, Any] | None]:
        """
        path를 우선으로 조회하고, path가 없을 때만 imprint_id 레거시 fallback.
        """
        raw_path = self._extract_path_arg(args, for_new_path=False)
        if raw_path is not None:
            default_kind = str(args.get("kind", "knowledge")).strip().lower() or "knowledge"
            path_info = self._parse_vfs_target_path(raw_path, default_kind=default_kind)
            if path_info["error"]:
                return None, path_info["error"], "invalid_path", {"path": raw_path}

            all_imprints = await self._list_structured_imprints(
                db=db,
                user_id=user_id,
                processor_id=processor_id,
            )
            path_index = self._build_path_index(all_imprints)
            imprint, _, alias_candidates = self._resolve_path_index_entry(path_info["path"], path_index)
            if not imprint:
                did_you_mean = alias_candidates or self._suggest_paths(path_info["path"], path_index, fuzzy=True)
                return (
                    None,
                    f"path로 코퍼스 항목을 찾을 수 없습니다: {path_info['path']}",
                    "path_not_found",
                    {
                        "path": path_info["path"],
                        "did_you_mean": did_you_mean,
                    },
                )
            return imprint, None, None, None

        imprint_id = coerce_uuid(args.get("imprint_id"))
        if imprint_id is None:
            return (
                None,
                "path는 필수입니다. (레거시 fallback: imprint_id)",
                "missing_path",
                {"required_any_of": ["path", "imprint_id"]},
            )

        imprint, err = await self._get_imprint_in_active_processor(
            db=db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_id=imprint_id,
        )
        if err:
            return None, err, "imprint_not_found", {"imprint_id": str(imprint_id)}
        return imprint, None, None, None

    async def _repair_imprints_from_structure(
        self,
        *,
        db,
        user_id: UUID,
        processor_id: UUID,
        imprints: list[Any],
    ) -> list[Any]:
        if not imprints:
            return imprints
        for imprint in imprints:
            self._preserve_public_occ_version(imprint)
        try:
            edges = await crud_corpus.get_edges_by_processor_scoped(
                db=db,
                user_id=user_id,
                processor_id=processor_id,
            )
        except Exception as exc:
            logger.warning("[CorpusManager] failed to load corpus edges for VFS repair: %s", exc)
            return imprints
        repair_imprint_vfs_metadata_from_structure(imprints, edges)
        return imprints

    async def _list_structured_imprints(
        self,
        *,
        db,
        user_id: UUID,
        processor_id: UUID,
    ) -> list[Any]:
        imprints = await crud_corpus.list_imprints(db=db, user_id=user_id, processor_id=processor_id)
        return await self._repair_imprints_from_structure(
            db=db,
            user_id=user_id,
            processor_id=processor_id,
            imprints=imprints,
        )

    async def _load_structured_imprints_by_ids(
        self,
        *,
        db,
        user_id: UUID,
        processor_id: UUID,
        imprint_ids: list[Any],
    ) -> list[Any]:
        deduped: list[UUID] = []
        seen: set[UUID] = set()
        for raw_id in imprint_ids:
            imprint_id = coerce_uuid(raw_id)
            if imprint_id is None or imprint_id in seen:
                continue
            seen.add(imprint_id)
            deduped.append(imprint_id)
        if not deduped:
            return []
        try:
            edges = await crud_corpus.get_edges_by_processor_scoped(
                db=db,
                user_id=user_id,
                processor_id=processor_id,
            )
        except Exception as exc:
            logger.warning("[CorpusManager] failed to load corpus edges for indexed identity repair: %s", exc)
            edges = []

        required_ids = set(deduped)
        changed = True
        while changed:
            changed = False
            for edge in edges:
                if str(getattr(edge, "relation_type", "") or "").strip().lower() != "part_of":
                    continue
                child_id = coerce_uuid(getattr(edge, "source_id", None))
                parent_id = coerce_uuid(getattr(edge, "target_id", None))
                if child_id in required_ids and parent_id is not None and parent_id not in required_ids:
                    required_ids.add(parent_id)
                    changed = True

        by_id = await crud_corpus.get_imprints_by_ids_scoped(
            db=db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_ids=sorted(required_ids, key=str),
        )
        structured_imprints = list(by_id.values())
        for imprint in structured_imprints:
            self._preserve_public_occ_version(imprint)
        repair_imprint_vfs_metadata_from_structure(structured_imprints, edges)
        return [by_id[imprint_id] for imprint_id in deduped if imprint_id in by_id]

    def _resolve_imprint_type(self, kind: Any, imprint_type: Any) -> tuple[str, str, str | None]:
        raw_kind = str(kind).strip().lower() if kind is not None else ""
        raw_imprint_type = str(imprint_type).strip().lower() if imprint_type is not None else ""

        if raw_kind and raw_kind not in {"knowledge", "memory"}:
            return "", "", "kind는 knowledge 또는 memory만 허용됩니다."

        normalized_type = ""
        if raw_imprint_type:
            normalized_type = "module" if raw_imprint_type == "knowledge" else raw_imprint_type
            if raw_kind == "knowledge" and normalized_type != "module":
                return "", "", "kind=knowledge일 때 imprint_type은 module(또는 knowledge)이어야 합니다."
            if raw_kind == "memory" and normalized_type != "memory":
                return "", "", "kind=memory일 때 imprint_type은 memory여야 합니다."
        elif raw_kind:
            normalized_type = KIND_TO_IMPRINT_TYPE[raw_kind]
        else:
            raw_kind = "knowledge"
            normalized_type = KIND_TO_IMPRINT_TYPE[raw_kind]

        normalized_kind = IMPRINT_TYPE_TO_KIND.get(normalized_type, "other")
        if normalized_kind not in {"knowledge", "memory", "other"}:
            normalized_kind = "other"

        return normalized_type, normalized_kind, None

    def _normalize_vfs_path(self, raw_path: Any) -> str:
        return normalize_vfs_path(raw_path)

    def _path_is_within_root(self, path: Any, root: Any) -> bool:
        return path_is_within_root(path, root)

    def _parse_vfs_target_path(self, raw_path: Any, default_kind: str = "knowledge") -> dict[str, Any]:
        source = str(raw_path or "").strip()
        if not source:
            return {
                "path": None,
                "kind": None,
                "parent_path": None,
                "leaf_name": None,
                "is_dir_hint": False,
                "error": "path는 비어 있을 수 없습니다.",
            }

        is_dir_hint = source.endswith("/")
        normalized = self._normalize_vfs_path(source)
        if normalized in {"", "/"}:
            return {
                "path": None,
                "kind": None,
                "parent_path": None,
                "leaf_name": None,
                "is_dir_hint": is_dir_hint,
                "error": "루트('/')만으로는 항목을 지정할 수 없습니다.",
            }

        parts = [p for p in normalized.strip("/").split("/") if p]
        if not parts:
            return {
                "path": None,
                "kind": None,
                "parent_path": None,
                "leaf_name": None,
                "is_dir_hint": is_dir_hint,
                "error": "유효한 path를 지정해야 합니다.",
            }

        head = parts[0].lower()
        if head in VFS_ROOT_KINDS:
            kind = head
            rel_parts = parts[1:]
        else:
            kind = default_kind if default_kind in VFS_ROOT_KINDS else "knowledge"
            rel_parts = parts

        if not rel_parts:
            return {
                "path": None,
                "kind": kind,
                "parent_path": None,
                "leaf_name": None,
                "is_dir_hint": is_dir_hint,
                "error": f"'{kind}' 루트만 지정할 수 없습니다. 하위 경로를 포함해야 합니다.",
            }

        leaf_name = rel_parts[-1]
        path = "/" + "/".join([kind, *rel_parts])
        parent_path = "/" + "/".join([kind, *rel_parts[:-1]]) if len(rel_parts) > 1 else f"/{kind}"

        return {
            "path": self._normalize_vfs_path(path),
            "kind": kind,
            "parent_path": self._normalize_vfs_path(parent_path),
            "leaf_name": leaf_name,
            "is_dir_hint": is_dir_hint,
            "error": None,
        }

    def _extract_vfs_path_from_imprint(self, imprint: Any) -> str:
        resolved = fallback_imprint_vfs_path(imprint)
        if resolved:
            return self._normalize_vfs_path(resolved)

        kind = IMPRINT_TYPE_TO_KIND.get(str(getattr(imprint, "imprint_type", "") or "").lower(), "other")
        fallback_name = str(getattr(imprint, "name", "untitled") or "untitled")
        return self._normalize_vfs_path(f"/{kind}/{fallback_name}")

    def _build_path_index(self, imprints: list[Any]) -> dict[str, Any]:
        index: dict[str, Any] = {}
        for imprint in imprints:
            if self._is_tag_imprint(imprint):
                continue
            path = self._extract_vfs_path_from_imprint(imprint)
            index[path] = imprint
        return index

    def _extensionless_markdown_alias_candidates(self, requested_path: str, path_index: dict[str, Any]) -> list[str]:
        """Return safe `.md` aliases for an extensionless VFS file path.

        Exact path lookup remains the owner. This helper only proposes same-folder
        markdown-file candidates when the requested leaf has no extension, so a
        real folder path such as `/knowledge/policies` is never shadowed when it
        exists in the index.
        """
        normalized = self._normalize_vfs_path(requested_path)
        requested_leaf = posixpath.basename(normalized)
        if not requested_leaf or "." in requested_leaf:
            return []

        requested_parent = posixpath.dirname(normalized) or "/"
        candidates: list[str] = []
        for candidate_path in sorted(path_index.keys()):
            normalized_candidate = self._normalize_vfs_path(candidate_path)
            if posixpath.dirname(normalized_candidate) != requested_parent:
                continue
            candidate_leaf = posixpath.basename(normalized_candidate)
            candidate_stem, candidate_ext = posixpath.splitext(candidate_leaf)
            if candidate_stem == requested_leaf and candidate_ext.lower() == ".md":
                candidates.append(normalized_candidate)
        return candidates

    def _resolve_path_index_entry(
        self, requested_path: str, path_index: dict[str, Any]
    ) -> tuple[Any | None, str, list[str]]:
        normalized = self._normalize_vfs_path(requested_path)
        if normalized in path_index:
            return path_index[normalized], normalized, []

        alias_candidates = self._extensionless_markdown_alias_candidates(normalized, path_index)
        if len(alias_candidates) == 1:
            alias_path = alias_candidates[0]
            return path_index[alias_path], alias_path, alias_candidates
        return None, normalized, alias_candidates

    def _is_dir_imprint(self, imprint: Any) -> bool:
        metadata = getattr(imprint, "imprint_metadata", {}) or {}
        if isinstance(metadata, dict) and "is_dir" in metadata:
            return bool(metadata.get("is_dir"))
        return str(getattr(imprint, "node_type", "") or "").lower() == "folder"

    async def _ensure_parent_folders(
        self,
        *,
        db,
        user_id: UUID,
        processor,
        path_index: dict[str, Any],
        kind: str,
        parent_path: str,
        create_parents: bool,
        dry_run: bool = False,
    ) -> tuple[Any | None, str | None]:
        if parent_path == f"/{kind}":
            return None, None

        segments = [s for s in parent_path.strip("/").split("/") if s]
        if not segments or segments[0] != kind:
            return None, f"부모 path가 유효하지 않습니다: {parent_path}"

        current_path = f"/{kind}"
        parent_node = None

        for segment in segments[1:]:
            current_path = f"{current_path}/{segment}"
            existing = path_index.get(current_path)

            if existing:
                if not self._is_dir_imprint(existing):
                    return None, f"부모 경로 '{current_path}'가 폴더가 아닙니다."
                parent_node = existing
                continue

            if not create_parents:
                return None, f"부모 폴더가 없습니다: {current_path}"

            folder_meta = {
                "path": current_path,
                "folder": posixpath.dirname(current_path) if current_path.count("/") > 1 else f"/{kind}",
                "is_dir": True,
                "vfs": True,
            }

            if dry_run:
                synthetic_folder = SimpleNamespace(
                    imprint_id=None,
                    processor_id=processor.processor_id,
                    name=segment,
                    imprint_type=KIND_TO_IMPRINT_TYPE.get(kind, "module"),
                    content=None,
                    node_type="folder",
                    context_projection=CONTEXT_PROJECTION_INDEX,
                    is_on=False,
                    embed_enabled=False,
                    embedding_status="raw",
                    imprint_metadata=folder_meta,
                )
                path_index[current_path] = synthetic_folder
                parent_node = synthetic_folder
                continue

            folder_data = NeuralImprintCreate(
                processor_id=processor.processor_id,
                imprint_type=KIND_TO_IMPRINT_TYPE.get(kind, "module"),
                name=segment,
                content=None,
                imprint_metadata=folder_meta,
                context_projection=CONTEXT_PROJECTION_INDEX,
                node_type="folder",
            )
            async def _prepare_folder(created_folder) -> None:
                created_folder.embed_enabled = False
                created_folder.embed_inherited = False

            command_result = await CorpusCommandService(db).create_imprint(
                user_id=user_id,
                processor_id=processor.processor_id,
                imprint_data=folder_data,
                source_surface="tool",
                actor_id=user_id,
                actor_type="user",
                parent_id=parent_node.imprint_id if parent_node is not None else None,
                changed_fields=["context_projection", "imprint_metadata", "name", "node_type", "path"],
                change_reason="ensure_parent_folder",
                request_id=getattr(self, "_active_request_id", None),
                before_revision=_prepare_folder,
                projection_reason="ensure_parent_folder",
            )
            created_folder = command_result.imprint

            path_index[current_path] = created_folder
            parent_node = created_folder

        return parent_node, None

    def _to_imprint_payload(
        self,
        imprint: Any,
        *,
        include_content: bool,
        include_content_preview: bool = True,
    ) -> dict[str, Any]:
        imprint_type = str(getattr(imprint, "imprint_type", "") or "")
        kind = IMPRINT_TYPE_TO_KIND.get(imprint_type, "other")
        metadata = getattr(imprint, "imprint_metadata", {}) or {}
        raw_metadata_path = metadata.get("path") if isinstance(metadata, dict) else None
        path = (
            raw_metadata_path
            if isinstance(raw_metadata_path, str) and raw_metadata_path.strip()
            else self._extract_vfs_path_from_imprint(imprint)
        )
        folder = metadata.get("folder")
        if not isinstance(folder, str) or not folder.strip():
            folder = posixpath.dirname(path) if path.count("/") > 1 else f"/{kind}"
        is_dir = self._is_dir_imprint(imprint)
        payload = {
            "imprint_id": str(getattr(imprint, "imprint_id", "")),
            "processor_id": str(getattr(imprint, "processor_id", "")),
            "name": getattr(imprint, "name", ""),
            "path": path,
            "folder": self._normalize_vfs_path(folder),
            "is_dir": is_dir,
            "kind": kind,
            "imprint_type": imprint_type,
            "node_type": getattr(imprint, "node_type", ""),
            "context_projection": normalize_context_projection(
                getattr(imprint, "context_projection", None),
                is_on=getattr(imprint, "is_on", False),
            ),
            "embed_enabled": bool(getattr(imprint, "embed_enabled", True)),
            "embedding_status": getattr(imprint, "embedding_status", "raw"),
            "imprint_metadata": metadata,
            "version": self._public_imprint_version(imprint),
        }
        if include_content:
            payload["content"] = getattr(imprint, "content", "")
        elif include_content_preview:
            content = getattr(imprint, "content", "") or ""
            payload["content_preview"] = content[:120] + ("..." if len(content) > 120 else "")
        return payload

    @staticmethod
    def _compute_size_bytes(content: Any) -> int:
        if content is None:
            return 0
        if isinstance(content, str):
            return len(content.encode("utf-8", errors="ignore"))
        if isinstance(content, (bytes, bytearray, memoryview)):
            return len(bytes(content))
        if isinstance(content, (int, float, bool)):
            return len(json.dumps(content, ensure_ascii=False).encode("utf-8", errors="ignore"))
        return 0

    @classmethod
    def _normalize_patch_op(cls, value: Any) -> str | None:
        token = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
        if not token:
            return None
        return PATCH_OPERATION_ALIASES.get(token)

    def _normalize_patch_operations(self, value: Any) -> tuple[list[dict[str, Any]] | None, str | None]:
        if value is None:
            return None, None
        if not isinstance(value, list) or not value:
            return None, "patches는 비어있지 않은 배열이어야 합니다."

        normalized: list[dict[str, Any]] = []
        for index, raw_patch in enumerate(value):
            if not isinstance(raw_patch, dict):
                return None, f"patches[{index}]는 object(dict)여야 합니다."

            op = self._normalize_patch_op(raw_patch.get("op"))
            old_alias = raw_patch.get("old", raw_patch.get("oldText"))
            new_alias = raw_patch.get("new", raw_patch.get("newText"))
            if op is None and old_alias is not None and new_alias is not None:
                op = "replace"

            target = self._normalize_optional_string(raw_patch.get("target"))
            clear_whole_document = False
            if (
                op is None
                and target is None
                and old_alias is None
                and new_alias is None
                and "content" in raw_patch
                and isinstance(raw_patch.get("content"), str)
                and raw_patch.get("content") == ""
            ):
                # UI "Clear" intents can arrive as {match:'section', content:''}.
                # Treat that exact empty-content, targetless patch as an explicit
                # whole-document replacement instead of rejecting it after action
                # validation succeeds.
                op = "replace"
                target = "content"
                clear_whole_document = True
            if op is None:
                return None, (
                    f"patches[{index}].op가 유효하지 않습니다. "
                    "(replace|append|insert_before|insert_after|remove)"
                )

            raw_match = raw_patch.get("match", "auto")
            match_mode = str(raw_match or "auto").strip().lower().replace("-", "_")
            if match_mode not in PATCH_MATCH_MODES:
                return None, f"patches[{index}].match는 auto|section|text|flexible만 허용됩니다."
            if clear_whole_document:
                # The synthesized whole-document target owns its own semantics;
                # a selector label sent alongside an empty Clear content must not
                # turn it into a heading/text lookup.
                match_mode = "auto"

            if op in {"replace", "remove"} and old_alias is not None:
                if (
                    target is None
                    or self._is_patch_selector_residue_target(target)
                    or self._is_whole_content_target(target)
                ):
                    # A whole-document alias ('document', 'body', ...) is a
                    # placeholder, not a literal anchor. When the caller also
                    # supplies oldText/old, that is the real anchor; silently
                    # dropping it replaced the entire document (2026-12-19).
                    target = self._normalize_optional_string(old_alias)

            if (
                target is not None
                and self._is_whole_content_target(target)
                and match_mode in {"text", "flexible"}
            ):
                return None, (
                    f"patches[{index}]의 target='{target}'은 전체 본문 별칭입니다. "
                    "부분 텍스트 편집에는 실제 텍스트를 target 또는 oldText로 주고, "
                    "전체 본문 교체는 match='auto'로 보내세요."
                )

            content_value = raw_patch.get("content")
            content_ops = {"replace", "append", "insert_before", "insert_after"}
            if content_value is None and op in content_ops:
                content_value = new_alias
            content: str | None = None
            if op in content_ops:
                if content_value is None:
                    return None, f"patches[{index}]의 op={op}에는 content가 필요합니다."
                if not isinstance(content_value, str):
                    return None, f"patches[{index}].content는 string이어야 합니다."
                content = content_value
            else:
                if "content" in raw_patch and not self._is_blank_placeholder(content_value):
                    return None, f"patches[{index}]의 op=remove에는 content를 사용할 수 없습니다. target을 사용하세요."

            if (
                op == "replace"
                and match_mode == "section"
                and self._is_patch_selector_residue_target(target)
                and old_alias is None
                and content is not None
            ):
                # Some UI/tool-call surfaces send the selector label itself as
                # target (target='section') while the replacement starts with the
                # actual Markdown heading. Recover only that bounded shape: the
                # first non-blank replacement line must be a heading. Otherwise
                # keep the literal target so normal structured failure remains.
                inferred_section_target = self._extract_leading_markdown_heading(content)
                if inferred_section_target is not None:
                    target = inferred_section_target

            if op in {"replace", "insert_before", "insert_after", "remove"} and not target:
                return None, f"patches[{index}]의 op={op}에는 target이 필요합니다."

            section_line = raw_patch.get("section_line")
            if section_line is not None and (
                type(section_line) is not int or section_line < 1 or not target
                or self._is_whole_content_target(target)
                or (match_mode != "section" and not (
                    match_mode == "auto" and (self._parse_markdown_heading(target) or (0, ""))[0] == 1
                ))
            ):
                return None, f"patches[{index}].section_line needs a positive integer and match='section' (or an auto H1 title)."

            normalized.append(
                {
                    "index": index,
                    "op": op,
                    **({"section_line": section_line} if section_line is not None else {}),
                    "target": target,
                    "match": match_mode,
                    "content": content,
                }
            )
        return normalized, None

    def _coerce_write_content_from_patch_compat(self, value: Any) -> tuple[str | None, bool]:
        """Fold a single whole-document replace patch into write.content.

        This is a private compatibility path for callers that choose action=write
        but send the patch-style shape used by the UI clear/replace affordance.
        It does not broaden the public write schema: only one explicit
        whole-content replace patch is accepted; all other patch shapes stay
        invalid for write.
        """
        patch_ops, patch_error = self._normalize_patch_operations(value)
        if patch_error is not None or not patch_ops or len(patch_ops) != 1:
            return None, False

        patch = patch_ops[0]
        if patch.get("op") != "replace":
            return None, False
        if patch.get("match") != "auto":
            # An explicit match mode means the target is a selector, not the
            # whole-document alias.
            return None, False
        target = str(patch.get("target") or "").strip().lower()
        if target not in WHOLE_CONTENT_TARGET_TOKENS:
            return None, False
        content = patch.get("content")
        if not isinstance(content, str):
            return None, False
        return content, True

    def _apply_content_patches(
        self,
        *,
        source_content: str,
        patches: list[dict[str, Any]],
    ) -> tuple[str, list[dict[str, Any]], dict[str, Any] | None]:
        content = source_content if isinstance(source_content, str) else ""
        patch_results: list[dict[str, Any]] = []

        for patch in patches:
            op = patch["op"]
            target = patch.get("target")
            match_mode = patch.get("match", "auto")
            section_line = patch.get("section_line")

            if op in {"append", "insert_before", "insert_after"}:
                insert_at = len(content)
                resolved_match = "end"
                if target:
                    span, resolved_mode = self._locate_patch_span(
                        content=content, target=target, match_mode=match_mode, section_line=section_line,
                    )
                    if span is None:
                        patch_error = self._build_patch_apply_error(
                            op=op,
                            patch_index=int(patch.get("index", -1)),
                            target=target,
                            match_mode=match_mode,
                            content=content,
                            section_line=section_line,
                            ambiguous=resolved_mode == "ambiguous_section",
                        )
                        attempted_applied_count = len(patch_results)
                        patch_error["attempted_applied_count"] = attempted_applied_count
                        patch_error["applied_count"] = 0
                        patch_error["persisted_count"] = 0
                        patch_error["failed_count"] = 1
                        patch_error["transaction_rolled_back"] = attempted_applied_count > 0
                        return source_content, [], patch_error
                    if op == "insert_before":
                        insert_at = span[0]
                        resolved_match = f"before_{resolved_mode}"
                    else:
                        insert_at = span[1]
                        resolved_match = f"after_{resolved_mode}"

                content = self._insert_patch_text(
                    content=content,
                    insert_at=insert_at,
                    patch_text=patch.get("content") or "",
                )
                patch_results.append(
                    {
                        "index": patch.get("index"),
                        "op": op,
                        "target": target,
                        "match": resolved_match,
                        "status": "applied",
                    }
                )
                continue

            span, resolved_mode = self._locate_patch_span(
                content=content, target=target or "", match_mode=match_mode, section_line=section_line,
            )
            if span is None:
                patch_error = self._build_patch_apply_error(
                    op=op,
                    patch_index=int(patch.get("index", -1)),
                    target=target or "",
                    match_mode=match_mode,
                    content=content,
                    section_line=section_line,
                    ambiguous=resolved_mode == "ambiguous_section",
                )
                attempted_applied_count = len(patch_results)
                patch_error["attempted_applied_count"] = attempted_applied_count
                patch_error["applied_count"] = 0
                patch_error["persisted_count"] = 0
                patch_error["failed_count"] = 1
                patch_error["transaction_rolled_back"] = attempted_applied_count > 0
                return source_content, [], patch_error

            start, end = span
            if op == "replace":
                replacement = patch.get("content") or ""
                if resolved_mode == "section":
                    replacement = replacement.rstrip("\n")
                    if replacement:
                        replacement += "\n"
                content = f"{content[:start]}{replacement}{content[end:]}"
            else:
                content = f"{content[:start]}{content[end:]}"

            patch_results.append(
                {
                    "index": patch.get("index"),
                    "op": op,
                    "target": target,
                    "match": resolved_mode,
                    "status": "applied",
                }
            )

        return content, patch_results, None

    def _locate_patch_span(
        self,
        *,
        content: str,
        target: str,
        match_mode: str,
        section_line: int | None = None,
    ) -> tuple[tuple[int, int] | None, str | None]:
        if (
            section_line is None
            and match_mode == "auto"
            and self._is_whole_content_target(target)
        ):
            # The whole-document alias only applies to the default auto match.
            # An explicit match='text'/'flexible'/'section' states how the
            # caller wants target interpreted, and must not be shortcut into a
            # whole-document replacement (2026-12-19 data-loss incident).
            return (0, len(content)), "content"

        if match_mode in {"auto", "section"}:
            headings = self._scan_patch_headings(content)
            indices = self._matching_patch_headings(headings, target, section_line=section_line)
            if len(indices) > 1:
                return None, "ambiguous_section"
            target_heading = self._parse_markdown_heading(target)
            if indices:
                index = indices[0]
                _, start, level, _, raw = headings[index]
                # Keep the existing title-rename contract: explicit auto H1
                # selects the heading line, not the rest of the document.
                if match_mode == "auto" and target_heading and target_heading[0] == 1:
                    return (start, start + len(raw)), "text"
                end = next((row[1] for row in headings[index + 1:] if row[2] <= level), len(content))
                return (start, end), "section"
            # A Markdown heading selector must not degrade to a substring
            # edit inside a code fence, prose, or a longer heading.
            if match_mode == "section" or target_heading:
                return None, None

        if match_mode in {"auto", "text"}:
            idx = content.find(target)
            if idx >= 0:
                return (idx, idx + len(target)), "text"

        if match_mode in {"auto", "flexible"}:
            flexible_span = self._find_flexible_text_span(content=content, target=target)
            if flexible_span is not None:
                return flexible_span, "flexible"

        return None, None

    def _find_flexible_text_span(self, *, content: str, target: str) -> tuple[int, int] | None:
        """
        Finds target in content while treating each whitespace run in the target as
        an arbitrary whitespace run in the stored content. Returns (start, end) in
        original content coordinates.
        """
        normalized_target = str(target or "").strip()
        if not normalized_target:
            return None

        # Build the regex from non-whitespace chunks instead of trying to mutate
        # re.escape(...) output. ``re.escape`` represents spaces/tabs/newlines
        # differently across Python versions; tokenizing first keeps the contract
        # stable for spaces, tabs, CRLF, and Markdown line wrapping.
        chunks = [chunk for chunk in re.split(r"\s+", normalized_target) if chunk]
        if not chunks:
            return None
        pattern_text = r"\s+".join(re.escape(chunk) for chunk in chunks)

        try:
            pattern = re.compile(pattern_text, re.DOTALL)
            match = pattern.search(content)
            if match:
                return match.start(), match.end()
        except Exception:
            logger.debug("Failed to compile flexible corpus patch pattern", exc_info=True)
        return None

    @staticmethod
    def _is_patch_selector_residue_target(target: Any) -> bool:
        """Detect UI selector placeholders that are not literal patch targets.

        Some edit surfaces keep ``target='section'`` while also sending the
        actual replacement selector through oldText/old. In that shape,
        treating "section" as literal text makes a normal replace intent fail
        before oldText can be used as the stable anchor.
        """
        token = str(target or "").strip().lower().replace("-", "_").replace(" ", "_")
        return token in {"section", "text", "selection", "selected_text", "old_text"}

    def _extract_leading_markdown_heading(self, content: Any) -> str | None:
        """Return the first non-blank line only when it is a Markdown heading."""
        if not isinstance(content, str):
            return None
        for line in content.splitlines():
            candidate = line.strip()
            if not candidate:
                continue
            if self._parse_markdown_heading(candidate) is None:
                return None
            return candidate
        return None

    @staticmethod
    def _is_whole_content_target(target: Any) -> bool:
        token = str(target or "").strip().lower().replace("-", "_").replace(" ", "_")
        if not token:
            return False
        return token in WHOLE_CONTENT_TARGET_TOKENS

    @staticmethod
    def _parse_markdown_heading(line: str) -> tuple[int, str] | None:
        if not line or len(line.splitlines()) != 1:
            return None
        matched = MARKDOWN_HEADING_RE.fullmatch(line)
        if not matched:
            return None
        level = len(matched.group(1))
        # A whitespace-delimited closing hash run is decoration, not title.
        title = re.sub(r"[ \t]+#+$", "", matched.group(2).strip())
        return level, " ".join(title.split())

    def _scan_patch_headings(self, content: str) -> list[tuple[int, int, int, str, str]]:
        """Return (line, offset, level, title, raw line) for top-level ATX headings."""
        headings = []
        fence = None
        offset = 0
        for number, line in enumerate(content.splitlines(keepends=True), 1):
            start = offset
            offset += len(line)
            raw = line.rstrip("\r\n")
            marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", raw)
            if fence is not None:
                if (marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence)
                        and not marker[2].strip()):
                    fence = None
                continue
            if marker and (marker[1][0] == "~" or "`" not in marker[2]):
                fence = marker[1]
                continue
            heading = self._parse_markdown_heading(raw)
            if heading is not None:
                headings.append((number, start, *heading, raw))
        return headings

    def _matching_patch_headings(
        self, headings: list[tuple[int, int, int, str, str]], target: str, *, section_line: int | None = None,
    ) -> list[int]:
        parsed = self._parse_markdown_heading(target)
        if parsed is None:
            if len(target.splitlines()) != 1:
                return []
            level, title = None, " ".join(target.split())
        else:
            level, title = parsed
        return [
            i for i, (line, _, candidate_level, candidate_title, _) in enumerate(headings)
            if (section_line is None or line == section_line)
            and (level is None or candidate_level == level)
            and candidate_title == title
        ]

    @staticmethod
    def _insert_patch_text(*, content: str, insert_at: int, patch_text: str) -> str:
        text = patch_text if isinstance(patch_text, str) else str(patch_text)
        if not text:
            return content

        prefix = ""
        if insert_at > 0 and not content[:insert_at].endswith("\n") and not text.startswith("\n"):
            prefix = "\n"

        suffix = ""
        if insert_at < len(content) and not text.endswith("\n") and not content[insert_at:].startswith("\n"):
            suffix = "\n"

        return f"{content[:insert_at]}{prefix}{text}{suffix}{content[insert_at:]}"

    def _build_patch_apply_error(
        self,
        *,
        op: str,
        patch_index: int,
        target: str,
        match_mode: str,
        content: str,
        section_line: int | None = None,
        ambiguous: bool = False,
    ) -> dict[str, Any]:
        heading_rows = self._scan_patch_headings(content)
        headings = [row[4].strip() for row in heading_rows[:20]]
        section_intent = match_mode == "section" or (
            match_mode == "auto" and (ambiguous or self._parse_markdown_heading(target) is not None)
        )
        candidates: list[dict[str, Any]] = []
        if section_intent:
            parsed = self._parse_markdown_heading(target)
            keep_title_only = match_mode == "auto" and parsed and parsed[0] == 1
            indices = self._matching_patch_headings(heading_rows, target)
            if not indices:
                title = parsed[1] if parsed else " ".join(target.split())
                # Rank suggestions across the whole document, never use them
                # to choose the section to mutate.
                titles = list(dict.fromkeys(
                    row[3] for row in heading_rows
                    if len(row[3]) <= 320 and (not keep_title_only or row[2] == 1)
                ))
                nearest = {name: rank for rank, name in enumerate(
                    get_close_matches(title[:320], titles, n=5, cutoff=0.5)
                )}
                indices = sorted(
                    (i for i, row in enumerate(heading_rows)
                     if row[3] in nearest and (not keep_title_only or row[2] == 1)),
                    key=lambda i: nearest[heading_rows[i][3]],
                )
            candidates = [
                {
                    "target": heading_rows[i][4].strip(),
                    "match": "auto" if keep_title_only else "section",
                    "section_line": heading_rows[i][0],
                }
                for i in indices[:8]
                if not keep_title_only or heading_rows[i][2] == 1
            ]

        closest_matches = (
            list(dict.fromkeys(row["target"] for row in candidates))[:5]
            if section_intent else self._collect_patch_closest_matches(target=target, headings=headings, content=content)
        )
        flexible_match = not section_intent and self._find_flexible_text_span(content=content, target=target)
        failure_reason = "No match found."
        if ambiguous:
            failure_reason = "Multiple headings match. Select a section candidate by line."
        elif section_line is not None:
            failure_reason = "The selected line no longer contains the target heading."
        elif flexible_match:
            failure_reason = "Whitespace/Newline mismatch (Flexible match would succeed)."

        return {
            "message": f"patches[{patch_index}] target 매칭 실패: {target} ({failure_reason})",
            "error_code": "PATCH_TARGET_AMBIGUOUS" if ambiguous else "PATCH_TARGET_NOT_FOUND",
            "patch_index": patch_index,
            "op": op,
            "target": target,
            "match_mode": match_mode,
            "section_line": section_line,
            "section_intent": section_intent,
            "failure_reason": failure_reason,
            "available_headings": headings,
            "hints": {
                "closest_matches": closest_matches,
                "available_sections": headings,
                "section_candidates": candidates,
                "flexible_match_hint": "Try using match='flexible' or normalize your target whitespace." if flexible_match else None,
            },
        }

    def _collect_patch_closest_matches(self, *, target: str, headings: list[str], content: str) -> list[str]:
        normalized_target = str(target or "").strip()
        if not normalized_target:
            return []

        merged: list[str] = []
        for candidate in get_close_matches(normalized_target, headings, n=3, cutoff=0.25):
            if candidate not in merged:
                merged.append(candidate)

        line_candidates: list[str] = []
        for line in content.splitlines():
            line_text = line.strip()
            if not line_text:
                continue
            line_candidates.append(line_text)
            if len(line_candidates) >= 120:
                break

        for candidate in get_close_matches(normalized_target, line_candidates, n=3, cutoff=0.45):
            if candidate not in merged:
                merged.append(candidate)
            if len(merged) >= 5:
                break
        return merged[:5]

    def _build_content_diff(self, *, submitted_content: str | None, stored_content: str | None) -> dict[str, Any] | None:
        if submitted_content is None:
            return None

        submitted = submitted_content if isinstance(submitted_content, str) else str(submitted_content)
        stored = stored_content if isinstance(stored_content, str) else ("" if stored_content is None else str(stored_content))
        if submitted == stored:
            return None

        patch = build_unified_text_diff(
            submitted,
            stored,
            fromfile="submitted",
            tofile="stored",
        ) or ""
        diff_lines = patch.splitlines(keepends=True)

        max_lines = 120
        truncated = False
        if len(diff_lines) > max_lines:
            patch = "".join(diff_lines[:max_lines])
            truncated = True
        max_chars = 8000
        if len(patch) > max_chars:
            patch = patch[:max_chars]
            truncated = True

        return {
            "format": "unified",
            "patch": patch,
            "truncated": truncated,
            "submitted_size_bytes": self._compute_size_bytes(submitted),
            "stored_size_bytes": self._compute_size_bytes(stored),
            "submitted_hash": hashlib.sha256(submitted.encode("utf-8", errors="ignore")).hexdigest()[:16],
            "stored_hash": hashlib.sha256(stored.encode("utf-8", errors="ignore")).hexdigest()[:16],
        }

    @staticmethod
    def _build_mutation_receipt(
        *,
        operation: str,
        imprint_payload: dict[str, Any],
        new_version: str | None,
        previous_version: str | None,
        size_bytes: int,
        changed_fields: list[str],
        dry_run: bool = False,
        content_diff: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        receipt = {
            "operation": operation,
            "apply_status": "dry_run" if dry_run else "applied",
            "imprint_id": imprint_payload.get("imprint_id"),
            "processor_id": imprint_payload.get("processor_id"),
            "path": imprint_payload.get("path"),
            "kind": imprint_payload.get("kind"),
            "is_dir": bool(imprint_payload.get("is_dir", False)),
            "context_projection": imprint_payload.get("context_projection"),
            "new_version": new_version,
            "size_bytes": int(size_bytes),
            "changed_fields": sorted({str(field) for field in changed_fields if str(field).strip()}),
        }
        if previous_version is not None:
            receipt["previous_version"] = previous_version
        if content_diff is not None:
            receipt["content_diff"] = content_diff
        return receipt

    def _capture_imprint_revision_state(self, imprint: Any | None) -> dict[str, Any] | None:
        return capture_imprint_revision_state(imprint)

    def _build_dry_run_mutation_diff(
        self,
        *,
        operation: str,
        before_state: dict[str, Any] | None,
        after_state: dict[str, Any] | None,
        actor_id: UUID,
    ) -> dict[str, Any]:
        return build_corpus_mutation_diff(
            operation=operation,
            before_state=before_state,
            after_state=after_state,
            apply_status="dry_run",
            source_surface="tool",
            actor_id=actor_id,
            actor_type="user",
            request_id=getattr(self, "_active_request_id", None),
        )

    async def _emit_corpus_sync_event(
        self,
        *,
        user_id: UUID,
        processor_id: UUID,
        action: str,
        imprint_id: UUID | None = None,
        resource_type: str = "node",
        path: str | None = None,
        old_path: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Publish best-effort corpus state events for Studio realtime refresh.

        Corpus tool mutations often run in worker/tool contexts rather than Studio's
        optimistic REST path. The durable DB mutation is the truth; this event is
        only a realtime invalidation signal consumed by kait_studio storeSync.
        """
        try:
            from kait_os_main.core.common.state_emitter import create_emitter_for_user

            normalized_action = str(action or "updated").strip().lower() or "updated"
            if normalized_action not in {"created", "updated", "deleted"}:
                normalized_action = "updated"
            resource_id = str(imprint_id or processor_id)
            payload: dict[str, Any] = {
                "source": "corpus_tool",
                "processor_id": str(processor_id),
            }
            if imprint_id is not None:
                payload["imprint_id"] = str(imprint_id)
                payload["node_id"] = str(imprint_id)
            if path:
                payload["path"] = path
            if old_path:
                payload["old_path"] = old_path
            if extra:
                payload.update(extra)

            emitter = create_emitter_for_user(str(user_id), execution_id=getattr(self, "_active_request_id", None))
            await emitter.emit_corpus_event(
                action=normalized_action,
                resource_type=resource_type,
                resource_id=resource_id,
                data=payload,
            )
        except Exception as exc:  # pragma: no cover - realtime invalidation is best effort
            logger.debug("[CorpusManager] corpus sync event publish failed: %s", exc)

    @staticmethod
    def _normalize_optional_string(value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @staticmethod
    def _extract_request_id(context: dict[str, Any]) -> str | None:
        for key in ("request_id", "trace_id", "execution_id"):
            value = context.get(key)
            if value is None:
                continue
            text = str(value).strip()
            if text:
                return text
        return None

    def _extract_path_arg(self, args: dict[str, Any], *, for_new_path: bool) -> str | None:
        candidates = NEW_PATH_ARG_CANDIDATES if for_new_path else PATH_ARG_CANDIDATES
        for key in candidates:
            value = args.get(key)
            if value is None:
                continue
            if isinstance(value, dict):
                nested = value.get("path") or value.get("value")
                value = nested
            normalized = self._normalize_optional_string(value)
            if not normalized:
                continue
            return normalized.strip("`\"' ")
        return None

    @staticmethod
    def _parse_fields_arg(value: Any, *, action: str | None = None) -> list[str] | None:
        if value is None:
            return None
        if isinstance(value, str):
            fields = [part.strip() for part in value.split(",") if part.strip()]
        elif isinstance(value, list):
            fields = [str(part).strip() for part in value if str(part).strip()]
        else:
            return None

        action_token = str(action or "").strip().lower()
        if action_token == "corpus_list":
            allowed_fields = PUBLIC_LIST_FIELD_PROJECTION_FIELDS
        elif action_token == "corpus_search":
            allowed_fields = PUBLIC_SEARCH_FIELD_PROJECTION_FIELDS
        elif action_token == "corpus_read":
            allowed_fields = PUBLIC_READ_FIELD_PROJECTION_FIELDS
            # The unified flat schema historically exposed `read` as a search-row
            # follow-up field. On action=read, callers naturally use it to mean the
            # addressed body. Normalize that alias to the single canonical body
            # owner, `content`, instead of rejecting the otherwise valid projection.
            fields = ["content" if field == "read" else field for field in fields]
        elif action_token == "corpus_audit":
            allowed_fields = PUBLIC_AUDIT_FINDING_FIELD_PROJECTION_FIELDS
        else:
            allowed_fields = PUBLIC_FIELD_PROJECTION_FIELDS
        public_fields = [field for field in fields if field in allowed_fields]
        return list(dict.fromkeys(public_fields)) or None

    @staticmethod
    def _select_fields(payload: dict[str, Any], fields: list[str]) -> dict[str, Any]:
        selected: dict[str, Any] = {}
        for field in fields:
            if field in payload:
                selected[field] = payload[field]
        return selected

    @staticmethod
    def _to_compact_item(item: dict[str, Any]) -> dict[str, Any]:
        row = {
            "path": item.get("path"),
            "kind": item.get("kind"),
            "context_projection": item.get("context_projection"),
            "is_dir": item.get("is_dir"),
            "name": item.get("name"),
            "version": item.get("version"),
            "asset_contract": item.get("asset_contract"),
        }
        return {key: value for key, value in row.items() if value is not None}

    def _suggest_paths(self, requested_path: str, path_index: dict[str, Any], *, fuzzy: bool, limit: int = 5) -> list[str]:
        all_paths = sorted(path_index.keys())
        if not all_paths:
            return []
        if requested_path in path_index:
            return [requested_path]

        normalized = self._normalize_vfs_path(requested_path)
        suggestions: list[str] = []

        prefix_matches = [path for path in all_paths if path.startswith(normalized)]
        if prefix_matches:
            suggestions.extend(prefix_matches[:limit])

        if fuzzy and len(suggestions) < limit:
            close = get_close_matches(normalized, all_paths, n=limit, cutoff=0.45)
            for candidate in close:
                if candidate not in suggestions:
                    suggestions.append(candidate)
                if len(suggestions) >= limit:
                    break
        return suggestions[:limit]

    @staticmethod
    def _format_did_you_mean_hint(paths: list[str]) -> str | None:
        if not paths:
            return None
        return f"did_you_mean: {', '.join(paths)}"

    def _build_path_hint_from_error_data(self, error_data: dict[str, Any] | None) -> str | None:
        if not isinstance(error_data, dict):
            return None
        suggestions = error_data.get("did_you_mean")
        if isinstance(suggestions, list):
            return self._format_did_you_mean_hint([str(item) for item in suggestions if str(item).strip()])
        return None

    def _public_imprint_version(self, imprint: Any) -> str | None:
        preserved = getattr(imprint, self._PUBLIC_OCC_VERSION_ATTR, None)
        if isinstance(preserved, str) and preserved:
            return preserved
        return self._compute_imprint_version(imprint)

    def _compute_imprint_version(self, imprint: Any) -> str | None:
        return canonical_imprint_version(imprint)

    def _validate_expected_version(
        self,
        *,
        expected_version: str | None,
        current_imprint: Any | None,
        not_found_code: str,
    ) -> tuple[bool, dict[str, Any] | None]:
        if not expected_version:
            return True, None

        if current_imprint is None:
            if expected_version in {"0", "new", "none"}:
                return True, None
            return False, self._error(
                "expected_version이 지정되었지만 대상 항목이 존재하지 않습니다.",
                not_found_code,
                details={"expected_version": expected_version},
            )

        current_version = self._public_imprint_version(current_imprint)
        if current_version != expected_version:
            return False, self._error(
                CorpusVersionMismatchError.message,
                "version_mismatch",
                hint=CorpusVersionMismatchError.recovery_hint,
                details={
                    "expected_version": expected_version,
                    "current_version": current_version,
                },
            )
        return True, None

    def _build_imprint_preview(
        self,
        *,
        imprint: Any,
        update_data: dict[str, Any],
        include_content: bool,
        embed_enabled: bool | None,
        include_content_preview: bool = True,
    ) -> dict[str, Any]:
        preview = self._to_imprint_payload(
            imprint,
            include_content=include_content,
            include_content_preview=include_content_preview,
        )

        if "name" in update_data:
            preview["name"] = update_data["name"]
        if "imprint_type" in update_data:
            preview["imprint_type"] = update_data["imprint_type"]
            preview["kind"] = IMPRINT_TYPE_TO_KIND.get(str(update_data["imprint_type"]).lower(), preview.get("kind", "other"))
        if "node_type" in update_data:
            preview["node_type"] = update_data["node_type"]
        if "context_projection" in update_data:
            preview["context_projection"] = normalize_context_projection(update_data.get("context_projection"))
        if "content" in update_data and include_content:
            preview["content"] = update_data.get("content")
        if "imprint_metadata" in update_data and isinstance(update_data["imprint_metadata"], dict):
            metadata = update_data["imprint_metadata"]
            preview["imprint_metadata"] = metadata
            if "path" in metadata:
                preview["path"] = metadata["path"]
            if "folder" in metadata:
                preview["folder"] = self._normalize_vfs_path(metadata["folder"])
            if "is_dir" in metadata:
                preview["is_dir"] = bool(metadata["is_dir"])

        if embed_enabled is not None:
            preview["embed_enabled"] = bool(embed_enabled)
        return preview

    def _append_audit_entry(
        self,
        *,
        imprint: Any,
        action: str,
        actor_id: UUID,
        reason: str | None,
        changed_fields: list[str],
    ) -> None:
        metadata = getattr(imprint, "imprint_metadata", {}) or {}
        if not isinstance(metadata, dict):
            metadata = {}

        entry = {
            "at": datetime.now(timezone.utc).isoformat(),
            "action": action,
            "actor": str(actor_id),
            "reason": reason,
            "changed_fields": list(changed_fields),
        }

        history = metadata.get("_audit_history")
        if not isinstance(history, list):
            history = []
        history.insert(0, entry)
        metadata["_audit_history"] = history[:20]
        metadata["_audit_last"] = entry
        imprint.imprint_metadata = metadata

    @staticmethod
    def _parse_bool(value: Any, *, default: bool | None) -> tuple[bool | None, bool]:
        """
        Returns:
            (parsed_value, has_error)
        """
        if value is None:
            return default, False
        if isinstance(value, bool):
            return value, False
        if isinstance(value, (int, float)):
            return bool(value), False
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered == "":
                return default, False
            parsed = coerce_bool_value(value, default=None)
            if parsed is None:
                return default, True
            return parsed, False
        return default, True

    @staticmethod
    def _is_blank_placeholder(value: Any) -> bool:
        if value is None:
            return True
        if isinstance(value, str):
            token = value.strip().lower()
            return token in {"", "null", "undefined"}
        if isinstance(value, (list, dict)):
            return len(value) == 0
        return False

    def _normalize_unified_action_args(self, args: dict[str, Any], action: str) -> dict[str, Any]:
        normalized = dict(args or {})

        # path alias를 path로 단일화한다(legacy 입력은 허용하되 최종 계약은 path 1개).
        if action in {
            "corpus_read",
            "corpus_write",
            "corpus_edit",
            "corpus_move",
            "corpus_delete",
            "corpus_context_projection",
        }:
            unified_path = self._extract_path_arg(normalized, for_new_path=False)
            if unified_path is not None:
                normalized["path"] = unified_path

        if action == "corpus_read":
            # Defense-in-depth for callers that invoke strict normalization
            # directly: read never mutates or filters by context_projection.
            normalized.pop("context_projection", None)

        # write에서 path_prefix는 public 계약이 아니지만, unified flat schema에 노출된
        # prefix 필드를 단일 extensionless 경로처럼 선택한 호출은 안전하게 path로 승격한다.
        if action == "corpus_write" and self._extract_path_arg(normalized, for_new_path=False) is None:
            prefix_path = self._normalize_optional_string(normalized.get("path_prefix"))
            if prefix_path:
                normalized["path"] = prefix_path.strip("`\"' ")

        if action == "corpus_move":
            unified_new_path = self._extract_path_arg(normalized, for_new_path=True)
            if unified_new_path is not None:
                normalized["new_path"] = unified_new_path

        # list/search에서 legacy path 입력은 path_prefix로 승격해 필터 범위를 유지한다.
        if action in {"corpus_list", "corpus_search"}:
            list_prefix = self._extract_path_arg(normalized, for_new_path=False)
            current_prefix = normalized.get("path_prefix")
            if list_prefix is not None and self._is_blank_placeholder(current_prefix):
                normalized["path_prefix"] = list_prefix

        normalized["action"] = self._to_public_action(action)
        # `options` is a caller-side SSOT surface. Downstream action code consumes
        # only the normalized canonical flat fields to avoid dual owners.
        normalized.pop("options", None)
        allowed_keys = UNIFIED_ALLOWED_KEYS_BY_ACTION.get(action, {"action"})
        return {key: value for key, value in normalized.items() if key in allowed_keys}

    def _should_route_patch_projection_alias(self, *, action: str, args: dict[str, Any]) -> bool:
        """Treat action=patch + projection-only batch target as context_projection.

        The unified corpus tool exposes both patch/content editing and projection
        management in one flat schema.  When callers provide action=patch with
        target selectors plus context_projection but no patch operations, the
        meaningful intent is projection management rather than text patching.
        """
        if action != "corpus_edit":
            return False
        if self._is_blank_placeholder(args.get("context_projection")):
            return False
        if "asset_contract" in args or "content" in args:
            return False

        patches_arg = args.get("patches")
        if isinstance(patches_arg, list):
            if any(not self._is_blank_placeholder(entry) for entry in patches_arg):
                return False
        elif not self._is_blank_placeholder(patches_arg):
            return False

        paths_arg = args.get("paths")
        has_paths = False
        if isinstance(paths_arg, list):
            for entry in paths_arg:
                if isinstance(entry, dict):
                    if self._extract_path_arg(entry, for_new_path=False) is not None:
                        has_paths = True
                        break
                elif not self._is_blank_placeholder(entry):
                    has_paths = True
                    break

        has_path = self._extract_path_arg(args, for_new_path=False) is not None
        has_path_prefix = not self._is_blank_placeholder(args.get("path_prefix"))
        return any((has_path, has_path_prefix, has_paths))

    def _validate_unified_required_args(self, *, action: str, args: dict[str, Any]) -> dict[str, Any] | None:
        required_keys = UNIFIED_REQUIRED_KEYS_BY_ACTION.get(action)
        if not required_keys:
            return None

        missing: list[str] = []
        for key in sorted(required_keys):
            if key not in args:
                if action == "corpus_search" and key == "query":
                    nested_search = args.get("search") if isinstance(args.get("search"), dict) else {}
                    if not self._is_blank_placeholder(nested_search.get("query")):
                        continue
                missing.append(key)
                continue

            value = args.get(key)
            if key == "content":
                # 빈 문자열은 유효한 content로 허용(빈 파일/명시적 공백 기록).
                if value is None:
                    missing.append(key)
                    continue
                if isinstance(value, str) and value.strip().lower() in {"null", "none", "undefined"}:
                    missing.append(key)
                continue

            if self._is_blank_placeholder(value):
                missing.append(key)

        if action == "corpus_read":
            paths_arg = args.get("paths")
            has_paths = False
            if isinstance(paths_arg, list):
                for entry in paths_arg:
                    if isinstance(entry, dict):
                        if self._extract_path_arg(entry, for_new_path=False) is not None:
                            has_paths = True
                            break
                    elif not self._is_blank_placeholder(entry):
                        has_paths = True
                        break

            has_path = self._extract_path_arg(args, for_new_path=False) is not None
            target_selector_count = sum(1 for present in (has_path, has_paths) if present)
            if target_selector_count == 0:
                missing.append("path|paths")
            elif target_selector_count > 1:
                return {
                    "message": "action=read에서는 path 또는 paths 중 하나만 지정해야 합니다.",
                    "code": "ambiguous_target",
                    "hint": "단건 read는 path, 배치 read는 paths를 사용하세요.",
                    "details": {"action": "read", "exclusive_one_of": ["path", "paths"]},
                }

        if action == "corpus_move":
            has_path = self._extract_path_arg(args, for_new_path=False) is not None
            has_new_path = self._extract_path_arg(args, for_new_path=True) is not None
            if not has_path and "path" not in missing:
                missing.append("path")
            if not has_new_path and "new_path" not in missing:
                missing.append("new_path")

        if action == "corpus_edit":
            paths_arg = args.get("paths")
            has_paths = False
            if isinstance(paths_arg, list):
                for entry in paths_arg:
                    if isinstance(entry, dict):
                        if self._extract_path_arg(entry, for_new_path=False) is not None:
                            has_paths = True
                            break
                    elif not self._is_blank_placeholder(entry):
                        has_paths = True
                        break

            has_path = self._extract_path_arg(args, for_new_path=False) is not None
            has_path_prefix = not self._is_blank_placeholder(args.get("path_prefix"))
            target_selector_count = sum(1 for present in (has_path, has_path_prefix, has_paths) if present)
            if target_selector_count == 0:
                missing.append("path|path_prefix|paths")
            elif target_selector_count > 1:
                return {
                    "message": "action=patch에서는 path, path_prefix 또는 paths 중 하나만 지정해야 합니다.",
                    "code": "ambiguous_target",
                    "hint": "단건은 path, 하위 전체는 path_prefix, 배치는 paths 중 하나를 사용하세요.",
                    "details": {"action": "patch", "exclusive_one_of": ["path", "path_prefix", "paths"]},
                }

            patches_arg = args.get("patches")
            has_patches = isinstance(patches_arg, list) and any(
                not self._is_blank_placeholder(entry) for entry in patches_arg
            )
            has_asset_contract = "asset_contract" in args and not self._is_blank_placeholder(
                args.get("asset_contract")
            )
            has_content = "content" in args and args.get("content") is not None
            has_projection = not self._is_blank_placeholder(args.get("context_projection"))
            if not any((has_patches, has_asset_contract, has_content, has_projection)):
                missing.append("patches|asset_contract|content|context_projection")

        if action == "corpus_delete":
            paths_arg = args.get("paths")
            has_path = self._extract_path_arg(args, for_new_path=False) is not None
            has_paths = False
            if isinstance(paths_arg, list):
                for entry in paths_arg:
                    if isinstance(entry, dict):
                        if self._extract_path_arg(entry, for_new_path=False) is not None:
                            has_paths = True
                            break
                    elif not self._is_blank_placeholder(entry):
                        has_paths = True
                        break

            target_selector_count = sum(1 for present in (has_path, has_paths) if present)
            if target_selector_count == 0:
                missing.append("path|paths")
            elif target_selector_count > 1:
                return {
                    "message": "action=delete에서는 path 또는 paths 중 하나만 지정해야 합니다.",
                    "code": "ambiguous_target",
                    "hint": "단건 삭제는 path, 배치 삭제는 paths를 사용하세요.",
                    "details": {"action": "delete", "exclusive_one_of": ["path", "paths"]},
                }

        if action == "corpus_context_projection":
            if self._is_blank_placeholder(args.get("context_projection")):
                missing.append("context_projection")

            paths_arg = args.get("paths")
            has_paths = False
            if isinstance(paths_arg, list):
                for entry in paths_arg:
                    if isinstance(entry, dict):
                        if self._extract_path_arg(entry, for_new_path=False) is not None:
                            has_paths = True
                            break
                    elif not self._is_blank_placeholder(entry):
                        has_paths = True
                        break

            has_path = self._extract_path_arg(args, for_new_path=False) is not None
            has_path_prefix = not self._is_blank_placeholder(args.get("path_prefix"))
            target_selector_count = sum(1 for present in (has_path, has_path_prefix, has_paths) if present)
            if target_selector_count == 0:
                missing.append("path|path_prefix|paths")
            elif target_selector_count > 1:
                return {
                    "message": "action=context_projection에서는 path, path_prefix 또는 paths 중 하나만 지정해야 합니다.",
                    "code": "ambiguous_target",
                    "hint": "단건은 path, 하위 전체는 path_prefix, 배치는 paths 중 하나를 사용하세요.",
                    "details": {"action": "context_projection", "exclusive_one_of": ["path", "path_prefix", "paths"]},
                }

        if not missing:
            return None

        public_action = self._to_public_action(action)
        if missing == ["path"]:
            return {
                "message": f"action={public_action}에는 path가 필수입니다.",
                "code": "missing_path",
                "hint": "예: path='/knowledge/guide.md'",
                "details": {"action": public_action, "missing": missing},
            }
        if missing == ["new_path"]:
            return {
                "message": "action=move에는 new_path가 필수입니다.",
                "code": "missing_new_path",
                "hint": "예: new_path='/knowledge/archive/guide.md'",
                "details": {"action": public_action, "missing": missing},
            }
        if set(missing) == {"path", "new_path"}:
            return {
                "message": "action=move에는 path와 new_path가 필수입니다.",
                "code": "missing_path",
                "hint": "예: path='/knowledge/guide.md', new_path='/knowledge/archive/guide.md'",
                "details": {"action": public_action, "missing": sorted(missing)},
            }
        if missing == ["path|paths"]:
            return {
                "message": f"action={public_action}에는 path 또는 paths 중 하나가 필수입니다.",
                "code": "missing_path",
                "hint": "예: path='/knowledge/guide.md' 또는 paths=['/knowledge/a.md']",
                "details": {"action": public_action, "missing_any_of": ["path", "paths"]},
            }
        if missing == ["path|path_prefix|paths"]:
            if public_action == "patch":
                return {
                    "message": (
                        "action=patch에는 편집할 Corpus 항목을 고르는 top-level path, path_prefix 또는 paths 중 "
                        "하나가 필수입니다. patches[].target='document'는 선택된 항목 안의 본문 범위이지 "
                        "Corpus 항목 주소가 아닙니다."
                    ),
                    "code": "missing_path",
                    "hint": (
                        "단건 append 예: path='/knowledge/guide.md', "
                        "patches=[{op:'append', content:'\\n새 섹션'}]"
                    ),
                    "details": {"action": public_action, "missing_any_of": ["path", "path_prefix", "paths"]},
                }
            return {
                "message": f"action={public_action}에는 path, path_prefix 또는 paths 중 하나가 필수입니다.",
                "code": "missing_path",
                "hint": "예: path='/knowledge/guide.md' 또는 path_prefix='/memory/archive' 또는 paths=['/knowledge/a.md']",
                "details": {"action": public_action, "missing_any_of": ["path", "path_prefix", "paths"]},
            }
        if missing == ["content"]:
            return {
                "message": "action=write에는 content가 필수입니다.",
                "code": "missing_content",
                "hint": "예: content='새 문서 내용'",
                "details": {"action": public_action, "missing": missing},
            }
        if missing == ["patches"]:
            return {
                "message": "action=patch에는 patches가 필수입니다.",
                "code": "missing_patches",
                "hint": "예: patches=[{op:'append', content:'\\n새 섹션'}]",
                "details": {"action": public_action, "missing": missing},
            }
        if missing == ["context_projection"]:
            return {
                "message": "action=context_projection에는 context_projection(content/index/none)이 필수입니다.",
                "code": "invalid_context_projection",
                "hint": "예: context_projection='none'",
                "details": {"action": public_action, "missing": missing},
            }
        return {
            "message": f"action={public_action}에 필요한 파라미터가 누락되었습니다: {', '.join(missing)}",
            "code": "missing_required",
            "details": {"action": public_action, "missing": missing},
        }

    @staticmethod
    def _is_unified_inert_flat_projection_noise(key: str, value: Any) -> bool:
        """Return True for cross-action defaults emitted by flat tool projection.

        Unified ``corpus`` is an action-discriminated tool, but some native-tool
        projection paths pass every public field with its schema/default value.
        Those inert values are transport noise, not caller intent.  Keep the
        action contract strict by accepting only exact no-op defaults here;
        meaningful cross-action values must still be rejected.
        """
        if key == "patches":
            return isinstance(value, list) and len(value) == 0
        if key in {"recursive", "fuzzy"}:
            return value is False
        if key == "include_audit":
            return value is False
        return False

    def _validate_unified_unexpected_args(self, *, action: str, args: dict[str, Any]) -> dict[str, Any] | None:
        allowed_keys = set(UNIFIED_ALLOWED_KEYS_BY_ACTION.get(action, {"action"}))
        public_allowed_keys = list(sorted(UNIFIED_ALLOWED_KEYS_BY_ACTION.get(action, {"action"})))

        # path alias는 호환 입력으로 유지하되, 액션 스키마 외 임의 필드는 엄격 차단한다.
        if action in {
            "corpus_list",
            "corpus_search",
            "corpus_read",
            "corpus_write",
            "corpus_edit",
            "corpus_move",
            "corpus_delete",
            "corpus_context_projection",
        }:
            allowed_keys.update(PATH_ARG_CANDIDATES)
        if action == "corpus_write":
            # Public write contract remains small. These private compatibility keys
            # absorb cross-action flat-schema drift before strict validation; strict
            # minimal normalization drops them so runtime write still sees only the
            # canonical write contract.
            allowed_keys.update({"path_prefix", "fuzzy", "recursive"})
            canonical_path = self._extract_path_arg(args, for_new_path=False)
            prefix_path = self._normalize_optional_string(args.get("path_prefix"))
            if canonical_path and prefix_path:
                prefix_path = prefix_path.strip("`\"' ")
                if prefix_path != canonical_path and not self._path_is_within_root(canonical_path, prefix_path):
                    return {
                        "message": "action=write에서는 path와 path_prefix가 서로 다른 대상을 가리킬 수 없습니다.",
                        "code": "ambiguous_target",
                        "hint": "단건 write는 path를 사용하세요. path_prefix는 path가 비어 있거나 path의 부모 prefix일 때만 호환 입력으로 허용됩니다.",
                        "details": {
                            "action": "write",
                            "canonical_field": "path",
                            "alias_field": "path_prefix",
                            "path": canonical_path,
                            "path_prefix": prefix_path,
                        },
                    }
        if action == "corpus_move":
            allowed_keys.update(NEW_PATH_ARG_CANDIDATES)

        unexpected = sorted(
            key
            for key, value in args.items()
            if key not in allowed_keys
            and not self._is_unified_inert_flat_projection_noise(key, value)
        )
        # Report the names the caller actually sent, without accepting any of them.
        # `_adaptive_kwargs` is a transport bag for fields the callable schema did
        # not declare. A field that this action's own contract allows is not caller
        # error: expanding it unconditionally made the error list the same parameter
        # as both allowed and disallowed, so a caller following the hint (or the
        # per-action schema) was rejected for using a supported field.
        extras = args.get("_adaptive_kwargs")
        if "_adaptive_kwargs" in unexpected and isinstance(extras, dict) and extras:
            stray = {key for key in extras if key not in allowed_keys}
            unexpected = sorted((set(unexpected) - {"_adaptive_kwargs"}) | stray)
        if not unexpected:
            return None

        public_action = self._to_public_action(action)
        allowed_display = ", ".join(public_allowed_keys)
        return {
            "message": f"action={public_action}에 허용되지 않은 파라미터가 포함되었습니다: {', '.join(unexpected)}",
            "code": "invalid_action_params",
            "hint": f"action={public_action}에서는 {allowed_display}만 사용하세요.",
            "details": {
                "action": public_action,
                "error_code": "INVALID_ACTION_PARAMS",
                "code": "INVALID_ACTION_PARAMS",
                "disallowed_params": unexpected,
                "unknown_fields": unexpected,
                "unexpected_fields": unexpected,
                "allowed_fields": sorted(allowed_keys),
                "allowed_params": public_allowed_keys,
            },
        }

    def _normalize_action_args(
        self,
        args: dict[str, Any],
        action: str,
        *,
        strict_minimal: bool = False,
    ) -> dict[str, Any]:
        normalized = dict(args or {})

        # Promote contract-legal fields out of the `_adaptive_kwargs` transport bag.
        # The lenient adapter moves any field the callable schema did not declare
        # into that bag; for an action-discriminated tool the callable schema is a
        # union, so a field this action legitimately supports can arrive there.
        # Without promotion the value is silently dropped by strict normalization
        # (the parameter appears accepted but has no effect), and unexpected-arg
        # validation reports it as disallowed even though it is in the contract.
        adaptive_extras = normalized.get("_adaptive_kwargs")
        if isinstance(adaptive_extras, dict) and adaptive_extras:
            promotable_keys = UNIFIED_ALLOWED_KEYS_BY_ACTION.get(action, {"action"})
            remaining_extras = dict(adaptive_extras)
            for key in list(remaining_extras):
                if key in promotable_keys and key not in normalized:
                    normalized[key] = remaining_extras.pop(key)
            if remaining_extras:
                normalized["_adaptive_kwargs"] = remaining_extras
            else:
                normalized.pop("_adaptive_kwargs", None)

        optional_placeholder_keys = {
            "path",
            "source_path",
            "current_path",
            "vfs_path",
            "file_path",
            "new_path",
            "target_path",
            "destination_path",
            "imprint_id",
            "imprint_type",
            "kind",
            "path_prefix",
            "query",
            "search",
            "mode",
            "max_results",
            "snippet_chars",
            "projection_scope",
            "include_tags",
            "page_token",
            "fields",
            "format",
            "reason",
            "expected_version",
            "limit",
            "page_size",
            "context_projection",
            "recursive",
            "dry_run",
            "fuzzy",
            "include_dirs",
            "create_parents",
            "overwrite",
            "is_dir",
            "embed_enabled",
            "auto_extract",
            "name",
            "node_type",
            "response_mode",
            "include_open",
            "include_audit",
            "include_imprint",
            "max_chars",
            "cursor",
            "options",
        }
        for key in optional_placeholder_keys:
            if key in normalized and self._is_blank_placeholder(normalized.get(key)):
                normalized.pop(key, None)

        for key in ("paths",):
            if key in normalized and self._is_blank_placeholder(normalized.get(key)):
                normalized.pop(key, None)

        # Historical context-projection calls may carry cascade instead of the
        # canonical recursive flag. Keep the alias runtime-only: it is normalized
        # before strict validation and never appears in the public unified Corpus
        # schema.
        if action == "corpus_context_projection" and "cascade" in normalized:
            cascade_value = normalized.pop("cascade")
            if self._is_blank_placeholder(normalized.get("recursive")):
                normalized["recursive"] = cascade_value

        # action=patch에서 실제 본문 변경의 소유자는 patches[].content이다.
        # top-level content는 unified flat schema의 cross-action residue로 자주 함께 오므로
        # patches가 있으면 strict validation 전에 제거한다. patches가 없으면 남겨 두어
        # missing_patches와 invalid params가 구조적으로 드러나게 한다.
        if action == "corpus_edit":
            requested_action = str(normalized.get("action") or "").strip().lower().replace("-", "_")
            if requested_action == "patch":
                if "content" in normalized and (
                    self._is_blank_placeholder(normalized.get("content")) or "patches" in normalized
                ):
                    normalized.pop("content", None)

        normalized = self._normalize_options_aliases(normalized, action)

        if "context_projection" in normalized:
            normalized["context_projection"] = coerce_context_projection(normalized.get("context_projection"))

        if action == "corpus_write" and "content" not in normalized and "patches" in normalized:
            write_content, is_compat_patch = self._coerce_write_content_from_patch_compat(normalized.get("patches"))
            if is_compat_patch:
                normalized["content"] = write_content
                normalized.pop("patches", None)

        if strict_minimal:
            normalized = self._normalize_unified_action_args(normalized, action)

        return normalized

    @staticmethod
    def _normalize_action(value: Any) -> str | None:
        if value is None:
            return None
        raw = str(value).strip().lower()
        if not raw:
            return None

        token = raw.replace("-", "_").replace(" ", "_")
        if token in CANONICAL_ACTIONS:
            return token
        alias = ACTION_ALIASES.get(token)
        if alias:
            return alias
        return None

    @staticmethod
    def _normalize_bulk_op(value: Any) -> str | None:
        token = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
        if not token:
            return None
        return {
            "context_projection": "context_projection",
            "set_active": "context_projection",
            "corpus_context_projection": "context_projection",
            "corpus_set_active": "context_projection",
            "delete": "delete",
            "remove": "delete",
            "move": "move",
            "mv": "move",
            "rename": "move",
            "corpus_move": "move",
        }.get(token)

    @classmethod
    def _normalize_bulk_item_operation(cls, value: Any) -> str | None:
        normalized = cls._normalize_bulk_op(value)
        if normalized is not None:
            return normalized

        action = cls._normalize_action(value)
        if action == "corpus_context_projection":
            return "context_projection"
        if action == "corpus_delete":
            return "delete"
        if action == "corpus_move":
            return "move"
        return None

    @staticmethod
    def _coerce_bulk_item(raw_item: Any) -> tuple[dict[str, Any] | None, str | None]:
        if isinstance(raw_item, dict):
            return dict(raw_item), None

        if isinstance(raw_item, str):
            raw_text = raw_item.strip()
            if not raw_text:
                return None, "items의 문자열 원소는 비어 있을 수 없습니다."
            try:
                parsed = json.loads(raw_text)
            except json.JSONDecodeError:
                return None, "items의 문자열 원소는 JSON object여야 합니다."
            if isinstance(parsed, dict):
                return parsed, None
            return None, "items의 문자열 원소는 JSON object여야 합니다."

        return None, "items의 각 원소는 object(dict) 또는 JSON object 문자열이어야 합니다."

    def _to_error_code(self, code: str | None) -> str:
        raw = str(code or "INTERNAL_ERROR").strip().upper()
        if raw.startswith(self.ERROR_PREFIX):
            return raw
        raw = raw.replace(" ", "_").replace("-", "_")
        return f"{self.ERROR_PREFIX}{raw}"

    def _resolve_response_preferences(self) -> dict[str, Any]:
        args = getattr(self, "_active_args", None)
        if not isinstance(args, dict):
            args = {}
        active_action = str(getattr(self, "_active_action", "") or "").strip().lower()
        args = self._normalize_options_aliases(args, active_action)

        response_mode = self._resolve_token_preference(
            value=args.get("response_mode"),
            allowed_values=RESPONSE_MODE_VALUES,
            default=self._response_mode_default(),
        )
        include_open = self._resolve_bool_preference(
            value=args.get("include_open"),
            default=not self._is_unified_tool_request(),
        )
        include_audit = self._resolve_bool_preference(
            value=None if self._is_unified_tool_request() else args.get("include_audit"),
            default=False if self._is_unified_tool_request() else True,
        )
        include_imprint = self._resolve_token_preference(
            value=args.get("include_imprint"),
            allowed_values=INCLUDE_IMPRINT_VALUES,
            default=self._include_imprint_default(),
        )
        return {
            "response_mode": response_mode,
            "include_open": include_open,
            "include_audit": include_audit,
            "include_imprint": include_imprint,
        }

    def _response_mode_default(self) -> str:
        if self._is_unified_tool_request():
            return "compact"
        return "full"

    def _include_imprint_default(self) -> str:
        if not self._is_unified_tool_request():
            return "full"

        active_action = str(getattr(self, "_active_action", "") or "").strip().lower()
        if active_action == "corpus_read":
            return "full"
        if active_action == "corpus_context_projection":
            return "none"
        if active_action == "corpus_list":
            return "minimal"
        return "minimal"

    def _is_unified_tool_request(self) -> bool:
        return bool(getattr(self, "_active_is_unified_tool", False))

    def _resolve_bool_preference(self, *, value: Any, default: bool) -> bool:
        parsed, has_error = self._parse_bool(value, default=default)
        if has_error or parsed is None:
            return default
        return bool(parsed)

    def _resolve_token_preference(self, *, value: Any, allowed_values: set[str], default: str) -> str:
        token = str(value or "").strip().lower()
        if token in allowed_values:
            return token
        return default

    def _apply_response_preferences(self, payload: dict[str, Any], preferences: dict[str, Any]) -> None:
        if not preferences.get("include_audit", True):
            self._strip_audit_fields_in_place(payload)

        include_imprint = str(preferences.get("include_imprint") or "full")
        if include_imprint in {"none", "minimal"}:
            self._reshape_imprint_fields_in_place(payload, include_imprint=include_imprint)

    def _strip_none_fields_in_place(self, node: Any) -> None:
        if isinstance(node, dict):
            for key in list(node):
                value = node.get(key)
                if value is None:
                    node.pop(key, None)
                else:
                    self._strip_none_fields_in_place(value)
            return
        if isinstance(node, list):
            for item in node:
                self._strip_none_fields_in_place(item)

    def _strip_audit_fields_in_place(self, node: Any) -> None:
        if isinstance(node, dict):
            metadata = node.get("imprint_metadata")
            if isinstance(metadata, dict):
                metadata.pop("_audit_history", None)
                metadata.pop("_audit_last", None)
            for value in node.values():
                self._strip_audit_fields_in_place(value)
            return

        if isinstance(node, list):
            for value in node:
                self._strip_audit_fields_in_place(value)

    def _reshape_imprint_fields_in_place(self, node: Any, *, include_imprint: str) -> None:
        if isinstance(node, dict):
            if "imprint" in node:
                raw_imprint = node.get("imprint")
                if include_imprint == "none":
                    node.pop("imprint", None)
                elif isinstance(raw_imprint, dict):
                    node["imprint"] = self._to_compact_item(raw_imprint)

            for key, value in list(node.items()):
                if key == "imprint":
                    continue
                self._reshape_imprint_fields_in_place(value, include_imprint=include_imprint)
            return

        if isinstance(node, list):
            for value in node:
                self._reshape_imprint_fields_in_place(value, include_imprint=include_imprint)

    def _build_patch_target_not_found_response(self, patch_error: dict[str, Any]) -> dict[str, Any]:
        target = patch_error.get("target")
        raw_hints = patch_error.get("hints")
        hints = raw_hints if isinstance(raw_hints, dict) else {}

        closest_matches = hints.get("closest_matches")
        if not isinstance(closest_matches, list):
            closest_matches = []
        available_sections = hints.get("available_sections")
        if not isinstance(available_sections, list):
            available_sections = patch_error.get("available_headings") or []
        flexible_match_hint = hints.get("flexible_match_hint")

        applied_count_raw = patch_error.get("applied_count", 0)
        attempted_applied_count_raw = patch_error.get("attempted_applied_count", applied_count_raw)
        persisted_count_raw = patch_error.get("persisted_count", applied_count_raw)
        failed_count_raw = patch_error.get("failed_count", 1)
        try:
            applied_count = max(0, int(applied_count_raw))
        except Exception:
            applied_count = 0
        try:
            attempted_applied_count = max(0, int(attempted_applied_count_raw))
        except Exception:
            attempted_applied_count = applied_count
        try:
            persisted_count = max(0, int(persisted_count_raw))
        except Exception:
            persisted_count = applied_count
        try:
            failed_count = max(1, int(failed_count_raw))
        except Exception:
            failed_count = 1
        transaction_rolled_back = bool(patch_error.get("transaction_rolled_back"))

        failed_patch = {
            "index": patch_error.get("patch_index"),
            "op": patch_error.get("op"),
            "target": target,
            "section_line": patch_error.get("section_line"),
        }
        if patch_error.get("match_mode") is not None:
            failed_patch["match"] = patch_error.get("match_mode")
        failed_patch = {key: value for key, value in failed_patch.items() if value is not None}

        details: dict[str, Any] = {
            "counts": {
                "attempted_applied": attempted_applied_count,
                "applied": applied_count,
                "persisted": persisted_count,
                "failed": failed_count,
            },
            "transaction_rolled_back": transaction_rolled_back,
        }
        if failed_patch:
            details["failed_patch"] = failed_patch
        failure_reason = patch_error.get("failure_reason")
        if failure_reason:
            details["failure_reason"] = failure_reason

        actionable_hints: dict[str, Any] = {}
        if closest_matches:
            actionable_hints["closest_matches"] = closest_matches
        if available_sections:
            actionable_hints["available_sections"] = available_sections
        if hints.get("section_candidates"):
            actionable_hints["section_candidates"] = hints["section_candidates"]
        if flexible_match_hint:
            actionable_hints["flexible_match_hint"] = flexible_match_hint
        if actionable_hints:
            details["hints"] = actionable_hints

        hint_parts: list[str] = []
        if transaction_rolled_back:
            hint_parts.append("이전 patch 적용 시도는 transaction rollback으로 저장되지 않았습니다.")
        if patch_error.get("section_intent"):
            hint_parts.append("정확한 제목을 쓰거나 section_candidates에서 원하는 후보의 target, match, section_line을 복사해 재시도하세요. 현재 문서 버전(expected_version)을 함께 사용하세요.")
        else:
            hint_parts.append("전체 본문은 target='content'(권장), 'body', 또는 'document' 중 하나를 사용하고, 부분 편집은 section 헤더(예: ## Notes), 정확한 텍스트, 또는 match='flexible'을 사용하세요.")

        return {
            "success": False,
            "error": {
                "code": patch_error.get("error_code", "PATCH_TARGET_NOT_FOUND"),
                "message": "patch target 매칭 실패",
                "hint": " ".join(hint_parts),
                "details": details,
            },
        }

    def _compact_success_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(getattr(self, "_active_action", "") or "").strip().lower()
        if action == "corpus_list":
            return self._compact_list_success_payload(payload)
        if action == "corpus_read":
            return self._compact_read_success_payload(payload)
        if action == "corpus_search":
            return self._compact_search_success_payload(payload)
        if action in {"corpus_write", "corpus_edit", "corpus_move"}:
            if action == "corpus_edit" and isinstance(payload.get("items"), list):
                return self._compact_batch_patch_success_payload(payload)
            return self._compact_write_like_success_payload(payload)
        if action == "corpus_delete":
            if str(payload.get("operation") or "").strip().lower() == "bulk":
                return self._compact_bulk_success_payload(payload)
            return self._compact_delete_success_payload(payload)
        if action == "corpus_audit":
            return self._compact_audit_success_payload(payload)
        if action == "corpus_context_projection":
            return self._compact_context_projection_success_payload(payload)
        return payload

    def _compact_search_success_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Project search to locator/ranking evidence; read remains the body owner."""
        compact_payload: dict[str, Any] = {
            "success": True,
            "search_status": payload.get("search_status"),
            "count": payload.get("count"),
            "has_more": bool(payload.get("has_more")),
            "items": [dict(item) for item in (payload.get("items") or []) if isinstance(item, dict)],
        }
        if compact_payload["has_more"] and payload.get("next_page_token") is not None:
            compact_payload["next_page_token"] = payload.get("next_page_token")

        search_completeness = payload.get("search_completeness")
        if isinstance(search_completeness, dict):
            compact_payload["search_completeness"] = dict(search_completeness)

        recall_quality = payload.get("recall_quality")
        if isinstance(recall_quality, dict):
            signal_counts = recall_quality.get("signal_counts")
            has_signals = isinstance(signal_counts, dict) and any(
                int(value or 0) > 0 for value in signal_counts.values()
            )
            has_quality_error = any(
                str(recall_quality.get(key) or "").strip().lower() == "error"
                for key in ("freshness", "contradictions", "duplicates")
            )
            if has_signals or has_quality_error:
                compact_payload["recall_quality"] = dict(recall_quality)

        strategy = payload.get("strategy")
        if isinstance(strategy, dict) and str(strategy.get("projection_health") or "") == "degraded":
            fallback_reason = str(strategy.get("fallback_reason") or "")
            # Normal lexical providers can be unavailable in tests/development;
            # keep compact output focused on locator/ranking evidence. Surface
            # only actual provider execution errors as decision-relevant health.
            if fallback_reason.endswith("_error") or str(strategy.get("indexed") or "") == "error":
                compact_payload["strategy"] = {
                    key: strategy.get(key)
                    for key in ("projection_health", "fallback_reason", "indexed")
                    if strategy.get(key) is not None
                }

        return {key: value for key, value in compact_payload.items() if value is not None}

    def _compact_audit_success_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Keep audit decision evidence while removing repeated compatibility prose."""
        compact_payload: dict[str, Any] = {
            "success": True,
            "operation": "audit",
        }
        for key in ("status", "read_only", "dry_run"):
            if payload.get(key) is not None:
                compact_payload[key] = payload.get(key)

        for key in ("scope", "summary", "coverage"):
            value = payload.get(key)
            if isinstance(value, dict):
                compact_payload[key] = dict(value)

        findings = payload.get("findings")
        if isinstance(findings, list):
            compact_payload["findings"] = [dict(item) for item in findings if isinstance(item, dict)]

        removal_readiness = payload.get("removal_readiness")
        if isinstance(removal_readiness, dict):
            readiness_summary: dict[str, Any] = {}
            for name, raw_state in removal_readiness.items():
                if not isinstance(raw_state, dict):
                    continue
                state = {
                    key: raw_state.get(key)
                    for key in ("ready", "status", "scope_evidence_complete")
                    if raw_state.get(key) is not None
                }
                if state:
                    readiness_summary[str(name)] = state
            if readiness_summary:
                compact_payload["removal_readiness"] = readiness_summary

        cleanup_policy = payload.get("cleanup_policy")
        if isinstance(cleanup_policy, dict):
            compact_payload["cleanup_policy"] = {
                key: cleanup_policy.get(key)
                for key in ("automatic_cleanup", "requires_review", "next_step")
                if cleanup_policy.get(key) is not None
            }
        return compact_payload

    def _project_audit_success_fields(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Project audit finding rows without dropping report-level decision evidence."""
        active_args = getattr(self, "_active_args", None)
        if not isinstance(active_args, dict):
            return payload
        normalized_args = self._normalize_options_aliases(active_args, "corpus_audit")
        requested_fields = self._parse_fields_arg(normalized_args.get("fields"), action="corpus_audit")
        max_chars: int | None = None
        raw_max_chars = normalized_args.get("max_chars")
        if not self._is_blank_placeholder(raw_max_chars):
            try:
                parsed_max_chars = int(raw_max_chars)
                if parsed_max_chars > 0:
                    max_chars = min(parsed_max_chars, 200000)
            except (TypeError, ValueError):
                max_chars = None
        if not requested_fields and max_chars is None:
            return payload

        raw_findings = payload.get("findings")
        if not isinstance(raw_findings, list):
            return payload

        projected = dict(payload)
        projected_findings: list[dict[str, Any]] = []
        for finding in raw_findings:
            if not isinstance(finding, dict):
                continue
            if requested_fields:
                row: dict[str, Any] = {}
                for field in ("type", "severity", *requested_fields):
                    if field in finding and finding.get(field) is not None:
                        row[field] = finding.get(field)
                projected_findings.append(row)
            else:
                projected_findings.append(dict(finding))

        if max_chars is not None:
            bounded_findings: list[dict[str, Any]] = []
            for finding in projected_findings:
                candidate = [*bounded_findings, finding]
                serialized = safe_json_dumps(candidate, ensure_ascii=False, separators=(",", ":"))
                if len(serialized) > max_chars:
                    break
                bounded_findings = candidate
            if len(bounded_findings) < len(projected_findings):
                omitted = len(projected_findings) - len(bounded_findings)
                summary = dict(projected.get("summary") or {})
                summary["returned_findings"] = len(bounded_findings)
                summary["findings_truncated"] = True
                summary["output_budget"] = {
                    "max_chars": max_chars,
                    "applied_to": "findings",
                    "omitted_findings": omitted,
                    "truncated": True,
                }
                projected["summary"] = summary
                projected_findings = bounded_findings

        projected["findings"] = projected_findings
        return projected

    def _resolve_compact_processor_id(self, payload: dict[str, Any]) -> str | None:
        processor_id = self._normalize_optional_string(payload.get("processor_id"))
        if not processor_id and isinstance(payload.get("receipt"), dict):
            processor_id = self._normalize_optional_string(payload["receipt"].get("processor_id"))
        if not processor_id:
            processor_id = self._normalize_optional_string(getattr(self, "_active_processor_id", None))
        return processor_id

    def _compact_list_success_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        raw_items = payload.get("items")
        active_args = getattr(self, "_active_args", None)
        if isinstance(active_args, dict):
            active_args = self._normalize_options_aliases(active_args, "corpus_list")
        requested_fields = self._parse_fields_arg(active_args.get("fields"), action="corpus_list") if isinstance(active_args, dict) else None
        compact_items: list[dict[str, Any]] = []
        if isinstance(raw_items, list):
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                if requested_fields:
                    row = {field: item.get(field) for field in requested_fields if item.get(field) is not None}
                else:
                    row = {
                        "path": item.get("path"),
                        "kind": item.get("kind"),
                        "context_projection": item.get("context_projection"),
                    }
                compact_items.append({k: v for k, v in row.items() if v is not None})

        compact_payload: dict[str, Any] = {
            "success": True,
            "items": compact_items,
        }
        processor_id = self._resolve_compact_processor_id(payload)
        if processor_id:
            compact_payload["processor_id"] = processor_id
        next_page_token = self._normalize_optional_string(payload.get("next_page_token"))
        if next_page_token:
            compact_payload["next_page_token"] = next_page_token
        return compact_payload

    @staticmethod
    def _compact_mutation_diff(mutation_diff: dict[str, Any]) -> dict[str, Any]:
        """Return the minimal model-facing mutation receipt.

        ``corpus_revision_events`` is the full evidence ledger.  Compact tool
        output should only expose diff facts not already present at the result
        top level.  Do not mirror ledger internals such as schema/event ids,
        object ids, hashes, actor envelopes, operation/path/version, or field
        before/after summaries into the chat result surface.
        """
        compact: dict[str, Any] = {}

        apply_status = mutation_diff.get("apply_status")
        if apply_status is not None:
            compact["status"] = apply_status

        content_diff = mutation_diff.get("content")
        if content_diff is not None:
            compact["content_changed"] = True
            if isinstance(content_diff, dict) and "truncated" in content_diff:
                compact["content_diff_truncated"] = bool(content_diff.get("truncated"))

        fields = mutation_diff.get("fields")
        if isinstance(fields, dict) and fields:
            compact["fields_changed_count"] = len(fields)

        return compact

    @staticmethod
    def _public_changed_fields(fields: Any) -> list[str]:
        """Keep dry-run field summaries on the public corpus contract.

        Revision/audit internals may include implementation metadata needed for the
        ledger, but model-facing dry-run output should describe only meaningful
        user-level changes.
        """
        public_fields = {
            "content",
            "context_projection",
            "embed_enabled",
            "embedding_status",
            "folder",
            "is_dir",
            "kind",
            "path",
            "status",
            "tags",
            "version",
        }
        if not isinstance(fields, list):
            return []
        normalized: list[str] = []
        for field in fields:
            token = str(field or "").strip()
            if not token or token not in public_fields or token in normalized:
                continue
            normalized.append(token)
        return normalized

    def _compact_write_like_success_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        compact_payload: dict[str, Any] = {"success": True}
        operation = self._normalize_optional_string(payload.get("operation"))
        if operation:
            compact_payload["operation"] = operation

        receipt = payload.get("receipt")
        receipt_dict = receipt if isinstance(receipt, dict) else {}

        path = self._normalize_optional_string(payload.get("path")) or self._normalize_optional_string(receipt_dict.get("path"))
        if path:
            compact_payload["path"] = path
        if operation == "move":
            old_path = self._normalize_optional_string(payload.get("old_path"))
            new_path = self._normalize_optional_string(payload.get("new_path")) or path
            if old_path:
                compact_payload["old_path"] = old_path
            if new_path:
                compact_payload["new_path"] = new_path
            moved_descendants = payload.get("moved_descendants")
            if isinstance(moved_descendants, int):
                compact_payload["moved_descendants"] = moved_descendants
        version = self._normalize_optional_string(payload.get("version"))
        if not version:
            version = self._normalize_optional_string(receipt_dict.get("new_version"))
        if version:
            compact_payload["version"] = version

        mutation_diff = payload.get("mutation_diff") or receipt_dict.get("mutation_diff")
        if isinstance(mutation_diff, dict):
            compact_payload["mutation_diff"] = self._compact_mutation_diff(mutation_diff)
        if bool(payload.get("dry_run")):
            compact_payload["dry_run"] = True
            would_change = self._public_changed_fields(payload.get("would_change"))
            if would_change:
                compact_payload["would_change"] = would_change
        return compact_payload

    def _resolve_read_window(self, *, content_length: int) -> dict[str, Any]:
        active_args = getattr(self, "_active_args", None)
        if isinstance(active_args, dict):
            active_args = self._normalize_options_aliases(active_args, "corpus_read")
        else:
            active_args = {}

        cursor = 0
        raw_cursor = active_args.get("cursor")
        if not self._is_blank_placeholder(raw_cursor):
            try:
                cursor = max(0, int(raw_cursor))
            except Exception:
                cursor = 0
        cursor = min(cursor, max(0, content_length))

        max_chars: int | None = None
        raw_max_chars = active_args.get("max_chars")
        if not self._is_blank_placeholder(raw_max_chars):
            try:
                parsed = int(raw_max_chars)
                if parsed > 0:
                    max_chars = min(parsed, 200000)
            except Exception:
                max_chars = None

        return {"cursor": cursor, "max_chars": max_chars}

    def _apply_read_content_window(self, compact_payload: dict[str, Any], content: str) -> None:
        window = self._resolve_read_window(content_length=len(content))
        cursor = int(window["cursor"])
        max_chars = window.get("max_chars")
        if max_chars is None:
            compact_payload["content"] = content[cursor:]
            if cursor > 0:
                compact_payload["content_range"] = {
                    "start": cursor,
                    "end": len(content),
                    "total_chars": len(content),
                    "has_more": False,
                }
            return

        end = min(len(content), cursor + int(max_chars))
        compact_payload["content"] = content[cursor:end]
        compact_payload["content_range"] = {
            "start": cursor,
            "end": end,
            "total_chars": len(content),
            "has_more": end < len(content),
        }
        if end < len(content):
            compact_payload["next_cursor"] = str(end)

    def _project_read_success_fields(
        self,
        payload: dict[str, Any],
        *,
        apply_content_window: bool,
    ) -> dict[str, Any]:
        active_args = getattr(self, "_active_args", None)
        if not isinstance(active_args, dict):
            return payload
        normalized_args = self._normalize_options_aliases(active_args, "corpus_read")
        requested_fields = self._parse_fields_arg(normalized_args.get("fields"), action="corpus_read")
        has_window_controls = any(
            not self._is_blank_placeholder(normalized_args.get(key))
            for key in ("max_chars", "cursor")
        )
        if not requested_fields and not (apply_content_window and has_window_controls):
            return payload

        def _window_row(row: dict[str, Any]) -> dict[str, Any]:
            windowed = dict(row)
            if not apply_content_window:
                return windowed
            content = windowed.get("content")
            if not isinstance(content, str):
                return windowed
            windowed.pop("content", None)
            windowed.pop("content_range", None)
            windowed.pop("next_cursor", None)
            self._apply_read_content_window(windowed, content)
            return windowed

        def _select_row(row: dict[str, Any]) -> dict[str, Any]:
            windowed = _window_row(row)
            if not requested_fields:
                return windowed
            selected = self._select_fields(windowed, requested_fields)
            if "content" in requested_fields:
                for recovery_field in ("content_range", "next_cursor"):
                    if recovery_field in windowed:
                        selected[recovery_field] = windowed[recovery_field]
            return selected

        projected: dict[str, Any] = {"success": True}
        raw_items = payload.get("items")
        if isinstance(raw_items, list):
            projected["count"] = payload.get("count") if isinstance(payload.get("count"), int) else len(raw_items)
            projected["items"] = [
                _select_row(item)
                for item in raw_items
                if isinstance(item, dict)
            ]
            return projected

        selected_payload = _select_row(payload)
        selected_payload.pop("success", None)
        projected.update(selected_payload)
        return projected

    def _compact_read_success_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        imprint = payload.get("imprint")

        raw_items = payload.get("items")
        if isinstance(raw_items, list):
            compact_payload: dict[str, Any] = {"success": True}
            processor_id = self._resolve_compact_processor_id(payload)
            if processor_id:
                compact_payload["processor_id"] = processor_id
            count = payload.get("count")
            compact_payload["count"] = count if isinstance(count, int) else len(raw_items)

            compact_items: list[dict[str, Any]] = []
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                item_imprint = item.get("imprint")
                item_imprint_dict = item_imprint if isinstance(item_imprint, dict) else {}
                item_payload: dict[str, Any] = {}

                path = self._normalize_optional_string(item.get("path")) or self._normalize_optional_string(
                    item_imprint_dict.get("path")
                )
                if path:
                    item_payload["path"] = path

                kind = self._normalize_optional_string(item.get("kind")) or self._normalize_optional_string(
                    item_imprint_dict.get("kind")
                )
                if kind:
                    item_payload["kind"] = kind

                context_projection = self._normalize_optional_string(
                    item.get("context_projection")
                ) or self._normalize_optional_string(item_imprint_dict.get("context_projection"))
                if context_projection:
                    item_payload["context_projection"] = context_projection

                version = self._normalize_optional_string(item.get("version")) or self._normalize_optional_string(
                    item_imprint_dict.get("version")
                )
                if version:
                    item_payload["version"] = version

                content = item.get("content", item_imprint_dict.get("content"))
                asset_contract = item.get("asset_contract", item_imprint_dict.get("asset_contract"))
                if isinstance(asset_contract, dict):
                    item_payload["asset_contract"] = asset_contract

                if isinstance(content, str):
                    self._apply_read_content_window(item_payload, content)

                compact_items.append(item_payload)
            compact_payload["items"] = compact_items
            return compact_payload

        imprint_dict = imprint if isinstance(imprint, dict) else {}
        has_explicit_read_fields = any(key in payload for key in ("path", "kind", "context_projection", "version", "content"))

        # 레거시 호환: 기존 호출자(_ok 직접 사용)가 imprint-only payload를 기대하는 경우 유지.
        if not has_explicit_read_fields and imprint_dict:
            legacy_payload: dict[str, Any] = {"success": True, "imprint": imprint_dict}
            processor_id = self._resolve_compact_processor_id(payload)
            if processor_id:
                legacy_payload["processor_id"] = processor_id
            return legacy_payload

        compact_payload: dict[str, Any] = {"success": True}

        processor_id = self._resolve_compact_processor_id(payload)
        if processor_id:
            compact_payload["processor_id"] = processor_id

        path = self._normalize_optional_string(payload.get("path")) or self._normalize_optional_string(imprint_dict.get("path"))
        if path:
            compact_payload["path"] = path

        kind = self._normalize_optional_string(payload.get("kind")) or self._normalize_optional_string(imprint_dict.get("kind"))
        if kind:
            compact_payload["kind"] = kind

        context_projection = self._normalize_optional_string(payload.get("context_projection")) or self._normalize_optional_string(
            imprint_dict.get("context_projection")
        )
        if context_projection:
            compact_payload["context_projection"] = context_projection

        version = self._normalize_optional_string(payload.get("version")) or self._normalize_optional_string(
            imprint_dict.get("version")
        )
        if version:
            compact_payload["version"] = version

        content = payload.get("content", imprint_dict.get("content"))
        asset_contract = payload.get("asset_contract", imprint_dict.get("asset_contract"))
        if isinstance(asset_contract, dict):
            compact_payload["asset_contract"] = asset_contract

        if isinstance(content, str):
            self._apply_read_content_window(compact_payload, content)

        return compact_payload

    def _compact_batch_patch_success_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        compact_payload: dict[str, Any] = {
            "success": True,
            "operation": self._normalize_optional_string(payload.get("operation")) or "edit",
        }
        processor_id = self._resolve_compact_processor_id(payload)
        if processor_id:
            compact_payload["processor_id"] = processor_id
        for key in ("op", "dry_run", "count", "success_count", "failed_count"):
            if payload.get(key) is not None:
                compact_payload[key] = payload.get(key)

        compact_items: list[dict[str, Any]] = []
        for row in payload.get("items") or []:
            if not isinstance(row, dict):
                continue
            compact_row: dict[str, Any] = {
                "index": row.get("index"),
                "path": self._normalize_optional_string(row.get("path")),
                "success": bool(row.get("success")),
            }
            result = row.get("result")
            if isinstance(result, dict):
                version = self._normalize_optional_string(result.get("version"))
                if not version and isinstance(result.get("receipt"), dict):
                    version = self._normalize_optional_string(result["receipt"].get("new_version"))
                if version:
                    compact_row["version"] = version
                mutation_diff = result.get("mutation_diff")
                if isinstance(mutation_diff, dict):
                    compact_row["mutation_diff"] = self._compact_mutation_diff(mutation_diff)
            error = row.get("error")
            if isinstance(error, dict):
                compact_row["error"] = error
            elif row.get("error_code") or row.get("error_message"):
                compact_row["error"] = {
                    "code": row.get("error_code"),
                    "message": row.get("error_message"),
                }
            compact_items.append({key: value for key, value in compact_row.items() if value is not None})
        compact_payload["items"] = compact_items
        return compact_payload

    def _compact_bulk_success_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        compact_payload: dict[str, Any] = {
            "success": True,
            "operation": "bulk",
        }
        processor_id = self._resolve_compact_processor_id(payload)
        if processor_id:
            compact_payload["processor_id"] = processor_id
        for key in ("op", "dry_run", "count", "success_count", "failed_count", "deleted_count", "requested_count"):
            if payload.get(key) is not None:
                compact_payload[key] = payload.get(key)
        deleted_paths = payload.get("deleted_paths")
        if isinstance(deleted_paths, list):
            public_paths = [str(item) for item in deleted_paths if self._normalize_optional_string(item)]
            if public_paths:
                compact_payload["deleted_paths"] = public_paths

        compact_items: list[dict[str, Any]] = []
        raw_items = payload.get("items")
        if isinstance(raw_items, list):
            for row in raw_items:
                if not isinstance(row, dict):
                    continue
                compact_row: dict[str, Any] = {
                    "index": row.get("index"),
                    "success": bool(row.get("success")),
                }
                result = row.get("result")
                if isinstance(result, dict):
                    if bool(payload.get("dry_run")):
                        would_delete = result.get("would_delete")
                        if isinstance(would_delete, dict):
                            compact_row["would_delete"] = {
                                key: value for key, value in would_delete.items() if value is not None
                            }
                    else:
                        path = self._normalize_optional_string(result.get("path")) or self._normalize_optional_string(
                            result.get("deleted_path")
                        )
                        if path:
                            compact_row["path"] = path
                    mutation_diff = result.get("mutation_diff")
                    if isinstance(mutation_diff, dict):
                        compact_row["mutation_diff"] = self._compact_mutation_diff(mutation_diff)
                error = row.get("error")
                if isinstance(error, dict):
                    compact_row["error"] = error
                elif row.get("error_code") or row.get("error_message"):
                    compact_row["error"] = {
                        "code": row.get("error_code"),
                        "message": row.get("error_message"),
                    }
                compact_items.append({key: value for key, value in compact_row.items() if value is not None})
        compact_payload["items"] = compact_items
        return compact_payload

    def _compact_delete_success_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        compact_payload: dict[str, Any] = {"success": True}
        operation = self._normalize_optional_string(payload.get("operation")) or "delete"
        compact_payload["operation"] = operation
        processor_id = self._resolve_compact_processor_id(payload)
        if processor_id:
            compact_payload["processor_id"] = processor_id

        if bool(payload.get("dry_run")):
            compact_payload["dry_run"] = True
            would_delete = payload.get("would_delete")
            if isinstance(would_delete, dict):
                compact_payload["would_delete"] = {k: v for k, v in would_delete.items() if v is not None}
            else:
                fallback_path = (
                    self._normalize_optional_string(payload.get("deleted_path"))
                    or self._normalize_optional_string(payload.get("path"))
                )
                if fallback_path:
                    compact_payload["would_delete"] = {"path": fallback_path}
                    if "recursive" in payload:
                        compact_payload["would_delete"]["recursive"] = bool(payload.get("recursive"))
        else:
            path = self._normalize_optional_string(payload.get("deleted_path")) or self._normalize_optional_string(payload.get("path"))
            if path:
                compact_payload["path"] = path
            if isinstance(payload.get("deleted_count"), int):
                compact_payload["deleted_count"] = payload["deleted_count"]
            if isinstance(payload.get("requested_count"), int):
                compact_payload["requested_count"] = payload["requested_count"]
            deleted_paths = payload.get("deleted_paths")
            if isinstance(deleted_paths, list):
                public_paths = [str(item) for item in deleted_paths if self._normalize_optional_string(item)]
                if public_paths:
                    compact_payload["deleted_paths"] = public_paths
        mutation_diff = payload.get("mutation_diff")
        if isinstance(mutation_diff, dict):
            compact_payload["mutation_diff"] = self._compact_mutation_diff(mutation_diff)
        return compact_payload

    def _compact_context_projection_success_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        # context_projection는 단건이어도 리스트 형태를 유지해 호출 패턴을 고정한다.
        compact_payload: dict[str, Any] = {"success": True}
        operation = self._normalize_optional_string(payload.get("operation")) or "context_projection"
        compact_payload["operation"] = operation
        processor_id = self._resolve_compact_processor_id(payload)
        if processor_id:
            compact_payload["processor_id"] = processor_id
        if bool(payload.get("dry_run")):
            compact_payload["dry_run"] = True

        items = payload.get("items")
        if not isinstance(items, list):
            return payload

        compact_items: list[dict[str, Any]] = []
        for row in items:
            if not isinstance(row, dict):
                continue
            compact_row = {
                "path": self._normalize_optional_string(row.get("path")),
                "ok": bool(row.get("ok", True)),
                "status": row.get("status"),
                "target_type": self._normalize_optional_string(row.get("target_type")),
                "changed": bool(row.get("changed")),
                "before_context_projection": row.get("before_context_projection"),
                "after_context_projection": row.get("after_context_projection"),
            }
            row_version = self._normalize_optional_string(row.get("version"))
            if (
                bool(row.get("ok", True))
                and row.get("status") in {"updated", "unchanged"}
                and row_version
            ):
                compact_row["version"] = row_version
            for key in ("selector", "expanded_from", "descendant_count", "warning", "next_action", "did_you_mean"):
                if row.get(key) is not None:
                    compact_row[key] = row.get(key)
            error = row.get("error")
            if isinstance(error, dict):
                compact_row["error"] = error
            elif row.get("error_code") or row.get("error_message"):
                compact_row["error"] = {
                    "code": row.get("error_code"),
                    "message": row.get("error_message"),
                }
            mutation_diff = row.get("mutation_diff")
            if isinstance(mutation_diff, dict):
                compact_row["mutation_diff"] = self._compact_mutation_diff(mutation_diff)
            compact_items.append({k: v for k, v in compact_row.items() if v is not None})

        for key in ("atomic", "execution_mode", "status", "affected_count", "changed_count", "unchanged_count", "failed_count", "targets", "projection_summary", "truth", "search_projection"):
            if payload.get(key) is not None:
                compact_payload[key] = payload.get(key)
        mutation_diff = payload.get("mutation_diff")
        if isinstance(mutation_diff, dict):
            compact_payload["mutation_diff"] = self._compact_mutation_diff(mutation_diff)
        compact_payload["items"] = compact_items
        return compact_payload

    def _ok(self, payload: dict[str, Any]) -> dict[str, Any]:
        body: dict[str, Any] = {"success": True}
        if isinstance(payload, dict):
            body.update(payload)

        # Flatten contract: remove redundant wrappers/noise.
        body["success"] = True
        body.pop("ok", None)
        body.pop("data", None)
        body.pop("meta", None)

        # Mutation reasons belong to the append-only audit/revision ledger, not the
        # public success surface. Echoing them duplicates caller input and can be
        # misclassified by UI/output-budget projection layers.
        if str(getattr(self, "_active_action", "") or "").strip().lower() in {
            "corpus_write",
            "corpus_edit",
            "corpus_move",
            "corpus_delete",
            "corpus_context_projection",
        }:
            body.pop("reason", None)

        # On success, null error fields are omitted.
        if body.get("error") is None:
            body.pop("error", None)
        if body.get("error_code") is None:
            body.pop("error_code", None)
        if body.get("error_message") is None:
            body.pop("error_message", None)

        preferences = self._resolve_response_preferences()
        self._apply_response_preferences(body, preferences)
        if self._is_unified_tool_request():
            self._strip_none_fields_in_place(body)
        if preferences.get("response_mode") == "compact":
            body = self._compact_success_payload(body)
        active_action = str(getattr(self, "_active_action", "") or "").strip().lower()
        if active_action == "corpus_read":
            body = self._project_read_success_fields(
                body,
                apply_content_window=preferences.get("response_mode") != "compact",
            )
        elif active_action == "corpus_audit":
            body = self._project_audit_success_fields(body)
        if self._is_unified_tool_request():
            self._strip_none_fields_in_place(body)

        if preferences.get("include_open", True):
            open_hint = self._build_open_hint(body)
            if open_hint is not None:
                body["open"] = open_hint
        else:
            body.pop("open", None)
        return body

    def _build_open_hint(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        explicit = self._normalize_open_hint(payload.get("open"))
        if explicit is not None:
            return explicit

        processor_id = self._normalize_optional_string(payload.get("processor_id"))
        if not processor_id and isinstance(payload.get("receipt"), dict):
            processor_id = self._normalize_optional_string(payload["receipt"].get("processor_id"))
        if not processor_id:
            processor_id = self._normalize_optional_string(getattr(self, "_active_processor_id", None))

        focus_path = self._extract_focus_path_for_open(payload)
        if not focus_path and isinstance(getattr(self, "_active_args", None), dict):
            focus_path = self._extract_focus_path_for_open(getattr(self, "_active_args"))

        state: dict[str, Any] = {"view_mode": "graph" if processor_id else "dashboard"}
        if processor_id:
            state["processor_id"] = processor_id
        if focus_path:
            state["focus_path"] = focus_path

        return {
            "slot": "corpus",
            "title": "Corpus",
            "state": state,
        }

    def _normalize_open_hint(self, raw_open: Any) -> dict[str, Any] | None:
        if not isinstance(raw_open, dict):
            return None

        slot = self._normalize_optional_string(raw_open.get("slot"))
        if slot and slot != "corpus":
            return None

        state_raw = raw_open.get("state")
        state = dict(state_raw) if isinstance(state_raw, dict) else {}
        processor_id = self._normalize_optional_string(state.get("processor_id"))
        focus_path = self._coerce_open_path(state.get("focus_path"))
        view_mode = self._normalize_optional_string(state.get("view_mode"))
        if view_mode not in {"graph", "list", "document", "dashboard"}:
            view_mode = "graph" if processor_id else "dashboard"

        normalized_state: dict[str, Any] = {"view_mode": view_mode}
        if processor_id:
            normalized_state["processor_id"] = processor_id
        if focus_path:
            normalized_state["focus_path"] = focus_path

        title = self._normalize_optional_string(raw_open.get("title")) or "Corpus"
        return {
            "slot": "corpus",
            "title": title,
            "state": normalized_state,
        }

    def _extract_focus_path_for_open(self, payload: dict[str, Any]) -> str | None:
        direct_keys = (
            "focus_path",
            "path",
            "new_path",
            "target_path",
            "source_path",
            "deleted_path",
            "path_prefix",
        )
        for key in direct_keys:
            normalized = self._coerce_open_path(payload.get(key))
            if normalized:
                return normalized

        receipt = payload.get("receipt")
        if isinstance(receipt, dict):
            normalized = self._coerce_open_path(receipt.get("path"))
            if normalized:
                return normalized

        imprint = payload.get("imprint")
        if isinstance(imprint, dict):
            normalized = self._coerce_open_path(imprint.get("path"))
            if normalized:
                return normalized

        items = payload.get("items")
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                normalized = self._coerce_open_path(item.get("path"))
                if normalized:
                    return normalized
                nested_imprint = item.get("imprint")
                if isinstance(nested_imprint, dict):
                    nested_path = self._coerce_open_path(nested_imprint.get("path"))
                    if nested_path:
                        return nested_path
        return None

    def _coerce_open_path(self, value: Any) -> str | None:
        text = self._normalize_optional_string(value)
        if not text:
            return None
        normalized = self._normalize_vfs_path(text)
        if normalized in {"", "/"}:
            return None
        return normalized

    def _asset_contract_error(self, exc: Exception) -> dict[str, Any]:
        """Project strict Asset Contract failures as a correction-ready tool error."""

        hint = getattr(exc, "hint", None)
        details = getattr(exc, "details", None)
        return self._error(
            str(exc),
            "invalid_asset_contract",
            hint=hint if isinstance(hint, str) else None,
            details=details if isinstance(details, dict) else None,
        )

    def _error(
        self,
        message: str,
        code: str,
        *,
        hint: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        error_code = self._to_error_code(code)
        error_obj: dict[str, Any] = {
            "code": error_code,
            "message": str(message),
        }
        if hint is not None:
            error_obj["hint"] = hint
        if details is not None:
            error_obj["details"] = details

        return {
            "success": False,
            "error": error_obj,
        }
