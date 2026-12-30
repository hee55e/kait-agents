"""
KAIT SDK Upload Models - File upload responses
"""

from pydantic import BaseModel


class UploadResponse(BaseModel):
    """파일 업로드 응답"""

    url: str
    filename: str
