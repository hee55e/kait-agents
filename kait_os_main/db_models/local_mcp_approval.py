"""Durable local MCP launch consent, not connector configuration or tool permission."""
from sqlalchemy import Column, String, Integer, Text
from kait_os_main.db_models.database import Base
from kait_os_main.db_models.types import JSONType


class LocalMCPApproval(Base):
    __tablename__ = 'local_mcp_approvals'
    user_id = Column(String(36), primary_key=True)
    connector_id = Column(String(100), primary_key=True)
    review_id = Column(String(36), nullable=False)
    status = Column(String(20), nullable=False)
    contract = Column(JSONType(), nullable=False)
    proof = Column(Text, nullable=False)
    expires_at = Column(Integer, nullable=False)
