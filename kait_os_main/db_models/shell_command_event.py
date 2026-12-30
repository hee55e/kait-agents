from __future__ import annotations

from sqlalchemy import Column, DateTime, Index, Integer, String, Text, UniqueConstraint, func

from .database import Base
from .types import JSONType


class ShellCommandEvent(Base):
    """Append-only durable event ledger for background shell commands."""

    __tablename__ = "shell_command_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    command_id = Column(String(255), nullable=False, index=True)
    seq = Column(Integer, nullable=False)
    event_type = Column(String(80), nullable=False)
    stream = Column(String(16), nullable=True)
    chunk = Column(Text, nullable=True)
    payload = Column(JSONType(), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), index=True)

    __table_args__ = (
        UniqueConstraint("command_id", "seq", name="uq_shell_command_events_command_seq"),
        Index("ix_shell_command_events_command_created", "command_id", "created_at"),
        Index("ix_shell_command_events_command_event_created", "command_id", "event_type", "created_at"),
    )
