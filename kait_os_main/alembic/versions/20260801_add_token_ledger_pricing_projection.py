"""Materialize the pricing projection on token_ledger.

The per-model cost card reads the model name out of ``token_usage`` (jsonb) for every
row in the window, and the long-context pricing condition additionally needs the
per-request records inside turn-rollup entries. Both force a TOAST decompress per row:
measured on the live 30-day window (58k rows, 1.5 GB TOAST), the model aggregate costs
~3.1 s and a full per-request partition derivation ~30 s. The same facts read from
small columns cost tens of milliseconds with identical answers — the same trade the
chat_messages analytics projection already made (20260730).

Columns:
* ``usage_model`` — verbatim copy of ``token_usage.prompt.model``.
* ``cache_creation_tokens`` — provider-reported cache-write count (copy).
* ``long_context_input/output/cached_tokens``, ``long_context_request_count`` — the
  tokens/requests of this entry attributable to requests that INDIVIDUALLY crossed the
  provider's long-context pricing threshold (turn-rollup entries are split by their
  ``token_usage.iterations`` records).
* ``pricing_rules_version`` — fingerprint of the partition vocabulary
  (``token_billing_parts/contracts/long_context.py``); a rules change marks old rows
  detectably stale instead of silently mispartitioned. Readers count stale rows in the
  same pass, price them at the base rate, and disclose the count.

All columns are nullable with no default, so the ALTER is catalog-only and does not
rewrite the table. NULL means "not yet projected" — a state readers must distinguish
from a measured zero.

Revision ID: 20260801_add_token_ledger_pricing_projection
Revises: 20260731_add_monetary_ledger
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260801_add_token_ledger_pricing_projection"
down_revision = "20260731_add_monetary_ledger"
branch_labels = None
depends_on = None

_PROJECTION_COLUMNS: tuple[tuple[str, sa.types.TypeEngine], ...] = (
    ("usage_model", sa.String(length=255)),
    ("cache_creation_tokens", sa.BigInteger()),
    ("long_context_input_tokens", sa.BigInteger()),
    ("long_context_output_tokens", sa.BigInteger()),
    ("long_context_cached_tokens", sa.BigInteger()),
    ("long_context_request_count", sa.Integer()),
    ("pricing_rules_version", sa.String(length=16)),
)


def _existing_columns(bind) -> set[str]:
    inspector = sa.inspect(bind)
    return {column["name"] for column in inspector.get_columns("token_ledger")}


def upgrade() -> None:
    bind = op.get_bind()
    present = _existing_columns(bind)
    for name, column_type in _PROJECTION_COLUMNS:
        if name not in present:
            op.add_column("token_ledger", sa.Column(name, column_type, nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    present = _existing_columns(bind)
    for name, _ in reversed(_PROJECTION_COLUMNS):
        if name in present:
            op.drop_column("token_ledger", name)
