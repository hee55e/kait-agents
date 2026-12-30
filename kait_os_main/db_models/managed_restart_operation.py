"""Durable fleet-wide managed restart admission and successor evidence."""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)

from .database import Base
from .types import JSONType, UUIDType


class ManagedRestartOperation(Base):
    """Authoritative admission generation and durable fleet restart fence."""

    __tablename__ = "managed_restart_operations"

    operation_id = Column(UUIDType(), nullable=False, default=uuid4)
    request_id = Column(UUIDType(), nullable=False)
    idempotency_key = Column(String(160), nullable=False)
    request_fingerprint = Column(String(64), nullable=False)
    admission_generation = Column(
        BigInteger().with_variant(Integer(), "sqlite"),
        Identity(start=1),
        primary_key=True,
        autoincrement=True,
        nullable=False,
    )
    status = Column(String(40), nullable=False)
    active_slot = Column(Integer, nullable=True)
    caller_execution_id = Column(UUIDType(), nullable=True)
    manifest_payload = Column(JSONType(), nullable=True)
    manifest_digest = Column(String(64), nullable=True)
    request_digest = Column(String(64), nullable=True)
    dispatch_id = Column(UUIDType(), nullable=True)
    dispatch_binding = Column(JSONType(), nullable=True)
    dispatch_binding_digest = Column(String(64), nullable=True)
    status_detail = Column(JSONType(), nullable=True)
    successor_evidence = Column(JSONType(), nullable=True)
    successor_evidence_digest = Column(String(64), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "operation_id",
            name="uq_managed_restart_operations_operation_id",
        ),
        UniqueConstraint(
            "request_id",
            name="uq_managed_restart_operations_request_id",
        ),
        UniqueConstraint(
            "idempotency_key",
            name="uq_managed_restart_operations_idempotency_key",
        ),
        UniqueConstraint(
            "active_slot",
            name="uq_managed_restart_operations_active_slot",
        ),
        UniqueConstraint(
            "dispatch_id",
            name="uq_managed_restart_operations_dispatch_id",
        ),
        CheckConstraint(
            "admission_generation > 0",
            name="ck_managed_restart_operations_generation_positive",
        ),
        CheckConstraint(
            "length(request_fingerprint) = 64",
            name="ck_managed_restart_operations_fingerprint_length",
        ),
        CheckConstraint(
            "manifest_digest IS NULL OR length(manifest_digest) = 64",
            name="ck_managed_restart_operations_manifest_digest_length",
        ),
        CheckConstraint(
            "request_digest IS NULL OR length(request_digest) = 64",
            name="ck_managed_restart_operations_request_digest_length",
        ),
        CheckConstraint(
            "dispatch_binding_digest IS NULL OR length(dispatch_binding_digest) = 64",
            name="ck_managed_restart_operations_dispatch_digest_length",
        ),
        CheckConstraint(
            "active_slot IS NULL OR active_slot = 1",
            name="ck_managed_restart_operations_active_slot",
        ),
        CheckConstraint(
            "((status IN ('fenced', 'requesting', 'awaiting_acks', "
            "'precommit_verified', 'dispatching', 'dispatched', "
            "'awaiting_successor', 'verification_required')) AND active_slot = 1 "
            "AND completed_at IS NULL) "
            "OR ((status = 'completed') AND active_slot IS NULL "
            "AND completed_at IS NOT NULL AND successor_evidence IS NOT NULL "
            "AND successor_evidence_digest IS NOT NULL) "
            "OR ((status = 'failed') AND active_slot IS NULL "
            "AND completed_at IS NOT NULL)",
            name="ck_managed_restart_operations_status_active_slot",
        ),
        CheckConstraint(
            "successor_evidence_digest IS NULL OR length(successor_evidence_digest) = 64",
            name="ck_managed_restart_operations_successor_digest_length",
        ),
        Index(
            "ix_managed_restart_operations_status_updated",
            "status",
            "updated_at",
        ),
        {"sqlite_autoincrement": True},
    )


class ManagedRestartRequestAlias(Base):
    """Append-only transport request identity bound to one admitted operation."""

    __tablename__ = "managed_restart_request_aliases"

    request_id = Column(UUIDType(), primary_key=True, nullable=False)
    operation_id = Column(
        UUIDType(),
        ForeignKey("managed_restart_operations.operation_id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        Index(
            "ix_managed_restart_request_aliases_operation",
            "operation_id",
            "created_at",
        ),
    )


class ManagedRestartSuccessorComponentEvidence(Base):
    """Immutable authoritative readiness receipt for one successor component."""

    __tablename__ = "managed_restart_successor_component_evidence"

    evidence_id = Column(UUIDType(), primary_key=True, nullable=False, default=uuid4)
    operation_id = Column(
        UUIDType(),
        ForeignKey("managed_restart_operations.operation_id", ondelete="RESTRICT"),
        nullable=False,
    )
    component = Column(String(120), nullable=False)
    dispatch_id = Column(UUIDType(), nullable=False)
    successor_process_generation = Column(UUIDType(), nullable=False)
    ready = Column(Boolean, nullable=False)
    evidence_payload = Column(JSONType(), nullable=False)
    evidence_digest = Column(String(64), nullable=False)
    observed_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "operation_id",
            "component",
            name="uq_managed_restart_successor_component",
        ),
        CheckConstraint(
            "ready = true",
            name="ck_managed_restart_successor_component_ready",
        ),
        CheckConstraint(
            "length(evidence_digest) = 64",
            name="ck_managed_restart_successor_component_digest_length",
        ),
        Index(
            "ix_managed_restart_successor_component_operation",
            "operation_id",
            "created_at",
        ),
    )


__all__ = [
    "ManagedRestartOperation",
    "ManagedRestartRequestAlias",
    "ManagedRestartSuccessorComponentEvidence",
]
