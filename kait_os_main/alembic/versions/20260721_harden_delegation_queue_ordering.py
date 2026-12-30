"""harden delegation queue ordering

Revision ID: 20260721_harden_delegation_queue_ordering
Revises: 20260719_add_board_compaction_handoffs
Create Date: 2026-07-21
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20260721_harden_delegation_queue_ordering"
down_revision = "20260719_add_board_compaction_handoffs"
branch_labels = None
depends_on = None


def _repair_duplicate_positions() -> None:
    """Renumber existing queue rows deterministically before enforcing uniqueness."""

    connection = op.get_bind()
    rows = list(
        connection.execute(
            sa.text(
                "SELECT queue_item_id, user_id, worker_session_id "
                "FROM delegation_queue_items "
                "ORDER BY user_id, worker_session_id, position, created_at, queue_item_id"
            )
        ).mappings()
    )
    current_scope: tuple[str, str] | None = None
    next_position = 0
    for row in rows:
        scope = (str(row["user_id"]), str(row["worker_session_id"]))
        if scope != current_scope:
            current_scope = scope
            next_position = 1
        else:
            next_position += 1
        connection.execute(
            sa.text(
                "UPDATE delegation_queue_items "
                "SET position = :position WHERE queue_item_id = :queue_item_id"
            ),
            {"position": next_position, "queue_item_id": row["queue_item_id"]},
        )


def upgrade() -> None:
    _repair_duplicate_positions()
    with op.batch_alter_table("delegation_queue_items") as batch_op:
        batch_op.create_unique_constraint(
            "uq_delegation_queue_worker_position",
            ["user_id", "worker_session_id", "position"],
        )


def downgrade() -> None:
    with op.batch_alter_table("delegation_queue_items") as batch_op:
        batch_op.drop_constraint(
            "uq_delegation_queue_worker_position",
            type_="unique",
        )
