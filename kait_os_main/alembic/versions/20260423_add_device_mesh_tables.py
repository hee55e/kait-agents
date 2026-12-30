"""add device mesh local durability tables

Revision ID: 20260423_add_device_mesh_tables
Revises: 78951600f366
Create Date: 2026-04-23
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision = "20260423_add_device_mesh_tables"
down_revision = "78951600f366"
branch_labels = None
depends_on = None


_JSONB = postgresql.JSONB(astext_type=sa.Text())
_UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "device_identities",
        sa.Column("device_id", sa.String(length=128), nullable=False),
        sa.Column("device_label", sa.String(length=255), nullable=False),
        sa.Column("device_class", sa.String(length=40), nullable=False),
        sa.Column("platform", sa.String(length=40), nullable=False),
        sa.Column("runtime_profile", sa.String(length=40), nullable=False),
        sa.Column("owner_account_id", _UUID, nullable=False),
        sa.Column("installation_id", sa.String(length=128), nullable=False),
        sa.Column("public_key", sa.Text(), nullable=False),
        sa.Column("capability_version", sa.Integer(), nullable=False),
        sa.Column("protocol_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("device_metadata", _JSONB, nullable=False),
        sa.ForeignKeyConstraint(["owner_account_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("device_id"),
        sa.UniqueConstraint("installation_id", name="uq_device_identities_installation_id"),
    )
    op.create_index("idx_device_identities_owner_account", "device_identities", ["owner_account_id"])
    op.create_index("idx_device_identities_platform", "device_identities", ["platform"])

    op.create_table(
        "device_pairings",
        sa.Column("pairing_id", sa.String(length=128), nullable=False),
        sa.Column("initiator_device_id", sa.String(length=128), nullable=False),
        sa.Column("target_device_id", sa.String(length=128), nullable=False),
        sa.Column("owner_account_id", _UUID, nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("trust_level", sa.String(length=80), nullable=False),
        sa.Column("transport_binding", _JSONB, nullable=False),
        sa.Column("scope", _JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pairing_metadata", _JSONB, nullable=False),
        sa.ForeignKeyConstraint(["initiator_device_id"], ["device_identities.device_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["target_device_id"], ["device_identities.device_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_account_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("pairing_id"),
        sa.UniqueConstraint("initiator_device_id", "target_device_id", name="uq_device_pairings_initiator_target"),
    )
    op.create_index("idx_device_pairings_target", "device_pairings", ["target_device_id"])
    op.create_index("idx_device_pairings_status", "device_pairings", ["status"])
    op.create_index("idx_device_pairings_owner", "device_pairings", ["owner_account_id"])

    op.create_table(
        "device_capabilities",
        sa.Column("capability_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("device_id", sa.String(length=128), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("availability", sa.String(length=60), nullable=False),
        sa.Column("privileged", sa.Boolean(), nullable=False),
        sa.Column("requires_confirmation", sa.Boolean(), nullable=False),
        sa.Column("constraints", _JSONB, nullable=False),
        sa.Column("capability_metadata", _JSONB, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["device_id"], ["device_identities.device_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("capability_id"),
        sa.UniqueConstraint("device_id", "name", name="uq_device_capabilities_device_name"),
    )
    op.create_index("idx_device_capabilities_device", "device_capabilities", ["device_id"])
    op.create_index("idx_device_capabilities_name", "device_capabilities", ["name"])

    op.create_table(
        "device_presence",
        sa.Column("device_id", sa.String(length=128), nullable=False),
        sa.Column("online", sa.Boolean(), nullable=False),
        sa.Column("runtime_status", sa.String(length=40), nullable=False),
        sa.Column("battery", _JSONB, nullable=True),
        sa.Column("network", _JSONB, nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_transport", sa.String(length=40), nullable=True),
        sa.Column("presence_metadata", _JSONB, nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["device_identities.device_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("device_id"),
    )
    op.create_index("idx_device_presence_online", "device_presence", ["online"])

    op.create_table(
        "device_outbox",
        sa.Column("envelope_id", sa.String(length=128), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("kind", sa.String(length=80), nullable=False),
        sa.Column("from_device_id", sa.String(length=128), nullable=False),
        sa.Column("to_device_id", sa.String(length=128), nullable=True),
        sa.Column("capability", sa.String(length=255), nullable=True),
        sa.Column("priority", sa.String(length=40), nullable=False),
        sa.Column("envelope", _JSONB, nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("max_retries", sa.Integer(), nullable=False),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("acked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=120), nullable=True),
        sa.Column("last_error_message", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["from_device_id"], ["device_identities.device_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("envelope_id"),
        sa.UniqueConstraint("idempotency_key", name="uq_device_outbox_idempotency_key"),
    )
    op.create_index("idx_device_outbox_status", "device_outbox", ["status"])
    op.create_index("idx_device_outbox_target", "device_outbox", ["to_device_id"])
    op.create_index("idx_device_outbox_next_retry", "device_outbox", ["next_retry_at"])

    op.create_table(
        "device_inbox",
        sa.Column("envelope_id", sa.String(length=128), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("kind", sa.String(length=80), nullable=False),
        sa.Column("from_device_id", sa.String(length=128), nullable=False),
        sa.Column("to_device_id", sa.String(length=128), nullable=True),
        sa.Column("capability", sa.String(length=255), nullable=True),
        sa.Column("envelope", _JSONB, nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("processed", sa.Boolean(), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected", sa.Boolean(), nullable=False),
        sa.Column("rejection_code", sa.String(length=120), nullable=True),
        sa.Column("rejection_message", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("envelope_id"),
        sa.UniqueConstraint("idempotency_key", name="uq_device_inbox_idempotency_key"),
    )
    op.create_index("idx_device_inbox_processed", "device_inbox", ["processed"])
    op.create_index("idx_device_inbox_source", "device_inbox", ["from_device_id"])

    op.create_table(
        "device_event_journal",
        sa.Column("seq", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("event_type", sa.String(length=120), nullable=False),
        sa.Column("envelope_id", sa.String(length=128), nullable=True),
        sa.Column("local_device_id", sa.String(length=128), nullable=False),
        sa.Column("remote_device_id", sa.String(length=128), nullable=True),
        sa.Column("payload", _JSONB, nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("appended_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["local_device_id"], ["device_identities.device_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("seq"),
        sa.UniqueConstraint("idempotency_key", name="uq_device_event_journal_idempotency_key"),
    )
    op.create_index("idx_device_event_journal_event_type", "device_event_journal", ["event_type"])
    op.create_index("idx_device_event_journal_envelope", "device_event_journal", ["envelope_id"])
    op.create_index("idx_device_event_journal_remote", "device_event_journal", ["remote_device_id"])

    op.create_table(
        "device_sync_cursors",
        sa.Column("cursor_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("local_device_id", sa.String(length=128), nullable=False),
        sa.Column("remote_device_id", sa.String(length=128), nullable=False),
        sa.Column("stream_name", sa.String(length=120), nullable=False),
        sa.Column("last_remote_seq", sa.Integer(), nullable=False),
        sa.Column("last_local_seq", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("cursor_metadata", _JSONB, nullable=False),
        sa.ForeignKeyConstraint(["local_device_id"], ["device_identities.device_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("cursor_id"),
        sa.UniqueConstraint("local_device_id", "remote_device_id", "stream_name", name="uq_device_sync_cursor_stream"),
    )

    op.create_table(
        "device_asset_references",
        sa.Column("asset_id", sa.String(length=128), nullable=False),
        sa.Column("owner_device_id", sa.String(length=128), nullable=False),
        sa.Column("uri", sa.Text(), nullable=False),
        sa.Column("mime_type", sa.String(length=255), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("local_path", sa.Text(), nullable=True),
        sa.Column("remote_ref", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("asset_metadata", _JSONB, nullable=False),
        sa.ForeignKeyConstraint(["owner_device_id"], ["device_identities.device_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("asset_id"),
    )
    op.create_index("idx_device_asset_references_owner", "device_asset_references", ["owner_device_id"])


def downgrade() -> None:
    op.drop_index("idx_device_asset_references_owner", table_name="device_asset_references")
    op.drop_table("device_asset_references")
    op.drop_table("device_sync_cursors")
    op.drop_index("idx_device_event_journal_remote", table_name="device_event_journal")
    op.drop_index("idx_device_event_journal_envelope", table_name="device_event_journal")
    op.drop_index("idx_device_event_journal_event_type", table_name="device_event_journal")
    op.drop_table("device_event_journal")
    op.drop_index("idx_device_inbox_source", table_name="device_inbox")
    op.drop_index("idx_device_inbox_processed", table_name="device_inbox")
    op.drop_table("device_inbox")
    op.drop_index("idx_device_outbox_next_retry", table_name="device_outbox")
    op.drop_index("idx_device_outbox_target", table_name="device_outbox")
    op.drop_index("idx_device_outbox_status", table_name="device_outbox")
    op.drop_table("device_outbox")
    op.drop_index("idx_device_presence_online", table_name="device_presence")
    op.drop_table("device_presence")
    op.drop_index("idx_device_capabilities_name", table_name="device_capabilities")
    op.drop_index("idx_device_capabilities_device", table_name="device_capabilities")
    op.drop_table("device_capabilities")
    op.drop_index("idx_device_pairings_owner", table_name="device_pairings")
    op.drop_index("idx_device_pairings_status", table_name="device_pairings")
    op.drop_index("idx_device_pairings_target", table_name="device_pairings")
    op.drop_table("device_pairings")
    op.drop_index("idx_device_identities_platform", table_name="device_identities")
    op.drop_index("idx_device_identities_owner_account", table_name="device_identities")
    op.drop_table("device_identities")
