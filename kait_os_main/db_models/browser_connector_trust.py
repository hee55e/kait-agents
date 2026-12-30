"""Browser connector pairing trusts (``services/browser/connector_trust.py`` is the only writer).

One row = one browser profile the owner approved once for one KAIT account on one KAIT
installation. ``key_encrypted`` holds the pairing key K (``SecretEncryption.encrypt_secrets``);
it is never returned by an API. A ``revoked`` row is a tombstone kept only until the browser
confirms the revocation (then deleted) or for 90 days.
"""

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, String, Text

from kait_os_main.db_models.database import Base
from kait_os_main.db_models.types import JSONType, UUIDType


class BrowserConnectorTrust(Base):
    __tablename__ = "browser_connector_trusts"

    trust_id = Column(String(32), primary_key=True)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    install_id = Column(String(32), nullable=False)
    extension_id = Column(String(32), nullable=False)
    browser_family = Column(String(32), nullable=False)
    profile_directory = Column(String(64), nullable=True)
    status = Column(String(16), nullable=False)
    key_encrypted = Column(Text, nullable=False)
    key_created_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)
    activated_at = Column(DateTime(timezone=True), nullable=True)
    last_auth_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoked_by = Column(String(16), nullable=True)
    revoke_delivered_at = Column(DateTime(timezone=True), nullable=True)
    extension_version = Column(String(64), nullable=False, default="")
    browser_product = Column(String(128), nullable=False, default="")
    # "metadata" is reserved on declarative classes; the column keeps the name.
    details = Column("metadata", JSONType(), nullable=False, default=dict)

    __table_args__ = (
        CheckConstraint("status IN ('pending', 'active', 'revoked')", name="ck_browser_connector_trust_status"),
        CheckConstraint(
            "revoked_by IS NULL OR revoked_by IN ('studio', 'browser', 'system')",
            name="ck_browser_connector_trust_revoked_by",
        ),
        Index("ix_browser_connector_trusts_install_user", "install_id", "user_id"),
    )
