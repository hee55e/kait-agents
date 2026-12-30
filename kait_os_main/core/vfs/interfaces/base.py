# kait_os_main/core/vfs/interfaces/base.py
"""
Virtual File System Interface
가상 파일 시스템의 핵심 인터페이스 정의
"""

from abc import ABC, abstractmethod
from enum import Enum
from typing import AsyncGenerator, Protocol
from datetime import UTC, datetime


class FileType(str, Enum):
    FILE = "file"
    DIRECTORY = "directory"


class FileNode:
    """가상 파일 노드 메타데이터"""
    def __init__(
        self,
        name: str,
        path: str,
        type: FileType,
        size: int = 0,
        modified_at: datetime | None = None,
        metadata: dict | None = None
    ):
        self.name = name
        self.path = path  # Absolute virtual path (e.g., /processors/my_node.llm)
        self.type = type
        self.size = size
        self.modified_at = modified_at or datetime.now(UTC)
        self.metadata = metadata or {}


class IVirtualFileSystem(ABC):
    """
    Virtual File System Interface
    DB나 메모리 등의 데이터를 파일 시스템처럼 다루는 표준 인터페이스
    """

    @abstractmethod
    async def stat(self, path: str) -> FileNode | None:
        """파일 정보 조회"""
        pass

    @abstractmethod
    async def list_dir(self, path: str) -> list[FileNode]:
        """디렉토리 내용 조회"""
        pass

    @abstractmethod
    async def read_file(self, path: str) -> str:
        """파일 내용 읽기 (Text)"""
        pass

    @abstractmethod
    async def write_file(self, path: str, content: str) -> bool:
        """파일 내용 쓰기"""
        pass

    @abstractmethod
    async def create_dir(self, path: str) -> bool:
        """디렉토리 생성"""
        pass

    @abstractmethod
    async def delete(self, path: str) -> bool:
        """파일/디렉토리 삭제"""
        pass

    @abstractmethod
    async def move(self, src_path: str, dest_path: str) -> bool:
        """이동/이름 변경"""
        pass
