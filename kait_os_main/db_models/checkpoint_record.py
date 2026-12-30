"""
Checkpoint Record Model - 스냅샷/재개 공용 체크포인트 저장
"""

from sqlalchemy import Column, DateTime, ForeignKey, Index, String, func

from .database import Base
from .types import JSONType, UUIDType


class CheckpointRecord(Base):
    """공용 체크포인트 테이블"""

    __tablename__ = "checkpoints"

    checkpoint_id = Column(String(64), primary_key=True)
    namespace = Column(String(32), nullable=False, index=True)

    session_id = Column(
        UUIDType(),
        ForeignKey("chat_sessions.session_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    ai_instance_id = Column(
        UUIDType(),
        ForeignKey("ai_instances.ai_instance_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    user_id = Column(
        UUIDType(),
        ForeignKey("users.user_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    payload = Column(JSONType(), nullable=False)
    # SQLAlchemy Declarative에서 metadata는 예약어라 컬럼명만 유지하고 속성명은 변경
    metadata_ = Column("metadata", JSONType(), nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("ix_checkpoints_namespace_session_created", "namespace", "session_id", "created_at"),
        Index("ix_checkpoints_namespace_user_created", "namespace", "user_id", "created_at"),
    )

    @property
    def state(self) -> dict:
        """protocols.CheckpointRecord와 동일한 필드명(state) alias"""
        return self.payload

    @state.setter
    def state(self, value: dict) -> None:
        self.payload = value
