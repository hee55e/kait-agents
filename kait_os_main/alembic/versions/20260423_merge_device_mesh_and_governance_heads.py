"""merge device mesh and governance migration heads

Revision ID: 20260423_merge_device_mesh_and_governance_heads
Revises: 20260423_add_device_mesh_tables, 20260423_add_governance_mode_tables
Create Date: 2026-04-23
"""

from __future__ import annotations


revision = "20260423_merge_device_mesh_and_governance_heads"
down_revision = ("20260423_add_device_mesh_tables", "20260423_add_governance_mode_tables")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
