"""Persist which per-request pricing conditions a ledger entry proves were at base.

Several verified rate cards attach a surcharge to a property of the REQUEST rather
than to token counts (Anthropic: 1h cache writes, batch, fast mode, inference
geography; xAI: priority tier, batch, server-side tool calls). Summing a 30-day
window discards those properties, so the aggregate could only report "conditions not
preserved" and mark every affected model a conditional estimate — a verdict that
fired regardless of what was actually sent, leaving the estimate badge with no signal.

The runtime knows these properties because it builds the request, so each provider
now records what it actually sent (or, for xAI, what the response confirms was
served) into ``token_usage.request_conditions``. This column materializes the derived
verdict next to the usage it explains, for the same reason the sibling pricing
columns exist: ``token_usage`` is TOASTed jsonb with no partial read, and deriving
this at read time would decompress every blob in the window.

``pricing_conditions_at_base`` stores a delimited membership string (``,batch,``) so a
reader can test membership with an unambiguous ``LIKE '%,batch,%'`` on any dialect —
SQLite, used by the contract tests, has no array type. An empty string (``,``) means
the row was stamped and proved nothing; NULL means it was never stamped, a state
readers must never read as "at base".

Nullable with no default, so the ALTER is catalog-only and does not rewrite the table.

Revision ID: 20260801_add_token_ledger_request_conditions
Revises: 20260801_add_token_ledger_pricing_projection
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260801_add_token_ledger_request_conditions"
down_revision = "20260801_add_token_ledger_pricing_projection"
branch_labels = None
depends_on = None

_COLUMN_NAME = "pricing_conditions_at_base"


def _existing_columns(bind) -> set[str]:
    inspector = sa.inspect(bind)
    return {column["name"] for column in inspector.get_columns("token_ledger")}


def upgrade() -> None:
    bind = op.get_bind()
    if _COLUMN_NAME not in _existing_columns(bind):
        op.add_column("token_ledger", sa.Column(_COLUMN_NAME, sa.String(length=255), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if _COLUMN_NAME in _existing_columns(bind):
        op.drop_column("token_ledger", _COLUMN_NAME)
