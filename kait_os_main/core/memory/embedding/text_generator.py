"""
TextGenerator - JSON 구조를 임베딩용 자연어 텍스트로 변환

원칙:
- Raw JSON을 그대로 임베딩하지 않음 (괄호, 따옴표가 노이즈)
- 구조적 정보를 자연어로 변환하여 의미적 검색 가능하게 함
- 민감 정보 (api_key, password 등) 필터링
"""

import json
import logging
from collections import Counter
from typing import Any

from kait_os_main.core.common.enums import EdgeType
from kait_os_main.core.common.secret_classifier import SecretClassifierError, walk_and_classify
from kait_os_main.utils.text_truncation import truncate_text_middle

logger = logging.getLogger(__name__)


class TextGenerator:
    """JSON → 자연어 텍스트 변환기"""

    def __init__(self):
        pass

    def generate_ai_instance_text(self, ai_instance: Any) -> str:
        """
        AI Instance를 임베딩용 텍스트로 변환

        Args:
            ai_instance: AIInstance DB 모델 객체

        Returns:
            임베딩용 자연어 텍스트
        """
        parts = [
            f"Name: {ai_instance.name}",
            f"Description: {ai_instance.description or 'No description'}",
            f"Category: {ai_instance.category or 'general'}",
        ]

        # 태그
        if hasattr(ai_instance, "tags") and ai_instance.tags:
            parts.append(f"Tags: {', '.join(ai_instance.tags)}")

        # cognitive_pipeline 분석
        if ai_instance.cognitive_pipeline:
            pipeline_text = self._analyze_pipeline(ai_instance.cognitive_pipeline)
            if pipeline_text:
                parts.append(pipeline_text)

        return "\n".join(parts)

    def generate_processor_text(self, processor: Any) -> str:
        """
        ProcessorUnit을 임베딩용 텍스트로 변환

        Args:
            processor: ProcessorUnit DB 모델 객체

        Returns:
            임베딩용 자연어 텍스트
        """
        parts = [
            f"Name: {processor.name}",
            f"Description: {processor.description or 'No description'}",
            f"Type: {processor.processor_type}",
        ]

        if hasattr(processor, "category") and processor.category:
            parts.append(f"Category: {processor.category}")

        # 허용 도구
        if processor.allowed_tools:
            parts.append(f"Tools: {', '.join(processor.allowed_tools)}")

        # config 분석 (민감 정보 제외)
        if processor.config:
            config_text = self._analyze_config(processor.config)
            if config_text:
                parts.append(config_text)

        return "\n".join(parts)

    def generate_execution_text(self, execution: Any) -> str:
        """
        ExecutionState를 임베딩용 텍스트로 변환

        Args:
            execution: ExecutionState DB 모델 객체

        Returns:
            임베딩용 자연어 텍스트
        """
        parts = [
            f"Status: {execution.status}",
        ]

        # 진행 상황
        if execution.current_step is not None and execution.total_steps is not None:
            parts.append(f"Progress: {execution.current_step}/{execution.total_steps} steps")

        # 소요 시간
        if execution.started_at and execution.completed_at:
            duration = (execution.completed_at - execution.started_at).total_seconds()
            parts.append(f"Duration: {duration:.1f}s")

        # 입력 요약
        if execution.input_data:
            input_summary = self._summarize_input(execution.input_data)
            if input_summary:
                parts.append(f"Input: {input_summary}")

        # 에러 정보
        if execution.error_info:
            error_text = self._format_error(execution.error_info)
            if error_text:
                parts.append(f"Error: {error_text}")

        return "\n".join(parts)

    def _analyze_pipeline(self, pipeline: dict[str, Any]) -> str:
        """cognitive_pipeline 구조 분석"""
        parts = []

        nodes = pipeline.get("nodes", {})
        edges = pipeline.get("edges", [])

        if nodes:
            parts.append(f"Pipeline: {len(nodes)} nodes, {len(edges)} edges")

            # 노드 타입 분석
            node_types = [n.get("type", "unknown") for n in nodes.values()]
            if node_types:
                type_counts = Counter(node_types)
                types_str = ", ".join(f"{t}:{c}" for t, c in type_counts.most_common())
                parts.append(f"Node types: {types_str}")

            # 도구 사용 분석
            all_tools = []
            for node in nodes.values():
                if "tool_name" in node:
                    all_tools.append(node["tool_name"])
                if "allowed_tools" in node:
                    all_tools.extend(node.get("allowed_tools", []))
                if "tools" in node:
                    all_tools.extend(node.get("tools", []))
                llm_config = node.get("llm_config") if isinstance(node, dict) else None
                if isinstance(llm_config, dict):
                    all_tools.extend(llm_config.get("tools", []))
            if all_tools:
                unique_tools = list(set(all_tools))[:10]  # 최대 10개
                parts.append(f"Uses tools: {', '.join(unique_tools)}")

        # 엣지 타입 분석
        if edges:
            edge_types = [e.get("type", EdgeType.LINEAR.value) for e in edges]
            unique_edge_types = list(set(edge_types))
            if EdgeType.PARALLEL.value in unique_edge_types:
                parts.append("Has parallel execution")
            if EdgeType.CONDITIONAL.value in unique_edge_types:
                parts.append("Has conditional branching")
            if EdgeType.CYCLIC.value in unique_edge_types:
                parts.append("Has cyclic flow")

        return "\n".join(parts) if parts else ""

    def _analyze_config(self, config: dict[str, Any]) -> str:
        """config 분석 (민감 정보 제외)"""
        parts = []

        # 민감 정보 필터링된 config
        safe_config = self._sanitize_config(config)

        if "provider" in safe_config:
            parts.append(f"Provider: {safe_config['provider']}")
        if "model" in safe_config:
            parts.append(f"Model: {safe_config['model']}")
        if "temperature" in safe_config:
            parts.append(f"Temperature: {safe_config['temperature']}")

        return "\n".join(parts) if parts else ""

    def _sanitize_config(self, config: dict[str, Any]) -> dict[str, Any]:
        """민감한 필드 제거 (판정 owner: core.common.secret_classifier)"""

        try:
            sanitized, _hits = walk_and_classify(config, mode="remove")
        except SecretClassifierError:
            # Too deep (or cyclic) to prove credential-free: embed no config text.
            return {}
        return sanitized if isinstance(sanitized, dict) else {}

    def _summarize_input(self, input_data: dict[str, Any]) -> str:
        """입력 데이터 요약 (최대 200자)"""
        if not input_data:
            return ""

        # user_message가 있으면 우선
        if "user_message" in input_data:
            msg = str(input_data["user_message"])
            return " ".join(truncate_text_middle(msg, max_chars=200).split()) if len(msg) > 200 else msg

        # 없으면 전체 문자열화
        text = str(input_data)
        return " ".join(truncate_text_middle(text, max_chars=200).split()) if len(text) > 200 else text

    def _format_error(self, error_info: dict[str, Any]) -> str:
        """에러 정보 포맷팅"""
        error_type = error_info.get("type", "Unknown")
        error_msg = error_info.get("message", "")

        if error_msg:
            return f"{error_type}: {error_msg[:100]}"
        return error_type

    def generate_corpus_text(self, imprint: Any) -> str:
        """
        NeuralImprint (지식 노드)를 임베딩용 텍스트로 변환 (단일 벡터용)

        Args:
            imprint: NeuralImprint DB 모델 객체

        Returns:
            임베딩용 자연어 텍스트
        """
        parts = [
            f"Name: {imprint.name}",
            f"Type: {imprint.imprint_type}",  # module, memory, plan, fact
        ]

        # 노드 타입 (concept, fact, procedure, memory)
        if hasattr(imprint, "node_type") and imprint.node_type:
            parts.append(f"Node: {imprint.node_type}")

        # 핵심 콘텐츠
        if imprint.content:
            # 콘텐츠가 너무 길면 청킹됨, 여기서는 앞부분만 포함
            content_preview = imprint.content[:2000]
            if len(imprint.content) > 2000:
                content_preview += "..."
            parts.append(f"Content: {content_preview}")

        # 메타데이터에서 유용한 정보 추출
        if hasattr(imprint, "imprint_metadata") and imprint.imprint_metadata:
            metadata = imprint.imprint_metadata
            # 폴더 경로 (구조적 컨텍스트)
            if "folder" in metadata:
                parts.append(f"Folder: {metadata['folder']}")
            # 태그
            if "tags" in metadata:
                tags = metadata["tags"]
                if isinstance(tags, list):
                    parts.append(f"Tags: {', '.join(tags)}")
            # 헤더 깊이 (중요도 가중치용)
            if "depth" in metadata:
                parts.append(f"Depth: {metadata['depth']}")

        return "\n".join(parts)

    def generate_corpus_blocks(self, imprint: Any) -> list[dict[str, Any]]:
        """
        NeuralImprint를 임베딩 블록들로 분할 (Contextual Retrieval 방식)

        Anthropic Contextual Retrieval 베스트 프랙티스 적용:
        - 마크다운 구조 인식 청킹
        - 각 블록에 문서 컨텍스트 주입
        - 블록별 메타데이터 추출

        Args:
            imprint: NeuralImprint DB 모델 객체

        Returns:
            임베딩 블록 딕셔너리 리스트
            [
                {
                    "anchor_id": "abc123...",
                    "text_for_embedding": "문서:메타인지 > 섹션:원칙 > 내용: ...",
                    "raw_text": "원본 텍스트...",
                    "metadata": {...}
                },
                ...
            ]
        """
        from .markdown_chunker import ChunkOptions, chunk_markdown, inject_context

        content = imprint.content or ""
        document_name = imprint.name or "Unknown"

        # 콘텐츠가 비어있으면 이름만으로 블록 생성
        if not content.strip():
            return [
                {
                    "anchor_id": f"{str(imprint.imprint_id)[:8]}_0",
                    "text_for_embedding": inject_context(f"이 문서는 '{document_name}'입니다.", document_name, []),
                    "raw_text": "",
                    "metadata": {
                        "document_name": document_name,
                        "imprint_id": str(imprint.imprint_id),
                        "imprint_type": imprint.imprint_type,
                        "node_type": getattr(imprint, "node_type", None),
                        "header_path": [],
                        "depth": 0,
                        "block_index": 0,
                        "is_empty": True,
                    },
                }
            ]

        # 청킹 옵션
        options = ChunkOptions(
            max_header_depth=3,
            include_root_header=True,
            include_code_blocks=True,
            min_chunk_size=30,  # 최소 30자 (짧은 항목도 포함)
            max_chunk_size=1200,  # 최대 1200자 (임베딩 모델 최적 범위)
            overlap_size=80,  # 80자 오버랩
        )

        # 마크다운 청킹
        blocks = chunk_markdown(
            markdown_text=content,
            document_name=document_name,
            options=options,
        )

        # 블록을 딕셔너리로 변환 + imprint 메타데이터 추가
        result = []
        for i, block in enumerate(blocks):
            block_dict = block.to_dict()

            # imprint 정보 추가
            block_dict["metadata"]["imprint_id"] = str(imprint.imprint_id)
            block_dict["metadata"]["imprint_type"] = imprint.imprint_type
            block_dict["metadata"]["node_type"] = getattr(imprint, "node_type", None)
            block_dict["metadata"]["processor_id"] = str(imprint.processor_id)
            block_dict["metadata"]["user_id"] = str(imprint.user_id)

            # imprint_metadata에서 추가 정보 상속
            if hasattr(imprint, "imprint_metadata") and imprint.imprint_metadata:
                meta = imprint.imprint_metadata
                if "path" in meta and "path" not in block_dict["metadata"]:
                    block_dict["metadata"]["path"] = meta["path"]
                if "folder" in meta and "folder" not in block_dict["metadata"]:
                    block_dict["metadata"]["folder"] = meta["folder"]

            result.append(block_dict)

        logger.debug(f"[TextGenerator] Generated {len(result)} blocks for '{document_name}'")
        return result

    def generate_session_turn_text(self, user_message: Any, assistant_message: Any, turn_index: int = 0) -> str:
        """
        대화 턴 (User + Assistant 쌍)을 임베딩용 텍스트로 변환

        Args:
            user_message: ChatMessage (sender_type='user')
            assistant_message: ChatMessage (sender_type='ai')
            turn_index: 세션 내 턴 순서

        Returns:
            임베딩용 자연어 텍스트
        """
        parts = [f"Turn {turn_index}:"]

        # 사용자 메시지
        if user_message:
            user_content = self._extract_message_content(user_message.content)
            parts.append(f"User: {user_content[:500]}")

        # AI 응답
        if assistant_message:
            ai_content = self._extract_message_content(assistant_message.content)
            parts.append(f"Assistant: {ai_content[:1000]}")

            # 도구 사용 정보
            if hasattr(assistant_message, "tool_calls") and assistant_message.tool_calls:
                tool_names = self._extract_tool_names(assistant_message.tool_calls)
                if tool_names:
                    parts.append(f"Tools used: {', '.join(tool_names)}")

        return "\n".join(parts)

    def _extract_message_content(self, content: Any) -> str:
        """메시지 콘텐츠에서 텍스트 추출 (UCF 호환)"""
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        if isinstance(content, (bytes, bytearray, memoryview)):
            return bytes(content).decode("utf-8", errors="replace")
        if isinstance(content, list):
            # UCF 형식: [{"type": "text", "text": "..."}, ...]
            texts = []
            for part in content:
                if isinstance(part, dict):
                    if part.get("type") == "text":
                        texts.append(part.get("text", ""))
                    elif "text" in part:
                        texts.append(part["text"])
                elif isinstance(part, str):
                    texts.append(part)
            return " ".join(texts)
        if isinstance(content, dict):
            text_value = content.get("text")
            if isinstance(text_value, str):
                return text_value
            nested = content.get("content")
            if nested is None:
                nested = content.get("parts")
            if nested is not None:
                return self._extract_message_content(nested)
            return ""
        if isinstance(content, (int, float, bool)):
            return json.dumps(content, ensure_ascii=False)
        return ""

    def _extract_tool_names(self, tool_calls: Any) -> list[str]:
        """도구 호출에서 도구 이름 추출"""
        if not tool_calls:
            return []
        if isinstance(tool_calls, list):
            names = []
            for call in tool_calls:
                if isinstance(call, dict):
                    name = call.get("name") or call.get("function", {}).get("name")
                    if name:
                        names.append(name)
            return list(set(names))  # 중복 제거
        return []
