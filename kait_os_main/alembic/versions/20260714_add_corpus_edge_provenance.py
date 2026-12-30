"""add explicit corpus edge provenance

Revision ID: 20260714_add_corpus_edge_provenance
Revises: 20260713_add_corpus_projection_work_items
Create Date: 2026-07-14
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260714_add_corpus_edge_provenance"
down_revision = "20260713_add_corpus_projection_work_items"
branch_labels = None
depends_on = None


_ALLOWED_PROVENANCE = "'manual', 'wikilink', 'hierarchy', 'mined'"


def upgrade() -> None:
    op.add_column(
        "corpus_edges",
        sa.Column("provenance", sa.String(length=20), nullable=True),
    )
    op.execute(
        sa.text(
            """
            UPDATE corpus_edges
            SET provenance = CASE
                WHEN relation_type = 'part_of' THEN 'hierarchy'
                WHEN relation_type = 'references' THEN 'wikilink'
                ELSE 'manual'
            END
            WHERE provenance IS NULL
            """
        )
    )
    op.alter_column(
        "corpus_edges",
        "provenance",
        existing_type=sa.String(length=20),
        nullable=False,
        server_default=sa.text("'manual'"),
    )
    op.create_check_constraint(
        "ck_corpus_edges_provenance",
        "corpus_edges",
        f"provenance IN ({_ALLOWED_PROVENANCE})",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_corpus_edges_provenance",
        "corpus_edges",
        type_="check",
    )
    op.drop_column("corpus_edges", "provenance")
