"""
KAIT Viewport Module - Backend-Centric Architecture

이 모듈은 AI가 제어할 수 있는 뷰포트 세션을 관리합니다.
프론트엔드는 순수 렌더러이고, 모든 로직은 백엔드에서 처리됩니다.

주요 컴포넌트:
- ViewportSlotRegistry: manifest.json 기반 슬롯 자동 발견
- ViewportSessionManager: 세션 생명주기 관리
- BaseViewportSession: 모든 슬롯의 기본 클래스

Directory Structure:
    viewport/
    ├── __init__.py
    ├── base.py              # BaseViewportSession
    ├── registry.py          # ViewportSlotRegistry
    ├── manager.py           # ViewportSessionManager
    └── slots/
        ├── browser/         # Playwright 기반 브라우저
        ├── terminal/        # PTY 기반 터미널
        ├── code/            # 파일/LSP 기반 코드 에디터
        ├── preview/         # 미디어 프리뷰
        ├── graph/           # 그래프 캔버스 (특수)
        └── webview/         # 범용 웹뷰
"""

from .base import BaseViewportSession, ViewportSessionStatus
from .context_envelope import (
    ViewportAttachmentManifest,
    ViewportAttachmentManifestRow,
    ViewportContextEnvelope,
    ViewportContextMeta,
    ViewportContextViewport,
)
from .manager import ViewportSessionManager
from .registry import ViewportSlotRegistry

__all__ = [
    "BaseViewportSession",
    "ViewportSessionStatus",
    "ViewportAttachmentManifest",
    "ViewportAttachmentManifestRow",
    "ViewportContextEnvelope",
    "ViewportContextMeta",
    "ViewportContextViewport",
    "ViewportSlotRegistry",
    "ViewportSessionManager",
]
