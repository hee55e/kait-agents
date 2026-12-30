"""drop deprecated recursion_checkpoints table (unified checkpoints only)

Revision ID: 20260206_drop_recursion_checkpoints
Revises: 20260131_checkpoints
Create Date: 2026-02-06
"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "20260206_drop_recursion_checkpoints"
down_revision = "20260131_checkpoints"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    dialect = conn.dialect.name

    # Deprecated metadata backfill (best-effort)
    try:
        if dialect == "postgresql":
            conn.execute(
                sa.text(
                    """
                    UPDATE checkpoints AS c
                    SET metadata = jsonb_build_object(
                        'recursion_id', r.recursion_id,
                        'iteration', r.iteration,
                        'step', r.step,
                        'phase', r.phase
                    )
                    FROM recursion_checkpoints AS r
                    WHERE c.namespace = 'recursion'
                      AND c.metadata IS NULL
                      AND c.checkpoint_id = r.checkpoint_id::text
                    """
                )
            )
    except Exception:
        # Non-fatal: table may not exist or dialect may not support jsonb_build_object
        pass

    # Drop deprecated table if present
    op.execute("DROP TABLE IF EXISTS recursion_checkpoints")


def downgrade() -> None:
    raise RuntimeError("Irreversible migration: recursion_checkpoints table was deprecated and removed permanently.")
