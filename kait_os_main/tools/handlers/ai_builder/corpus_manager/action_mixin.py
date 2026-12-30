from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.core.common.uuid_utils import coerce_uuid
from kait_os_main.core.corpus.command_service import (
    CorpusCommandService,
    CorpusVersionMismatchError,
)

from kait_os_main.core.corpus.vfs_identity import (
    CorpusVfsIdentityError,
    canonicalize_create_vfs_identity,
    canonicalize_update_vfs_identity,
)
from kait_os_main.core.corpus.asset_contract import (
    AssetContractError,
    project_asset_contract,
)
from kait_os_main.core.corpus.projection_reconciliation import (
    complete_corpus_projection_work_by_scope,
    mark_corpus_projection_work_completed,
    mark_corpus_projection_work_failed,
)
from kait_os_main.core.corpus.context_projection import (
    CONTEXT_PROJECTION_CONTENT,
    CONTEXT_PROJECTION_INDEX,
    coerce_context_projection,
    coerce_projection_scope,
    context_projection_matches_scope,
    normalize_context_projection,
)
from kait_os_main.crud.corpus import crud_corpus
from kait_os_main.schemas.corpus import NeuralImprintCreate, NeuralImprintUpdate

from .constants import KIND_TO_IMPRINT_TYPE, VALID_KINDS

logger = logging.getLogger(__name__)


class CorpusManagerActionMixin:
    _HYGIENE_MAX_WARNINGS = 3
    _HYGIENE_MAX_CANDIDATES = 3
    _HYGIENE_COMMON_TOKENS = {
        "a",
        "an",
        "and",
        "as",
        "contract",
        "fix",
        "for",
        "implementation",
        "memory",
        "of",
        "patch",
        "pattern",
        "the",
        "tool",
    }
    _HYGIENE_DATE_RE = re.compile(r"(?:^|[_-])20\d{2}[_-]\d{2}[_-]\d{2}(?=\D|$)")
    _HYGIENE_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
    _PROJECTION_GUIDANCE_RE = re.compile(
        r"\b(always|never|must|before|after|when using|tool|routing|ssot|owner|verify|safety|default|guideline|policy|invariant|operating|metacognitive)\b"
        r"|(?:항상|절대|해야|하지 말|도구|라우팅|검증|기본|가이드|불변|운영|메타인지)",
        re.IGNORECASE,
    )
    _WRITE_DEFAULT_PROJECTION_CONFIG_KEY = "write_default_context_projection"
    _WRITE_DEFAULT_PROJECTION_REQUIRE_EXPLICIT = "require_explicit"

    def _resolve_write_default_context_projection(self, processor: Any) -> str:
        """Resolve omitted projection for a new write from processor-scoped policy."""
        processor_config = getattr(processor, "config", None)
        corpus_config = (
            processor_config.get("corpus_filter")
            if isinstance(processor_config, dict)
            else None
        )
        raw_value = (
            corpus_config.get(self._WRITE_DEFAULT_PROJECTION_CONFIG_KEY)
            if isinstance(corpus_config, dict)
            else None
        )
        if raw_value is None:
            return CONTEXT_PROJECTION_INDEX
        normalized = str(raw_value).strip().lower()
        if normalized == self._WRITE_DEFAULT_PROJECTION_REQUIRE_EXPLICIT:
            return normalized
        projection = coerce_context_projection(raw_value)
        if projection is not None:
            return projection
        logger.warning(
            "Invalid processor.config.corpus_filter.%s=%r; using safe index fallback.",
            self._WRITE_DEFAULT_PROJECTION_CONFIG_KEY,
            raw_value,
        )
        return CONTEXT_PROJECTION_INDEX


    def _version_mismatch_error(self, exc: CorpusVersionMismatchError) -> dict[str, Any]:
        return self._error(
            str(exc),
            exc.code,
            hint=exc.recovery_hint,
            details=exc.details,
        )

    def _revision_after_state_from_preview(
        self,
        *,
        before_state: dict[str, Any] | None,
        preview: dict[str, Any],
        update_data: dict[str, Any],
        embed_enabled: bool | None,
    ) -> dict[str, Any] | None:
        """Merge explicit prepared fields without treating compact omissions as deletion."""
        preview_state = self._capture_imprint_revision_state(preview)
        if before_state is None or preview_state is None:
            return preview_state
        after_state = dict(before_state)
        state_fields_by_update = {
            "name": ("name",),
            "content": ("content",),
            "context_projection": ("context_projection",),
            "node_type": ("node_type",),
            "imprint_type": ("imprint_type", "kind"),
            "imprint_metadata": ("imprint_metadata", "path", "is_dir", "kind"),
        }
        for update_field, state_fields in state_fields_by_update.items():
            if update_field not in update_data:
                continue
            for state_field in state_fields:
                after_state[state_field] = preview_state.get(state_field)
        if embed_enabled is not None:
            after_state["embed_enabled"] = preview_state.get("embed_enabled")
        return after_state


    def _hygiene_normalize_text(self, value: Any) -> str:
        text = str(value or "").lower()
        text = self._HYGIENE_DATE_RE.sub(" ", text)
        return re.sub(r"[^a-z0-9]+", " ", text).strip()

    def _hygiene_tokens(self, value: Any) -> set[str]:
        normalized = self._hygiene_normalize_text(value)
        return {
            token
            for token in self._HYGIENE_TOKEN_RE.findall(normalized)
            if len(token) >= 3 and token not in self._HYGIENE_COMMON_TOKENS
        }

    def _hygiene_first_heading(self, content: Any) -> str | None:
        if not isinstance(content, str):
            return None
        for line in content.splitlines()[:20]:
            stripped = line.strip()
            if stripped.startswith("#"):
                heading = stripped.lstrip("#").strip()
                if heading:
                    return heading
        return None

    def _hygiene_path_stem(self, path: Any) -> str:
        text = str(path or "")
        try:
            stem = Path(text).name
        except Exception:
            stem = text.rsplit("/", 1)[-1]
        if "." in stem:
            stem = stem.rsplit(".", 1)[0]
        return self._hygiene_normalize_text(stem)

    def _hygiene_jaccard(self, left: set[str], right: set[str]) -> float:
        if not left or not right:
            return 0.0
        return len(left & right) / len(left | right)

    def _build_projection_placement_warning(self, *, content: str | None, context_projection: Any) -> dict[str, Any] | None:
        projection = normalize_context_projection(context_projection)
        if projection != CONTEXT_PROJECTION_INDEX or not isinstance(content, str):
            return None
        preview = content[:4000]
        matches = sorted({str(match.group(0)).lower() for match in self._PROJECTION_GUIDANCE_RE.finditer(preview)})
        if len(matches) < 2:
            return None
        return {
            "type": "projection_cognitive_placement",
            "severity": "info",
            "message": "This index entry looks like operating guidance. If it should affect future reasoning before search, compact/promote an always-on content spine and keep the long body as index/none.",
            "signals": matches[:8],
        }

    def _build_corpus_hygiene(
        self,
        *,
        target_path: str,
        content: str | None,
        existing: Any,
        path_index: dict[str, Any],
        context_projection: Any = None,
    ) -> dict[str, Any] | None:
        warnings: list[dict[str, Any]] = []
        projection_warning = self._build_projection_placement_warning(
            content=content,
            context_projection=context_projection,
        )
        if projection_warning is not None:
            warnings.append(projection_warning)

        if existing is None:
            target_tokens = self._hygiene_tokens(self._hygiene_path_stem(target_path))
            heading = self._hygiene_first_heading(content)
            if heading:
                target_tokens |= self._hygiene_tokens(heading)

            if target_tokens:
                target_folder = target_path.rsplit("/", 1)[0] if "/" in target_path else ""
                target_kind = target_path.split("/", 2)[1] if target_path.startswith("/") and len(target_path.split("/")) > 1 else None
                candidates: list[dict[str, Any]] = []
                for candidate_path, imprint in path_index.items():
                    if candidate_path == target_path or not isinstance(candidate_path, str):
                        continue
                    if target_kind and not candidate_path.startswith(f"/{target_kind}/"):
                        continue
                    candidate_folder = candidate_path.rsplit("/", 1)[0] if "/" in candidate_path else ""
                    same_folder = candidate_folder == target_folder
                    if not same_folder and len(candidates) >= self._HYGIENE_MAX_CANDIDATES * 4:
                        continue
                    candidate_tokens = self._hygiene_tokens(self._hygiene_path_stem(candidate_path))
                    candidate_heading = self._hygiene_first_heading(getattr(imprint, "content", None))
                    if candidate_heading:
                        candidate_tokens |= self._hygiene_tokens(candidate_heading)
                    score = self._hygiene_jaccard(target_tokens, candidate_tokens)
                    if same_folder and score >= 0.42:
                        reason = "similar path/heading in same folder"
                    elif score >= 0.62:
                        reason = "similar path/heading tokens"
                    else:
                        continue
                    candidates.append({"path": candidate_path, "score": round(score, 3), "reason": reason})

                if candidates:
                    candidates.sort(key=lambda item: (-float(item.get("score", 0.0)), str(item.get("path") or "")))
                    warnings.append(
                        {
                            "type": "possible_duplicate",
                            "severity": "info",
                            "message": "Similar corpus entry exists; patch/update the existing owner entry if this is not a distinct durable fact.",
                            "candidates": candidates[: self._HYGIENE_MAX_CANDIDATES],
                        }
                    )

        if not warnings:
            return None
        return {"status": "checked", "warnings": warnings[: self._HYGIENE_MAX_WARNINGS]}

    async def _write(self, args: dict[str, Any], db, user_id: UUID, processor) -> dict[str, Any]:
        processor_id = processor.processor_id
        raw_path = self._extract_path_arg(args, for_new_path=False)
        if raw_path is None:
            return self._error(
                "path는 필수입니다.",
                "missing_path",
                hint="`path` 또는 `source_path`에 VFS 경로를 지정하세요. 예: /knowledge/policies/payment.md",
            )

        resolved = self._resolve_imprint_type(kind=args.get("kind"), imprint_type=args.get("imprint_type"))
        if resolved[2]:
            return self._error(resolved[2], "invalid_kind")
        requested_kind = resolved[1]

        path_info = self._parse_vfs_target_path(raw_path, default_kind=requested_kind)
        if path_info["error"]:
            return self._error(path_info["error"], "invalid_path")

        target_path = path_info["path"]
        path_kind = path_info["kind"]
        parent_path = path_info["parent_path"]
        leaf_name = path_info["leaf_name"]
        path_is_dir_hint = path_info["is_dir_hint"]

        if ("kind" in args or "imprint_type" in args) and path_kind != requested_kind:
            return self._error(
                f"path 루트('{path_kind}')와 kind('{requested_kind}')가 일치하지 않습니다.",
                "kind_path_mismatch",
            )

        is_dir, bool_err = self._parse_bool(args.get("is_dir"), default=path_is_dir_hint)
        if bool_err:
            return self._error("is_dir는 boolean이어야 합니다.", "invalid_boolean")
        is_dir = bool(is_dir)

        create_parents, bool_err = self._parse_bool(args.get("create_parents"), default=True)
        if bool_err:
            return self._error("create_parents는 boolean이어야 합니다.", "invalid_boolean")
        create_parents = bool(create_parents)

        overwrite, bool_err = self._parse_bool(args.get("overwrite"), default=True)
        if bool_err:
            return self._error("overwrite는 boolean이어야 합니다.", "invalid_boolean")
        overwrite = bool(overwrite)

        projection_explicit = "context_projection" in args
        context_projection = None
        if projection_explicit:
            context_projection = coerce_context_projection(args.get("context_projection"))
            if context_projection is None:
                return self._error("context_projection은 content/index/none 중 하나여야 합니다.", "invalid_context_projection")

        auto_extract, bool_err = self._parse_bool(args.get("auto_extract"), default=True)
        if bool_err:
            return self._error("auto_extract는 boolean이어야 합니다.", "invalid_boolean")

        dry_run, bool_err = self._parse_bool(args.get("dry_run"), default=False)
        if bool_err:
            return self._error("dry_run은 boolean이어야 합니다.", "invalid_boolean")
        dry_run = bool(dry_run)

        default_embed = False if is_dir else True
        embed_enabled, bool_err = self._parse_bool(args.get("embed_enabled"), default=default_embed)
        if bool_err:
            return self._error("embed_enabled는 boolean이어야 합니다.", "invalid_boolean")

        content = args.get("content")
        if content is not None and not isinstance(content, str):
            return self._error("content는 string이어야 합니다.", "invalid_content_type")

        user_metadata = args.get("imprint_metadata") or {}
        if not isinstance(user_metadata, dict):
            return self._error("imprint_metadata는 object(dict)여야 합니다.", "invalid_metadata")

        expected_version = self._normalize_optional_string(args.get("expected_version"))
        reason = self._normalize_optional_string(args.get("reason"))

        all_imprints = await self._list_structured_imprints(
            db=db,
            user_id=user_id,
            processor_id=processor.processor_id,
        )
        path_index = self._build_path_index(all_imprints)
        existing = path_index.get(target_path)

        if not projection_explicit:
            if existing is not None:
                context_projection = normalize_context_projection(
                    getattr(existing, "context_projection", None),
                    is_on=getattr(existing, "is_on", None),
                )
            else:
                context_projection = self._resolve_write_default_context_projection(processor)
                if context_projection == self._WRITE_DEFAULT_PROJECTION_REQUIRE_EXPLICIT:
                    return self._error(
                        "이 프로세서는 신규 Corpus write에 context_projection 명시가 필요합니다.",
                        "context_projection_required",
                        hint="content, index, none 중 하나를 명시하세요. 불확실하면 index를 선택하세요.",
                        details={
                            "setting": "processor.config.corpus_filter.write_default_context_projection",
                            "mode": self._WRITE_DEFAULT_PROJECTION_REQUIRE_EXPLICIT,
                            "allowed_values": ["content", "index", "none"],
                        },
                    )

        parent_node, parent_err = await self._ensure_parent_folders(
            db=db,
            user_id=user_id,
            processor=processor,
            path_index=path_index,
            kind=path_kind,
            parent_path=parent_path,
            create_parents=create_parents,
            dry_run=dry_run,
        )
        if parent_err:
            return self._error(parent_err, "parent_folder_error")

        try:
            hygiene = self._build_corpus_hygiene(
                target_path=target_path,
                content=content,
                existing=existing,
                context_projection=context_projection,
                path_index=path_index,
            )
        except Exception as exc:  # pragma: no cover - hygiene must never block writes.
            logger.debug("Corpus hygiene check skipped: %s", exc)
            hygiene = {"status": "skipped", "reason": "check_failed"}
        if expected_version:
            ok, version_err = self._validate_expected_version(
                expected_version=expected_version,
                current_imprint=existing,
                not_found_code="path_not_found",
            )
            if not ok:
                return version_err

        imprint_type = KIND_TO_IMPRINT_TYPE.get(path_kind, "module")
        node_type = "folder" if is_dir else (args.get("node_type") or ("memory" if path_kind == "memory" else "concept"))

        metadata = dict(user_metadata)
        asset_contract_explicit = "asset_contract" in args or "asset_contract" in metadata
        if "asset_contract" in args:
            metadata["asset_contract"] = args.get("asset_contract")
        metadata["path"] = target_path
        metadata["folder"] = parent_path
        metadata["is_dir"] = is_dir
        metadata.setdefault("vfs", True)
        command_service = CorpusCommandService(db)
        canonicalization_now = datetime.now(UTC)

        if existing:
            if not overwrite:
                return self._error(f"이미 존재하는 path입니다: {target_path}", "path_exists")

            existing_is_dir = self._is_dir_imprint(existing)
            if existing_is_dir != is_dir:
                return self._error(
                    f"경로 타입 충돌: 기존은 {'folder' if existing_is_dir else 'file'}입니다.",
                    "path_type_conflict",
                )
            existing_node_type = (
                "folder"
                if is_dir
                else (args.get("node_type") or getattr(existing, "node_type", None) or ("memory" if path_kind == "memory" else "concept"))
            )

            update_data: dict[str, Any] = {}
            if projection_explicit:
                update_data["context_projection"] = context_projection
            if "kind" in args or "imprint_type" in args:
                update_data["imprint_type"] = imprint_type
            if "node_type" in args:
                update_data["node_type"] = existing_node_type
            if user_metadata or asset_contract_explicit:
                existing_metadata = dict(getattr(existing, "imprint_metadata", {}) or {})
                existing_metadata.update(metadata)
                update_data["imprint_metadata"] = existing_metadata
            if "content" in args:
                update_data["content"] = content
            previous_version = self._public_imprint_version(existing)
            before_state = self._capture_imprint_revision_state(existing)

            if dry_run:
                try:
                    prepared_update = command_service.prepare_update_data(
                        existing,
                        NeuralImprintUpdate(**update_data),
                        asset_contract_explicit=asset_contract_explicit,
                        now=canonicalization_now,
                    )
                    prepared_update = canonicalize_update_vfs_identity(existing, prepared_update)
                except AssetContractError as exc:
                    return self._asset_contract_error(exc)
                except CorpusVfsIdentityError as exc:
                    return self._error(
                        str(exc),
                        "invalid_vfs_identity",
                        hint="기존 경로의 내용 갱신은 path를 유지하고, 이름/경로 변경은 action=move를 사용하세요.",
                    )
                preview_update_data = prepared_update.model_dump(exclude_unset=True)
                preview = self._build_imprint_preview(
                    imprint=existing,
                    update_data=preview_update_data,
                    include_content=False,
                    include_content_preview=False,
                    embed_enabled=embed_enabled,
                )
                if "content" in preview_update_data:
                    preview["content"] = preview_update_data.get("content")
                preview_size_source = preview_update_data.get("content") if "content" in preview_update_data else getattr(existing, "content", "")
                receipt = self._build_mutation_receipt(
                    operation="update",
                    imprint_payload=preview,
                    new_version=None,
                    previous_version=previous_version,
                    size_bytes=self._compute_size_bytes(preview_size_source),
                    changed_fields=sorted(update_data.keys()),
                    dry_run=True,
                )
                after_state = self._revision_after_state_from_preview(
                    before_state=before_state,
                    preview=preview,
                    update_data=preview_update_data,
                    embed_enabled=embed_enabled,
                )
                mutation_diff = self._build_dry_run_mutation_diff(
                    operation="update",
                    before_state=before_state,
                    after_state=after_state,
                    actor_id=user_id,
                )
                receipt["mutation_diff"] = mutation_diff
                payload = {
                    "operation": "update",
                    "dry_run": True,
                    "receipt": receipt,
                    "mutation_diff": mutation_diff,
                    "would_change": sorted(update_data.keys()),
                }
                if hygiene:
                    payload["hygiene"] = hygiene
                return self._ok(payload)

            async def _prepare_updated(imprint) -> None:
                imprint.embed_enabled = bool(embed_enabled)
                imprint.embed_inherited = False
                self._append_audit_entry(
                    imprint=imprint,
                    action="write_update",
                    actor_id=user_id,
                    reason=reason,
                    changed_fields=sorted(changed_fields),
                )

            changed_fields = set(update_data.keys())
            changed_fields.add("embed_enabled")
            try:
                command_result = await command_service.update_imprint(
                    user_id=user_id,
                    processor_id=processor_id,
                    imprint_id=existing.imprint_id,
                    imprint_data=NeuralImprintUpdate(**update_data),
                    source_surface="tool",
                    actor_id=user_id,
                    operation="update",
                    before_state=before_state,
                    auto_extract=bool(auto_extract and not is_dir and "content" in update_data),
                    changed_fields=sorted(changed_fields),
                    change_reason=reason,
                    bulk_operation_id=args.get("_bulk_operation_id"),
                    request_id=getattr(self, "_active_request_id", None),
                    parent_id=parent_node.imprint_id if parent_node is not None else None,
                    replace_parent=True,
                    projection_imprint_ids=self._collect_parent_imprint_ids_from_path_index(
                        path_index,
                        parent_path=parent_path,
                        kind=path_kind,
                    ),
                    projection_reason="write_update",
                    before_revision=_prepare_updated,
                    asset_contract_explicit=asset_contract_explicit,
                    canonicalization_now=canonicalization_now,
                    expected_version=expected_version,
                )
            except CorpusVersionMismatchError as exc:
                return self._version_mismatch_error(exc)
            except AssetContractError as exc:
                return self._asset_contract_error(exc)
            except CorpusVfsIdentityError as exc:
                return self._error(
                    str(exc),
                    "invalid_vfs_identity",
                    hint="기존 경로의 내용 갱신은 path를 유지하고, 이름/경로 변경은 action=move를 사용하세요.",
                )
            if command_result is None:
                return self._error("코퍼스 항목 갱신에 실패했습니다.", "update_failed")
            updated = command_result.imprint
            mutation_diff = command_result.mutation_diff

            self._refresh_public_occ_version(updated)

            projection_imprint_ids = [
                updated.imprint_id,
                *self._collect_parent_imprint_ids_from_path_index(path_index, parent_path=parent_path, kind=path_kind),
            ]
            projection_work = getattr(command_result, "projection_work_items", None) or []
            await self._safe_db_commit(db, context="corpus_write_update_commit")
            imprint_payload = self._to_imprint_payload(
                updated,
                include_content=False,
                include_content_preview=False,
            )
            imprint_payload["path"] = target_path
            imprint_payload["folder"] = parent_path
            receipt = self._build_mutation_receipt(
                operation="update",
                imprint_payload=imprint_payload,
                new_version=imprint_payload.get("version"),
                previous_version=previous_version,
                size_bytes=self._compute_size_bytes(getattr(updated, "content", "")),
                changed_fields=sorted(changed_fields),
                dry_run=False,
            )
            search_projection_status = await self._refresh_corpus_search_projection_for_ids(
                db=db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_ids=projection_imprint_ids,
                work_items=projection_work,
            )
            receipt["mutation_diff"] = mutation_diff
            receipt["search_projection"] = search_projection_status
            await self._emit_corpus_sync_event(
                user_id=user_id,
                processor_id=processor.processor_id,
                action="updated",
                imprint_id=updated.imprint_id,
                path=imprint_payload.get("path"),
                extra={"operation": "update"},
            )
            return self._ok(
                {
                    "operation": "update",
                    "receipt": receipt,
                    "mutation_diff": mutation_diff,
                }
            )

        imprint_data = NeuralImprintCreate(
            processor_id=processor.processor_id,
            imprint_type=imprint_type,
            name=leaf_name,
            content=content,
            imprint_metadata=metadata,
            context_projection=context_projection,
            node_type=node_type,
        )

        if dry_run:
            try:
                prepared_create = command_service.prepare_create_data(
                    imprint_data,
                    now=canonicalization_now,
                )
                prepared_create = canonicalize_create_vfs_identity(prepared_create)
            except AssetContractError as exc:
                return self._asset_contract_error(exc)
            except CorpusVfsIdentityError as exc:
                return self._error(str(exc), "invalid_vfs_identity")
            preview = {
                "imprint_id": None,
                "processor_id": str(processor.processor_id),
                "name": leaf_name,
                "path": target_path,
                "folder": parent_path,
                "is_dir": is_dir,
                "kind": path_kind,
                "imprint_type": imprint_type,
                "node_type": node_type,
                "context_projection": context_projection,
                "embed_enabled": bool(embed_enabled),
                "embedding_status": "raw",
                "imprint_metadata": prepared_create.imprint_metadata,
                "version": None,
            }
            if not is_dir or "content" in args:
                preview["content"] = content
            receipt = self._build_mutation_receipt(
                operation="create",
                imprint_payload=preview,
                new_version=None,
                previous_version=None,
                size_bytes=self._compute_size_bytes(content),
                changed_fields=["content", "context_projection", "imprint_metadata", "name", "node_type", "path"],
                dry_run=True,
            )
            after_state = self._capture_imprint_revision_state(preview)
            mutation_diff = self._build_dry_run_mutation_diff(
                operation="create",
                before_state=None,
                after_state=after_state,
                actor_id=user_id,
            )
            receipt["mutation_diff"] = mutation_diff
            payload = {"operation": "create", "dry_run": True, "receipt": receipt, "mutation_diff": mutation_diff}
            if hygiene:
                payload["hygiene"] = hygiene
            return self._ok(payload)

        async def _prepare_created(imprint) -> None:
            imprint.embed_enabled = bool(embed_enabled)
            imprint.embed_inherited = False
            self._append_audit_entry(
                imprint=imprint,
                action="write_create",
                actor_id=user_id,
                reason=reason,
                changed_fields=["content", "context_projection", "imprint_metadata", "name", "node_type", "path"],
            )

        try:
            command_result = await command_service.create_imprint(
                user_id=user_id,
                processor_id=processor_id,
                imprint_data=imprint_data,
                source_surface="tool",
                actor_id=user_id,
                parent_id=parent_node.imprint_id if parent_node is not None else None,
                auto_extract=bool(auto_extract and not is_dir),
                changed_fields=["content", "context_projection", "imprint_metadata", "name", "node_type", "path"],
                change_reason=reason,
                bulk_operation_id=args.get("_bulk_operation_id"),
                request_id=getattr(self, "_active_request_id", None),
                projection_imprint_ids=self._collect_parent_imprint_ids_from_path_index(
                    path_index,
                    parent_path=parent_path,
                    kind=path_kind,
                ),
                projection_reason="write_create",
                before_revision=_prepare_created,
                canonicalization_now=canonicalization_now,
            )
        except AssetContractError as exc:
            return self._asset_contract_error(exc)
        except CorpusVfsIdentityError as exc:
            return self._error(str(exc), "invalid_vfs_identity")
        created = command_result.imprint
        mutation_diff = command_result.mutation_diff

        self._refresh_public_occ_version(created)

        projection_imprint_ids = [
            created.imprint_id,
            *self._collect_parent_imprint_ids_from_path_index(path_index, parent_path=parent_path, kind=path_kind),
        ]
        projection_work = getattr(command_result, "projection_work_items", None) or []
        await self._safe_db_commit(db, context="corpus_write_create_commit")
        imprint_payload = self._to_imprint_payload(
            created,
            include_content=False,
            include_content_preview=False,
        )
        receipt = self._build_mutation_receipt(
            operation="create",
            imprint_payload=imprint_payload,
            new_version=imprint_payload.get("version"),
            previous_version=None,
            size_bytes=self._compute_size_bytes(getattr(created, "content", "")),
            changed_fields=["content", "context_projection", "imprint_metadata", "name", "node_type", "path"],
            dry_run=False,
        )
        search_projection_status = await self._refresh_corpus_search_projection_for_ids(
            db=db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_ids=projection_imprint_ids,
            work_items=projection_work,
        )
        receipt["mutation_diff"] = mutation_diff
        receipt["search_projection"] = search_projection_status
        await self._emit_corpus_sync_event(
            user_id=user_id,
            processor_id=processor.processor_id,
            action="created",
            imprint_id=created.imprint_id,
            path=imprint_payload.get("path"),
            extra={"operation": "create"},
        )
        payload = {"operation": "create", "receipt": receipt, "mutation_diff": mutation_diff}
        if hygiene:
            payload["hygiene"] = hygiene
        return self._ok(payload)

    async def _list(self, args: dict[str, Any], db, user_id: UUID, processor) -> dict[str, Any]:
        args = self._normalize_options_aliases(dict(args or {}), "corpus_list")
        kind = (self._normalize_optional_string(args.get("kind")) or "all").lower()
        if kind not in VALID_KINDS:
            return self._error("kind는 knowledge/memory/all/other 중 하나여야 합니다.", "invalid_kind")

        limit_raw = args.get("limit", 200)
        if isinstance(limit_raw, str) and not limit_raw.strip():
            limit_raw = 200
        page_size_raw = args.get("page_size", limit_raw)
        if isinstance(page_size_raw, str) and not page_size_raw.strip():
            page_size_raw = limit_raw
        try:
            page_size = int(page_size_raw)
        except Exception:
            source_field = "page_size" if "page_size" in args else "limit"
            return self._error(
                "page_size(또는 limit)는 1~1000 범위의 정수여야 합니다.",
                "invalid_limit",
                hint="예: page_size=50",
                details={
                    "field": source_field,
                    "expected": "integer in [1, 1000]",
                    "received": page_size_raw,
                    "error_code": "INVALID_LIMIT",
                },
            )
        if page_size < 1 or page_size > 1000:
            source_field = "page_size" if "page_size" in args else "limit"
            return self._error(
                "page_size(또는 limit)는 1~1000 범위의 정수여야 합니다.",
                "invalid_limit",
                hint="예: page_size=50",
                details={
                    "field": source_field,
                    "expected": "integer in [1, 1000]",
                    "received": page_size,
                    "error_code": "INVALID_LIMIT",
                },
            )

        page_token = self._normalize_optional_string(args.get("page_token"))
        try:
            page_offset = int(page_token) if page_token else 0
        except Exception:
            return self._error("page_token은 0 이상의 정수 문자열이어야 합니다.", "invalid_page_token")
        if page_offset < 0:
            return self._error("page_token은 0 이상의 정수 문자열이어야 합니다.", "invalid_page_token")

        projection_scope_raw = self._normalize_optional_string(args.get("projection_scope"))
        projection_scope = "all"
        if projection_scope_raw:
            parsed_projection_scope = coerce_projection_scope(projection_scope_raw)
            if parsed_projection_scope is None:
                return self._error(
                    "projection_scope는 all/content/index/none/visible/hidden 중 하나여야 합니다.",
                    "invalid_projection_scope",
                )
            projection_scope = parsed_projection_scope

        include_dirs, bool_err = self._parse_bool(args.get("include_dirs"), default=True)
        if bool_err:
            return self._error("include_dirs는 boolean이어야 합니다.", "invalid_boolean")

        fuzzy, bool_err = self._parse_bool(args.get("fuzzy"), default=False)
        if bool_err:
            return self._error("fuzzy는 boolean이어야 합니다.", "invalid_boolean")

        recursive, bool_err = self._parse_bool(args.get("recursive"), default=True)
        if bool_err:
            return self._error("recursive는 boolean이어야 합니다.", "invalid_boolean")

        response_preferences = self._resolve_response_preferences()
        default_format = "compact" if response_preferences.get("response_mode") == "compact" else "json"
        output_format = str(args.get("format", default_format) or default_format).strip().lower()
        if output_format not in {"json", "compact"}:
            return self._error("format은 json 또는 compact만 허용됩니다.", "invalid_format")

        path_prefix_raw = self._normalize_optional_string(args.get("path_prefix"))
        path_prefix = self._normalize_vfs_path(path_prefix_raw) if path_prefix_raw else None
        if path_prefix in {"/", ""}:
            path_prefix = None

        field_names = self._parse_fields_arg(args.get("fields"), action="corpus_list")

        imprints = await self._list_structured_imprints(
            db=db,
            user_id=user_id,
            processor_id=processor.processor_id,
        )

        filtered: list[dict[str, Any]] = []
        for imprint in imprints:
            if self._is_tag_imprint(imprint):
                continue
            payload = self._to_imprint_payload(imprint, include_content=False)
            payload["asset_contract"] = project_asset_contract(
                payload.get("imprint_metadata")
            )
            if kind != "all" and payload["kind"] != kind:
                continue
            payload_projection = normalize_context_projection(payload.get("context_projection"), is_on=payload.get("is_on"))
            payload["context_projection"] = payload_projection
            if not context_projection_matches_scope(payload_projection, projection_scope):
                continue
            if not include_dirs and payload["is_dir"]:
                continue
            if path_prefix:
                if not self._path_is_within_root(payload["path"], path_prefix):
                    continue
                if not recursive and payload["path"] != path_prefix:
                    continue
            filtered.append(payload)

        filtered.sort(key=lambda x: (x["path"], x["name"].lower()))

        page_slice = filtered[page_offset : page_offset + page_size]
        has_more = (page_offset + page_size) < len(filtered)
        next_page_token = str(page_offset + page_size) if has_more else None

        did_you_mean: list[str] = []
        if path_prefix and not filtered:
            did_you_mean = self._suggest_paths(path_prefix, self._build_path_index(imprints), fuzzy=fuzzy, limit=5)

        if field_names:
            page_slice = [self._select_fields(item, field_names) for item in page_slice]

        if output_format == "compact":
            page_slice = [self._to_compact_item(item) for item in page_slice]

        knowledge_count = sum(1 for x in filtered if x["kind"] == "knowledge")
        memory_count = sum(1 for x in filtered if x["kind"] == "memory")
        other_count = sum(1 for x in filtered if x["kind"] == "other")
        content_count = sum(1 for x in filtered if x.get("context_projection") == "content")
        index_count = sum(1 for x in filtered if x.get("context_projection") == "index")
        none_count = sum(1 for x in filtered if x.get("context_projection") == "none")

        if response_preferences.get("response_mode") == "compact":
            compact_payload: dict[str, Any] = {
                "count": len(page_slice),
                "total_filtered": len(filtered),
                "next_page_token": next_page_token,
                "has_more": has_more,
                "format": output_format,
                "items": page_slice,
            }
            if page_token:
                compact_payload["page_token"] = page_token
            if kind != "all":
                compact_payload["kind_filter"] = kind
            if projection_scope != "all":
                compact_payload["projection_scope_filter"] = projection_scope
            if path_prefix:
                compact_payload["path_prefix"] = path_prefix
            if path_prefix and not recursive:
                compact_payload["recursive"] = False
            if did_you_mean:
                compact_payload["did_you_mean"] = did_you_mean
            return self._ok(compact_payload)

        return self._ok(
            {
                "processor_id": str(processor.processor_id),
                "kind_filter": kind,
                "projection_scope_filter": projection_scope,
                "count": len(page_slice),
                "total_filtered": len(filtered),
                "page_size": page_size,
                "page_token": page_token,
                "next_page_token": next_page_token,
                "has_more": has_more,
                "format": output_format,
                "path_prefix": path_prefix,
                "recursive": recursive,
                "did_you_mean": did_you_mean,
                "knowledge_count": knowledge_count,
                "memory_count": memory_count,
                "other_count": other_count,
                "content_count": content_count,
                "index_count": index_count,
                "none_count": none_count,
                "items": page_slice,
            }
        )

    def _build_read_payload_from_imprint(self, imprint: Any) -> dict[str, Any]:
        content = getattr(imprint, "content", "") or ""
        # Read has one public body owner: top-level content. The nested imprint
        # is metadata/detail only so full mode does not echo the same body twice.
        imprint_payload = self._to_imprint_payload(
            imprint,
            include_content=False,
            include_content_preview=False,
        )
        imprint_metadata = imprint_payload.get("imprint_metadata")
        asset_contract = project_asset_contract(
            imprint_metadata,
            include_references=True,
        )
        if isinstance(imprint_metadata, dict) and "asset_contract" in imprint_metadata:
            # Read has one public Asset Contract owner at the top level. Preserve
            # all other full imprint metadata without echoing the same contract.
            imprint_payload = dict(imprint_payload)
            public_metadata = dict(imprint_metadata)
            public_metadata.pop("asset_contract", None)
            imprint_payload["imprint_metadata"] = public_metadata
        return {
            "imprint": imprint_payload,
            # include_imprint=none이어도 핵심 read 결과는 남긴다.
            "path": imprint_payload.get("path"),
            "kind": imprint_payload.get("kind"),
            "context_projection": imprint_payload.get("context_projection"),
            "version": imprint_payload.get("version"),
            "asset_contract": asset_contract,
            "content": content,
        }

    def _extract_read_paths(self, args: dict[str, Any]) -> tuple[list[str] | None, dict[str, Any] | None]:
        paths_arg = args.get("paths")
        if not isinstance(paths_arg, list):
            return None, None

        paths: list[str] = []
        for index, entry in enumerate(paths_arg):
            if isinstance(entry, dict):
                raw_path = self._extract_path_arg(entry, for_new_path=False)
                if raw_path is None:
                    return None, {
                        "message": f"paths[{index}]에는 path가 필요합니다.",
                        "code": "invalid_paths",
                        "hint": "paths 항목은 문자열 또는 {path: '...'} 객체여야 합니다.",
                        "details": {"index": index},
                    }
            else:
                raw_path = self._normalize_optional_string(entry)
                if raw_path is None:
                    return None, {
                        "message": f"paths[{index}]에는 비어있지 않은 path 문자열이 필요합니다.",
                        "code": "invalid_paths",
                        "hint": "paths 항목은 문자열 또는 {path: '...'} 객체여야 합니다.",
                        "details": {"index": index},
                    }
            paths.append(raw_path)
        return paths, None

    async def _read(self, args: dict[str, Any], db, user_id: UUID, processor) -> dict[str, Any]:
        read_paths, paths_error = self._extract_read_paths(args)
        if paths_error is not None:
            return self._error(
                paths_error["message"],
                paths_error["code"],
                hint=paths_error.get("hint"),
                details=paths_error.get("details"),
            )

        if read_paths is not None:
            items: list[dict[str, Any]] = []
            for index, raw_path in enumerate(read_paths):
                item_args = dict(args)
                item_args["path"] = raw_path
                item_args.pop("paths", None)
                imprint, err, code, error_data = await self._resolve_imprint_from_path_or_id(
                    args=item_args,
                    db=db,
                    user_id=user_id,
                    processor_id=processor.processor_id,
                )
                if err:
                    return self._error(
                        err,
                        code,
                        hint=self._build_path_hint_from_error_data(error_data),
                        details={"index": index, "path": raw_path, **(error_data or {})},
                    )
                items.append(self._build_read_payload_from_imprint(imprint))
            return self._ok({"count": len(items), "items": items})

        imprint, err, code, error_data = await self._resolve_imprint_from_path_or_id(
            args=args,
            db=db,
            user_id=user_id,
            processor_id=processor.processor_id,
        )
        if err:
            return self._error(
                err,
                code,
                hint=self._build_path_hint_from_error_data(error_data),
                details=error_data,
            )

        return self._ok(self._build_read_payload_from_imprint(imprint))

    def _has_edit_batch_target(self, args: dict[str, Any]) -> bool:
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

        has_path_prefix = not self._is_blank_placeholder(args.get("path_prefix"))
        return has_paths or has_path_prefix

    async def _edit_many(self, args: dict[str, Any], db, user_id: UUID, processor) -> dict[str, Any]:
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

        raw_path = self._extract_path_arg(args, for_new_path=False)
        path_prefix_raw = self._normalize_optional_string(args.get("path_prefix"))
        has_path_prefix = path_prefix_raw is not None
        target_selector_count = sum(1 for present in (raw_path is not None, has_paths, has_path_prefix) if present)
        if target_selector_count != 1:
            return self._error(
                "action=patch에서는 path, path_prefix 또는 paths 중 하나만 지정해야 합니다.",
                "ambiguous_target" if target_selector_count > 1 else "missing_path",
                hint="단건은 path, 하위 전체는 path_prefix, 배치는 paths 중 하나를 사용하세요.",
                details={"exclusive_one_of": ["path", "path_prefix", "paths"]},
            )

        dry_run, bool_err = self._parse_bool(args.get("dry_run"), default=False)
        if bool_err:
            return self._error("dry_run은 boolean이어야 합니다.", "invalid_boolean")
        dry_run = bool(dry_run)

        all_imprints = await self._list_structured_imprints(
            db=db,
            user_id=user_id,
            processor_id=processor.processor_id,
        )
        path_index = self._build_path_index(all_imprints)

        global_expected_version = self._normalize_optional_string(args.get("expected_version"))
        targets: list[dict[str, Any]] = []
        if has_paths and isinstance(paths_arg, list):
            for index, entry in enumerate(paths_arg):
                expected_version: str | None = None
                if isinstance(entry, dict):
                    raw_target_path = self._extract_path_arg(entry, for_new_path=False)
                    if raw_target_path is None:
                        return self._error(
                            f"paths[{index}]에는 path가 필요합니다.",
                            "invalid_paths",
                            hint="paths 항목은 문자열 또는 {path: '...'} 객체여야 합니다.",
                            details={"index": index},
                        )
                    expected_version = self._normalize_optional_string(entry.get("expected_version"))
                else:
                    raw_target_path = self._normalize_optional_string(entry)
                    if not raw_target_path:
                        return self._error(
                            f"paths[{index}]에는 비어있지 않은 path 문자열이 필요합니다.",
                            "invalid_paths",
                            hint="paths 항목은 문자열 또는 {path: '...'} 객체여야 합니다.",
                            details={"index": index},
                        )
                targets.append({
                    "raw_path": raw_target_path,
                    "expected_version": expected_version or global_expected_version,
                })
        elif has_path_prefix:
            path_prefix = self._normalize_vfs_path(path_prefix_raw)
            if path_prefix in {"", "/"}:
                return self._error(
                    "action=patch의 path_prefix에는 루트('/')만 지정할 수 없습니다.",
                    "invalid_path_prefix",
                    hint="예: path_prefix='/memory/personal'",
                    details={"path_prefix": path_prefix},
                )
            for path in sorted(path_index.keys()):
                if self._path_is_within_root(path, path_prefix):
                    targets.append({"raw_path": path, "expected_version": global_expected_version})
            if not targets:
                did_you_mean = self._suggest_paths(path_prefix, path_index, fuzzy=True)
                return self._error(
                    f"path_prefix로 매칭되는 코퍼스 항목이 없습니다: {path_prefix}",
                    "path_not_found",
                    hint=self._format_did_you_mean_hint(did_you_mean),
                    details={"path_prefix": path_prefix, "did_you_mean": did_you_mean},
                )

        rows: list[dict[str, Any]] = []
        success_count = 0
        failed_count = 0
        bulk_operation_id = uuid4()
        for index, target in enumerate(targets):
            item_args = dict(args)
            item_args.pop("paths", None)
            item_args.pop("path_prefix", None)
            item_args["path"] = target.get("raw_path")
            if target.get("expected_version"):
                item_args["expected_version"] = target.get("expected_version")
            item_args.setdefault("dry_run", dry_run)
            item_args.setdefault("_bulk_operation_id", bulk_operation_id)

            result = await self._edit(item_args, db, user_id, processor)
            row_ok = bool(result.get("ok") if "ok" in result else result.get("success"))
            if row_ok:
                success_count += 1
            else:
                failed_count += 1

            row: dict[str, Any] = {
                "index": index,
                "path": target.get("raw_path"),
                "success": row_ok,
            }
            if isinstance(result, dict):
                row_payload = dict(result)
                row_payload.pop("ok", None)
                row_payload.pop("success", None)
                row_payload.pop("data", None)
                row_payload.pop("meta", None)

                error_obj = row_payload.pop("error", None)
                error_code = row_payload.pop("error_code", None)
                error_message = row_payload.pop("error_message", None)

                if row_payload:
                    row["result"] = row_payload
                if error_obj is not None:
                    row["error"] = error_obj
                if error_code is not None:
                    row["error_code"] = error_code
                if error_message is not None:
                    row["error_message"] = error_message
            rows.append(row)

        return self._ok(
            {
                "operation": "edit",
                "op": "patch",
                "dry_run": dry_run,
                "bulk_operation_id": str(bulk_operation_id),
                "count": len(rows),
                "success_count": success_count,
                "failed_count": failed_count,
                "items": rows,
            }
        )

    async def _edit(self, args: dict[str, Any], db, user_id: UUID, processor) -> dict[str, Any]:
        if self._has_edit_batch_target(args):
            return await self._edit_many(args, db, user_id, processor)

        processor_id = processor.processor_id
        resolved = self._resolve_imprint_type(kind=args.get("kind"), imprint_type=args.get("imprint_type"))
        if resolved[2]:
            return self._error(resolved[2], "invalid_kind")
        requested_kind = resolved[1]

        dry_run, bool_err = self._parse_bool(args.get("dry_run"), default=False)
        if bool_err:
            return self._error("dry_run은 boolean이어야 합니다.", "invalid_boolean")
        dry_run = bool(dry_run)

        auto_extract, bool_err = self._parse_bool(args.get("auto_extract"), default=True)
        if bool_err:
            return self._error("auto_extract는 boolean이어야 합니다.", "invalid_boolean")

        create_parents, bool_err = self._parse_bool(args.get("create_parents"), default=True)
        if bool_err:
            return self._error("create_parents는 boolean이어야 합니다.", "invalid_boolean")
        create_parents = bool(create_parents)

        embed_enabled, bool_err = self._parse_bool(args.get("embed_enabled"), default=None)
        if bool_err:
            return self._error("embed_enabled는 boolean이어야 합니다.", "invalid_boolean")

        reason = self._normalize_optional_string(args.get("reason"))
        expected_version = self._normalize_optional_string(args.get("expected_version"))

        all_imprints = await self._list_structured_imprints(
            db=db,
            user_id=user_id,
            processor_id=processor.processor_id,
        )
        path_index = self._build_path_index(all_imprints)

        raw_path = self._extract_path_arg(args, for_new_path=False)
        imprint = None
        current_path = None
        current_kind = requested_kind
        current_path_info: dict[str, Any] | None = None

        if raw_path is not None:
            current_path_info = self._parse_vfs_target_path(raw_path, default_kind=requested_kind)
            if current_path_info["error"]:
                return self._error(current_path_info["error"], "invalid_path")

            current_path = current_path_info["path"]
            current_kind = current_path_info["kind"]

            if ("kind" in args or "imprint_type" in args) and current_kind != requested_kind:
                return self._error(
                    f"path 루트('{current_kind}')와 kind('{requested_kind}')가 일치하지 않습니다.",
                    "kind_path_mismatch",
                )

            imprint = path_index.get(current_path)
            if not imprint:
                did_you_mean = self._suggest_paths(current_path, path_index, fuzzy=True)
                return self._error(
                    f"path로 코퍼스 항목을 찾을 수 없습니다: {current_path}",
                    "path_not_found",
                    hint=self._format_did_you_mean_hint(did_you_mean),
                    details={"path": current_path, "did_you_mean": did_you_mean},
                )

        if imprint is None:
            imprint_id = coerce_uuid(args.get("imprint_id"))
            if imprint_id is None:
                return self._error(
                    "path 또는 imprint_id 중 하나는 필수입니다.",
                    "missing_path",
                    hint="`path`를 우선 사용하고, 레거시 호환이 필요하면 `imprint_id`를 사용하세요.",
                )
            imprint, err = await self._get_imprint_in_active_processor(
                db=db,
                user_id=user_id,
                processor_id=processor.processor_id,
                imprint_id=imprint_id,
            )
            if err:
                return self._error(err, "imprint_not_found")
            current_path = self._extract_vfs_path_from_imprint(imprint)
            current_path_info = self._parse_vfs_target_path(current_path, default_kind=requested_kind)
            current_kind = current_path_info["kind"]

        version_ok, version_error = self._validate_expected_version(
            expected_version=expected_version,
            current_imprint=imprint,
            not_found_code="path_not_found",
        )
        if not version_ok:
            return version_error

        current_is_dir = self._is_dir_imprint(imprint)
        new_path_raw = self._extract_path_arg(args, for_new_path=True)
        if new_path_raw is not None:
            new_path_info = self._parse_vfs_target_path(new_path_raw, default_kind=current_kind)
            if new_path_info["error"]:
                return self._error(new_path_info["error"], "invalid_new_path")
        else:
            new_path_info = dict(current_path_info or {})

        target_path = new_path_info["path"]
        target_kind = new_path_info["kind"]
        parent_path = new_path_info["parent_path"]
        leaf_name = new_path_info["leaf_name"]
        path_is_dir_hint = new_path_info["is_dir_hint"]

        if ("kind" in args or "imprint_type" in args) and target_kind != requested_kind:
            return self._error(
                f"new_path 루트('{target_kind}')와 kind('{requested_kind}')가 일치하지 않습니다.",
                "kind_path_mismatch",
            )

        if target_path != current_path:
            existing_target = path_index.get(target_path)
            if existing_target and existing_target.imprint_id != imprint.imprint_id:
                return self._error(f"new_path가 이미 존재합니다: {target_path}", "path_exists")

        is_dir, bool_err = self._parse_bool(args.get("is_dir"), default=path_is_dir_hint if new_path_raw else current_is_dir)
        if bool_err:
            return self._error("is_dir는 boolean이어야 합니다.", "invalid_boolean")
        is_dir = bool(is_dir)

        if current_is_dir != is_dir:
            return self._error(
                "기존 타입(folder/file)과 is_dir 값이 다릅니다. 타입 변경은 지원하지 않습니다.",
                "path_type_conflict",
            )

        user_metadata = args.get("imprint_metadata")
        if user_metadata is not None and not isinstance(user_metadata, dict):
            return self._error("imprint_metadata는 object(dict)여야 합니다.", "invalid_metadata")

        if "name" in args and str(args.get("name", "")).strip() != leaf_name:
            return self._error("name은 path의 마지막 세그먼트와 일치해야 합니다.", "name_path_mismatch")

        patch_result: dict[str, Any] | None = None
        patch_ops, patch_parse_error = self._normalize_patch_operations(args.get("patches"))
        if patch_parse_error:
            return self._error(
                patch_parse_error,
                "invalid_patches",
                hint=(
                    "patches는 [{op:'replace|append|insert_before|insert_after|remove', "
                    "target?:'...', content?:'...'}] 형식이어야 합니다."
                ),
            )

        requested_action_token = str(args.get("action") or "").strip().lower().replace("-", "_")
        if requested_action_token == "patch" and not any(
            (
                patch_ops is not None,
                "asset_contract" in args,
                "content" in args,
                not self._is_blank_placeholder(args.get("context_projection")),
            )
        ):
            return self._error(
                "action=patch에는 patches, asset_contract, content 또는 context_projection 중 하나가 필요합니다.",
                "missing_patch_mutation",
                hint="본문 수정은 patches/content, 자산 계약 수정은 asset_contract, 인지 배치는 context_projection을 사용하세요.",
            )

        parent_node, parent_err = await self._ensure_parent_folders(
            db=db,
            user_id=user_id,
            processor=processor,
            path_index=path_index,
            kind=target_kind,
            parent_path=parent_path,
            create_parents=create_parents,
            dry_run=dry_run,
        )
        if parent_err:
            return self._error(parent_err, "parent_folder_error")

        update_data: dict[str, Any] = {}
        identity_changed = target_path != current_path
        if identity_changed or "name" in args:
            update_data["name"] = leaf_name
        if identity_changed or "kind" in args or "imprint_type" in args:
            update_data["imprint_type"] = KIND_TO_IMPRINT_TYPE.get(target_kind, "module")
        if identity_changed or "node_type" in args:
            update_data["node_type"] = (
                "folder" if is_dir else (args.get("node_type") or imprint.node_type or "concept")
            )

        previous_metadata = dict(getattr(imprint, "imprint_metadata", {}) or {})
        metadata = dict(previous_metadata)
        asset_contract_explicit = "asset_contract" in args or (
            isinstance(user_metadata, dict) and "asset_contract" in user_metadata
        )
        if user_metadata:
            metadata.update(user_metadata)
        if "asset_contract" in args:
            metadata["asset_contract"] = args.get("asset_contract")
        if identity_changed:
            metadata["path"] = target_path
            metadata.pop("vfs_path", None)
            metadata["folder"] = parent_path
        else:
            # Unrelated metadata edits must preserve the durable locator exactly,
            # including legacy leading/trailing Unicode whitespace in the leaf.
            for identity_key in ("path", "vfs_path", "folder"):
                if identity_key in previous_metadata:
                    metadata[identity_key] = previous_metadata[identity_key]
                else:
                    metadata.pop(identity_key, None)
        metadata["is_dir"] = is_dir
        metadata.setdefault("vfs", True)
        metadata_changed = user_metadata is not None or target_path != current_path or asset_contract_explicit
        if metadata_changed:
            update_data["imprint_metadata"] = metadata
        command_service = CorpusCommandService(db)
        canonicalization_now = datetime.now(UTC)

        if "context_projection" in args:
            projection = coerce_context_projection(args.get("context_projection"))
            if projection is None:
                return self._error("context_projection은 content/index/none 중 하나여야 합니다.", "invalid_context_projection")
            update_data["context_projection"] = projection
        has_explicit_content_arg = "content" in args
        if patch_ops is not None and has_explicit_content_arg:
            return self._error(
                "content와 patches는 동시에 지정할 수 없습니다.",
                "content_patch_conflict",
                hint="전체 교체는 content, 부분 수정은 patches 중 하나만 사용하세요.",
            )

        if patch_ops is not None:
            current_content = getattr(imprint, "content", "") or ""
            patched_content, patch_items, patch_error = self._apply_content_patches(
                source_content=current_content,
                patches=patch_ops,
            )
            if patch_error is not None:
                return self._build_patch_target_not_found_response(patch_error)
            update_data["content"] = patched_content
            patch_result = {
                "count": len(patch_items),
                "items": patch_items,
            }

        elif "content" in args:
            content = args.get("content")
            if content is not None and not isinstance(content, str):
                return self._error("content는 string이어야 합니다.", "invalid_content_type")
            update_data["content"] = content
        previous_version = self._public_imprint_version(imprint)
        before_state = self._capture_imprint_revision_state(imprint)

        if dry_run:
            try:
                prepared_update = command_service.prepare_update_data(
                    imprint,
                    NeuralImprintUpdate(**update_data),
                    asset_contract_explicit=asset_contract_explicit,
                    now=canonicalization_now,
                )
                prepared_update = canonicalize_update_vfs_identity(imprint, prepared_update)
            except AssetContractError as exc:
                return self._asset_contract_error(exc)
            except CorpusVfsIdentityError as exc:
                return self._error(
                    str(exc),
                    "invalid_vfs_identity",
                    hint="기존 경로의 본문 수정은 path만 사용하고, 이름/경로 변경은 action=move를 사용하세요.",
                )
            preview_update_data = prepared_update.model_dump(exclude_unset=True)
            preview = self._build_imprint_preview(
                imprint=imprint,
                update_data=preview_update_data,
                include_content=False,
                include_content_preview=False,
                embed_enabled=embed_enabled,
            )
            if "content" in preview_update_data:
                preview["content"] = preview_update_data.get("content")
            preview_size_source = preview_update_data.get("content") if "content" in preview_update_data else getattr(imprint, "content", "")
            dry_run_fields = set(update_data.keys())
            if embed_enabled is not None:
                dry_run_fields.add("embed_enabled")
            receipt = self._build_mutation_receipt(
                operation="edit",
                imprint_payload=preview,
                new_version=None,
                previous_version=previous_version,
                size_bytes=self._compute_size_bytes(preview_size_source),
                changed_fields=sorted(dry_run_fields),
                dry_run=True,
            )
            after_state = self._revision_after_state_from_preview(
                before_state=before_state,
                preview=preview,
                update_data=preview_update_data,
                embed_enabled=embed_enabled,
            )
            mutation_diff = self._build_dry_run_mutation_diff(
                operation="edit",
                before_state=before_state,
                after_state=after_state,
                actor_id=user_id,
            )
            receipt["mutation_diff"] = mutation_diff
            return self._ok(
                {
                    "operation": "edit",
                    "dry_run": True,
                    "receipt": receipt,
                    "mutation_diff": mutation_diff,
                    "would_change": sorted(update_data.keys()),
                    "patch_result": patch_result,
                }
            )

        changed_fields = set(update_data.keys())
        if embed_enabled is not None:
            changed_fields.add("embed_enabled")

        async def _prepare_updated(imprint) -> None:
            if embed_enabled is not None:
                imprint.embed_enabled = bool(embed_enabled)
                imprint.embed_inherited = False
            self._append_audit_entry(
                imprint=imprint,
                action="edit",
                actor_id=user_id,
                reason=reason,
                changed_fields=sorted(changed_fields),
            )

        try:
            command_result = await command_service.update_imprint(
                user_id=user_id,
                processor_id=processor_id,
                imprint_id=imprint.imprint_id,
                imprint_data=NeuralImprintUpdate(**update_data),
                source_surface="tool",
                actor_id=user_id,
                operation="edit",
                before_state=before_state,
                auto_extract=bool(auto_extract and not is_dir and "content" in update_data),
                changed_fields=sorted(changed_fields),
                change_reason=reason,
                bulk_operation_id=args.get("_bulk_operation_id"),
                request_id=getattr(self, "_active_request_id", None),
                parent_id=parent_node.imprint_id if parent_node is not None else None,
                replace_parent=True,
                projection_imprint_ids=self._collect_parent_imprint_ids_from_path_index(
                    path_index,
                    parent_path=parent_path,
                    kind=target_kind,
                ),
                projection_reason="edit_update",
                before_revision=_prepare_updated,
                asset_contract_explicit=asset_contract_explicit,
                canonicalization_now=canonicalization_now,
                expected_version=expected_version,
            )
        except CorpusVersionMismatchError as exc:
            return self._version_mismatch_error(exc)
        except AssetContractError as exc:
            return self._asset_contract_error(exc)
        except CorpusVfsIdentityError as exc:
            return self._error(
                str(exc),
                "invalid_vfs_identity",
                hint="기존 경로의 본문 수정은 path만 사용하고, 이름/경로 변경은 action=move를 사용하세요.",
            )
        if command_result is None:
            return self._error("코퍼스 항목 수정에 실패했습니다.", "update_failed")
        updated = command_result.imprint
        mutation_diff = command_result.mutation_diff

        self._refresh_public_occ_version(updated)

        projection_imprint_ids = [
            updated.imprint_id,
            *self._collect_parent_imprint_ids_from_path_index(path_index, parent_path=parent_path, kind=target_kind),
        ]
        projection_work = getattr(command_result, "projection_work_items", None) or []
        await self._safe_db_commit(db, context="corpus_edit_update_commit")
        imprint_payload = self._to_imprint_payload(
            updated,
            include_content=False,
            include_content_preview=False,
        )
        imprint_payload["path"] = target_path
        imprint_payload["folder"] = parent_path
        receipt = self._build_mutation_receipt(
            operation="edit",
            imprint_payload=imprint_payload,
            new_version=imprint_payload.get("version"),
            previous_version=previous_version,
            size_bytes=self._compute_size_bytes(getattr(updated, "content", "")),
            changed_fields=sorted(changed_fields),
            dry_run=False,
        )
        search_projection_status = await self._refresh_corpus_search_projection_for_ids(
            db=db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_ids=projection_imprint_ids,
            work_items=projection_work,
        )
        receipt["mutation_diff"] = mutation_diff
        receipt["search_projection"] = search_projection_status
        await self._emit_corpus_sync_event(
            user_id=user_id,
            processor_id=processor.processor_id,
            action="updated",
            imprint_id=updated.imprint_id,
            path=imprint_payload.get("path"),
            extra={"operation": "edit"},
        )
        return self._ok({"operation": "edit", "receipt": receipt, "mutation_diff": mutation_diff, "patch_result": patch_result})

    async def _move(self, args: dict[str, Any], db, user_id: UUID, processor) -> dict[str, Any]:
        """Move or rename one VFS node within the same corpus kind.

        This is the first-class owner for corpus VFS path changes.  Content edits
        stay in `_edit`; filesystem moves stay in `file_ops`.  Folder moves update
        descendant VFS metadata so list/search/read surfaces keep one path SSOT.
        """
        processor_id = processor.processor_id
        resolved = self._resolve_imprint_type(kind=args.get("kind"), imprint_type=args.get("imprint_type"))
        if resolved[2]:
            return self._error(resolved[2], "invalid_kind")
        requested_kind = resolved[1]

        raw_path = self._extract_path_arg(args, for_new_path=False)
        if raw_path is None:
            return self._error(
                "action=move에는 path가 필수입니다.",
                "missing_path",
                hint="예: path='/knowledge/guide.md', new_path='/knowledge/archive/guide.md'",
            )

        raw_new_path = self._extract_path_arg(args, for_new_path=True)
        if raw_new_path is None:
            return self._error(
                "action=move에는 new_path가 필수입니다.",
                "missing_new_path",
                hint="예: new_path='/knowledge/archive/guide.md'",
            )

        dry_run, bool_err = self._parse_bool(args.get("dry_run"), default=False)
        if bool_err:
            return self._error("dry_run은 boolean이어야 합니다.", "invalid_boolean")
        dry_run = bool(dry_run)

        create_parents, bool_err = self._parse_bool(args.get("create_parents"), default=True)
        if bool_err:
            return self._error("create_parents는 boolean이어야 합니다.", "invalid_boolean")
        create_parents = bool(create_parents)

        reason = self._normalize_optional_string(args.get("reason"))
        expected_version = self._normalize_optional_string(args.get("expected_version"))

        all_imprints = await self._list_structured_imprints(
            db=db,
            user_id=user_id,
            processor_id=processor.processor_id,
        )
        path_index = self._build_path_index(all_imprints)

        source_path_info = self._parse_vfs_target_path(raw_path, default_kind=requested_kind)
        if source_path_info["error"]:
            return self._error(source_path_info["error"], "invalid_path")

        source_path = source_path_info["path"]
        source_kind = source_path_info["kind"]
        if ("kind" in args or "imprint_type" in args) and source_kind != requested_kind:
            return self._error(
                f"path 루트('{source_kind}')와 kind('{requested_kind}')가 일치하지 않습니다.",
                "kind_path_mismatch",
            )

        imprint, current_path, alias_candidates = self._resolve_path_index_entry(source_path, path_index)
        if not imprint:
            did_you_mean = alias_candidates or self._suggest_paths(source_path, path_index, fuzzy=True)
            return self._error(
                f"path로 코퍼스 항목을 찾을 수 없습니다: {source_path}",
                "path_not_found",
                hint=self._format_did_you_mean_hint(did_you_mean),
                details={"path": source_path, "did_you_mean": did_you_mean},
            )

        current_path_info = self._parse_vfs_target_path(current_path, default_kind=source_kind)
        if current_path_info["error"]:
            return self._error(current_path_info["error"], "invalid_path")
        current_kind = current_path_info["kind"]
        current_parent_path = current_path_info["parent_path"]
        current_is_dir = self._is_dir_imprint(imprint)

        version_ok, version_error = self._validate_expected_version(
            expected_version=expected_version,
            current_imprint=imprint,
            not_found_code="path_not_found",
        )
        if not version_ok:
            return version_error

        target_path_info = self._parse_vfs_target_path(raw_new_path, default_kind=current_kind)
        if target_path_info["error"]:
            return self._error(target_path_info["error"], "invalid_new_path")

        target_path = target_path_info["path"]
        target_kind = target_path_info["kind"]
        target_parent_path = target_path_info["parent_path"]
        if ("kind" in args or "imprint_type" in args) and target_kind != requested_kind:
            return self._error(
                f"new_path 루트('{target_kind}')와 kind('{requested_kind}')가 일치하지 않습니다.",
                "kind_path_mismatch",
            )
        if target_kind != current_kind:
            return self._error(
                "move는 knowledge/memory 루트(kind)를 변경하지 않습니다. 루트 변경은 새 항목 작성 후 기존 항목 삭제로 명시하세요.",
                "kind_path_mismatch",
                details={"source_kind": current_kind, "target_kind": target_kind},
            )
        if target_path_info.get("is_dir_hint") and not current_is_dir:
            return self._error(
                "파일 move의 new_path는 대상 파일명까지 포함해야 합니다. 폴더 경로처럼 끝나는 '/'는 사용할 수 없습니다.",
                "path_type_conflict",
                details={"new_path": raw_new_path},
            )

        if target_path == current_path:
            if expected_version:
                imprint_id = coerce_uuid(getattr(imprint, "imprint_id", None))
                if imprint_id is None:
                    return self._error("이동 대상의 imprint_id가 유효하지 않습니다.", "invalid_imprint")
                try:
                    imprint = await CorpusCommandService(db).assert_imprint_version(
                        user_id=user_id,
                        processor_id=processor_id,
                        imprint_id=imprint_id,
                        expected_version=expected_version,
                    )
                except CorpusVersionMismatchError as exc:
                    return self._version_mismatch_error(exc)
            payload = self._to_imprint_payload(imprint, include_content=False, include_content_preview=False)
            return self._ok(
                {
                    "operation": "move",
                    "path": current_path,
                    "old_path": current_path,
                    "new_path": target_path,
                    "changed": False,
                    "moved_descendants": 0,
                    "version": payload.get("version"),
                    "dry_run": dry_run,
                }
            )

        if current_is_dir and self._path_is_within_root(target_path, current_path):
            return self._error(
                "폴더를 자기 자신 또는 하위 경로로 이동할 수 없습니다.",
                "invalid_move_target",
                details={"path": current_path, "new_path": target_path},
            )

        root_id = coerce_uuid(getattr(imprint, "imprint_id", None))
        if root_id is None:
            return self._error("이동 대상의 imprint_id가 유효하지 않습니다.", "invalid_imprint")

        moved_imprints_by_id: dict[UUID, Any] = {root_id: imprint}
        old_paths_by_id: dict[UUID, str] = {root_id: current_path}
        if current_is_dir:
            edge_descendants = await self._collect_descendant_imprints(
                db=db,
                user_id=user_id,
                processor_id=processor_id,
                parent_id=root_id,
                active_only=False,
            )
            for candidate in edge_descendants:
                candidate_id = coerce_uuid(getattr(candidate, "imprint_id", None))
                if candidate_id is None or candidate_id == root_id or self._is_tag_imprint(candidate):
                    continue
                moved_imprints_by_id[candidate_id] = candidate
                old_paths_by_id[candidate_id] = self._extract_vfs_path_from_imprint(candidate)

            prefix = f"{current_path}/"
            for candidate_path, candidate in path_index.items():
                if not str(candidate_path).startswith(prefix):
                    continue
                candidate_id = coerce_uuid(getattr(candidate, "imprint_id", None))
                if candidate_id is None or candidate_id == root_id or self._is_tag_imprint(candidate):
                    continue
                moved_imprints_by_id[candidate_id] = candidate
                old_paths_by_id[candidate_id] = self._normalize_vfs_path(candidate_path)

        move_plans: list[dict[str, Any]] = []
        for imprint_id, moving_imprint in moved_imprints_by_id.items():
            old_path = self._normalize_vfs_path(old_paths_by_id.get(imprint_id) or self._extract_vfs_path_from_imprint(moving_imprint))
            if imprint_id == root_id:
                new_path = target_path
            else:
                prefix = f"{current_path}/"
                if not old_path.startswith(prefix):
                    return self._error(
                        "하위 항목 path가 이동 대상 폴더 하위에 있지 않아 안전하게 move할 수 없습니다.",
                        "descendant_path_inconsistent",
                        details={"path": current_path, "descendant_path": old_path},
                    )
                suffix = old_path[len(current_path) :]
                new_path = self._normalize_vfs_path(f"{target_path}{suffix}")

            new_parent = new_path.rsplit("/", 1)[0] if "/" in new_path.strip("/") else f"/{target_kind}"
            new_parent = self._normalize_vfs_path(new_parent)
            new_name = new_path.rsplit("/", 1)[-1]
            existing_name = str(getattr(moving_imprint, "name", "") or "")
            old_leaf = old_path.rsplit("/", 1)[-1]
            preserves_root_legacy_leaf = (
                imprint_id == root_id
                and old_leaf == new_name
                and existing_name != new_name
                and existing_name.strip() == new_name
            )
            if preserves_root_legacy_leaf:
                # The public locator is canonicalized, but a parent-only move must not
                # silently turn an unchanged legacy whitespace leaf into a rename.
                new_name = existing_name
                new_path = f"{new_parent.rstrip('/')}/{new_name}"
            is_dir = self._is_dir_imprint(moving_imprint)
            metadata = dict(getattr(moving_imprint, "imprint_metadata", {}) or {})
            metadata["path"] = new_path
            metadata["folder"] = new_parent
            metadata["is_dir"] = is_dir
            metadata.setdefault("vfs", True)

            changed_fields = {"imprint_metadata", "path"}
            if str(getattr(moving_imprint, "name", "") or "") != new_name:
                changed_fields.add("name")

            move_plans.append(
                {
                    "imprint_id": imprint_id,
                    "imprint": moving_imprint,
                    "old_path": old_path,
                    "new_path": new_path,
                    "new_name": new_name,
                    "metadata": metadata,
                    "is_dir": is_dir,
                    "changed_fields": sorted(changed_fields),
                }
            )

        root_plan = next(plan for plan in move_plans if plan["imprint_id"] == root_id)
        target_path = root_plan["new_path"]
        target_parent_path = root_plan["new_path"].rsplit("/", 1)[0] or f"/{target_kind}"

        seen_targets: dict[str, UUID] = {}
        for plan in move_plans:
            existing_owner = seen_targets.get(plan["new_path"])
            if existing_owner is not None and existing_owner != plan["imprint_id"]:
                return self._error(
                    f"move 대상 경로가 중복됩니다: {plan['new_path']}",
                    "move_conflict",
                    details={"new_path": plan["new_path"]},
                )
            seen_targets[plan["new_path"]] = plan["imprint_id"]

        validation_path_index = dict(path_index)
        _, parent_err = await self._ensure_parent_folders(
            db=db,
            user_id=user_id,
            processor=processor,
            path_index=validation_path_index,
            kind=target_kind,
            parent_path=target_parent_path,
            create_parents=create_parents,
            dry_run=True,
        )
        if parent_err:
            return self._error(parent_err, "parent_folder_error")

        moved_ids = {plan["imprint_id"] for plan in move_plans}
        for existing_path, existing_imprint in validation_path_index.items():
            existing_id = coerce_uuid(getattr(existing_imprint, "imprint_id", None))
            if existing_id in moved_ids:
                continue
            if existing_path in seen_targets:
                return self._error(
                    f"new_path가 이미 존재합니다: {existing_path}",
                    "path_exists",
                    details={"new_path": existing_path},
                )

        move_plans.sort(key=lambda plan: plan["new_path"].count("/"))
        before_states = {
            plan["imprint_id"]: self._capture_imprint_revision_state(plan["imprint"])
            for plan in move_plans
        }
        previous_version = self._public_imprint_version(imprint)
        moved_descendants = max(0, len(move_plans) - 1)

        if dry_run:
            mutation_diff_items: list[dict[str, Any]] = []
            root_mutation_diff: dict[str, Any] | None = None
            try:
                canonical_move_updates = {
                    plan["imprint_id"]: canonicalize_update_vfs_identity(
                        plan["imprint"],
                        NeuralImprintUpdate(
                            **(
                                {
                                    "name": plan["new_name"],
                                    "imprint_metadata": plan["metadata"],
                                }
                                if "name" in plan["changed_fields"]
                                else {"imprint_metadata": plan["metadata"]}
                            )
                        ),
                    )
                    for plan in move_plans
                }
            except CorpusVfsIdentityError as exc:
                return self._error(str(exc), "invalid_vfs_identity")
            for plan in move_plans:
                canonical_update = canonical_move_updates[plan["imprint_id"]]
                canonical_update_data = canonical_update.model_dump(exclude_unset=True)
                before_state = before_states.get(plan["imprint_id"])
                after_state = dict(before_state or {})
                after_state["path"] = canonical_update.imprint_metadata["path"]
                after_state["name"] = canonical_update_data.get(
                    "name", getattr(plan["imprint"], "name", plan["new_name"])
                )
                after_state["is_dir"] = plan["is_dir"]
                after_state["kind"] = target_kind
                after_state["imprint_metadata"] = canonical_update.imprint_metadata
                mutation_diff = self._build_dry_run_mutation_diff(
                    operation="move",
                    before_state=before_state,
                    after_state=after_state,
                    actor_id=user_id,
                )
                if plan["imprint_id"] == root_id:
                    root_mutation_diff = mutation_diff
                else:
                    mutation_diff_items.append(mutation_diff)

            preview_payload = self._to_imprint_payload(imprint, include_content=False, include_content_preview=False)
            preview_payload["name"] = root_plan["new_name"]
            preview_payload["path"] = target_path
            preview_payload["folder"] = target_parent_path
            preview_payload["is_dir"] = current_is_dir
            receipt = self._build_mutation_receipt(
                operation="move",
                imprint_payload=preview_payload,
                new_version=None,
                previous_version=previous_version,
                size_bytes=0 if current_is_dir else self._compute_size_bytes(getattr(imprint, "content", "")),
                changed_fields=next(plan["changed_fields"] for plan in move_plans if plan["imprint_id"] == root_id),
                dry_run=True,
            )
            receipt["old_path"] = current_path
            receipt["new_path"] = target_path
            receipt["moved_descendants"] = moved_descendants
            if root_mutation_diff is not None:
                receipt["mutation_diff"] = root_mutation_diff

            payload: dict[str, Any] = {
                "operation": "move",
                "dry_run": True,
                "path": target_path,
                "old_path": current_path,
                "new_path": target_path,
                "changed": True,
                "moved_descendants": moved_descendants,
                "receipt": receipt,
                "mutation_diff": root_mutation_diff,
            }
            if mutation_diff_items:
                payload["mutation_diff_items"] = mutation_diff_items
            return self._ok(payload)

        parent_node, parent_err = await self._ensure_parent_folders(
            db=db,
            user_id=user_id,
            processor=processor,
            path_index=path_index,
            kind=target_kind,
            parent_path=target_parent_path,
            create_parents=create_parents,
            dry_run=False,
        )
        if parent_err:
            await self._safe_db_rollback(db, context="corpus_move_parent_error")
            return self._error(parent_err, "parent_folder_error")

        async def _prepare_moved(updated) -> None:
            plan = next(
                (candidate for candidate in move_plans if candidate["imprint_id"] == updated.imprint_id),
                None,
            )
            if plan is not None:
                self._append_audit_entry(
                    imprint=updated,
                    action="move",
                    actor_id=user_id,
                    reason=reason,
                    changed_fields=plan["changed_fields"],
                )

        projection_imprint_ids = [
            *(plan["imprint_id"] for plan in move_plans),
            *self._collect_parent_imprint_ids_from_path_index(path_index, parent_path=current_parent_path, kind=current_kind),
            *self._collect_parent_imprint_ids_from_path_index(path_index, parent_path=target_parent_path, kind=target_kind),
        ]
        try:
            command_results = await CorpusCommandService(db).apply_move_imprints(
                user_id=user_id,
                processor_id=processor_id,
                updates=[
                    (
                        plan["imprint_id"],
                        NeuralImprintUpdate(
                            **(
                                {
                                    "name": plan["new_name"],
                                    "imprint_metadata": plan["metadata"],
                                }
                                if "name" in plan["changed_fields"]
                                else {"imprint_metadata": plan["metadata"]}
                            )
                        ),
                        before_states.get(plan["imprint_id"]),
                    )
                    for plan in move_plans
                ],
                parent_by_imprint_id={root_id: parent_node.imprint_id if parent_node is not None else None},
                source_surface="tool",
                actor_id=user_id,
                actor_type="user",
                changed_fields_by_imprint_id={
                    plan["imprint_id"]: plan["changed_fields"] for plan in move_plans
                },
                change_reason=reason,
                bulk_operation_id=coerce_uuid(args.get("_bulk_operation_id")),
                request_id=getattr(self, "_active_request_id", None),
                before_revision=_prepare_moved,
                parent_event_root_id=root_id,
                projection_imprint_ids=projection_imprint_ids,
                projection_reason="move",
                move_root_ids={root_id},
                expected_version_by_imprint_id=(
                    {root_id: expected_version} if expected_version else None
                ),
            )
        except CorpusVersionMismatchError as exc:
            await self._safe_db_rollback(db, context="corpus_move_version_mismatch")
            return self._version_mismatch_error(exc)
        except CorpusVfsIdentityError as exc:
            await self._safe_db_rollback(db, context="corpus_move_command_failed")
            return self._error(str(exc), "invalid_vfs_identity")
        except ValueError as exc:
            await self._safe_db_rollback(db, context="corpus_move_command_failed")
            return self._error(str(exc), "move_failed")
        if not command_results:
            await self._safe_db_rollback(db, context="corpus_move_update_failed")
            return self._error("코퍼스 항목 이동에 실패했습니다.", "move_failed")


        for result in command_results:
            self._refresh_public_occ_version(result.imprint)

        updated_by_id = {result.imprint.imprint_id: result.imprint for result in command_results}
        root_result = next((result for result in command_results if result.imprint.imprint_id == root_id), None)
        root_mutation_diff = root_result.mutation_diff if root_result is not None else None
        descendant_mutation_diffs = [
            result.mutation_diff
            for result in command_results
            if result.imprint.imprint_id != root_id
        ]
        projection_work = getattr(command_results[0], "projection_work_items", None) or []
        await self._safe_db_commit(db, context="corpus_move_commit")
        root_updated = updated_by_id[root_id]
        imprint_payload = self._to_imprint_payload(
            root_updated,
            include_content=False,
            include_content_preview=False,
        )
        receipt = self._build_mutation_receipt(
            operation="move",
            imprint_payload=imprint_payload,
            new_version=imprint_payload.get("version"),
            previous_version=previous_version,
            size_bytes=0 if current_is_dir else self._compute_size_bytes(getattr(root_updated, "content", "")),
            changed_fields=next(plan["changed_fields"] for plan in move_plans if plan["imprint_id"] == root_id),
            dry_run=False,
        )
        receipt["old_path"] = current_path
        receipt["new_path"] = target_path
        receipt["moved_descendants"] = moved_descendants
        if root_mutation_diff is not None:
            receipt["mutation_diff"] = root_mutation_diff

        search_projection_status = await self._refresh_corpus_search_projection_for_ids(
            db=db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_ids=projection_imprint_ids,
            work_items=projection_work,
        )
        receipt["search_projection"] = search_projection_status

        payload = {
            "operation": "move",
            "path": target_path,
            "old_path": current_path,
            "new_path": target_path,
            "changed": True,
            "moved_descendants": moved_descendants,
            "receipt": receipt,
            "mutation_diff": root_mutation_diff,
            "search_projection": search_projection_status,
        }
        if descendant_mutation_diffs:
            payload["mutation_diff_items"] = descendant_mutation_diffs
        await self._emit_corpus_sync_event(
            user_id=user_id,
            processor_id=processor.processor_id,
            action="updated",
            imprint_id=root_updated.imprint_id,
            path=target_path,
            old_path=current_path,
            extra={"operation": "move", "moved_descendants": moved_descendants},
        )
        return self._ok(payload)

    async def _delete_many(self, args: dict[str, Any], db, user_id: UUID, processor) -> dict[str, Any]:
        paths_arg = args.get("paths")
        if not isinstance(paths_arg, list) or not paths_arg:
            return self._error(
                "action=delete의 paths는 비어있지 않은 배열이어야 합니다.",
                "invalid_paths",
                hint="예: paths=['/knowledge/a.md', '/memory/b.md']",
            )

        if self._extract_path_arg(args, for_new_path=False) is not None:
            return self._error(
                "action=delete에서는 path와 paths를 동시에 지정할 수 없습니다.",
                "ambiguous_target",
                hint="단건 삭제는 path, 배치 삭제는 paths 중 하나만 사용하세요.",
            )

        recursive, bool_err = self._parse_bool(args.get("recursive"), default=True)
        if bool_err:
            return self._error("recursive는 boolean이어야 합니다.", "invalid_boolean")
        recursive = bool(recursive)

        dry_run, bool_err = self._parse_bool(args.get("dry_run"), default=False)
        if bool_err:
            return self._error("dry_run은 boolean이어야 합니다.", "invalid_boolean")
        dry_run = bool(dry_run)

        global_expected_version = self._normalize_optional_string(args.get("expected_version"))
        items: list[dict[str, Any]] = []
        for index, entry in enumerate(paths_arg):
            item_recursive = recursive
            expected_version: str | None = None
            if isinstance(entry, dict):
                raw_path = self._extract_path_arg(entry, for_new_path=False)
                if raw_path is None:
                    return self._error(
                        f"paths[{index}]에는 path가 필요합니다.",
                        "invalid_paths",
                        hint="paths 항목은 문자열 또는 {path: '...'} 객체여야 합니다.",
                        details={"index": index},
                    )
                if "recursive" in entry and not self._is_blank_placeholder(entry.get("recursive")):
                    item_recursive, bool_err = self._parse_bool(entry.get("recursive"), default=recursive)
                    if bool_err:
                        return self._error(
                            f"paths[{index}].recursive는 boolean이어야 합니다.",
                            "invalid_boolean",
                            details={"index": index},
                        )
                    item_recursive = bool(item_recursive)
                expected_version = self._normalize_optional_string(entry.get("expected_version")) or global_expected_version
            else:
                raw_path = self._normalize_optional_string(entry)
                expected_version = global_expected_version
                if not raw_path:
                    return self._error(
                        f"paths[{index}]에는 비어있지 않은 path 문자열이 필요합니다.",
                        "invalid_paths",
                        hint="paths 항목은 문자열 또는 {path: '...'} 객체여야 합니다.",
                        details={"index": index},
                    )

            item_args: dict[str, Any] = {"path": raw_path, "recursive": item_recursive}
            if expected_version:
                item_args["expected_version"] = expected_version
            items.append(item_args)

        bulk_args: dict[str, Any] = {
            "op": "delete",
            "items": items,
            "dry_run": dry_run,
        }
        reason = self._normalize_optional_string(args.get("reason"))
        if reason:
            bulk_args["reason"] = reason
        return await self._bulk(bulk_args, db, user_id, processor)

    async def _delete(self, args: dict[str, Any], db, user_id: UUID, processor) -> dict[str, Any]:
        if "paths" in args and not self._is_blank_placeholder(args.get("paths")):
            return await self._delete_many(args, db, user_id, processor)

        processor_id = processor.processor_id
        reason = self._normalize_optional_string(args.get("reason"))
        imprint, err, code, error_data = await self._resolve_imprint_from_path_or_id(
            args=args,
            db=db,
            user_id=user_id,
            processor_id=processor.processor_id,
        )
        if err:
            return self._error(
                err,
                code,
                hint=self._build_path_hint_from_error_data(error_data),
                details=error_data,
            )

        recursive, bool_err = self._parse_bool(args.get("recursive"), default=True)
        if bool_err:
            return self._error("recursive는 boolean이어야 합니다.", "invalid_boolean")

        dry_run, bool_err = self._parse_bool(args.get("dry_run"), default=False)
        if bool_err:
            return self._error("dry_run은 boolean이어야 합니다.", "invalid_boolean")
        dry_run = bool(dry_run)

        expected_version = self._normalize_optional_string(args.get("expected_version"))
        version_ok, version_error = self._validate_expected_version(
            expected_version=expected_version,
            current_imprint=imprint,
            not_found_code="path_not_found",
        )
        if not version_ok:
            return version_error

        before_state = self._capture_imprint_revision_state(imprint)
        descendant_states: list[dict[str, Any]] = []
        if recursive:
            descendants = await self._collect_descendant_imprints(
                db=db,
                user_id=user_id,
                processor_id=processor_id,
                parent_id=imprint.imprint_id,
                active_only=False,
            )
            descendant_states = [
                state
                for state in (self._capture_imprint_revision_state(descendant) for descendant in descendants)
                if state is not None
            ]

        from kait_os_main.core.config import Config
        from kait_os_main.core.memory.store.chroma_store import get_corpus_store

        if dry_run:
            would_delete = {
                "path": self._extract_vfs_path_from_imprint(imprint),
                "recursive": recursive,
            }
            mutation_diff = self._build_dry_run_mutation_diff(
                operation="delete",
                before_state=before_state,
                after_state=None,
                actor_id=user_id,
            )
            payload: dict[str, Any] = {
                "operation": "delete",
                "dry_run": True,
                "would_delete": would_delete,
                "mutation_diff": mutation_diff,
            }
            if reason:
                payload["reason"] = reason
            return self._ok(payload)

        corpus_store = get_corpus_store(Config.CHROMA_PERSIST_DIR)
        try:
            command_results = await CorpusCommandService(db).delete_imprint(
                user_id=user_id,
                processor_id=processor_id,
                imprint_id=imprint.imprint_id,
                source_surface="tool",
                actor_id=user_id,
                actor_type="user",
                recursive=bool(recursive),
                corpus_store=corpus_store,
                change_reason=reason,
                changed_fields=["content", "context_projection", "imprint_metadata", "name", "node_type", "path"],
                bulk_operation_id=coerce_uuid(args.get("_bulk_operation_id")),
                request_id=getattr(self, "_active_request_id", None),
                projection_reason="delete",
                expected_version=expected_version,
            )
        except CorpusVersionMismatchError as exc:
            return self._version_mismatch_error(exc)
        if not command_results:
            return self._error("코퍼스 항목 삭제에 실패했습니다.", "delete_failed")

        deleted_imprint_id = imprint.imprint_id
        deleted_path = self._extract_vfs_path_from_imprint(imprint)
        deleted_name = imprint.name
        root_result = next(
            (result for result in command_results if getattr(result.imprint, "imprint_id", None) == deleted_imprint_id),
            command_results[0],
        )
        mutation_diff = root_result.mutation_diff
        descendant_mutation_diffs = [
            result.mutation_diff
            for result in command_results
            if getattr(result.imprint, "imprint_id", None) != deleted_imprint_id
        ]
        projection_delete_ids = [
            result.imprint.imprint_id
            for result in command_results
            if getattr(result.imprint, "imprint_id", None) is not None
        ]
        projection_work = getattr(command_results[0], "projection_work_items", None) or []
        await self._safe_db_commit(db, context="corpus_delete_commit")
        search_projection_status = await self._delete_corpus_search_projection_for_ids(
            db=db,
            user_id=user_id,
            processor_id=processor_id,
            imprint_ids=projection_delete_ids,
            work_items=projection_work,
        )

        # 고아 태그 정리 실패는 non-fatal
        orphans_cleaned = 0
        try:
            from kait_os_main.core.corpus.infrastructure.relation_manager import RelationManager

            orphans_cleaned = await RelationManager(db).cleanup_orphan_tags(
                user_id=user_id,
                processor_id=processor.processor_id,
            )
            if orphans_cleaned > 0:
                await self._safe_db_commit(db, context="corpus_delete_orphans_commit")
        except Exception as cleanup_err:  # pragma: no cover - non-fatal
            logger.warning("[CorpusManager] orphan tag cleanup failed: %s", cleanup_err)

        await self._emit_corpus_sync_event(
            user_id=user_id,
            processor_id=processor.processor_id,
            action="deleted",
            imprint_id=deleted_imprint_id,
            path=deleted_path,
            extra={"operation": "delete", "recursive": recursive},
        )
        return self._ok(
            {
                "operation": "delete",
                "reason": reason,
                "deleted_imprint_id": str(deleted_imprint_id),
                "deleted_path": deleted_path,
                "deleted_name": deleted_name,
                "recursive": recursive,
                "orphans_cleaned": orphans_cleaned,
                "mutation_diff": mutation_diff,
                "mutation_diff_items": descendant_mutation_diffs,
                "search_projection": search_projection_status,
            }
        )

    async def _set_context_projection(self, args: dict[str, Any], db, user_id: UUID, processor) -> dict[str, Any]:
        processor_id = processor.processor_id
        target_context_projection = coerce_context_projection(args.get("context_projection"))
        if target_context_projection is None:
            return self._error("context_projection은 content/index/none 중 하나여야 합니다.", "invalid_context_projection")

        atomic, bool_err = self._parse_bool(args.get("atomic"), default=False)
        if bool_err:
            return self._error("atomic은 boolean이어야 합니다.", "invalid_boolean")
        atomic = bool(atomic)
        execution_mode = "atomic" if atomic else "best_effort"

        recursive, bool_err = self._parse_bool(args.get("recursive"), default=False)
        if bool_err:
            return self._error("recursive는 boolean이어야 합니다.", "invalid_boolean")
        recursive = bool(recursive)

        dry_run, bool_err = self._parse_bool(args.get("dry_run"), default=False)
        if bool_err:
            return self._error("dry_run은 boolean이어야 합니다.", "invalid_boolean")
        dry_run = bool(dry_run)

        fuzzy, bool_err = self._parse_bool(args.get("fuzzy"), default=False)
        if bool_err:
            return self._error("fuzzy는 boolean이어야 합니다.", "invalid_boolean")

        reason = self._normalize_optional_string(args.get("reason"))
        global_expected_version = self._normalize_optional_string(args.get("expected_version"))
        response_preferences = self._resolve_response_preferences()
        include_imprint_mode = str(response_preferences.get("include_imprint") or "full")

        def _attach_imprint(row: dict[str, Any], imprint_payload: dict[str, Any]) -> None:
            if include_imprint_mode == "full":
                row["imprint"] = imprint_payload
            elif include_imprint_mode == "minimal":
                row["imprint"] = self._to_compact_item(imprint_payload)

        all_imprints = await self._list_structured_imprints(
            db=db,
            user_id=user_id,
            processor_id=processor.processor_id,
        )
        path_index = self._build_path_index(all_imprints)

        path_prefix_raw = self._normalize_optional_string(args.get("path_prefix"))
        path_prefix = self._normalize_vfs_path(path_prefix_raw) if path_prefix_raw else None
        if path_prefix in {"", "/"}:
            path_prefix = None

        target_selector_count = sum(
            1
            for present in (
                self._extract_path_arg(args, for_new_path=False) is not None,
                isinstance(args.get("paths"), list) and bool(args.get("paths")),
                path_prefix is not None,
            )
            if present
        )
        if target_selector_count > 1:
            return self._error(
                "action=context_projection에서는 path, path_prefix 또는 paths 중 하나만 지정해야 합니다.",
                "ambiguous_target",
                hint="단건은 path, 하위 전체는 path_prefix, 배치는 paths 중 하나를 사용하세요.",
                details={"exclusive_one_of": ["path", "path_prefix", "paths"]},
            )

        targets: list[dict[str, Any]] = []
        paths_arg = args.get("paths")
        if isinstance(paths_arg, list) and paths_arg:
            for entry in paths_arg:
                if isinstance(entry, dict):
                    raw_path = self._extract_path_arg(entry, for_new_path=False)
                    if raw_path is None:
                        continue
                    targets.append(
                        {
                            "raw_path": raw_path,
                            "expected_version": self._normalize_optional_string(entry.get("expected_version")),
                        }
                    )
                else:
                    raw_path = self._normalize_optional_string(entry)
                    if not raw_path:
                        continue
                    targets.append({"raw_path": raw_path, "expected_version": None})
        else:
            single_path = self._extract_path_arg(args, for_new_path=False)
            if single_path is not None:
                targets.append({"raw_path": single_path, "expected_version": global_expected_version})

        if path_prefix and not targets:
            for path in sorted(path_index.keys()):
                if self._path_is_within_root(path, path_prefix):
                    targets.append({"raw_path": path, "expected_version": global_expected_version})
            if not targets:
                did_you_mean = self._suggest_paths(path_prefix, path_index, fuzzy=fuzzy)
                return self._error(
                    f"path_prefix로 매칭되는 코퍼스 항목이 없습니다: {path_prefix}",
                    "path_not_found",
                    hint=self._format_did_you_mean_hint(did_you_mean),
                    details={"path_prefix": path_prefix, "did_you_mean": did_you_mean},
                )

        if not targets:
            imprint, err, code, error_data = await self._resolve_imprint_from_path_or_id(
                args=args,
                db=db,
                user_id=user_id,
                processor_id=processor.processor_id,
            )
            if err:
                return self._error(
                    err,
                    code,
                    hint=self._build_path_hint_from_error_data(error_data),
                    details=error_data,
                )
            targets.append(
                {
                    "raw_path": self._extract_vfs_path_from_imprint(imprint),
                    "expected_version": global_expected_version,
                }
            )

        operation_rows: list[dict[str, Any]] = []
        changed_count = 0
        unchanged_count = 0
        failed_count = 0
        did_commit = False
        projection_refresh_ids: list[UUID] = []
        projection_work: list[Any] = []

        target_summary: dict[str, Any] = {
            "requested_count": len(targets),
            "resolved_count": 0,
            "file_count": 0,
            "directory_count": 0,
            "recursive": recursive,
            "recursive_expanded_count": 0,
        }
        projection_summary: dict[str, Any] = {
            "before": {"content": 0, "index": 0, "none": 0},
            "after": {"content": 0, "index": 0, "none": 0},
            "transitions": {},
        }

        def _record_projection_transition(before: str, after: str) -> None:
            projection_summary["before"][before] = projection_summary["before"].get(before, 0) + 1
            projection_summary["after"][after] = projection_summary["after"].get(after, 0) + 1
            transition = f"{before}->{after}"
            projection_summary["transitions"][transition] = projection_summary["transitions"].get(transition, 0) + 1

        def _directory_scope_warning(path: str, descendant_count: int) -> dict[str, Any]:
            return {
                "type": "directory_scope_not_recursive",
                "severity": "warning",
                "message": (
                    "Directory target was treated as a single folder node because recursive=true was not set; "
                    "descendant entries were not changed."
                ),
                "descendant_count": descendant_count,
            }

        def _directory_next_action(path: str) -> dict[str, Any]:
            return {
                "action": "context_projection",
                "path": path,
                "recursive": True,
                "dry_run": True,
                "message": "Preview recursive=true first to inspect all descendants, then repeat without dry_run to apply.",
            }

        def _truth_status() -> dict[str, Any]:
            if dry_run:
                status = "dry_run"
            elif did_commit:
                status = "updated"
            elif failed_count and not changed_count:
                status = "failed"
            else:
                status = "unchanged"
            return {
                "source": "neural_imprints.context_projection",
                "status": status,
                "changed_count": changed_count,
                "unchanged_count": unchanged_count,
                "failed_count": failed_count,
            }

        def _result_status() -> str:
            if dry_run:
                return "dry_run"
            if failed_count and (changed_count or unchanged_count):
                return "partial_success"
            if failed_count:
                return "failed"
            return "success"

        resolved_targets: list[dict[str, Any]] = []
        resolved_target_by_path: dict[str, dict[str, Any]] = {}

        def _append_resolved_target(
            *,
            target_path: str,
            imprint: Any,
            expected_version: str | None,
            selector: str,
            expanded_from: str | None = None,
            descendant_count: int | None = None,
            warning: dict[str, Any] | None = None,
            next_action: dict[str, Any] | None = None,
        ) -> None:
            existing_target = resolved_target_by_path.get(target_path)
            if existing_target is not None:
                # An explicit child owns its OCC token even when an earlier
                # recursive parent expansion discovered the same path.
                if expanded_from is None and existing_target.get("expanded_from") is not None:
                    target_summary["recursive_expanded_count"] -= 1
                    existing_target["expected_version"] = expected_version
                    existing_target["selector"] = selector
                    existing_target.pop("expanded_from", None)
                    for key, value in (
                        ("descendant_count", descendant_count),
                        ("warning", warning),
                        ("next_action", next_action),
                    ):
                        if value is None:
                            existing_target.pop(key, None)
                        else:
                            existing_target[key] = value
                return
            is_directory = self._is_dir_imprint(imprint)
            target_summary["resolved_count"] += 1
            if is_directory:
                target_summary["directory_count"] += 1
            else:
                target_summary["file_count"] += 1
            if expanded_from is not None:
                target_summary["recursive_expanded_count"] += 1
            row: dict[str, Any] = {
                "raw_path": target_path,
                "target_path": target_path,
                "imprint": imprint,
                "expected_version": expected_version,
                "selector": selector,
                "target_type": "directory" if is_directory else "file",
            }
            if expanded_from is not None:
                row["expanded_from"] = expanded_from
            if descendant_count is not None:
                row["descendant_count"] = descendant_count
            if warning is not None:
                row["warning"] = warning
            if next_action is not None:
                row["next_action"] = next_action
            resolved_targets.append(row)
            resolved_target_by_path[target_path] = row

        def _resolve_descendant_targets(*, parent_path: str) -> list[dict[str, Any]]:
            descendants: list[dict[str, Any]] = []
            for candidate_path in sorted(path_index.keys()):
                if candidate_path == parent_path or not self._path_is_within_root(candidate_path, parent_path):
                    continue
                candidate_imprint = path_index.get(candidate_path)
                if candidate_imprint is None:
                    continue
                descendants.append(
                    {
                        "raw_path": candidate_path,
                        "target_path": candidate_path,
                        "imprint": candidate_imprint,
                        "expected_version": None,
                    }
                )
            return descendants

        def _effective_expected_version(target: dict[str, Any]) -> str | None:
            explicit_version = target.get("expected_version")
            if explicit_version:
                return explicit_version
            if target.get("expanded_from") is not None:
                return None
            return global_expected_version

        def _attach_target_receipt(row: dict[str, Any], target: dict[str, Any]) -> None:
            for key in (
                "target_type",
                "selector",
                "expanded_from",
                "descendant_count",
                "warning",
                "next_action",
            ):
                if key in target:
                    row[key] = target[key]

        search_projection_status: dict[str, Any] | None = None

        for target in targets:
            target_path_info = self._parse_vfs_target_path(target.get("raw_path"), default_kind="knowledge")
            if target_path_info["error"]:
                failed_count += 1
                operation_rows.append(
                    {
                        "path": str(target.get("raw_path")),
                        "ok": False,
                        "changed": False,
                        "status": "failed",
                        "target_type": "unknown",
                        "error": {
                            "code": self._to_error_code("invalid_path"),
                            "message": target_path_info["error"],
                        },
                    }
                )
                continue

            target_path = target_path_info["path"]
            imprint = path_index.get(target_path)
            if not imprint and fuzzy:
                suggestions = self._suggest_paths(target_path, path_index, fuzzy=True, limit=1)
                if suggestions:
                    imprint = path_index.get(suggestions[0])
                    target_path = suggestions[0]

            if not imprint:
                failed_count += 1
                did_you_mean = self._suggest_paths(target_path, path_index, fuzzy=True)
                operation_rows.append(
                    {
                        "path": target_path,
                        "ok": False,
                        "changed": False,
                        "status": "failed",
                        "target_type": "unknown",
                        "error": {
                            "code": self._to_error_code("path_not_found"),
                            "message": f"path로 코퍼스 항목을 찾을 수 없습니다: {target_path}",
                        },
                        "did_you_mean": did_you_mean,
                    }
                )
                continue

            expected_version = target.get("expected_version") or global_expected_version
            selector = "path_prefix" if path_prefix else "path"
            if path_prefix:
                _append_resolved_target(
                    target_path=target_path,
                    imprint=imprint,
                    expected_version=expected_version,
                    selector=selector,
                )
                continue

            descendant_targets = _resolve_descendant_targets(parent_path=target_path)
            if self._is_dir_imprint(imprint):
                if recursive:
                    _append_resolved_target(
                        target_path=target_path,
                        imprint=imprint,
                        expected_version=expected_version,
                        selector=selector,
                        descendant_count=len(descendant_targets),
                    )
                    for descendant in descendant_targets:
                        _append_resolved_target(
                            target_path=descendant["target_path"],
                            imprint=descendant["imprint"],
                            expected_version=descendant.get("expected_version"),
                            selector=selector,
                            expanded_from=target_path,
                        )
                else:
                    _append_resolved_target(
                        target_path=target_path,
                        imprint=imprint,
                        expected_version=expected_version,
                        selector=selector,
                        descendant_count=len(descendant_targets),
                        warning=_directory_scope_warning(target_path, len(descendant_targets)),
                        next_action=_directory_next_action(target_path),
                    )
                continue

            _append_resolved_target(
                target_path=target_path,
                imprint=imprint,
                expected_version=expected_version,
                selector=selector,
            )

        if atomic:
            failed_paths = {
                row.get("path")
                for row in operation_rows
                if isinstance(row, dict) and row.get("status") == "failed"
            }
            for target in resolved_targets:
                target_path = target["target_path"]
                imprint = target["imprint"]
                expected_version = _effective_expected_version(target)
                version_ok, version_error = self._validate_expected_version(
                    expected_version=expected_version,
                    current_imprint=imprint,
                    not_found_code="path_not_found",
                )
                if version_ok and expected_version and not dry_run:
                    try:
                        target["imprint"] = await CorpusCommandService(db).assert_imprint_version(
                            user_id=user_id,
                            processor_id=processor_id,
                            imprint_id=imprint.imprint_id,
                            expected_version=expected_version,
                        )
                    except CorpusVersionMismatchError as exc:
                        version_ok = False
                        version_error = self._version_mismatch_error(exc)
                if version_ok:
                    continue
                failed_count += 1
                failed_paths.add(target_path)
                operation_rows.append(
                    {
                        "path": target_path,
                        "ok": False,
                        "changed": False,
                        "target_type": target.get("target_type"),
                        "selector": target.get("selector"),
                        "expanded_from": target.get("expanded_from"),
                        "descendant_count": target.get("descendant_count"),
                        "warning": target.get("warning"),
                        "next_action": target.get("next_action"),
                        "status": "failed",
                        "error": dict(version_error.get("error") or {}),
                        "expected_version": expected_version,
                        "current_version": (version_error.get("error") or {}).get("details", {}).get(
                            "current_version",
                            self._compute_imprint_version(imprint),
                        ),
                    }
                )

            if failed_count:
                for target in resolved_targets:
                    target_path = target["target_path"]
                    if target_path in failed_paths:
                        continue
                    row = {
                        "path": target_path,
                        "ok": False,
                        "changed": False,
                        "status": "not_attempted",
                        "error": {
                            "code": self._to_error_code("atomic_batch_aborted"),
                            "message": "Atomic batch validation failed; no corpus rows were changed.",
                        },
                    }
                    _attach_target_receipt(row, target)
                    operation_rows.append(row)
                payload = {
                    "operation": "context_projection",
                    "atomic": True,
                    "execution_mode": execution_mode,
                    "status": "failed",
                    "dry_run": dry_run,
                    "context_projection": target_context_projection,
                    "count": len(operation_rows),
                    "affected_count": 0,
                    "changed_count": 0,
                    "unchanged_count": 0,
                    "failed_count": failed_count,
                    "targets": target_summary,
                    "projection_summary": projection_summary,
                    "truth": {
                        "source": "neural_imprints.context_projection",
                        "status": "failed",
                        "changed_count": 0,
                        "unchanged_count": 0,
                        "failed_count": failed_count,
                    },
                    "items": operation_rows,
                }
                if path_prefix:
                    payload["path_prefix"] = path_prefix
                return self._ok(payload)

        for target in resolved_targets:
            target_path = target["target_path"]
            imprint = target["imprint"]
            expected_version = _effective_expected_version(target)
            version_ok, version_error = self._validate_expected_version(
                expected_version=expected_version,
                current_imprint=imprint,
                not_found_code="path_not_found",
            )
            if not version_ok:
                failed_count += 1
                operation_rows.append(
                    {
                        "path": target_path,
                        "ok": False,
                        "changed": False,
                        "target_type": target.get("target_type"),
                        "selector": target.get("selector"),
                        "expanded_from": target.get("expanded_from"),
                        "descendant_count": target.get("descendant_count"),
                        "warning": target.get("warning"),
                        "next_action": target.get("next_action"),
                        "status": "failed",
                        "error": dict(version_error.get("error") or {}),
                        "expected_version": expected_version,
                        "current_version": self._compute_imprint_version(imprint),
                    }
                )
                continue

            before_context_projection = normalize_context_projection(
                getattr(imprint, "context_projection", None),
                is_on=getattr(imprint, "is_on", False),
            )
            _record_projection_transition(before_context_projection, target_context_projection)
            before_state = self._capture_imprint_revision_state(imprint)
            if before_context_projection == target_context_projection:
                if expected_version and not dry_run and not atomic:
                    try:
                        imprint = await CorpusCommandService(db).assert_imprint_version(
                            user_id=user_id,
                            processor_id=processor_id,
                            imprint_id=imprint.imprint_id,
                            expected_version=expected_version,
                        )
                    except CorpusVersionMismatchError as exc:
                        version_error = self._version_mismatch_error(exc)
                        failure_row = {
                            "path": target_path,
                            "ok": False,
                            "changed": False,
                            "status": "failed",
                            "error": dict(version_error.get("error") or {}),
                            "expected_version": exc.expected_version,
                            "current_version": exc.current_version,
                        }
                        _attach_target_receipt(failure_row, target)
                        operation_rows.append(failure_row)
                        failed_count += 1
                        continue
                unchanged_count += 1
                row = {
                    "path": target_path,
                    "ok": True,
                    "changed": False,
                    "status": "unchanged",
                    "before_context_projection": before_context_projection,
                    "after_context_projection": before_context_projection,
                    "version": self._compute_imprint_version(imprint),
                }
                _attach_target_receipt(row, target)
                _attach_imprint(row, self._to_imprint_payload(imprint, include_content=False))
                operation_rows.append(row)
                continue

            if dry_run:
                changed_count += 1
                preview = self._to_imprint_payload(imprint, include_content=False)
                preview["context_projection"] = target_context_projection
                # Dry-run projection changes must model only the projection field.
                # Building revision state from a compact preview loses content and
                # implicit fields, which makes a projection preview look like a
                # content deletion in the public mutation diff.
                if before_state is not None:
                    after_state = dict(before_state)
                    after_state["context_projection"] = target_context_projection
                else:
                    after_state = self._capture_imprint_revision_state(preview)
                mutation_diff = self._build_dry_run_mutation_diff(
                    operation="context_projection",
                    before_state=before_state,
                    after_state=after_state,
                    actor_id=user_id,
                )
                row = {
                    "path": target_path,
                    "ok": True,
                    "changed": True,
                    "status": "dry_run",
                    "before_context_projection": before_context_projection,
                    "after_context_projection": target_context_projection,
                    "mutation_diff": mutation_diff,
                }
                _attach_target_receipt(row, target)
                _attach_imprint(row, preview)
                operation_rows.append(row)
                continue

            try:
                async def _prepare_projection(updated_imprint) -> None:
                    self._append_audit_entry(
                        imprint=updated_imprint,
                        action="context_projection",
                        actor_id=user_id,
                        reason=reason,
                        changed_fields=["context_projection"],
                    )

                command_result = await CorpusCommandService(db).change_context_projection(
                    user_id=user_id,
                    processor_id=processor_id,
                    imprint_id=imprint.imprint_id,
                    context_projection=target_context_projection,
                    source_surface="tool",
                    actor_id=user_id,
                    actor_type="user",
                    before_state=before_state,
                    change_reason=reason,
                    bulk_operation_id=coerce_uuid(args.get("_bulk_operation_id")),
                    request_id=getattr(self, "_active_request_id", None),
                    before_revision=_prepare_projection,
                    expected_version=expected_version,
                )
                updated = command_result.imprint if command_result is not None else None

                if updated is not None:
                    self._refresh_public_occ_version(updated)
            except CorpusVersionMismatchError as exc:
                version_error = self._version_mismatch_error(exc)
                failure_row = {
                    "path": target_path,
                    "ok": False,
                    "changed": False,
                    "status": "failed",
                    "error": dict(version_error.get("error") or {}),
                    "expected_version": exc.expected_version,
                    "current_version": exc.current_version,
                }
                _attach_target_receipt(failure_row, target)
                operation_rows.append(failure_row)
                failed_count += 1
                if not atomic:
                    continue
                await self._rollback_projection_transaction(
                    db,
                    context="corpus_context_projection_atomic_version_mismatch",
                )
                for existing_row in operation_rows:
                    if existing_row.get("status") == "updated":
                        existing_row["ok"] = False
                        existing_row["changed"] = False
                        existing_row["status"] = "rolled_back"
                        existing_row.pop("version", None)
                        existing_row["error"] = {
                            "code": self._to_error_code("atomic_batch_rolled_back"),
                            "message": "Atomic batch was rolled back because a later item failed.",
                        }
                return self._ok(
                    {
                        "operation": "context_projection",
                        "atomic": True,
                        "execution_mode": execution_mode,
                        "status": "failed",
                        "dry_run": False,
                        "context_projection": target_context_projection,
                        "count": len(operation_rows),
                        "affected_count": 0,
                        "changed_count": 0,
                        "unchanged_count": 0,
                        "failed_count": failed_count,
                        "targets": target_summary,
                        "projection_summary": projection_summary,
                        "truth": {
                            "source": "neural_imprints.context_projection",
                            "status": "rolled_back",
                            "changed_count": 0,
                            "unchanged_count": 0,
                            "failed_count": failed_count,
                        },
                        "items": operation_rows,
                    }
                )
            except Exception as exc:
                if not atomic:
                    raise
                await self._rollback_projection_transaction(
                    db,
                    context="corpus_context_projection_atomic_item_failure",
                )
                for existing_row in operation_rows:
                    if existing_row.get("status") == "updated":
                        existing_row["ok"] = False
                        existing_row["changed"] = False
                        existing_row["status"] = "rolled_back"
                        existing_row.pop("version", None)
                        existing_row["error"] = {
                            "code": self._to_error_code("atomic_batch_rolled_back"),
                            "message": "Atomic batch was rolled back because a later item failed.",
                        }
                failure_row = {
                    "path": target_path,
                    "ok": False,
                    "changed": False,
                    "status": "failed",
                    "error": {
                        "code": self._to_error_code("projection_update_failed"),
                        "message": str(exc),
                    },
                }
                _attach_target_receipt(failure_row, target)
                operation_rows.append(failure_row)
                failed_count += 1
                return self._ok(
                    {
                        "operation": "context_projection",
                        "atomic": True,
                        "execution_mode": execution_mode,
                        "status": "failed",
                        "dry_run": False,
                        "context_projection": target_context_projection,
                        "count": len(operation_rows),
                        "affected_count": 0,
                        "changed_count": 0,
                        "unchanged_count": 0,
                        "failed_count": failed_count,
                        "targets": target_summary,
                        "projection_summary": projection_summary,
                        "truth": {
                            "source": "neural_imprints.context_projection",
                            "status": "rolled_back",
                            "changed_count": 0,
                            "unchanged_count": 0,
                            "failed_count": failed_count,
                        },
                        "items": operation_rows,
                    }
                )
            if not updated:
                failed_count += 1
                failure_row = {
                    "path": target_path,
                    "ok": False,
                    "changed": False,
                    "target_type": target.get("target_type"),
                    "status": "failed",
                    "error": {
                        "code": self._to_error_code("projection_update_failed"),
                        "message": "코퍼스 context_projection 변경에 실패했습니다.",
                    },
                }
                _attach_target_receipt(failure_row, target)
                operation_rows.append(failure_row)

                if atomic:
                    await self._rollback_projection_transaction(
                        db,
                        context="corpus_context_projection_atomic_update_failed",
                    )
                    for existing_row in operation_rows:
                        if existing_row.get("status") == "updated":
                            existing_row["ok"] = False
                            existing_row["changed"] = False
                            existing_row["status"] = "rolled_back"
                            existing_row.pop("version", None)
                            existing_row["error"] = {
                                "code": self._to_error_code("atomic_batch_rolled_back"),
                                "message": "Atomic batch was rolled back because a later item failed.",
                            }
                    return self._ok(
                        {
                            "operation": "context_projection",
                            "atomic": True,
                            "execution_mode": execution_mode,
                            "status": "failed",
                            "dry_run": False,
                            "context_projection": target_context_projection,
                            "count": len(operation_rows),
                            "affected_count": 0,
                            "changed_count": 0,
                            "unchanged_count": 0,
                            "failed_count": failed_count,
                            "targets": target_summary,
                            "projection_summary": projection_summary,
                            "truth": {
                                "source": "neural_imprints.context_projection",
                                "status": "rolled_back",
                                "changed_count": 0,
                                "unchanged_count": 0,
                                "failed_count": failed_count,
                            },
                            "items": operation_rows,
                        }
                    )
                continue


            mutation_diff = command_result.mutation_diff
            cascade_mutation_diffs: list[dict[str, Any]] = []
            projection_refresh_ids.append(updated.imprint_id)
            projection_work.extend(getattr(command_result, "projection_work_items", None) or [])
            changed_count += 1
            did_commit = True
            row = {
                "path": target_path,
                "ok": True,
                "changed": True,
                "status": "updated",
                "before_context_projection": before_context_projection,
                "after_context_projection": normalize_context_projection(
                    getattr(updated, "context_projection", None),
                    is_on=getattr(updated, "is_on", False),
                ),
                "mutation_diff": mutation_diff,
                "version": self._compute_imprint_version(updated),
            }
            _attach_target_receipt(row, target)
            if cascade_mutation_diffs:
                row["mutation_diff_items"] = cascade_mutation_diffs
            _attach_imprint(row, self._to_imprint_payload(updated, include_content=False))
            operation_rows.append(row)

        if did_commit:
            await self._safe_db_flush(db, context="corpus_context_projection_flush")
            await self._safe_db_commit(db, context="corpus_context_projection_commit")
            search_projection_status = await self._refresh_corpus_search_projection_for_ids(
                db=db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_ids=projection_refresh_ids,
                work_items=projection_work,
            )

        if did_commit:
            sync_imprint_id = projection_refresh_ids[0] if len(projection_refresh_ids) == 1 else None
            await self._emit_corpus_sync_event(
                user_id=user_id,
                processor_id=processor.processor_id,
                action="updated",
                imprint_id=sync_imprint_id,
                path=operation_rows[0].get("path") if len(operation_rows) == 1 else None,
                extra={"operation": "context_projection", "changed_count": changed_count},
            )

        if response_preferences.get("response_mode") == "compact" and failed_count == 0 and len(operation_rows) == 1:
            row = operation_rows[0]
            compact_payload: dict[str, Any] = {
                "operation": "context_projection",
                "atomic": atomic,
                "execution_mode": execution_mode,
                "status": _result_status(),
                "path": row.get("path"),
                "before_context_projection": row.get("before_context_projection"),
                "after_context_projection": row.get("after_context_projection"),
                "changed": bool(row.get("changed")),
                "version": row.get("version"),
            }
            for key in (
                "target_type",
                "selector",
                "expanded_from",
                "descendant_count",
                "warning",
                "next_action",
            ):
                if row.get(key) is not None:
                    compact_payload[key] = row.get(key)
            if isinstance(row.get("mutation_diff"), dict):
                compact_payload["mutation_diff"] = self._compact_mutation_diff(row.get("mutation_diff"))
            if dry_run:
                compact_payload["dry_run"] = True
            compact_payload["targets"] = target_summary
            compact_payload["projection_summary"] = projection_summary
            compact_payload["truth"] = _truth_status()
            if search_projection_status is not None:
                compact_payload["search_projection"] = search_projection_status
            elif dry_run:
                compact_payload["search_projection"] = {"status": "dry_run", "source": "corpus_search_documents", "upserted_count": 0}
            return self._ok(compact_payload)

        payload: dict[str, Any] = {
            "operation": "context_projection",
            "atomic": atomic,
            "execution_mode": execution_mode,
            "status": _result_status(),
            "dry_run": dry_run,
            "context_projection": target_context_projection,
            "count": len(operation_rows),
            "affected_count": changed_count + unchanged_count,
            "changed_count": changed_count,
            "unchanged_count": unchanged_count,
            "failed_count": failed_count,
            "targets": target_summary,
            "projection_summary": projection_summary,
            "truth": _truth_status(),
            "items": operation_rows,
        }
        if path_prefix:
            payload["path_prefix"] = path_prefix
        if search_projection_status is not None:
            payload["search_projection"] = search_projection_status
        elif dry_run:
            payload["search_projection"] = {"status": "dry_run", "source": "corpus_search_documents", "upserted_count": 0}
        return self._ok(payload)

    def _collect_parent_imprint_ids_from_path_index(
        self,
        path_index: dict[str, Any],
        *,
        parent_path: str,
        kind: str,
    ) -> list[UUID]:
        ids: list[UUID] = []
        seen: set[UUID] = set()
        normalized_parent = self._normalize_vfs_path(parent_path)
        segments = [segment for segment in normalized_parent.strip("/").split("/") if segment]
        if not segments or segments[0] != kind:
            return ids
        current_path = f"/{kind}"
        for segment in segments[1:]:
            current_path = f"{current_path}/{segment}"
            imprint = path_index.get(current_path)
            imprint_id = coerce_uuid(getattr(imprint, "imprint_id", None))
            if imprint_id is None or imprint_id in seen:
                continue
            seen.add(imprint_id)
            ids.append(imprint_id)
        return ids

    async def _rollback_projection_transaction(self, db, *, context: str) -> None:
        rollback = getattr(db, "rollback", None)
        if not callable(rollback):
            return
        try:
            await rollback()
        except Exception as rollback_err:  # pragma: no cover - defensive cleanup
            logger.warning("[CorpusManager] %s rollback failed: %s", context, rollback_err)

    async def _refresh_corpus_search_projection_for_ids(
        self,
        *,
        db,
        user_id: UUID,
        processor_id: UUID,
        imprint_ids: list[Any],
        work_items: list[Any] | None = None,
    ) -> dict[str, Any]:
        deduped: list[UUID] = []
        seen: set[UUID] = set()
        for raw_id in imprint_ids:
            imprint_id = coerce_uuid(raw_id)
            if imprint_id is None or imprint_id in seen:
                continue
            seen.add(imprint_id)
            deduped.append(imprint_id)
        if not deduped:
            return {"status": "skipped", "reason": "empty_imprint_ids", "upserted_count": 0}

        try:
            from kait_os_main.core.common.corpus_search_projection import upsert_corpus_search_projection
            from kait_os_main.core.common.corpus_search_read_model import is_missing_corpus_search_documents_error

            imprints = await crud_corpus.get_imprints_by_ids_scoped(
                db=db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_ids=deduped,
            )
            upserted_count = 0
            for imprint_id in deduped:
                imprint = imprints.get(imprint_id)
                if imprint is None:
                    continue
                projection = await upsert_corpus_search_projection(db, imprint=imprint)
                if projection is not None:
                    upserted_count += 1
            if work_items:
                await mark_corpus_projection_work_completed(db, work_items=work_items)
            await complete_corpus_projection_work_by_scope(
                db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_ids=deduped,
                operation="upsert",
            )
            await self._safe_db_commit(db, context="corpus_search_projection_refresh_commit")
            return {
                "status": "updated",
                "upserted_count": upserted_count,
                "requested_count": len(deduped),
                "missing_count": max(0, len(deduped) - len(imprints)),
                "source": "corpus_search_documents",
            }
        except Exception as exc:  # projection is derived; corpus mutation remains authoritative.
            await self._rollback_projection_transaction(db, context="corpus_search_projection_refresh")
            if work_items:
                try:
                    await mark_corpus_projection_work_failed(db, work_items=work_items, error=exc)
                    await self._safe_db_commit(db, context="corpus_search_projection_dirty_commit")
                except Exception as dirty_exc:
                    logger.error("[CorpusManager] projection dirty receipt update failed: %s", dirty_exc)
            try:
                missing = is_missing_corpus_search_documents_error(exc)  # type: ignore[name-defined]
            except Exception:
                missing = False
            if missing:
                return {"status": "unavailable", "reason": "projection_table_missing", "upserted_count": 0}
            logger.warning("[CorpusManager] corpus search projection refresh failed: %s", exc)
            return {"status": "error", "reason": type(exc).__name__, "message": str(exc), "upserted_count": 0}

    async def _delete_corpus_search_projection_for_ids(
        self,
        *,
        db,
        user_id: UUID,
        processor_id: UUID,
        imprint_ids: list[Any],
        work_items: list[Any] | None = None,
    ) -> dict[str, Any]:
        deduped: list[UUID] = []
        seen: set[UUID] = set()
        for raw_id in imprint_ids:
            imprint_id = coerce_uuid(raw_id)
            if imprint_id is None or imprint_id in seen:
                continue
            seen.add(imprint_id)
            deduped.append(imprint_id)
        if not deduped:
            return {"status": "skipped", "reason": "empty_imprint_ids", "deleted_count": 0}

        try:
            from kait_os_main.core.common.corpus_search_projection import delete_corpus_search_projection
            from kait_os_main.core.common.corpus_search_read_model import is_missing_corpus_search_documents_error

            deleted_count = await delete_corpus_search_projection(
                db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_ids=deduped,
            )
            if work_items:
                await mark_corpus_projection_work_completed(db, work_items=work_items)
            await complete_corpus_projection_work_by_scope(
                db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_ids=deduped,
                operation="delete",
            )
            await self._safe_db_commit(db, context="corpus_search_projection_delete_commit")
            return {
                "status": "deleted",
                "deleted_count": deleted_count,
                "requested_count": len(deduped),
                "source": "corpus_search_documents",
            }
        except Exception as exc:  # projection is derived; corpus mutation remains authoritative.
            await self._rollback_projection_transaction(db, context="corpus_search_projection_delete")
            if work_items:
                try:
                    await mark_corpus_projection_work_failed(db, work_items=work_items, error=exc)
                    await self._safe_db_commit(db, context="corpus_search_projection_delete_dirty_commit")
                except Exception as dirty_exc:
                    logger.error("[CorpusManager] projection delete dirty receipt update failed: %s", dirty_exc)
            try:
                missing = is_missing_corpus_search_documents_error(exc)  # type: ignore[name-defined]
            except Exception:
                missing = False
            if missing:
                return {"status": "unavailable", "reason": "projection_table_missing", "deleted_count": 0}
            logger.warning("[CorpusManager] corpus search projection delete failed: %s", exc)
            return {"status": "error", "reason": type(exc).__name__, "message": str(exc), "deleted_count": 0}

    async def _collect_descendant_imprints(
        self,
        *,
        db,
        user_id: UUID,
        processor_id: UUID,
        parent_id: UUID,
        active_only: bool = False,
    ) -> list[Any]:
        """Collect descendants following part_of child->parent edges."""
        collected: list[Any] = []
        seen: set[UUID] = set()

        async def _walk(current_parent_id: UUID) -> None:
            edges = await crud_corpus.get_edges_by_node_scoped(
                db=db,
                user_id=user_id,
                processor_id=processor_id,
                node_id=current_parent_id,
                direction="incoming",
            )
            child_ids = [edge.source_id for edge in edges if getattr(edge, "relation_type", None) == "part_of"]
            if not child_ids:
                return
            child_map = await crud_corpus.get_imprints_by_ids_scoped(
                db=db,
                user_id=user_id,
                processor_id=processor_id,
                imprint_ids=child_ids,
            )
            for child_id in child_ids:
                if child_id in seen:
                    continue
                seen.add(child_id)
                child = child_map.get(child_id)
                if child is None:
                    continue
                if not active_only or bool(getattr(child, "is_on", False)):
                    collected.append(child)
                await _walk(child_id)

        await _walk(parent_id)
        return collected

    async def _bulk(self, args: dict[str, Any], db, user_id: UUID, processor) -> dict[str, Any]:
        op = str(args.get("op", "") or "").strip().lower()
        if not op:
            return self._error(
                "corpus_bulk에는 op가 필요합니다.",
                "invalid_operation",
                hint="op는 context_projection | delete | move 중 하나를 사용하세요.",
            )

        dry_run, bool_err = self._parse_bool(args.get("dry_run"), default=False)
        if bool_err:
            return self._error("dry_run은 boolean이어야 합니다.", "invalid_boolean")
        dry_run = bool(dry_run)

        continue_on_error, bool_err = self._parse_bool(args.get("continue_on_error"), default=True)
        if bool_err:
            return self._error("continue_on_error는 boolean이어야 합니다.", "invalid_boolean")
        continue_on_error = bool(continue_on_error)

        reason = self._normalize_optional_string(args.get("reason"))
        items = args.get("items")
        if not isinstance(items, list) or not items:
            return self._error(
                "corpus_bulk.items는 비어있지 않은 배열이어야 합니다.",
                "invalid_items",
                hint="items는 각 작업 단위를 담은 object 배열이어야 합니다.",
            )

        normalized_op = self._normalize_bulk_op(op)
        if normalized_op is None:
            return self._error(
                f"지원하지 않는 corpus_bulk op입니다: {op}",
                "invalid_operation",
                hint="지원 op: context_projection, delete, move",
            )

        rows: list[dict[str, Any]] = []
        success_count = 0
        failed_count = 0
        bulk_operation_id = uuid4()

        for index, raw_item in enumerate(items):
            item_args, item_parse_error = self._coerce_bulk_item(raw_item)
            if item_parse_error:
                failed_count += 1
                rows.append(
                    {
                        "index": index,
                        "success": False,
                        "error_code": self._to_error_code("invalid_item"),
                        "error_message": item_parse_error,
                    }
                )
                if not continue_on_error:
                    break
                continue

            raw_item_op = item_args.pop("op", None)
            raw_item_action = item_args.pop("action", None)

            item_op_token = raw_item_op if raw_item_op is not None else raw_item_action
            if item_op_token is not None:
                item_op = self._normalize_bulk_item_operation(item_op_token)
                if item_op is None:
                    failed_count += 1
                    rows.append(
                        {
                            "index": index,
                            "success": False,
                            "error_code": self._to_error_code("invalid_item_operation"),
                            "error_message": (
                                "items[].op/action은 context_projection | delete | move "
                                "(또는 corpus_context_projection | corpus_delete | corpus_move) 중 하나여야 합니다."
                            ),
                        }
                    )
                    if not continue_on_error:
                        break
                    continue

                if item_op != normalized_op:
                    failed_count += 1
                    rows.append(
                        {
                            "index": index,
                            "success": False,
                            "error_code": self._to_error_code("item_op_mismatch"),
                            "error_message": (
                                f"items[{index}]의 op/action('{item_op}')이 "
                                f"상위 op('{normalized_op}')와 일치하지 않습니다."
                            ),
                        }
                    )
                    if not continue_on_error:
                        break
                    continue

            item_args.setdefault("dry_run", dry_run)
            item_args.setdefault("_bulk_operation_id", bulk_operation_id)
            if reason and "reason" not in item_args:
                item_args["reason"] = reason

            if normalized_op == "context_projection":
                if "context_projection" not in item_args and "context_projection" in args:
                    item_args["context_projection"] = args.get("context_projection")
                result = await self._set_context_projection(item_args, db, user_id, processor)
            elif normalized_op == "delete":
                result = await self._delete(item_args, db, user_id, processor)
            else:
                result = await self._move(item_args, db, user_id, processor)

            row_ok = bool(result.get("ok") if "ok" in result else result.get("success"))
            if row_ok:
                success_count += 1
            else:
                failed_count += 1

            row: dict[str, Any] = {
                "index": index,
                "success": row_ok,
            }
            if isinstance(result, dict):
                row_payload = dict(result)
                row_payload.pop("ok", None)
                row_payload.pop("success", None)
                row_payload.pop("data", None)
                row_payload.pop("meta", None)

                error_obj = row_payload.pop("error", None)
                error_code = row_payload.pop("error_code", None)
                error_message = row_payload.pop("error_message", None)

                if row_payload:
                    row["result"] = row_payload
                if error_obj is not None:
                    row["error"] = error_obj
                if error_code is not None:
                    row["error_code"] = error_code
                if error_message is not None:
                    row["error_message"] = error_message

            rows.append(row)

            if not row_ok and not continue_on_error:
                break

        payload: dict[str, Any] = {
            "operation": "bulk",
            "op": normalized_op,
            "dry_run": dry_run,
            "bulk_operation_id": str(bulk_operation_id),
            "count": len(rows),
            "success_count": success_count,
            "failed_count": failed_count,
            "items": rows,
        }
        if normalized_op == "delete" and not dry_run:
            deleted_paths: list[str] = []
            for row in rows:
                if not isinstance(row, dict) or not bool(row.get("success")):
                    continue
                row_result = row.get("result")
                if not isinstance(row_result, dict):
                    continue
                deleted_path = self._normalize_optional_string(row_result.get("path"))
                if deleted_path:
                    deleted_paths.append(deleted_path)
            payload["deleted_count"] = len(deleted_paths)
            payload["requested_count"] = len(items)
            if deleted_paths:
                payload["deleted_paths"] = deleted_paths
        return self._ok(payload)
