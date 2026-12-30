"""Allow several saved sign-ins per origin (secondary accounts).

A site is not an identity. The Owner's primary and secondary accounts for the same site are
two saved sign-ins that must coexist; the previous natural key ``(user_id, origin)`` made the
second save silently replace the first.

The key gains ``account_key``: a keyed digest of the identifier
(``SecretEncryption.fingerprint``), never the identifier itself. The same account saved twice
still replaces, a different account coexists, and the table does not gain a plaintext
identifier just to tell accounts apart.

Existing rows keep an empty ``account_key``. Their identifier is sealed, so the digest can only
be computed under the Owner's master key — which this migration must not need. The vault
adopts such a row on its next save of that same account (it decrypts the identifier to confirm
it is the same one) and leaves it untouched otherwise. Nothing is rewritten or dropped here.

``downgrade`` cannot be lossless once a second account exists for one origin: the old key
cannot represent both rows, so it refuses rather than deleting a saved sign-in.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261203_login_accounts"
down_revision = "20261130_login_credentials"
branch_labels = None
depends_on = None


def upgrade():
    # ``batch_alter_table`` keeps this a single portable path for both the client-local SQLite
    # database and PostgreSQL, where dropping a named constraint is not the same statement.
    with op.batch_alter_table("login_credentials") as batch_op:
        batch_op.add_column(
            sa.Column("account_key", sa.String(64), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column("description", sa.String(500), nullable=False, server_default="")
        )
        batch_op.drop_constraint("uq_login_credentials_user_origin", type_="unique")
        batch_op.create_unique_constraint(
            "uq_login_credentials_user_origin_account",
            ["user_id", "origin", "account_key"],
        )


def downgrade():
    connection = op.get_bind()
    duplicated = connection.execute(
        sa.text(
            "SELECT COUNT(*) FROM ("
            "  SELECT user_id, origin FROM login_credentials"
            "  WHERE status = 'active' GROUP BY user_id, origin HAVING COUNT(*) > 1"
            ") AS shared"
        )
    ).scalar()
    if duplicated:
        raise RuntimeError(
            "refusing to downgrade: several saved sign-ins share one origin, and the previous "
            "unique key (user_id, origin) cannot represent them without deleting one"
        )
    with op.batch_alter_table("login_credentials") as batch_op:
        batch_op.drop_constraint("uq_login_credentials_user_origin_account", type_="unique")
        batch_op.create_unique_constraint(
            "uq_login_credentials_user_origin", ["user_id", "origin"]
        )
        batch_op.drop_column("description")
        batch_op.drop_column("account_key")
