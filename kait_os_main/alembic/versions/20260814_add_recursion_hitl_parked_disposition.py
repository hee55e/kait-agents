"""add recursion HITL parked restart-recovery disposition

Revision ID: 20260814_add_recursion_hitl_parked_disposition
Revises: 20260812_add_ai_profile_image_urls
Create Date: 2026-08-14
"""

from __future__ import annotations

from alembic import op


revision = "20260814_add_recursion_hitl_parked_disposition"
down_revision = "20260812_add_ai_profile_image_urls"
branch_labels = None
depends_on = None

_RECOVERY_DISPOSITIONS_WITH_PARKED_HITL = (
    "'claimed', 'verification_required', 'hold_unresolved_tool', "
    "'recursion_hitl_parked', 'continuation_created'"
)
_RECOVERY_DISPOSITIONS_BEFORE_PARKED_HITL = (
    "'claimed', 'verification_required', 'hold_unresolved_tool', "
    "'continuation_created'"
)


def _replace_constraint(allowed_values: str) -> None:
    with op.batch_alter_table("execution_states") as batch_op:
        batch_op.drop_constraint(
            "ck_execution_states_recovery_disposition",
            type_="check",
        )
        batch_op.create_check_constraint(
            "ck_execution_states_recovery_disposition",
            f"recovery_disposition IS NULL OR recovery_disposition IN ({allowed_values})",
        )


def upgrade() -> None:
    _replace_constraint(_RECOVERY_DISPOSITIONS_WITH_PARKED_HITL)


def downgrade() -> None:
    _replace_constraint(_RECOVERY_DISPOSITIONS_BEFORE_PARKED_HITL)
