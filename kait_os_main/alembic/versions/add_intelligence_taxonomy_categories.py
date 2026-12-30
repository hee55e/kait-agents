"""Add Intelligence Taxonomy categories to ProcessorUnit and AIInstance

Revision ID: add_intelligence_taxonomy
Revises:
Create Date: 2025-09-16

This migration adds category fields to ProcessorUnit and AIInstance tables
to support hierarchical organization of AI components.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers
revision = "add_intelligence_taxonomy"
down_revision = "b1234567890a"  # Previous migration: unique constraint for session participants
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add category columns with default value and index"""

    # Add category column to processor_units table
    op.add_column(
        "processor_units",
        sa.Column("category", sa.String(), nullable=False, server_default=sa.text("'_uncategorized'::text")),
    )

    # Create index for processor_units category
    op.create_index("ix_processor_units_category", "processor_units", ["category"], unique=False)

    # Add category column to ai_instances table
    op.add_column(
        "ai_instances",
        sa.Column("category", sa.String(), nullable=False, server_default=sa.text("'_uncategorized'::text")),
    )

    # Create index for ai_instances category
    op.create_index("ix_ai_instances_category", "ai_instances", ["category"], unique=False)

    # Optional: Update existing records with default categories
    # This is where we can categorize the 19 existing ProcessorUnits
    op.execute("""
        UPDATE processor_units
        SET category = CASE
            -- Analysis & Strategy
            WHEN name IN ('System Architect', 'Strategic Forecaster', 'The Market Analyst')
                THEN 'analysis.strategy'

            -- Creativity & Expression
            WHEN name IN ('Concept Visualizer', 'Story Weaver', 'Gourmet Muse', 'The Sommelier')
                THEN 'creativity.expression'

            -- Technology & Development
            WHEN name IN ('Code Guardian', 'Documentation Scribe', 'The Engineer')
                THEN 'technology.development'

            -- Human & Society
            WHEN name IN ('The Mediator', 'The Jungian Analyst')
                THEN 'human.society'

            -- Challenge & Verification
            WHEN name IN ('Ethos Inquisitor', 'Devil''s Advocate', 'Sun Tzu, the Strategist', 'The Jester')
                THEN 'challenge.verification'

            -- Meta & Management
            WHEN name = 'Self-Reflector'
                THEN 'meta.management'

            -- Knowledge & Inquiry
            WHEN name IN ('The Socratic Tutor', 'The Naturalist')
                THEN 'knowledge.inquiry'

            -- Default
            ELSE '_uncategorized'
        END
        WHERE category = '_uncategorized'
    """)


def downgrade() -> None:
    """Remove category columns and indexes"""

    # Drop indexes
    op.drop_index("ix_processor_units_category", table_name="processor_units")
    op.drop_index("ix_ai_instances_category", table_name="ai_instances")

    # Drop columns
    op.drop_column("processor_units", "category")
    op.drop_column("ai_instances", "category")
