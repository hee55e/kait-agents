"""add save_tool_history field to processor config

Revision ID: add_save_tool_history
Revises: add_exclude_from_final_context
Create Date: 2025-08-29 00:00:00.000000

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "add_save_tool_history"
down_revision = "add_exclude_from_final_context"
branch_labels = None
depends_on = None


def upgrade():
    """
    도구 사용 기록 저장 옵션을 config JSONB 필드에 추가
    기본값은 false (도구 기록을 히스토리에 저장하지 않음)
    """
    # processor_units 테이블의 config 필드 업데이트
    # save_tool_history 필드를 config JSONB 내부에 추가
    op.execute("""
        UPDATE processor_units
        SET config = jsonb_set(
            COALESCE(config, '{}'::jsonb),
            '{save_tool_history}',
            'false'::jsonb,
            true
        )
        WHERE config IS NULL OR NOT config ? 'save_tool_history'
    """)

    # context_visibility 내부에도 show_tool_calls_in_history 추가 (UI와 호환성)
    op.execute("""
        UPDATE processor_units
        SET config = jsonb_set(
            COALESCE(config, '{}'::jsonb),
            '{context_visibility,show_tool_calls_in_history}',
            'false'::jsonb,
            true
        )
        WHERE config IS NOT NULL 
        AND config ? 'context_visibility'
        AND NOT (config->'context_visibility') ? 'show_tool_calls_in_history'
    """)


def downgrade():
    """
    save_tool_history 필드 제거
    """
    # config에서 save_tool_history 필드 제거
    op.execute("""
        UPDATE processor_units
        SET config = config - 'save_tool_history'
        WHERE config IS NOT NULL AND config ? 'save_tool_history'
    """)

    # context_visibility에서 show_tool_calls_in_history 필드 제거
    op.execute("""
        UPDATE processor_units
        SET config = jsonb_set(
            config,
            '{context_visibility}',
            (config->'context_visibility') - 'show_tool_calls_in_history',
            false
        )
        WHERE config IS NOT NULL 
        AND config ? 'context_visibility'
        AND (config->'context_visibility') ? 'show_tool_calls_in_history'
    """)
