# 파일명: db_models/sandbox_node.py

import uuid

from sqlalchemy import Column, ForeignKey, String

from .database import Base
from .types import JSONType, UUIDType


class SandboxNode(Base):
    """
    사용자 정의 샌드박스 노드 모델.
    각 샌드박스 노드는 재사용 가능한 Python 코드 실행 부품입니다.
    """

    __tablename__ = "sandbox_nodes"

    sandbox_node_id = Column(UUIDType(), primary_key=True, default=uuid.uuid4)
    # null 허용: 시스템 기본 샌드박스 노드용 (글로벌 노드)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=True, index=True)

    # 시스템 전체에서 고유
    name = Column(String, nullable=False, unique=True)
    description = Column(String)

    # 샌드박스 노드 타입 (e.g., 'sandbox_data_transformer')
    node_type = Column(String, nullable=False, index=True)

    # 샌드박스 노드 설정
    # {
    #   "implementation": {
    #     "type": "python",
    #     "code": "def execute(ctx, input_data, node_data, **kwargs): ..."
    #   },
    #   "timeout_seconds": 5,
    #   "allowed_modules": ["json", "datetime"],
    #   "max_memory_mb": 128
    # }
    config = Column(JSONType(), nullable=False, default=dict)
