# 파일명: core/orchestration/graph/edges/routing.py
"""
RoutingEdge - protocol-driven routing edge.

RoutingEdge chooses a route through one configured routing protocol. SelectiveEdge
is a separate processor-selection contract rather than an alias for this class.
"""

import json
import logging
import re
from enum import Enum
from typing import Any, cast

from kait_os_main.core.config import config
from kait_os_main.core.orchestration.graph.edges.base import EdgeBase
from kait_os_main.core.orchestration.graph.execution.context_keys import (
    SELECTED_ROUTE_COMMAND,
    SELECTED_ROUTES,
)
from kait_os_main.core.orchestration.graph.execution.context_types import SelectedRouteCommand
from ...target_resolution import extract_target_id

logger = logging.getLogger(__name__)


class RoutingMode(Enum):
    """라우팅 방식 (정직한 명명)"""

    # 현재 구현된 방식들
    OUTPUT_PARSING = "output_parsing"  # 출력에서 마커/JSON 파싱
    TOOL_CALL = "tool_call"  # delegate_to 도구 호출 기반

    # 진짜 AI 라우팅 (추가 구현 필요)
    LLM_ROUTER = "llm_router"  # 별도 LLM 호출로 라우팅 결정
    SEMANTIC = "semantic"  # 임베딩 유사도 기반


class RoutingEdge(EdgeBase):
    """
    라우팅 엣지 - 다양한 방식으로 다음 경로 결정

    ⚠️ 정직한 설명:
    - OUTPUT_PARSING: 노드 출력에서 [ROUTE:x] 마커 또는 JSON 필드 파싱
    - TOOL_CALL: 노드가 delegate_to 도구를 호출하면 그 결과로 라우팅
    - LLM_ROUTER: 별도 경량 LLM 호출로 라우팅 결정 (진짜 AI 선택)
    - SEMANTIC: 출력 텍스트와 각 경로 설명의 임베딩 유사도 비교

    ❌ "AI가 스스로 선택"이 아님
    ✅ "정의된 프로토콜에 따라 라우팅"
    """

    def __init__(
        self,
        source_node_id: str,
        routes: dict[str, str | dict[str, Any]],
        routing_mode: str = "output_parsing",
        fallback_node_id: str | None = None,
        # LLM Router 모드 옵션
        router_model: str | None = None,  # "gpt-4o-mini" 등
        router_prompt: str | None = None,
        # Semantic 모드 옵션
        route_descriptions: dict[str, str] | None = None,
        similarity_threshold: float = 0.7,
        metadata: dict[str, Any] = None,
    ):
        """
        Args:
            source_node_id: 출발 노드 ID
            routes: 라우팅 옵션 {name: node_id | {node_id, description}}
            routing_mode: 라우팅 방식
            fallback_node_id: 라우팅 실패 시 기본 노드
            router_model: LLM_ROUTER 모드에서 사용할 모델
            router_prompt: LLM_ROUTER 모드에서 사용할 프롬프트
            route_descriptions: SEMANTIC 모드에서 각 경로의 설명
            similarity_threshold: SEMANTIC 모드에서 최소 유사도
            metadata: 엣지 메타데이터
        """
        super().__init__(source_node_id, metadata)

        # 라우트 정규화
        self.routes: dict[str, dict[str, Any]] = {}
        for name, val in (routes or {}).items():
            if isinstance(val, dict):
                self.routes[name] = {
                    "node_id": extract_target_id(val, allow_next=False),
                    "description": val.get("description", ""),
                    "mode": val.get("mode", "delegate"),
                }
            else:
                self.routes[name] = {
                    "node_id": extract_target_id(val, allow_next=False) or str(val),
                    "description": "",
                    "mode": "delegate",
                }

        self.routing_mode = RoutingMode(routing_mode)
        self.fallback_node_id = fallback_node_id
        self.router_model = router_model
        self.router_prompt = router_prompt
        self.route_descriptions = route_descriptions or {}
        self.similarity_threshold = similarity_threshold
        self.priority = config.EDGE_PRIORITY_ROUTING

        # 라우트 이름 -> 노드 ID 매핑 (간편 조회용)
        # 두 형식 지원: string 또는 dict
        self.route_to_node = {k: (v if isinstance(v, str) else v.get("node_id")) for k, v in self.routes.items()}

    async def traverse(self, context: dict[str, Any]) -> list[str]:
        """
        라우팅 모드에 따라 다음 노드 결정
        """
        if self.routing_mode == RoutingMode.OUTPUT_PARSING:
            return await self._route_by_output_parsing(context)
        elif self.routing_mode == RoutingMode.TOOL_CALL:
            return await self._route_by_tool_call(context)
        elif self.routing_mode == RoutingMode.LLM_ROUTER:
            return await self._route_by_llm(context)
        elif self.routing_mode == RoutingMode.SEMANTIC:
            return await self._route_by_semantic(context)
        else:
            return self._fallback()

    async def _route_by_output_parsing(self, context: dict[str, Any]) -> list[str]:
        """
        출력 파싱 기반 라우팅

        지원하는 형식:
        1. [ROUTE:option_name] 마커
        2. JSON의 "selected_route" 필드
        3. JSON의 "route" 필드
        """
        output = context.get("output", "")

        # 1. 마커 파싱: [ROUTE:option_name]
        if isinstance(output, str):
            match = re.search(r"\[ROUTE:(\w+)\]", output)
            if match:
                route_name = match.group(1)
                if route_name in self.route_to_node:
                    logger.info(f"[RoutingEdge] OUTPUT_PARSING: Found marker [ROUTE:{route_name}]")
                    return [self.route_to_node[route_name]]

        # 2. JSON 파싱
        json_output = output
        if isinstance(output, str):
            try:
                json_output = json.loads(output)
            except (json.JSONDecodeError, TypeError):
                json_output = None

        if isinstance(json_output, dict):
            for field in ["selected_route", "route", "routing", "next"]:
                route_name = json_output.get(field)
                if route_name and route_name in self.route_to_node:
                    logger.info(f"[RoutingEdge] OUTPUT_PARSING: Found JSON field '{field}': {route_name}")
                    return [self.route_to_node[route_name]]

        return self._fallback()

    async def _route_by_tool_call(self, context: dict[str, Any]) -> list[str]:
        """
        도구 호출 기반 라우팅

        노드가 delegate_to 또는 select_route 도구를 호출하면 그 결과로 라우팅
        """
        # 1. delegate_to 명령 확인
        meta = context.get(SELECTED_ROUTE_COMMAND)
        if meta:
            meta = cast(SelectedRouteCommand, meta)
            node_id = meta.get("node_id")
            if node_id and node_id in self.route_to_node.values():
                logger.info(f"[RoutingEdge] TOOL_CALL: delegate_to command -> {node_id}")
                return [node_id]

        # 2. SELECTED_ROUTES 확인 (도구 호출 결과)
        selected = context.get(SELECTED_ROUTES, [])
        if selected:
            result = []
            for route_name in selected:
                if route_name in self.route_to_node:
                    result.append(self.route_to_node[route_name])
            if result:
                logger.info(f"[RoutingEdge] TOOL_CALL: {SELECTED_ROUTES} -> {result}")
                return result

        return self._fallback()

    async def _route_by_llm(self, context: dict[str, Any]) -> list[str]:
        """
        별도 LLM 호출 기반 라우팅 (진짜 AI 선택)

        경량 LLM을 호출해서 라우팅 결정을 위임
        """
        if not self.router_model:
            logger.warning("[RoutingEdge] LLM_ROUTER mode requires router_model")
            return self._fallback()

        output = context.get("output", "")

        # 라우팅 프롬프트 구성
        route_options = "\n".join(
            [f"- {name}: {info.get('description', 'No description')}" for name, info in self.routes.items()]
        )

        prompt = (
            self.router_prompt
            or f"""Based on the following output, select the most appropriate next route.

Output:
{str(output)[:1000]}

Available routes:
{route_options}

Respond with ONLY the route name, nothing else."""
        )

        try:
            # LLM 호출 (core.llm_direct 사용)
            from kait_os_main.core.llm_direct import get_provider

            provider = get_provider(self.router_model)
            messages = [{"role": "user", "content": prompt}]

            response = await provider.ainvoke(messages)
            route_name = response.content.strip().lower()

            # 정확한 매칭 시도
            for name in self.routes.keys():
                if name.lower() == route_name or name.lower() in route_name:
                    logger.info(f"[RoutingEdge] LLM_ROUTER: LLM selected '{name}'")
                    return [self.route_to_node[name]]

            logger.warning(f"[RoutingEdge] LLM_ROUTER: LLM response '{route_name}' not in routes")

        except Exception as e:
            logger.error(f"[RoutingEdge] LLM_ROUTER failed: {e}")

        return self._fallback()

    async def _route_by_semantic(self, context: dict[str, Any]) -> list[str]:
        """
        의미적 유사도 기반 라우팅

        출력 텍스트와 각 경로 설명의 임베딩 유사도를 비교
        """
        output = context.get("output", "")
        if not output:
            return self._fallback()

        output_text = str(output)[:500]  # 처음 500자만

        try:
            from kait_os_main.core.embedding_direct import get_embedder

            embedder = get_embedder()

            # 출력 임베딩
            output_embedding = await embedder.embed(output_text)

            # 각 경로와 유사도 계산
            best_route = None
            best_similarity = 0.0

            for name, info in self.routes.items():
                description = info.get("description") or self.route_descriptions.get(name, name)
                route_embedding = await embedder.embed(description)

                similarity = self._cosine_similarity(output_embedding, route_embedding)

                if similarity > best_similarity and similarity >= self.similarity_threshold:
                    best_similarity = similarity
                    best_route = name

            if best_route:
                logger.info(f"[RoutingEdge] SEMANTIC: Best match '{best_route}' (similarity: {best_similarity:.3f})")
                return [self.route_to_node[best_route]]
            else:
                logger.info(f"[RoutingEdge] SEMANTIC: No route above threshold {self.similarity_threshold}")

        except Exception as e:
            logger.error(f"[RoutingEdge] SEMANTIC failed: {e}")

        return self._fallback()

    def _cosine_similarity(self, a: list[float], b: list[float]) -> float:
        """코사인 유사도 계산"""
        import math

        dot = sum(x * y for x, y in zip(a, b))
        norm_a = math.sqrt(sum(x * x for x in a))
        norm_b = math.sqrt(sum(x * x for x in b))
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return dot / (norm_a * norm_b)

    def _fallback(self) -> list[str]:
        """Fallback 노드 반환"""
        if self.fallback_node_id:
            logger.info(f"[RoutingEdge] Using fallback: {self.fallback_node_id}")
            return [self.fallback_node_id]

        logger.info("[RoutingEdge] No match and no fallback, ending")
        return []

    def get_routing_info(self) -> dict[str, Any]:
        """라우팅 정보 (프로세서에 전달용)"""
        return {
            "type": "routing",
            "mode": self.routing_mode.value,
            "source": self.source_node_id,
            "routes": self.routes,
            "fallback": self.fallback_node_id,
            "instruction": self._get_instruction(),
        }

    def _get_instruction(self) -> str:
        """모드별 안내 메시지"""
        if self.routing_mode == RoutingMode.OUTPUT_PARSING:
            options = ", ".join(self.routes.keys())
            return f"Include [ROUTE:option] in output to route. Options: {options}"
        elif self.routing_mode == RoutingMode.TOOL_CALL:
            return "Use delegate_to tool to select next route"
        elif self.routing_mode == RoutingMode.LLM_ROUTER:
            return "(Routing will be decided by separate LLM call)"
        elif self.routing_mode == RoutingMode.SEMANTIC:
            return "(Routing will be decided by semantic similarity)"
        return ""
