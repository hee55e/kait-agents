from __future__ import annotations

from sqlalchemy import Boolean, Column, DateTime, Index, Integer, String, Text, func, text

from .database import Base
from .types import JSONType


class ShellCommandState(Base):
    """Latest durable projection for background shell command state."""

    __tablename__ = "shell_command_states"

    command_id = Column(String(255), primary_key=True)

    user_id = Column(String(255), nullable=True, index=True)
    session_id = Column(String(255), nullable=True, index=True)
    ai_instance_id = Column(String(255), nullable=True, index=True)

    tool_name = Column(String(80), nullable=False, default="shell", server_default="shell")
    action = Column(String(40), nullable=False, default="run", server_default="run")
    command_text = Column(Text, nullable=True)
    cwd = Column(Text, nullable=True)
    requested_cwd = Column(Text, nullable=True)
    effective_cwd = Column(Text, nullable=True)
    profile = Column(String(80), nullable=True)
    platform = Column(String(40), nullable=True)
    encoding_hint = Column(String(80), nullable=True)
    command_hint = Column(Text, nullable=True)
    process_pid = Column(Integer, nullable=True)
    process_identity = Column(JSONType(), nullable=True)
    process_tree = Column(JSONType(), nullable=True)

    status = Column(String(32), nullable=False, default="pending", server_default="pending", index=True)
    exit_code = Column(Integer, nullable=True)
    command_success = Column(Boolean, nullable=True)
    terminated_by_user = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    timed_out = Column(Boolean, nullable=False, default=False, server_default=text("false"))

    owner_instance_id = Column(String(255), nullable=True, index=True)
    lease_expires_at = Column(DateTime(timezone=True), nullable=True, index=True)

    started_at = Column(DateTime(timezone=True), nullable=True, index=True)
    finished_at = Column(DateTime(timezone=True), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), index=True)
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
        index=True,
    )

    capture_path = Column(Text, nullable=True)
    capture_error = Column(Text, nullable=True)

    shell_classification = Column(JSONType(), nullable=True)
    shell_validation = Column(JSONType(), nullable=True)
    shell_ui = Column(JSONType(), nullable=True)
    shell_sandbox = Column(JSONType(), nullable=True)

    stdout_tail = Column(Text, nullable=True)
    stderr_tail = Column(Text, nullable=True)

    seq_next = Column(Integer, nullable=False, default=0, server_default="0")
    base_seq = Column(Integer, nullable=False, default=0, server_default="0")

    __table_args__ = (
        Index("ix_shell_command_states_session_status", "session_id", "status"),
        Index("ix_shell_command_states_owner_status", "owner_instance_id", "status"),
        Index("ix_shell_command_states_user_created", "user_id", "created_at"),
    )
