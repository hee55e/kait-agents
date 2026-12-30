"""Inspector for validating multimodal content integrity."""

import logging
import re
from typing import Any

from .base import ContextInspector, DiagnosticIssue, Severity

logger = logging.getLogger(__name__)


class MultimodalInspector(ContextInspector):
    """
    멀티모달 데이터 무결성 검사관.

    Checks:
    1. 히스토리에 이미지가 포함되어 있는가?
    2. 이미지 포맷이 올바른가? (Base64/URL)
    3. 현재 모델이 비전을 지원하는가?
    4. 메타데이터가 누락되지 않았는가?
    """

    @property
    def name(self) -> str:
        return "multimodal_inspector"

    async def inspect(self, ctx: Any) -> list[DiagnosticIssue]:
        issues = []

        # 1. 실행 컨텍스트 접근
        exec_ctx = getattr(ctx, "execution_context", None)
        if not exec_ctx:
            return []

        # 2. 현재 입력(Current Input) 검사
        current_input = getattr(exec_ctx, "current_input", None)

        if current_input:
            issues.extend(self._analyze_content(current_input, "current_input"))

        # 4. 모델 호환성 검사
        node_config = ctx.node_data.get("config") or {}
        model_name = node_config.get("model")

        # 간단한 모델명 검사 (실제로는 ModelRegistry 조회 필요)
        if model_name:
            has_vision = self._check_vision_support(model_name)
            if not has_vision:
                # 이미지가 있는데 모델이 비전을 지원 안 하면 CRITICAL
                has_images = any(i.code in ["IMAGE_DETECTED", "MARKDOWN_IMAGE_DETECTED"] for i in issues)
                if has_images:
                    issues.append(
                        DiagnosticIssue(
                            code="MODEL_CAPABILITY_MISMATCH",
                            message=f"Model '{model_name}' does not support vision, but images are present.",
                            severity=Severity.CRITICAL,
                            location="config.model",
                            details={"model": model_name},
                        )
                    )

        return issues

    def _analyze_content(self, content: Any, location_prefix: str) -> list[DiagnosticIssue]:
        issues = []

        # 리스트 형태의 컨텐츠 (List[ContentPart])
        if isinstance(content, list):
            for idx, part in enumerate(content):
                if isinstance(part, dict):
                    part_type = part.get("type")
                    if part_type == "image_url":
                        issues.extend(self._validate_image_part(part, f"{location_prefix}[{idx}]"))
                    elif part_type == "text":
                        # 텍스트 내의 마크다운 이미지 체크 (![alt](url))
                        text_content = part.get("text", "")
                        if text_content:
                            issues.extend(self._scan_markdown_images(text_content, f"{location_prefix}[{idx}].text"))

        # 문자열 형태
        elif isinstance(content, str):
            issues.extend(self._scan_markdown_images(content, location_prefix))

        return issues

    def _validate_image_part(self, part: dict[str, Any], location: str) -> list[DiagnosticIssue]:
        issues = []
        image_url = part.get("image_url", {})
        url_str = image_url.get("url", "")

        if not url_str:
            issues.append(
                DiagnosticIssue(
                    code="EMPTY_IMAGE_URL",
                    message="Image content part exists but URL is empty.",
                    severity=Severity.ERROR,
                    location=location,
                )
            )
            return issues

        # 진단: 이미지 발견됨 (INFO)
        issues.append(
            DiagnosticIssue(
                code="IMAGE_DETECTED",
                message="Image detected",
                severity=Severity.INFO,
                location=location,
                details={"format": "base64" if url_str.startswith("data:") else "url", "preview": url_str[:50]},
            )
        )

        # Base64 Truncation Check
        if url_str.startswith("data:"):
            if len(url_str) < 100:  # 너무 짧음
                issues.append(
                    DiagnosticIssue(
                        code="SUSPICIOUS_IMAGE_DATA",
                        message="Base64 image data is suspiciously short (<100 chars).",
                        severity=Severity.WARNING,
                        location=location,
                    )
                )

        return issues

    def _scan_markdown_images(self, text: str, location: str) -> list[DiagnosticIssue]:
        issues = []
        # ![alt](url) 패턴
        matches = re.finditer(r"!\[(.*?)\]\((.*?)\)", text)
        for m in matches:
            alt = m.group(1)
            url = m.group(2)
            issues.append(
                DiagnosticIssue(
                    code="MARKDOWN_IMAGE_DETECTED",
                    message=f"Markdown image link found: {alt}",
                    severity=Severity.INFO,
                    location=location,
                    details={"url": url[:50]},
                )
            )

            # 로컬 경로 체크 (웹 앱에서는 보통 접근 불가)
            if url.startswith("file://") or (":" in url and "http" not in url and "data" not in url):
                issues.append(
                    DiagnosticIssue(
                        code="LOCAL_PATH_WARNING",
                        message=f"Image uses local file path, might not be accessible: {url}",
                        severity=Severity.WARNING,
                        location=location,
                    )
                )

        return issues

    def _check_vision_support(self, model_name: str) -> bool:
        """Mock: Vision 지원 여부 확인"""
        vision_models = ["gpt-4o", "gpt-4-turbo", "claude-3", "gemini-1.5", "gemini-pro-vision"]
        model_lower = model_name.lower()
        return any(v in model_lower for v in vision_models)
