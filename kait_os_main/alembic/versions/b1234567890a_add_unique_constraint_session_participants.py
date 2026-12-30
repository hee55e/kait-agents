"""Add unique constraint to session_participants

Revision ID: b1234567890a
Revises: a29490c3ffa5
Create Date: 2025-09-15 10:00:00.000000

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "b1234567890a"
down_revision = "6dc1dc1ad0b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Create unique constraint on session_participants
    # But first clean up any duplicates
    op.execute("""
        DELETE FROM session_participants a USING session_participants b
        WHERE a.id > b.id
        AND a.session_id = b.session_id
        AND a.participant_id = b.participant_id
    """)

    # Now add the unique constraint
    op.create_unique_constraint("uq_session_participant", "session_participants", ["session_id", "participant_id"])


def downgrade() -> None:
    # Drop the unique constraint
    op.drop_constraint("uq_session_participant", "session_participants", type_="unique")
