"""repair PlanningScope session identity after the active-work backfill

Revision ID: 20260903_repair_planning_scope_session_identity
Revises: 20260902_planning_scope_active_work_bindings
Create Date: 2026-09-03

`planning_scopes.session_id` is the session identity owner.  The UUID embedded
in a legacy `scope_key` is consulted once, only for rows whose typed
`session_id` is null.  Non-null typed values are preserved; session namespace
keys are rewritten to them, with selector suffixes retained.  Every mutation is
recorded in a migration-owned repair table so downgrade can restore the exact
pre-migration key and binding values.
"""

from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "20260903_repair_planning_scope_session_identity"
down_revision = "20260902_planning_scope_active_work_bindings"
branch_labels = None
depends_on = None

REPAIR_TABLE = "planning_scope_session_identity_repairs_20260903"
SESSION_UUID_CAPTURE = (
    r"^session:([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12})(::.*)?$"
)
SESSION_SCOPE_PATTERN = (
    r"^session:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(::.*)?$"
)

_SESSION_BINDING_CTE = f"""
WITH scope_inventory AS (
    SELECT
        planning.scope_key,
        planning.user_id,
        planning.session_id,
        planning.ai_instance_id,
        CASE
            WHEN planning.scope_key ~ '{SESSION_SCOPE_PATTERN}'
            THEN substring(
                planning.scope_key
                from '{SESSION_UUID_CAPTURE}'
            )::uuid
            ELSE NULL
        END AS legacy_key_session_id,
        CASE
            WHEN position('::' in planning.scope_key) > 0
            THEN substring(planning.scope_key from position('::' in planning.scope_key))
            ELSE ''
        END AS selector_suffix
    FROM planning_scopes AS planning
), classified AS (
    SELECT
        inventory.*,
        key_session.session_id AS existing_key_session_id,
        key_session.user_id AS key_session_user_id,
        key_session.ai_instance_id AS key_session_ai_instance_id,
        typed_session.session_id AS existing_typed_session_id,
        typed_session.user_id AS typed_session_user_id,
        typed_session.ai_instance_id AS typed_session_ai_instance_id,
        CASE
            WHEN inventory.scope_key NOT LIKE 'session:%' THEN 'non_session_namespace'
            WHEN inventory.session_id IS NULL
                 AND inventory.legacy_key_session_id IS NULL THEN 'legacy_null_invalid_key'
            WHEN inventory.session_id IS NULL
                 AND key_session.session_id IS NULL THEN 'legacy_null_orphan_session'
            WHEN inventory.session_id IS NULL
                 AND key_session.user_id IS DISTINCT FROM inventory.user_id THEN 'legacy_null_owner_mismatch'
            WHEN inventory.session_id IS NULL THEN 'legacy_null_repairable'
            WHEN typed_session.session_id IS NULL THEN 'typed_orphan_session'
            WHEN typed_session.user_id IS DISTINCT FROM inventory.user_id THEN 'typed_owner_mismatch'
            WHEN inventory.legacy_key_session_id IS DISTINCT FROM inventory.session_id THEN 'typed_scope_key_mismatch'
            WHEN inventory.ai_instance_id IS DISTINCT FROM typed_session.ai_instance_id THEN 'typed_ai_mismatch'
            ELSE 'canonical_session_binding'
        END AS classification,
        CASE
            WHEN inventory.session_id IS NOT NULL
                 AND typed_session.session_id IS NOT NULL
                 AND typed_session.user_id = inventory.user_id
                 AND inventory.scope_key LIKE 'session:%'
            THEN 'session:' || inventory.session_id::text || inventory.selector_suffix
            ELSE inventory.scope_key
        END AS target_scope_key
    FROM scope_inventory AS inventory
    LEFT JOIN chat_sessions AS key_session
      ON key_session.session_id = inventory.legacy_key_session_id
    LEFT JOIN chat_sessions AS typed_session
      ON typed_session.session_id = inventory.session_id
)
"""

INVENTORY_SQL = _SESSION_BINDING_CTE + """
SELECT classification, count(*)::bigint AS row_count
FROM classified
GROUP BY classification
ORDER BY classification
"""

INVENTORY_SAMPLE_SQL = _SESSION_BINDING_CTE + """
SELECT
    scope_key,
    user_id,
    session_id,
    ai_instance_id,
    legacy_key_session_id,
    typed_session_ai_instance_id,
    classification,
    target_scope_key
FROM classified
WHERE classification NOT IN ('canonical_session_binding', 'non_session_namespace')
ORDER BY classification, scope_key
LIMIT :sample_limit
"""

BLOCKING_ROWS_SQL = _SESSION_BINDING_CTE + """
SELECT scope_key, classification
FROM classified
WHERE classification IN ('typed_orphan_session', 'typed_owner_mismatch')
ORDER BY scope_key
LIMIT 20
"""

COLLISIONS_SQL = _SESSION_BINDING_CTE + """
SELECT candidate.scope_key, candidate.target_scope_key
FROM classified AS candidate
JOIN planning_scopes AS occupied
  ON occupied.scope_key = candidate.target_scope_key
 AND occupied.scope_key <> candidate.scope_key
WHERE candidate.classification = 'typed_scope_key_mismatch'
UNION ALL
SELECT min(candidate.scope_key) AS scope_key, candidate.target_scope_key
FROM classified AS candidate
WHERE candidate.classification = 'typed_scope_key_mismatch'
GROUP BY candidate.target_scope_key
HAVING count(*) > 1
ORDER BY target_scope_key, scope_key
LIMIT 20
"""

PLANNING_INDEX_NAME = "ix_planning_scopes_active_work"
PLANNING_INDEX_SQL = """
    CREATE INDEX ix_planning_scopes_active_work
    ON planning_scopes (user_id, ai_instance_id, updated_at DESC, scope_key DESC)
    INCLUDE (session_id)
    WHERE session_id IS NOT NULL
      AND ai_instance_id IS NOT NULL
      AND scope_key LIKE 'session:%'
"""
PREVIOUS_PLANNING_INDEX_SQL = """
    CREATE INDEX ix_planning_scopes_active_work
    ON planning_scopes (user_id, ai_instance_id, updated_at DESC, scope_key DESC)
    INCLUDE (session_id)
    WHERE session_id IS NOT NULL
      AND ai_instance_id IS NOT NULL
"""


def _fail_if_rows(bind, sql: str, *, message: str) -> None:
    rows = bind.execute(text(sql)).mappings().all()
    if rows:
        raise RuntimeError(f"{message}: {rows}")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    _fail_if_rows(
        bind,
        BLOCKING_ROWS_SQL,
        message="PlanningScope typed session binding has missing or cross-user ChatSession authority",
    )
    _fail_if_rows(
        bind,
        COLLISIONS_SQL,
        message="PlanningScope canonical session scope_key repair would collide",
    )

    op.execute(
        f"""
        CREATE TABLE {REPAIR_TABLE} (
            original_scope_key text PRIMARY KEY,
            repaired_scope_key text NOT NULL UNIQUE,
            original_session_id uuid NULL,
            repaired_session_id uuid NULL,
            original_ai_instance_id uuid NULL,
            repaired_ai_instance_id uuid NULL,
            repair_kind text NOT NULL,
            repaired_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )

    # The only legacy fallback: parse scope_key when the typed session_id is
    # null, require an existing same-user session, then persist the typed owner.
    op.execute(
        f"""
        INSERT INTO {REPAIR_TABLE} (
            original_scope_key,
            repaired_scope_key,
            original_session_id,
            repaired_session_id,
            original_ai_instance_id,
            repaired_ai_instance_id,
            repair_kind
        )
        SELECT
            planning.scope_key,
            planning.scope_key,
            planning.session_id,
            sessions.session_id,
            planning.ai_instance_id,
            sessions.ai_instance_id,
            'legacy_null_binding'
        FROM planning_scopes AS planning
        JOIN chat_sessions AS sessions
          ON sessions.session_id = substring(
                planning.scope_key
                from '{SESSION_UUID_CAPTURE}'
             )::uuid
         AND sessions.user_id = planning.user_id
        WHERE planning.session_id IS NULL
          AND planning.scope_key ~ '{SESSION_SCOPE_PATTERN}'
        """
    )
    op.execute(
        f"""
        UPDATE planning_scopes AS planning
        SET session_id = repair.repaired_session_id,
            ai_instance_id = repair.repaired_ai_instance_id
        FROM {REPAIR_TABLE} AS repair
        WHERE repair.repair_kind = 'legacy_null_binding'
          AND planning.scope_key = repair.original_scope_key
        """
    )

    # For non-null typed bindings, never parse the key as authority.  Rewrite
    # the session namespace prefix to the typed value and preserve `::selector`.
    op.execute(
        f"""
        INSERT INTO {REPAIR_TABLE} (
            original_scope_key,
            repaired_scope_key,
            original_session_id,
            repaired_session_id,
            original_ai_instance_id,
            repaired_ai_instance_id,
            repair_kind
        )
        SELECT
            planning.scope_key,
            'session:' || planning.session_id::text ||
                CASE
                    WHEN position('::' in planning.scope_key) > 0
                    THEN substring(planning.scope_key from position('::' in planning.scope_key))
                    ELSE ''
                END,
            planning.session_id,
            planning.session_id,
            planning.ai_instance_id,
            sessions.ai_instance_id,
            CASE
                WHEN planning.scope_key = 'session:' || planning.session_id::text ||
                    CASE
                        WHEN position('::' in planning.scope_key) > 0
                        THEN substring(planning.scope_key from position('::' in planning.scope_key))
                        ELSE ''
                    END
                THEN 'typed_ai_binding'
                ELSE 'typed_scope_key_binding'
            END
        FROM planning_scopes AS planning
        JOIN chat_sessions AS sessions
          ON sessions.session_id = planning.session_id
         AND sessions.user_id = planning.user_id
        WHERE planning.session_id IS NOT NULL
          AND planning.scope_key LIKE 'session:%'
          AND (
              planning.scope_key <> 'session:' || planning.session_id::text ||
                  CASE
                      WHEN position('::' in planning.scope_key) > 0
                      THEN substring(planning.scope_key from position('::' in planning.scope_key))
                      ELSE ''
                  END
              OR planning.ai_instance_id IS DISTINCT FROM sessions.ai_instance_id
          )
        """
    )
    op.execute(
        f"""
        UPDATE planning_scopes AS planning
        SET scope_key = repair.repaired_scope_key,
            ai_instance_id = repair.repaired_ai_instance_id
        FROM {REPAIR_TABLE} AS repair
        WHERE repair.repair_kind IN ('typed_ai_binding', 'typed_scope_key_binding')
          AND planning.scope_key = repair.original_scope_key
        """
    )

    op.execute(f"DROP INDEX IF EXISTS {PLANNING_INDEX_NAME}")
    op.execute(PLANNING_INDEX_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute(f"DROP INDEX IF EXISTS {PLANNING_INDEX_NAME}")
    op.execute(PREVIOUS_PLANNING_INDEX_SQL)

    _fail_if_rows(
        bind,
        f"""
        SELECT repair.original_scope_key, repair.repaired_scope_key
        FROM {REPAIR_TABLE} AS repair
        LEFT JOIN planning_scopes AS current
          ON current.scope_key = repair.repaired_scope_key
        WHERE current.scope_key IS NULL
        ORDER BY repair.original_scope_key
        LIMIT 20
        """,
        message="PlanningScope downgrade cannot find a repaired row",
    )
    _fail_if_rows(
        bind,
        f"""
        SELECT repair.original_scope_key, repair.repaired_scope_key
        FROM {REPAIR_TABLE} AS repair
        JOIN planning_scopes AS occupied
          ON occupied.scope_key = repair.original_scope_key
         AND occupied.scope_key <> repair.repaired_scope_key
        ORDER BY repair.original_scope_key
        LIMIT 20
        """,
        message="PlanningScope downgrade original scope_key is occupied",
    )

    op.execute(
        f"""
        UPDATE planning_scopes AS planning
        SET scope_key = repair.original_scope_key,
            session_id = repair.original_session_id,
            ai_instance_id = repair.original_ai_instance_id
        FROM {REPAIR_TABLE} AS repair
        WHERE planning.scope_key = repair.repaired_scope_key
        """
    )
    op.execute(f"DROP TABLE {REPAIR_TABLE}")
