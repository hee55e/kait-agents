"""Transactional Connector Profile application service.

All methods join the caller-owned AsyncSession transaction and flush only. API
routers own commit/rollback. No method decrypts or returns connector secrets.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.connector_profiles.runtime_contract import (
    ConnectorProfileServiceError,
)
from kait_os_main.db_models.cognitive_architecture import AIInstance, ProcessorUnit
from kait_os_main.db_models.connector_profile import (
    AIConnectorConnectionBinding,
    AIConnectorProfileAssignment,
    ConnectorProfile,
    ConnectorProfileRevision,
    ConnectorUseSiteOverride,
)
from kait_os_main.db_models.user_connector import UserConnector
from kait_os_main.services.connector_profiles.contracts import (
    PROFILE_SCHEMA_VERSION,
    assert_connector_profile_secret_free,
    canonical_content_hash,
    validate_profile_entries,
)


@dataclass(frozen=True)
class ResolvedProfileRevision:
    assignment: AIConnectorProfileAssignment
    profile: ConnectorProfile
    revision: ConnectorProfileRevision


class ConnectorProfileService:
    async def _get_profile(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        profile_id: UUID,
        for_update: bool = False,
    ) -> ConnectorProfile:
        query = select(ConnectorProfile).where(
            ConnectorProfile.user_id == user_id,
            ConnectorProfile.profile_id == profile_id,
        )
        if for_update:
            query = query.with_for_update()
        profile = await db.scalar(query)
        if profile is None:
            raise ConnectorProfileServiceError("profile_not_found", "Connector Profile was not found", status_code=404)
        return profile

    async def _get_ai(self, db: AsyncSession, *, user_id: UUID, ai_instance_id: UUID) -> AIInstance:
        ai = await db.scalar(
            select(AIInstance).where(
                AIInstance.user_id == user_id,
                AIInstance.ai_instance_id == ai_instance_id,
            )
        )
        if ai is None:
            raise ConnectorProfileServiceError("ai_not_found", "AI instance was not found", status_code=404)
        return ai

    async def _get_processor(self, db: AsyncSession, *, user_id: UUID, processor_id: UUID) -> ProcessorUnit:
        processor = await db.scalar(
            select(ProcessorUnit).where(
                ProcessorUnit.user_id == user_id,
                ProcessorUnit.processor_id == processor_id,
            )
        )
        if processor is None:
            raise ConnectorProfileServiceError("processor_not_found", "Processor was not found", status_code=404)
        return processor

    async def _get_revision(
        self,
        db: AsyncSession,
        *,
        profile_id: UUID,
        revision_id: UUID,
    ) -> ConnectorProfileRevision:
        revision = await db.scalar(
            select(ConnectorProfileRevision).where(
                ConnectorProfileRevision.profile_id == profile_id,
                ConnectorProfileRevision.revision_id == revision_id,
            )
        )
        if revision is None:
            raise ConnectorProfileServiceError(
                "revision_not_found",
                "Connector Profile revision was not found for this profile",
                status_code=404,
            )
        return revision

    async def create_profile(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        name: str,
        entries: dict[str, Any],
        description: str | None = None,
    ) -> tuple[ConnectorProfile, ConnectorProfileRevision]:
        normalized_name = str(name or "").strip()
        if not normalized_name:
            raise ConnectorProfileServiceError("invalid_profile_name", "Profile name is required")
        if len(normalized_name) > 120:
            raise ConnectorProfileServiceError("invalid_profile_name", "Profile name exceeds 120 characters")
        normalized_description = str(description).strip() if description is not None else None
        assert_connector_profile_secret_free(normalized_name, path="$.profile.name")
        if normalized_description is not None:
            assert_connector_profile_secret_free(normalized_description, path="$.profile.description")
        existing = await db.scalar(
            select(ConnectorProfile.profile_id).where(
                ConnectorProfile.user_id == user_id,
                func.lower(ConnectorProfile.name) == normalized_name.lower(),
            )
        )
        if existing is not None:
            raise ConnectorProfileServiceError(
                "profile_name_conflict", "A Connector Profile with this name already exists", status_code=409
            )

        normalized_entries = validate_profile_entries(entries)
        profile = ConnectorProfile(
            user_id=user_id,
            name=normalized_name,
            description=normalized_description,
        )
        db.add(profile)
        await db.flush()

        revision = ConnectorProfileRevision(
            profile_id=profile.profile_id,
            revision_number=1,
            schema_version=PROFILE_SCHEMA_VERSION,
            entries=normalized_entries,
            content_hash=canonical_content_hash(normalized_entries),
        )
        db.add(revision)
        await db.flush()
        await db.refresh(profile)
        await db.refresh(revision)
        return profile, revision

    async def list_profiles(self, db: AsyncSession, *, user_id: UUID) -> list[ConnectorProfile]:
        result = await db.scalars(
            select(ConnectorProfile)
            .where(ConnectorProfile.user_id == user_id)
            .order_by(ConnectorProfile.updated_at.desc(), ConnectorProfile.name.asc())
        )
        return list(result.all())

    async def get_profile(self, db: AsyncSession, *, user_id: UUID, profile_id: UUID) -> ConnectorProfile:
        return await self._get_profile(db, user_id=user_id, profile_id=profile_id)

    async def list_revisions(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        profile_id: UUID,
    ) -> list[ConnectorProfileRevision]:
        await self._get_profile(db, user_id=user_id, profile_id=profile_id)
        result = await db.scalars(
            select(ConnectorProfileRevision)
            .where(ConnectorProfileRevision.profile_id == profile_id)
            .order_by(ConnectorProfileRevision.revision_number.desc())
        )
        return list(result.all())

    async def update_profile_metadata(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        profile_id: UUID,
        name: str | None = None,
        description: str | None | object = None,
        description_is_set: bool = False,
    ) -> ConnectorProfile:
        profile = await self._get_profile(db, user_id=user_id, profile_id=profile_id, for_update=True)
        if name is not None:
            normalized_name = str(name).strip()
            if not normalized_name or len(normalized_name) > 120:
                raise ConnectorProfileServiceError("invalid_profile_name", "Profile name must be 1..120 characters")
            assert_connector_profile_secret_free(normalized_name, path="$.profile.name")
            existing = await db.scalar(
                select(ConnectorProfile.profile_id).where(
                    ConnectorProfile.user_id == user_id,
                    func.lower(ConnectorProfile.name) == normalized_name.lower(),
                    ConnectorProfile.profile_id != profile_id,
                )
            )
            if existing is not None:
                raise ConnectorProfileServiceError(
                    "profile_name_conflict", "A Connector Profile with this name already exists", status_code=409
                )
            profile.name = normalized_name
        if description_is_set:
            normalized_description = str(description).strip() if description is not None else None
            if normalized_description is not None:
                assert_connector_profile_secret_free(normalized_description, path="$.profile.description")
            profile.description = normalized_description
        await db.flush()
        await db.refresh(profile)
        return profile

    async def create_revision(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        profile_id: UUID,
        entries: dict[str, Any],
    ) -> ConnectorProfileRevision:
        await self._get_profile(db, user_id=user_id, profile_id=profile_id, for_update=True)
        normalized_entries = validate_profile_entries(entries)
        latest_number = await db.scalar(
            select(func.max(ConnectorProfileRevision.revision_number)).where(
                ConnectorProfileRevision.profile_id == profile_id
            )
        )
        revision = ConnectorProfileRevision(
            profile_id=profile_id,
            revision_number=int(latest_number or 0) + 1,
            schema_version=PROFILE_SCHEMA_VERSION,
            entries=normalized_entries,
            content_hash=canonical_content_hash(normalized_entries),
        )
        db.add(revision)
        await db.flush()
        await db.refresh(revision)
        return revision

    async def delete_profile(self, db: AsyncSession, *, user_id: UUID, profile_id: UUID) -> None:
        profile = await self._get_profile(db, user_id=user_id, profile_id=profile_id, for_update=True)
        assignment_count = await db.scalar(
            select(func.count())
            .select_from(AIConnectorProfileAssignment)
            .where(AIConnectorProfileAssignment.profile_id == profile_id)
        )
        if int(assignment_count or 0) > 0:
            raise ConnectorProfileServiceError(
                "profile_in_use",
                "Remove or reassign all AI usages before deleting this Connector Profile",
                status_code=409,
            )
        await db.delete(profile)
        await db.flush()

    async def assign_profile(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        ai_instance_id: UUID,
        profile_id: UUID,
        tracking_mode: str,
        pinned_revision_id: UUID | None = None,
    ) -> AIConnectorProfileAssignment:
        await self._get_ai(db, user_id=user_id, ai_instance_id=ai_instance_id)
        await self._get_profile(db, user_id=user_id, profile_id=profile_id)
        normalized_mode = str(tracking_mode or "").strip().lower()
        if normalized_mode not in {"follow_latest", "pin_revision"}:
            raise ConnectorProfileServiceError(
                "invalid_tracking_mode", "tracking_mode must be follow_latest or pin_revision"
            )
        if normalized_mode == "follow_latest":
            if pinned_revision_id is not None:
                raise ConnectorProfileServiceError(
                    "unexpected_pinned_revision", "follow_latest cannot carry pinned_revision_id"
                )
        else:
            if pinned_revision_id is None:
                raise ConnectorProfileServiceError(
                    "pinned_revision_required", "pin_revision requires pinned_revision_id"
                )
            await self._get_revision(db, profile_id=profile_id, revision_id=pinned_revision_id)

        assignment = await db.scalar(
            select(AIConnectorProfileAssignment).where(
                AIConnectorProfileAssignment.user_id == user_id,
                AIConnectorProfileAssignment.ai_instance_id == ai_instance_id,
            )
        )
        if assignment is None:
            assignment = AIConnectorProfileAssignment(
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                profile_id=profile_id,
                tracking_mode=normalized_mode,
                pinned_revision_id=pinned_revision_id,
            )
            db.add(assignment)
        else:
            assignment.profile_id = profile_id
            assignment.tracking_mode = normalized_mode
            assignment.pinned_revision_id = pinned_revision_id
        await db.flush()
        await db.refresh(assignment)
        return assignment

    async def remove_profile_assignment(self, db: AsyncSession, *, user_id: UUID, ai_instance_id: UUID) -> bool:
        assignment = await db.scalar(
            select(AIConnectorProfileAssignment).where(
                AIConnectorProfileAssignment.user_id == user_id,
                AIConnectorProfileAssignment.ai_instance_id == ai_instance_id,
            )
        )
        if assignment is None:
            return False
        await db.delete(assignment)
        await db.flush()
        return True

    async def get_profile_assignment(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        ai_instance_id: UUID,
    ) -> AIConnectorProfileAssignment | None:
        await self._get_ai(db, user_id=user_id, ai_instance_id=ai_instance_id)
        return await db.scalar(
            select(AIConnectorProfileAssignment).where(
                AIConnectorProfileAssignment.user_id == user_id,
                AIConnectorProfileAssignment.ai_instance_id == ai_instance_id,
            )
        )

    async def resolve_profile_revision(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        ai_instance_id: UUID,
    ) -> ConnectorProfileRevision | None:
        assignment = await self.get_profile_assignment(db, user_id=user_id, ai_instance_id=ai_instance_id)
        if assignment is None:
            return None
        await self._get_profile(db, user_id=user_id, profile_id=assignment.profile_id)
        if assignment.tracking_mode == "pin_revision":
            if assignment.pinned_revision_id is None:
                raise ConnectorProfileServiceError(
                    "invalid_assignment", "Pinned assignment has no revision", status_code=409
                )
            return await self._get_revision(
                db,
                profile_id=assignment.profile_id,
                revision_id=assignment.pinned_revision_id,
            )
        revision = await db.scalar(
            select(ConnectorProfileRevision)
            .where(ConnectorProfileRevision.profile_id == assignment.profile_id)
            .order_by(ConnectorProfileRevision.revision_number.desc())
            .limit(1)
        )
        if revision is None:
            raise ConnectorProfileServiceError(
                "profile_has_no_revision", "Assigned Connector Profile has no revision", status_code=409
            )
        return revision

    async def bind_connection(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        ai_instance_id: UUID,
        connector_id: str,
        connector_instance_id: UUID,
    ) -> AIConnectorConnectionBinding:
        await self._get_ai(db, user_id=user_id, ai_instance_id=ai_instance_id)
        normalized_connector_id = str(connector_id or "").strip()
        connector = await db.scalar(
            select(UserConnector).where(
                UserConnector.user_id == user_id,
                UserConnector.connector_instance_id == connector_instance_id,
            )
        )
        if connector is None:
            raise ConnectorProfileServiceError(
                "connector_instance_not_found",
                "ConnectorInstance was not found for the current user",
                status_code=404,
            )
        if connector.connector_id != normalized_connector_id:
            raise ConnectorProfileServiceError(
                "connector_definition_mismatch",
                "ConnectorInstance does not belong to the requested ConnectorDefinition",
                status_code=409,
            )
        if connector.status != "connected" or connector.is_token_expired():
            raise ConnectorProfileServiceError(
                "connector_instance_unavailable",
                "Only a connected, non-expired ConnectorInstance can be bound",
                status_code=409,
            )

        binding = await db.scalar(
            select(AIConnectorConnectionBinding).where(
                AIConnectorConnectionBinding.user_id == user_id,
                AIConnectorConnectionBinding.ai_instance_id == ai_instance_id,
                AIConnectorConnectionBinding.connector_id == normalized_connector_id,
            )
        )
        if binding is None:
            binding = AIConnectorConnectionBinding(
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                connector_id=normalized_connector_id,
                connector_instance_id=connector_instance_id,
            )
            db.add(binding)
        else:
            binding.connector_instance_id = connector_instance_id
        await db.flush()
        await db.refresh(binding)
        return binding

    async def list_connection_bindings(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        ai_instance_id: UUID,
    ) -> list[AIConnectorConnectionBinding]:
        await self._get_ai(db, user_id=user_id, ai_instance_id=ai_instance_id)
        result = await db.scalars(
            select(AIConnectorConnectionBinding)
            .where(
                AIConnectorConnectionBinding.user_id == user_id,
                AIConnectorConnectionBinding.ai_instance_id == ai_instance_id,
            )
            .order_by(AIConnectorConnectionBinding.connector_id.asc())
        )
        return list(result.all())

    async def remove_connection_binding(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        ai_instance_id: UUID,
        connector_id: str,
    ) -> bool:
        binding = await db.scalar(
            select(AIConnectorConnectionBinding).where(
                AIConnectorConnectionBinding.user_id == user_id,
                AIConnectorConnectionBinding.ai_instance_id == ai_instance_id,
                AIConnectorConnectionBinding.connector_id == str(connector_id or "").strip(),
            )
        )
        if binding is None:
            return False
        await db.delete(binding)
        await db.flush()
        return True

    @staticmethod
    def _graph_node(ai: AIInstance, node_id: str) -> dict[str, Any] | None:
        graph = ai.cognitive_pipeline if isinstance(ai.cognitive_pipeline, dict) else {}
        nodes = graph.get("nodes")
        if isinstance(nodes, dict):
            node = nodes.get(node_id)
            return node if isinstance(node, dict) else None
        if isinstance(nodes, list):
            for node in nodes:
                if isinstance(node, dict) and str(node.get("id") or node.get("node_id") or "") == node_id:
                    return node
        return None

    @staticmethod
    def _graph_references_processor(ai: AIInstance, processor_id: UUID) -> bool:
        graph = ai.cognitive_pipeline if isinstance(ai.cognitive_pipeline, dict) else {}
        nodes = graph.get("nodes")
        if isinstance(nodes, dict):
            candidates = nodes.values()
        elif isinstance(nodes, list):
            candidates = nodes
        else:
            return False
        expected_processor_id = str(processor_id)
        return any(
            isinstance(node, dict) and str(node.get("processor_id") or "") == expected_processor_id
            for node in candidates
        )

    async def upsert_use_site_override(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        ai_instance_id: UUID,
        processor_id: UUID,
        scope_type: str,
        scope_key: str,
        connector_id: str,
        configs: dict[str, Any],
    ) -> ConnectorUseSiteOverride:
        ai = await self._get_ai(db, user_id=user_id, ai_instance_id=ai_instance_id)
        await self._get_processor(db, user_id=user_id, processor_id=processor_id)
        normalized_scope = str(scope_type or "").strip().lower()
        normalized_key = str(scope_key or "").strip()
        if normalized_scope == "processor":
            if normalized_key != "processor":
                raise ConnectorProfileServiceError(
                    "invalid_processor_use_site", "Processor scope_key must be 'processor'"
                )

            if not self._graph_references_processor(ai, processor_id):
                raise ConnectorProfileServiceError(
                    "invalid_processor_use_site",
                    "AI graph does not reference the requested Processor",
                    status_code=409,
                )
        elif normalized_scope == "node":
            if not normalized_key.startswith("node:") or len(normalized_key) <= 5:
                raise ConnectorProfileServiceError("invalid_node_use_site", "Node scope_key must be node:<node_id>")
            node_id = normalized_key[5:]
            node = self._graph_node(ai, node_id)
            if node is None or str(node.get("processor_id") or "") != str(processor_id):
                raise ConnectorProfileServiceError(
                    "invalid_node_use_site",
                    "AI graph node does not reference the requested Processor",
                    status_code=409,
                )
        else:
            raise ConnectorProfileServiceError("invalid_scope_type", "scope_type must be processor or node")

        normalized_connector_id = str(connector_id or "").strip()
        normalized_entry = validate_profile_entries({normalized_connector_id: {"configs": configs}})[
            normalized_connector_id
        ]
        normalized_configs = normalized_entry["configs"]
        row = await db.scalar(
            select(ConnectorUseSiteOverride).where(
                ConnectorUseSiteOverride.user_id == user_id,
                ConnectorUseSiteOverride.ai_instance_id == ai_instance_id,
                ConnectorUseSiteOverride.processor_id == processor_id,
                ConnectorUseSiteOverride.scope_type == normalized_scope,
                ConnectorUseSiteOverride.scope_key == normalized_key,
                ConnectorUseSiteOverride.connector_id == normalized_connector_id,
            )
        )
        if row is None:
            row = ConnectorUseSiteOverride(
                user_id=user_id,
                ai_instance_id=ai_instance_id,
                processor_id=processor_id,
                scope_type=normalized_scope,
                scope_key=normalized_key,
                connector_id=normalized_connector_id,
                configs=normalized_configs,
                content_hash=canonical_content_hash(normalized_configs),
            )
            db.add(row)
        else:
            row.configs = normalized_configs
            row.content_hash = canonical_content_hash(normalized_configs)
        await db.flush()
        await db.refresh(row)
        return row

    async def list_use_site_overrides(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        ai_instance_id: UUID,
        processor_id: UUID | None = None,
    ) -> list[ConnectorUseSiteOverride]:
        ai = await self._get_ai(db, user_id=user_id, ai_instance_id=ai_instance_id)
        if processor_id is not None:
            await self._get_processor(db, user_id=user_id, processor_id=processor_id)
            if not self._graph_references_processor(ai, processor_id):
                raise ConnectorProfileServiceError(
                    "invalid_processor_use_site",
                    "AI graph does not reference the requested Processor",
                    status_code=409,
                )
        query = select(ConnectorUseSiteOverride).where(
            ConnectorUseSiteOverride.user_id == user_id,
            ConnectorUseSiteOverride.ai_instance_id == ai_instance_id,
        )
        if processor_id is not None:
            query = query.where(ConnectorUseSiteOverride.processor_id == processor_id)
        result = await db.scalars(
            query.order_by(
                ConnectorUseSiteOverride.processor_id.asc(),
                ConnectorUseSiteOverride.scope_type.asc(),
                ConnectorUseSiteOverride.scope_key.asc(),
                ConnectorUseSiteOverride.connector_id.asc(),
            )
        )
        return list(result.all())

    async def remove_use_site_override(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        override_id: UUID,
    ) -> bool:
        row = await db.scalar(
            select(ConnectorUseSiteOverride).where(
                ConnectorUseSiteOverride.user_id == user_id,
                ConnectorUseSiteOverride.override_id == override_id,
            )
        )
        if row is None:
            return False
        await db.delete(row)
        await db.flush()
        return True

    async def export_profile(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        profile_id: UUID,
        revision_id: UUID | None = None,
    ) -> dict[str, Any]:
        profile = await self._get_profile(db, user_id=user_id, profile_id=profile_id)
        if revision_id is None:
            revision = await db.scalar(
                select(ConnectorProfileRevision)
                .where(ConnectorProfileRevision.profile_id == profile_id)
                .order_by(ConnectorProfileRevision.revision_number.desc())
                .limit(1)
            )
            if revision is None:
                raise ConnectorProfileServiceError(
                    "profile_has_no_revision", "Connector Profile has no revision", status_code=409
                )
        else:
            revision = await self._get_revision(db, profile_id=profile_id, revision_id=revision_id)
        entries = validate_profile_entries(revision.entries)
        return {
            "schema_version": PROFILE_SCHEMA_VERSION,
            "profile": {
                "name": profile.name,
                "description": profile.description,
            },
            "entries": entries,
        }

    async def import_profile(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        payload: dict[str, Any],
    ) -> tuple[ConnectorProfile, ConnectorProfileRevision]:
        if not isinstance(payload, dict) or set(payload) != {"schema_version", "profile", "entries"}:
            raise ConnectorProfileServiceError("invalid_portable_profile", "Portable profile payload shape is invalid")
        if payload.get("schema_version") != PROFILE_SCHEMA_VERSION:
            raise ConnectorProfileServiceError(
                "unsupported_profile_schema", "Portable profile schema version is unsupported"
            )
        metadata = payload.get("profile")
        if not isinstance(metadata, dict) or set(metadata) - {"name", "description"}:
            raise ConnectorProfileServiceError("invalid_portable_profile", "Portable profile metadata is invalid")

        assert_connector_profile_secret_free(metadata, path="$.profile")
        return await self.create_profile(
            db,
            user_id=user_id,
            name=str(metadata.get("name") or ""),
            description=metadata.get("description"),
            entries=payload.get("entries"),
        )


connector_profile_service = ConnectorProfileService()

__all__ = [
    "ConnectorProfileService",
    "ConnectorProfileServiceError",
    "ResolvedProfileRevision",
    "connector_profile_service",
]
