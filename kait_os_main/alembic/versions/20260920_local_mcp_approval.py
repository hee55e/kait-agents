"""Add durable exact local MCP consent (configuration remains UserConnector-owned)."""
from alembic import op
import sqlalchemy as sa

revision = '20260920_local_mcp_approval'
down_revision = '20260905_session_turn_search_result_ts'
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table('local_mcp_approvals'):
        op.create_table('local_mcp_approvals',
            sa.Column('user_id', sa.String(36), primary_key=True),
            sa.Column('connector_id', sa.String(100), primary_key=True),
            sa.Column('review_id', sa.String(36), nullable=False),
            sa.Column('status', sa.String(20), nullable=False),
            sa.Column('contract', sa.JSON(), nullable=False),
            sa.Column('proof', sa.Text(), nullable=False),
            sa.Column('expires_at', sa.Integer(), nullable=False),
        )


def downgrade():
    op.drop_table('local_mcp_approvals')
