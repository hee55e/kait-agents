"""
Base Message Formatter - Provider별 메시지 변환의 공통 인터페이스

DSL 준비: 모든 Provider 메시지 변환 로직을 표준 인터페이스로 캡슐화
"""

from abc import ABC, abstractmethod
from typing import Any

from kait_os_main.core.common.payload_sanitizer import sanitize_text_payload

class BaseMessageFormatter(ABC):
    """
    Provider별 메시지 변환을 위한 기본 클래스

    각 Provider(OpenAI, Anthropic, Google 등)는 이 클래스를 상속받아
    자신만의 메시지 형식 변환 로직을 구현합니다.
    """

    @abstractmethod
    def format_tool_message(
        self,
        tool_call_id: str,
        content: str | list[dict[str, Any]],
        tool_name: str | None = None,
    ) -> dict[str, Any]:
        """
        도구 결과 메시지를 Provider 형식으로 변환

        Args:
            tool_call_id: 도구 호출 ID
            content: 도구 실행 결과
            tool_name: 도구 이름 (Gemini 필수)

        Returns:
            Provider 형식의 메시지 딕셔너리
        """
        pass

    @abstractmethod
    def format_tool_calls(
        self,
        tool_calls: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """
        도구 호출 목록을 Provider 형식으로 변환

        Args:
            tool_calls: KAIT 내부 형식의 도구 호출 목록

        Returns:
            Provider 형식의 도구 호출 목록
        """
        pass

    @abstractmethod
    def format_content(
        self,
        content: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """
        멀티모달 콘텐츠를 Provider 형식으로 변환

        Args:
            content: KAIT 내부 형식의 콘텐츠 배열

        Returns:
            Provider 형식의 콘텐츠 배열
        """
        pass

    @abstractmethod
    def format_tool_result_for_history(
        self,
        tool_call_id: str,
        content: str | list[dict[str, Any]],
        tool_name: str | None = None,
        is_error: bool = False,
    ) -> dict[str, Any]:
        """
        도구 결과를 히스토리에 추가할 형식으로 변환

        Anthropic은 tool_results를 user 메시지로 배치 처리하고,
        OpenAI/Gemini는 개별 tool 메시지로 처리합니다.

        Args:
            tool_call_id: 도구 호출 ID
            content: 결과 내용
            tool_name: 도구 이름
            is_error: 에러 여부

        Returns:
            히스토리 추가용 메시지 또는 메시지 파트
        """
        pass

    def requires_batched_tool_results(self) -> bool:
        """
        도구 결과를 배치로 처리해야 하는지 여부

        Anthropic은 True (모든 tool_results를 하나의 user 메시지로),
        OpenAI/Gemini는 False (개별 tool 메시지)
        """
        return False

    def create_batched_tool_results_message(
        self,
        tool_results: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """
        배치된 도구 결과를 단일 메시지로 변환 (Anthropic용)

        Args:
            tool_results: format_tool_result_for_history 결과 목록

        Returns:
            단일 user 메시지
        """
        return {"role": "user", "content": tool_results}

    def format_tool_result_as_message(
        self,
        tool_call_id: str,
        content: str | list[dict[str, Any]],
        tool_name: str | None = None,
    ) -> dict[str, Any]:
        """
        도구 결과를 완전한 메시지 형식으로 반환 (role 포함)

        Message.to_dict()에서 role="tool" 메시지 변환에 사용.
        Provider별로 다른 형식:
        - OpenAI: role="tool", tool_call_id, content
        - Anthropic: role="user", content=[{type: "tool_result", ...}]
        - Google: role="user", parts=[{functionResponse: {...}}]

        Returns:
            완전한 메시지 딕셔너리 (role 포함)
        """
        # 기본 구현: format_tool_message와 동일
        msg = self.format_tool_message(tool_call_id, content, tool_name)
        if "role" not in msg:
            msg["role"] = "tool"
        return msg

    def should_append_tool_calls_to_content(self) -> bool:
        """
        tool_calls를 content 배열에 추가해야 하는지 여부

        Anthropic: True (tool_use를 content에 포함)
        OpenAI/Google: False (tool_calls 필드 사용)
        """
        return False

    def format_tool_calls_for_content(
        self,
        tool_calls: list[dict[str, Any]],
        existing_content: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """
        tool_calls를 content에 추가 (Anthropic용)

        Args:
            tool_calls: KAIT 형식의 도구 호출 목록
            existing_content: 기존 content 배열

        Returns:
            tool_use 블록이 추가된 content 배열
        """
        # 기본 구현: 변경 없음
        return existing_content

    def ensure_unique_tool_call_ids(
        self,
        messages: list[dict[str, Any]],  # List[Message] but typed loosely for base
        tool_calls: list[dict[str, Any]],
        ai_message: Any | None = None,
    ) -> None:
        """
        도구 호출 ID의 고유성을 보장하고 필요한 경우 위생 처리(Sanitize)합니다.

        Anthropic 등 일부 Provider는 tool_use_id가 이전 대화 기록 내에서
        유일해야 하거나, 특정 형식을 따라야 할 수 있습니다.

        Args:
            messages: 현재까지의 대화 기록 (Message 객체 리스트)
            tool_calls: 새로 생성된 도구 호출 리스트 (수정될 수 있음)
            ai_message: 도구 호출을 포함하는 AI 메시지 객체 (수정될 수 있음)
        """

    def format_messages(self, messages: list[Any]) -> list[dict[str, Any]]:
        """
        KAIT Message 객체 리스트를 Provider 전용 Dict 리스트로 변환하는 템플릿 메서드.

        이 메서드는 하위 클래스에서 구현된 다음 추상 메서드들을 사용하여 조립합니다:
        - format_content
        - format_tool_calls
        - should_append_tool_calls_to_content
        - format_tool_calls_for_content
        - format_tool_result_as_message
        - requires_batched_tool_results
        - format_tool_result_for_history
        - create_batched_tool_results_message
        """
        formatted_messages = []
        pending_tool_results = []

        for msg in messages:
            msg_content = msg.content
            tool_name = self._resolve_tool_message_name(msg)
            if msg.role == "tool":
                # Tool 문자열 결과는 provider-visible model context truth다.
                # 여기서 임의 길이로 자르면 delegated worker 최종 답변 같은
                # 의미 결과가 부모 AI에게 손실된다. Base64/data-url 방어만
                # 수행하고 텍스트 예산 축소는 명시적 budget manager가 소유한다.
                # 리스트/구조화 멀티모달 content는 원형 유지(멀티모달 경로 보호).
                if isinstance(msg_content, str):
                    msg_content = sanitize_text_payload(msg_content, max_len=None)

            # 0. Tool Result 배치 처리 (Anthropic)
            if msg.role == "tool" and self.requires_batched_tool_results():
                # 배치 처리를 위해 임시 저장
                pending_tool_results.append(
                    {
                        "tool_call_id": msg.tool_call_id,
                        "content": msg_content,
                        "tool_name": tool_name,
                        "is_error": getattr(msg, "is_error", False),
                    }
                )
                continue

            # 이전에 쌓인 Tool Result가 있다면 먼저 처리 (다음 메시지가 tool이 아니면 배치 종료)
            if pending_tool_results:
                batch_content = []
                for res in pending_tool_results:
                    # 히스토리용 포맷으로 변환 (예: {type: tool_result, ...})
                    formatted_res = self.format_tool_result_for_history(
                        res["tool_call_id"], res["content"], res["tool_name"], res["is_error"]
                    )
                    # Anthropic은 tool_result 자체가 dict임 (content 리스트의 일부가 아니라)
                    # 하지만 format_tool_result_for_history는 dict를 반환함.
                    # create_batched_tool_results_message가 리스트를 받아서 메시지를 만듬.
                    batch_content.append(formatted_res)

                # 배치 메시지 생성
                formatted_messages.append(self.create_batched_tool_results_message(batch_content))
                pending_tool_results = []

            # 1. 일반 메시지 처리 (User/Assistant/System)

            # Content 변환
            if isinstance(msg_content, list):
                final_content = self.format_content(msg_content)
            else:
                final_content = msg_content

            # Tool Calls 변환
            final_tool_calls = None
            if msg.tool_calls:
                # KAIT 내부 포맷 -> Provider 포맷
                formatted_tool_calls = self.format_tool_calls(msg.tool_calls)

                if self.should_append_tool_calls_to_content():
                    # Anthropic style: Content에 추가
                    if isinstance(final_content, str):
                        final_content = [{"type": "text", "text": final_content}]
                    final_content = self.format_tool_calls_for_content(formatted_tool_calls, final_content)
                else:
                    # OpenAI style: tool_calls 필드 사용
                    final_tool_calls = formatted_tool_calls

            # 메시지 조립
            if msg.role == "tool":
                # OpenAI style (Not batched): 개별 메시지
                tool_call_id = msg.tool_call_id
                formatted_msg = self.format_tool_result_as_message(
                    tool_call_id=tool_call_id, content=msg_content, tool_name=tool_name
                )
            else:
                # User / Assistant / System
                formatted_msg = {"role": msg.role, "content": final_content}
                if final_tool_calls:
                    formatted_msg["tool_calls"] = final_tool_calls

            formatted_messages.append(formatted_msg)

        # 루프 종료 후 남은 pending_tool_results 처리
        if pending_tool_results:
            batch_content = []
            for res in pending_tool_results:
                formatted_res = self.format_tool_result_for_history(
                    res["tool_call_id"], res["content"], res["tool_name"], res["is_error"]
                )
                batch_content.append(formatted_res)
            formatted_messages.append(self.create_batched_tool_results_message(batch_content))

        return formatted_messages

    @staticmethod
    def _resolve_tool_message_name(msg: Any) -> str | None:
        for attr in ("tool_name", "name"):
            value = getattr(msg, attr, None)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None
