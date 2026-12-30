# 파일명: tools/handlers/input_handler.py
"""
Input Handler - AI가 자신에게 입력을 보내는 도구

AI가 현재 execution 흐름 안에 새 사용자 입력을 주입할 수 있게 합니다.
멀티모달 컨텐츠(이미지, 문서 등)를 첨부하여 같은 실행 시퀀스에서 이어서 분석할 수 있습니다.

핵심 원칙:
- turn seam을 만들지 않음: 현재 execution에 연속 입력으로 주입
- 기존 입력 처리 파이프라인 완전 재사용
- 일반 사용자 입력과 동일하게 처리됨
"""

import logging
import mimetypes
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class InputInjectionResult:
    """
    INPUT_INJECTION 특수 반환값

    Runtime이 이 타입을 감지하면:
    1. input_injection 이벤트 발생
    2. 같은 execution history에 사용자 입력이 추가됨
    3. 다음 iteration에서 즉시 이어서 처리됨
    """

    TYPE_MARKER = "INPUT_INJECTION"

    def __init__(self, text: str, attachments: list[dict[str, Any]], metadata: dict[str, Any] | None = None):
        self.text = text
        self.attachments = attachments
        self.metadata = metadata or {}

    def to_dict(self) -> dict[str, Any]:
        """Orchestrator가 감지할 수 있는 dict 형태로 변환"""
        return {
            "__type__": self.TYPE_MARKER,
            "text": self.text,
            "attachments": self.attachments,
            "inject_as": "user",  # 사용자 입력으로 주입
            "end_current_turn": False,
            "metadata": self.metadata,
        }


def _guess_mime_type(path: Path) -> str:
    """파일 확장자 기반 MIME 타입 추측"""
    mime_type, _ = mimetypes.guess_type(str(path))
    return mime_type or "application/octet-stream"


def _validate_attachment(path_str: str) -> dict[str, Any] | None:
    """
    첨부파일 유효성 검증

    Returns:
        검증 성공 시 첨부파일 정보 dict, 실패 시 None
    """
    try:
        path = Path(path_str)

        if not path.exists():
            logger.warning(f"[InputHandler] Attachment not found: {path_str}")
            return None

        if not path.is_file():
            logger.warning(f"[InputHandler] Not a file: {path_str}")
            return None

        # 파일 크기 확인 (100MB 제한)
        max_size = 100 * 1024 * 1024  # 100MB
        file_size = path.stat().st_size

        if file_size > max_size:
            logger.warning(f"[InputHandler] File too large: {path_str} ({file_size} bytes)")
            return None

        resolved_path = str(path.resolve())

        return {"path": resolved_path, "filename": path.name, "mime_type": _guess_mime_type(path), "size": file_size}

    except Exception as e:
        logger.error(f"[InputHandler] Validation error for {path_str}: {e}")
        return None


async def input_to_self(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    AI가 자신에게 입력을 보내는 도구

    현재 execution 흐름에 새 사용자 입력을 주입합니다.
    멀티모달 컨텐츠(이미지, 문서 등)를 첨부할 수 있습니다.

    Args:
        params:
            - text: 다음 턴에 전달할 텍스트 메시지 (필수)
            - attachments: 첨부할 파일 경로 리스트 (선택)
        context:
            - execution_context: ExecutionContext
            - db: Database session
            - user_id: User UUID

    Returns:
        INPUT_INJECTION 특수 반환값 (dict)
        Runtime이 이를 감지하여 같은 execution에서 연속 처리

    Example:
        AI가 생성한 이미지를 분석하려면:
        >>> input_to_self({
        ...     "text": "생성된 이미지가 요청과 일치하는지 확인해줘",
        ...     "attachments": ["/tmp/generated_image.png"]
        ... })

        비디오 연결 워크플로우:
        >>> input_to_self({
        ...     "text": "이 프레임에서 자연스럽게 이어지는 장면을 만들어줘",
        ...     "attachments": ["/tmp/last_frame.jpg"]
        ... })
    """
    text = params.get("text", "").strip()
    attachment_paths = params.get("attachments", [])

    # 텍스트 검증
    if not text:
        return {"success": False, "error": "text parameter is required"}

    # 첨부파일 검증
    validated_attachments = []
    invalid_paths = []

    for path_str in attachment_paths:
        attachment = _validate_attachment(path_str)
        if attachment:
            validated_attachments.append(attachment)
        else:
            invalid_paths.append(path_str)

    # 모든 첨부파일이 실패한 경우 경고 (텍스트만으로도 진행 가능)
    if invalid_paths:
        logger.warning(f"[InputHandler] Some attachments invalid: {invalid_paths}. Valid: {len(validated_attachments)}")

    # 메타데이터 수집
    metadata = {}
    if context:
        metadata["source_execution_id"] = context.get("execution_id")
        metadata["source_node_id"] = context.get("current_node_id")

    if invalid_paths:
        metadata["skipped_attachments"] = invalid_paths

    # INPUT_INJECTION 결과 생성
    result = InputInjectionResult(text=text, attachments=validated_attachments, metadata=metadata)

    logger.info(
        f"[InputHandler] input_to_self called: text_length={len(text)}, attachments={len(validated_attachments)}"
    )

    return result.to_dict()


# 추가 유틸리티 함수들


def is_input_injection_result(result: Any) -> bool:
    """결과가 INPUT_INJECTION 타입인지 확인"""
    return isinstance(result, dict) and result.get("__type__") == InputInjectionResult.TYPE_MARKER


def extract_injection_payload(result: dict[str, Any]) -> dict[str, Any]:
    """INPUT_INJECTION 결과에서 payload 추출"""
    if not is_input_injection_result(result):
        raise ValueError("Not an INPUT_INJECTION result")

    return {
        "text": result["text"],
        "attachments": result["attachments"],
        "inject_as": result.get("inject_as", "user"),
        "metadata": result.get("metadata", {}),
    }
