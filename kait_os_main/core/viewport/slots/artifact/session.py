"""
ArtifactViewportSession - AI-Generated Artifact Renderer Session

AI가 생성한 아티팩트(HTML/JS/React 등)를 샌드박스 iframe에서 렌더링합니다.
Claude의 Artifacts 기능과 유사한 동적 콘텐츠 표시를 지원합니다.

핵심 원칙:
- 백엔드는 콘텐츠와 메타데이터만 관리
- 실제 렌더링은 프론트엔드 샌드박스 iframe에서 수행
- AI는 스트리밍으로 콘텐츠를 점진적으로 생성 가능
- 보안을 위해 sandbox 속성으로 격리
"""

import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from ...base import BaseViewportSession, ViewportSessionStatus

logger = logging.getLogger(__name__)


class ArtifactType(str, Enum):
    """지원되는 아티팩트 타입"""

    HTML = "html"
    REACT = "react"
    SVG = "svg"
    MERMAID = "mermaid"
    CODE = "code"


# 아티팩트 타입별 기본 템플릿
ARTIFACT_TEMPLATES = {
    ArtifactType.HTML: """<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; }
    </style>
    {styles}
</head>
<body>
    {content}
    {scripts}
</body>
</html>""",
    ArtifactType.REACT: """<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <script src="https://unpkg.com/react@18/umd/react.development.js"></script>
    <script src="https://unpkg.com/react-dom@18/umd/react-dom.development.js"></script>
    <script src="https://unpkg.com/@babel/standalone/babel.min.js"></script>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; }
        #root { width: 100%; height: 100vh; }
    </style>
    {styles}
</head>
<body>
    <div id="root"></div>
    <script type="text/babel">
        {content}

        const container = document.getElementById('root');
        const root = ReactDOM.createRoot(container);
        root.render(<App />);
    </script>
</body>
</html>""",
    ArtifactType.SVG: """<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <style>
        body { display: flex; justify-content: center; align-items: center; min-height: 100vh; margin: 0; background: #1e1e1e; }
        svg { max-width: 100%; max-height: 100vh; }
    </style>
</head>
<body>
    {content}
</body>
</html>""",
    ArtifactType.MERMAID: """<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <script src="https://cdn.jsdelivr.net/npm/mermaid/dist/mermaid.min.js"></script>
    <style>
        body { display: flex; justify-content: center; align-items: center; min-height: 100vh; margin: 0; background: #1e1e1e; }
        .mermaid { background: transparent; }
    </style>
</head>
<body>
    <div class="mermaid">
        {content}
    </div>
    <script>
        mermaid.initialize({{ startOnLoad: true, theme: 'dark' }});
    </script>
</body>
</html>""",
    ArtifactType.CODE: """<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/prism/1.29.0/themes/prism-tomorrow.min.css">
    <script src="https://cdnjs.cloudflare.com/ajax/libs/prism/1.29.0/prism.min.js"></script>
    <style>
        body { margin: 0; padding: 16px; background: #1e1e1e; }
        pre { margin: 0; border-radius: 8px; }
    </style>
</head>
<body>
    <pre><code class="language-{language}">{content}</code></pre>
    <script>
        Prism.highlightAll();
    </script>
</body>
</html>""",
}


class ArtifactViewportSession(BaseViewportSession):
    """
    AI 생성 아티팩트 렌더러 세션.

    주요 기능:
    1. HTML/React/SVG/Mermaid 콘텐츠 렌더링
    2. 스트리밍 콘텐츠 지원 (점진적 업데이트)
    3. 샌드박스 iframe 보안 격리
    4. React 컴포넌트 props 업데이트

    설계 원칙:
    - 콘텐츠는 백엔드에서 관리
    - 렌더링은 프론트엔드 sandbox iframe
    - AI가 실시간으로 콘텐츠 스트리밍 가능
    """

    slot_type = "artifact"

    # 최대 콘텐츠 크기 (1MB)
    MAX_CONTENT_SIZE = 1024 * 1024

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        # 아티팩트 메타데이터
        self._artifact_id: str = self.config.get("artifact_id") or str(uuid.uuid4())
        self._title: str = self.config.get("title", "Artifact")
        self._artifact_type: ArtifactType = ArtifactType(self.config.get("type", "html"))

        # 콘텐츠 상태
        self._content: str = ""
        self._styles: str = ""
        self._scripts: str = ""
        self._is_complete: bool = False
        self._is_streaming: bool = False

        # React 전용
        self._props: dict[str, Any] = {}

        # 렌더링 상태
        self._render_error: str | None = None
        self._console_logs: list[dict[str, Any]] = []

        # 보안 설정
        self._sandbox_permissions: list[str] = self.config.get("sandbox_permissions", ["allow-scripts"])

    async def start(self) -> None:
        """세션 시작"""
        self._running = True
        self.status = ViewportSessionStatus.RUNNING

        # 초기 콘텐츠가 있으면 설정
        initial_content = self.config.get("content")
        if initial_content:
            self._content = initial_content
            self._is_complete = True

        self.update_state(
            artifact_id=self._artifact_id,
            title=self._title,
            type=self._artifact_type.value,
            is_complete=self._is_complete,
        )

        logger.info(f"Artifact session started: {self.session_id} (type={self._artifact_type.value})")

    async def stop(self) -> None:
        """세션 종료"""
        self._running = False
        self.status = ViewportSessionStatus.STOPPED
        logger.info(f"Artifact session stopped: {self.session_id}")

    async def stream_updates(self) -> AsyncIterator[dict[str, Any]]:
        """아티팩트 상태 스트리밍"""
        import asyncio

        # 초기 상태 전송
        yield await self._get_state_event()

        # Keepalive 루프
        while self._running:
            await asyncio.sleep(5.0)  # 5초마다
            if self._running:
                yield {
                    "type": "keepalive",
                    "timestamp": datetime.now(UTC).isoformat(),
                }

    async def _get_state_event(self) -> dict[str, Any]:
        """현재 상태 이벤트 생성"""
        return {
            "type": "artifact_state",
            "timestamp": datetime.now(UTC).isoformat(),
            "artifact_id": self._artifact_id,
            "title": self._title,
            "artifact_type": self._artifact_type.value,
            "content": self._content,
            "styles": self._styles,
            "scripts": self._scripts,
            "rendered_html": self._render_content(),
            "is_complete": self._is_complete,
            "is_streaming": self._is_streaming,
            "props": self._props,
            "sandbox_permissions": self._sandbox_permissions,
            "error": self._render_error,
        }

    async def handle_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """아티팩트 액션 처리"""
        try:
            if action == "set_content":
                return await self._action_set_content(params)

            elif action == "append_content":
                return await self._action_append_content(params)

            elif action == "finalize":
                return await self._action_finalize()

            elif action == "set_styles":
                return await self._action_set_styles(params)

            elif action == "set_scripts":
                return await self._action_set_scripts(params)

            elif action == "update_props":
                return await self._action_update_props(params)

            elif action == "refresh":
                return await self._action_refresh()

            elif action == "get_rendered":
                return await self._action_get_rendered()

            elif action == "log_console":
                return await self._action_log_console(params)

            else:
                return {"success": False, "error": f"Unknown action: {action}"}

        except Exception as e:
            logger.error(f"Artifact action '{action}' failed: {e}")
            return {"success": False, "error": str(e)}

    # ==================== Internal Methods ====================

    def _render_content(self) -> str:
        """콘텐츠를 렌더링 가능한 HTML로 변환"""
        if not self._content:
            return ""

        template = ARTIFACT_TEMPLATES.get(self._artifact_type, ARTIFACT_TEMPLATES[ArtifactType.HTML])

        if self._artifact_type == ArtifactType.CODE:
            # 코드 타입은 언어 감지 필요
            language = self.config.get("language", "javascript")
            return template.format(
                content=self._escape_html(self._content),
                language=language,
            )
        elif self._artifact_type in (ArtifactType.SVG, ArtifactType.MERMAID):
            # SVG와 Mermaid는 content만
            return template.format(content=self._content)
        else:
            # HTML과 React는 styles/scripts 포함
            return template.format(
                content=self._content,
                styles=f"<style>{self._styles}</style>" if self._styles else "",
                scripts=f"<script>{self._scripts}</script>" if self._scripts else "",
            )

    def _escape_html(self, text: str) -> str:
        """HTML 특수문자 이스케이프"""
        return (
            text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&#39;")
        )

    def _validate_content_size(self, content: str) -> bool:
        """콘텐츠 크기 검증"""
        return len(content.encode("utf-8")) <= self.MAX_CONTENT_SIZE

    # ==================== Action Handlers ====================

    async def _action_set_content(self, params: dict[str, Any]) -> dict[str, Any]:
        """콘텐츠 설정"""
        content = params.get("content", "")
        artifact_type = params.get("type")

        if not self._validate_content_size(content):
            return {"success": False, "error": "Content exceeds maximum size (1MB)"}

        if artifact_type:
            try:
                self._artifact_type = ArtifactType(artifact_type)
            except ValueError:
                return {"success": False, "error": f"Unknown artifact type: {artifact_type}"}

        self._content = content
        self._is_complete = True
        self._is_streaming = False
        self._render_error = None

        self.update_state(
            content=self._content,
            is_complete=True,
            type=self._artifact_type.value,
        )

        return {
            "success": True,
            "artifact_id": self._artifact_id,
            "rendered_html": self._render_content(),
        }

    async def _action_append_content(self, params: dict[str, Any]) -> dict[str, Any]:
        """콘텐츠 추가 (스트리밍용)"""
        chunk = params.get("chunk", "")

        new_content = self._content + chunk
        if not self._validate_content_size(new_content):
            return {"success": False, "error": "Content exceeds maximum size (1MB)"}

        self._content = new_content
        self._is_streaming = True
        self._is_complete = False

        # content_update 이벤트 전송 (프론트엔드에서 구독)
        self.update_state(
            content=self._content,
            is_streaming=True,
            is_complete=False,
        )

        return {
            "success": True,
            "total_length": len(self._content),
        }

    async def _action_finalize(self) -> dict[str, Any]:
        """스트리밍 완료"""
        self._is_complete = True
        self._is_streaming = False

        self.update_state(
            is_complete=True,
            is_streaming=False,
        )

        return {
            "success": True,
            "artifact_id": self._artifact_id,
            "rendered_html": self._render_content(),
        }

    async def _action_set_styles(self, params: dict[str, Any]) -> dict[str, Any]:
        """CSS 스타일 설정"""
        self._styles = params.get("styles", "")

        return {"success": True}

    async def _action_set_scripts(self, params: dict[str, Any]) -> dict[str, Any]:
        """JavaScript 설정"""
        self._scripts = params.get("scripts", "")

        return {"success": True}

    async def _action_update_props(self, params: dict[str, Any]) -> dict[str, Any]:
        """React 컴포넌트 props 업데이트"""
        if self._artifact_type != ArtifactType.REACT:
            return {"success": False, "error": "Props only available for React artifacts"}

        props = params.get("props", {})
        self._props.update(props)

        self.update_state(props=self._props)

        return {"success": True, "props": self._props}

    async def _action_refresh(self) -> dict[str, Any]:
        """아티팩트 새로고침"""
        self._render_error = None

        return {
            "success": True,
            "rendered_html": self._render_content(),
        }

    async def _action_get_rendered(self) -> dict[str, Any]:
        """렌더링된 HTML 조회"""
        return {
            "success": True,
            "rendered_html": self._render_content(),
            "artifact_type": self._artifact_type.value,
        }

    async def _action_log_console(self, params: dict[str, Any]) -> dict[str, Any]:
        """콘솔 로그 기록 (프론트엔드 iframe에서 전송)"""
        log_entry = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": params.get("level", "log"),
            "message": params.get("message", ""),
            "data": params.get("data"),
        }
        self._console_logs.append(log_entry)

        # 최대 100개 로그 유지
        if len(self._console_logs) > 100:
            self._console_logs = self._console_logs[-100:]

        return {"success": True}

    def get_state_snapshot(self) -> dict[str, Any]:
        """현재 상태 스냅샷"""
        snapshot = super().get_state_snapshot()
        snapshot["artifact_info"] = {
            "artifact_id": self._artifact_id,
            "title": self._title,
            "type": self._artifact_type.value,
            "content_length": len(self._content),
            "is_complete": self._is_complete,
            "is_streaming": self._is_streaming,
            "has_styles": bool(self._styles),
            "has_scripts": bool(self._scripts),
            "props": self._props,
            "sandbox_permissions": self._sandbox_permissions,
            "console_log_count": len(self._console_logs),
        }
        return snapshot
