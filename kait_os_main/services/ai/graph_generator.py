# 파일명: services/graph_generator.py
"""
Graph Generator Service

Phase 4: AI-Based Graph Generation
LLM을 사용하여 자연어 요구사항에서 cognitive_pipeline JSON을 생성합니다.
"""

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from kait_os_main.core.common.enums import EdgeType
from kait_os_main.core.config_modules.lazy_loading import is_lazy_loading_enabled

logger = logging.getLogger(__name__)


@dataclass
class GenerationResult:
    """그래프 생성 결과"""

    graph: dict[str, Any] | None
    is_valid: bool
    validation_issues: list[Any] = field(default_factory=list)
    quality_prediction: dict[str, Any] = field(default_factory=dict)
    refinement_attempts: int = 0
    context_used: dict[str, Any] | None = None


@dataclass(frozen=True)
class GraphCatalogPromptBudget:
    """Catalog-only prompt projection budget, measured in Unicode characters."""

    tool_chars: int = 12_000
    processor_chars: int = 6_000


class GraphGeneratorContextBuilder:
    """그래프 생성에 필요한 컨텍스트 구성"""

    def __init__(self, db):
        self.db = db

    async def build_context(self, user_request: str, user_id: UUID) -> dict[str, Any]:
        """
        LLM에 전달할 컨텍스트 구성

        포함 정보:
        - 유사 템플릿 (Phase 3)
        - 사용 가능한 도구
        - 사용자의 프로세서
        - 빈출 패턴
        """
        context = {
            "user_request": user_request,
            "similar_templates": [],
            "available_tools": [],
            "user_processors": [],
            "common_patterns": [],
            "node_type_guide": self._get_node_type_guide(),
            "edge_type_guide": self._get_edge_type_guide(),
        }

        # 1. 유사 템플릿 검색
        try:
            from kait_os_main.crud.ai import crud_template

            templates = await crud_template.search_templates(
                db=self.db, query=user_request, min_quality=0.6, user_id=user_id, include_public=True, limit=3
            )
            context["similar_templates"] = [
                {
                    "name": t.name,
                    "category": t.category,
                    "quality_score": t.avg_quality_score,
                    "description": t.description,
                    "cognitive_pipeline": t.cognitive_pipeline,
                }
                for t in templates
            ]
        except Exception as e:
            logger.debug(f"[GraphGenerator] Template search failed: {e}")

        # 2. 사용 가능한 도구
        try:
            from kait_os_main.tools.tool_registry import lazy_registry, utcp_manuals

            if is_lazy_loading_enabled() and lazy_registry is not None:
                # Lazy 모드: 메타데이터에서 도구 정보 추출
                tools_info = []
                for name, meta in lazy_registry.metadata_registry.items():

                    from kait_os_main.tools.tool_visibility import is_public_tool_metadata

                    if not is_public_tool_metadata(meta):
                        continue
                    if isinstance(meta, dict):
                        description = str(meta.get("description", ""))
                        category = str(meta.get("_category") or meta.get("category") or "unknown")
                    else:
                        description = str(getattr(meta, "description", ""))
                        category = str(getattr(meta, "category", None) or "unknown")
                    tools_info.append(
                        {
                            "name": name,
                            "description": description[:200],
                            "category": category,
                        }
                    )
                context["available_tools"] = sorted(
                    tools_info,
                    key=lambda item: (str(item.get("category") or ""), str(item.get("name") or "")),
                )
            else:
                # Eager 모드: utcp_manuals에서 직접
                tools_info = []
                for name, manual in utcp_manuals.items():

                    from kait_os_main.tools.tool_visibility import is_public_tool_manual

                    if not is_public_tool_manual(manual):
                        continue
                    tools_info.append(
                        {
                            "name": name,
                            "description": manual.get("description", "")[:200],
                            "category": manual.get("_category", "unknown"),
                        }
                    )
                context["available_tools"] = sorted(
                    tools_info,
                    key=lambda item: (str(item.get("category") or ""), str(item.get("name") or "")),
                )
        except Exception as e:
            logger.debug(f"[GraphGenerator] Tool listing failed: {e}")

        # 3. 사용자 프로세서
        try:
            from kait_os_main.crud.ai import crud_cognitive_architecture

            processors = await crud_cognitive_architecture.list_processor_units(self.db, user_id)
            context["user_processors"] = sorted(
                [
                    {
                        "processor_id": str(p.processor_id),
                        "name": p.name,
                        "processor_type": p.processor_type,
                        "description": p.description or "",
                    }
                    for p in processors
                ],
                key=lambda item: (str(item.get("name") or "").lower(), str(item.get("processor_id") or "")),
            )
        except Exception as e:
            logger.debug(f"[GraphGenerator] Processor listing failed: {e}")

        # 4. 빈출 패턴
        try:
            from kait_os_main.services.data.pattern_mining import PatternMiner

            miner = PatternMiner(self.db)
            patterns = await miner.get_applicable_patterns(category=None, limit=5)
            context["common_patterns"] = [
                {"name": p.name, "structure": p.pattern_structure, "usage_count": p.usage_count} for p in patterns
            ]
        except Exception as e:
            logger.debug(f"[GraphGenerator] Pattern loading failed: {e}")

        return context

    def _get_node_type_guide(self) -> str:
        return """## 노드 타입 가이드

### llm_node (권장)
LLM을 호출하는 노드. 필요한 도구와 system_prompt를 설정하세요.

```json
{
  "type": "llm_node",
  "llm_config": {
    "provider": "openai",
    "model": "gpt-4o",
    "temperature": 0.7,
    "enable_tool_recursion": true,
    "tools": ["요청에_맞는_도구"]
  },
  "system_prompt": "역할과 출력 형식 정의..."
}
```

도구가 필요 없으면 `tools: []`로 설정.

### tool_node
LLM 없이 단일 도구 직접 실행:
```json
{
  "type": "tool_node",
  "tool_name": "serper_search",
  "tool_config": {
    "query": "${input.search_query}"
  }
}
```

### script_node
간단한 데이터 변환:
```json
{
  "type": "script_node",
  "code": "result = {'transformed': input['data'].upper()}"
}
```

### merge_node
병렬 결과 병합:
```json
{
  "type": "merge_node",
  "merge_strategy": "dict"
}
```

### hitl_node
사용자 승인/입력 대기:
```json
{
  "type": "hitl_node",
  "prompt": "다음 단계로 진행하시겠습니까?",
  "input_type": "approval"
}
```

**주의**: `processor` 타입은 사용하지 마세요.
"""

    def _get_edge_type_guide(self) -> str:
        return """## 엣지 타입 가이드

### linear (기본)
순차 실행. A → B
```json
{"source": "A", "target": "B", "type": "linear"}
```

### conditional
조건 분기. 조건식 결과에 따라 분기.
```json
{
  "source": "classifier",
  "type": "conditional",
  "data": {
    "branches": [
      {"condition": "${input.category} == 'faq'", "target": "faq_handler"},
      {"condition": "true", "target": "human_handler"}
    ]
  }
}
```

### parallel
병렬 실행. A → [B, C, D]
```json
{
  "source": "start",
  "type": "parallel",
  "data": {
    "targets": ["search_a", "search_b", "search_c"],
    "merge_node": "merge_results"
  }
}
```

### selective
AI가 다음 노드를 선택.
```json
{
  "source": "router",
  "type": "selective",
  "data": {
    "targets": ["option_a", "option_b", "option_c"],
    "selection_prompt": "가장 적합한 처리 경로를 선택하세요"
  }
}
```

### cyclic
의도적인 루프 (재시도 등)
```json
{
  "source": "check_result",
  "target": "retry_node",
  "type": "cyclic",
  "data": {
    "max_iterations": 3,
    "condition": "${input.success} == false"
  }
}
```
"""


class GraphGenerator:
    """LLM 기반 그래프 생성"""

    TOOL_CATEGORY_PRIORITY = ("self_modify", "search", "utility", "filesystem", "code", "media", "agent")

    SYSTEM_PROMPT = """당신은 KAIT 그래프 설계 전문가입니다.

사용자의 요구사항을 분석하여 **요청에 맞는 기능을 가진** cognitive_pipeline JSON을 생성합니다.

## 핵심 규칙

1. 반드시 유효한 JSON을 출력하세요.
2. entry_node_id는 반드시 nodes에 존재해야 합니다.
3. 모든 엣지의 source/target은 nodes에 존재해야 합니다.
4. 노드 ID는 영어 소문자와 언더스코어만 사용 (예: classify_input, generate_response).
5. 노드 타입: llm_node, tool_node, script_node, merge_node, hitl_node. **processor 사용 금지.**
6. **최소 2-3개 노드**로 설계하세요. 단일 노드는 품질이 낮습니다.

## 도구 선택 원칙

**사용자 요청에 필요한 도구만 선택**하세요. 불필요한 도구는 포함하지 마세요.

llm_node에서 도구 사용:
```json
{
  "type": "llm_node",
  "llm_config": {
    "provider": "openai",
    "model": "gpt-4o",
    "temperature": 0.7,
    "enable_tool_recursion": true,
    "tools": ["요청에_맞는_도구"]
  },
  "system_prompt": "..."
}
```

### 용도별 도구 가이드
- **검색/정보 수집**: `serper_search`, `tavily_search`, `jina_reader`
- **코드 실행**: `code_python`, `bash`
- **파일 처리**: `read_file`, `write_file`, `edit_file`
- **HTTP/API**: `http_request`
- **자기 수정** (명시적 요청 시만): `get_my_structure`, `update_my_config`, `add_node_to_me`

## 출력 형식

```json
{
  "nodes": {
    "node_id": {
      "type": "llm_node",
      "llm_config": {
        "provider": "openai",
        "model": "gpt-4o",
        "temperature": 0.7,
        "enable_tool_recursion": true,
        "tools": ["요청에_맞는_도구"]
      },
      "system_prompt": "구체적인 역할과 출력 형식 정의"
    }
  },
  "edges": [
    {"source": "node_a", "target": "node_b", "type": "linear"}
  ],
  "entry_node_id": "first_node"
}
```
"""

    def __init__(self, db, *, catalog_prompt_budget: GraphCatalogPromptBudget | None = None):
        self.db = db
        self.context_builder = GraphGeneratorContextBuilder(db)
        self.catalog_prompt_budget = catalog_prompt_budget or GraphCatalogPromptBudget()

    @staticmethod
    def _append_within_char_budget(lines: list[str], line: str, budget_chars: int) -> bool:
        if sum(len(item) for item in lines) + len(lines) + len(line) > max(budget_chars, 0):
            return False
        lines.append(line)
        return True

    def _project_tool_catalog(self, available_tools: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
        priority = {category: index for index, category in enumerate(self.TOOL_CATEGORY_PRIORITY)}
        categorized: dict[str, list[str]] = {}
        for tool in available_tools:
            name = str(tool.get("name") or "")
            if not name:
                continue
            category = str(tool.get("category") or "utility")
            categorized.setdefault(category, []).append(name)
        ordered_categories = sorted(
            categorized,
            key=lambda category: (priority.get(category, len(priority)), category),
        )
        budget_chars = max(int(self.catalog_prompt_budget.tool_chars), 0)
        lines: list[str] = []
        included_count = 0
        for category in ordered_categories:
            included_names: list[str] = []
            for name in sorted(categorized[category]):
                candidate_names = [*included_names, name]
                candidate_line = f"- {category}: {', '.join(candidate_names)}"
                if len("\n".join([*lines, candidate_line])) <= budget_chars:
                    included_names.append(name)
                    included_count += 1
            if included_names:
                lines.append(f"- {category}: {', '.join(included_names)}")

        source_count = sum(len(names) for names in categorized.values())
        projection = "\n".join(lines)
        metadata = {
            "budget_chars": budget_chars,
            "used_chars": len(projection),
            "source_count": source_count,
            "included_count": included_count,
            "omitted_count": source_count - included_count,
            "truncated": included_count < source_count,
        }
        return projection, metadata

    def _project_processor_catalog(
        self,
        user_processors: list[dict[str, Any]],
    ) -> tuple[str, str, dict[str, Any]]:
        ordered_processors = sorted(
            user_processors,
            key=lambda item: (str(item.get("name") or "").lower(), str(item.get("processor_id") or "")),
        )
        budget_chars = max(int(self.catalog_prompt_budget.processor_chars), 0)
        roster_lines: list[str] = []
        included_processors: list[dict[str, Any]] = []
        for processor in ordered_processors:
            name = str(processor.get("name") or "")
            if not name:
                continue
            processor_type = str(processor.get("processor_type") or "unknown")
            if self._append_within_char_budget(roster_lines, f"- {name} ({processor_type})", budget_chars):
                included_processors.append(processor)

        detail_lines: list[str] = []
        descriptions_included = 0
        for processor in included_processors:
            description = str(processor.get("description") or "")
            if not description:
                continue
            name = str(processor.get("name") or "")
            combined_lines = [*roster_lines, *detail_lines]
            detail_line = f"- {name}: {description}"
            if self._append_within_char_budget(combined_lines, detail_line, budget_chars):
                detail_lines.append(detail_line)
                descriptions_included += 1

        source_count = sum(1 for processor in ordered_processors if str(processor.get("name") or ""))
        descriptions_source_count = sum(
            1 for processor in included_processors if str(processor.get("description") or "")
        )
        roster = "\n".join(roster_lines)
        details = "\n".join(detail_lines)
        used_chars = len("\n".join([*roster_lines, *detail_lines]))
        metadata = {
            "budget_chars": budget_chars,
            "used_chars": used_chars,
            "source_count": source_count,
            "included_count": len(included_processors),
            "omitted_count": source_count - len(included_processors),
            "descriptions_source_count": descriptions_source_count,
            "descriptions_included_count": descriptions_included,
            "descriptions_omitted_count": descriptions_source_count - descriptions_included,
            "truncated": len(included_processors) < source_count or descriptions_included < descriptions_source_count,
        }
        return roster, details, metadata

    async def generate(
        self,
        user_request: str,
        user_id: UUID,
        max_refinements: int = 3,
        provider: str = "openai",
        model: str = "gpt-4o",
    ) -> GenerationResult:
        """
        자연어 요청에서 그래프 생성

        1. 컨텍스트 구성
        2. LLM으로 그래프 생성
        3. 검증 (구조 + 의미)
        4. 실패 시 피드백 후 재생성
        5. 품질 예측
        """
        from kait_os_main.services.ai.graph_validator import SemanticValidator, StructuralValidator, ValidationSeverity

        # 1. 컨텍스트 구성
        context = await self.context_builder.build_context(user_request, user_id)

        generated_graph = None
        validation_history: list[dict] = []
        all_issues = []
        is_valid = False

        structural_validator = StructuralValidator()
        semantic_validator = SemanticValidator(self.db)

        for attempt in range(max_refinements):
            logger.info(f"[GraphGenerator] Generation attempt {attempt + 1}/{max_refinements}")

            # 2. LLM 호출
            try:
                raw_output = await self._call_llm(context, validation_history, provider, model)
            except Exception as e:
                logger.error(f"[GraphGenerator] LLM call failed: {e}")
                validation_history.append({"attempt": attempt + 1, "error": f"LLM call failed: {str(e)}"})
                continue

            # 3. JSON 파싱
            try:
                generated_graph = self._parse_json(raw_output)
            except Exception as e:
                logger.warning(f"[GraphGenerator] JSON parsing failed: {e}")
                validation_history.append(
                    {
                        "attempt": attempt + 1,
                        "error": f"JSON parsing failed: {str(e)}",
                        "raw_output": raw_output[:500],  # 디버깅용
                    }
                )
                continue

            # 4. 구조적 검증
            structural_result = structural_validator.validate(generated_graph)

            # 5. 의미적 검증
            semantic_result = await semantic_validator.validate(generated_graph)

            # 6. 검증 결과 합산
            all_issues = structural_result.issues + semantic_result.issues
            is_valid = structural_result.is_valid and semantic_result.is_valid

            if is_valid:
                logger.info(f"[GraphGenerator] Valid graph generated on attempt {attempt + 1}")
                break

            # 7. 피드백 추가
            error_issues = [
                {"code": i.code, "message": i.message, "suggestion": i.suggestion}
                for i in all_issues
                if i.severity == ValidationSeverity.ERROR
            ]
            validation_history.append({"attempt": attempt + 1, "issues": error_issues})
            logger.info(f"[GraphGenerator] Attempt {attempt + 1} failed with {len(error_issues)} errors")

        # 8. 레이아웃 적용 (좌표 자동 계산)
        if generated_graph and is_valid:
            try:
                from kait_os_main.core.orchestration.graph.layout_engine import LayoutEngine

                layout_engine = LayoutEngine()
                generated_graph = layout_engine.apply_layout(generated_graph)
                logger.info("[GraphGenerator] Layout applied to generated graph")
            except Exception as e:
                logger.warning(f"[GraphGenerator] Layout application failed: {e}")
                # 레이아웃 실패해도 그래프 생성은 계속 진행

        # 9. 품질 예측
        quality_prediction = await self._predict_quality(generated_graph, context)

        return GenerationResult(
            graph=generated_graph,
            is_valid=is_valid,
            validation_issues=all_issues,
            quality_prediction=quality_prediction,
            refinement_attempts=len(validation_history),
            context_used=context,
        )

    async def _call_llm(self, context: dict, validation_history: list[dict], provider: str, model: str) -> str:
        """LLM 호출"""
        import os

        from kait_os_main.core.llm_direct import DirectLLM, Message

        # API 키 획득
        api_key = None
        if provider == "openai":
            api_key = os.getenv("OPENAI_API_KEY")
        elif provider == "anthropic":
            api_key = os.getenv("ANTHROPIC_API_KEY")
        elif provider == "google":
            api_key = os.getenv("GOOGLE_API_KEY")

        if not api_key:
            raise ValueError(f"API key not found for provider: {provider}")

        # LLM 인스턴스 생성
        llm = DirectLLM(provider, model, api_key=api_key, temperature=0.7)

        # 프롬프트 구성
        user_prompt = self._build_user_prompt(context, validation_history)

        # LLM 호출 (Message 객체로 변환)
        response = await llm.ainvoke([Message.system(self.SYSTEM_PROMPT), Message.user(user_prompt)])

        # 응답에서 content 추출
        if hasattr(response, "content"):
            # Message.content is List[Dict] in multimodal format
            content = response.content
            if isinstance(content, list):
                # Extract text from multimodal content
                text_parts = []
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "text":
                        text_parts.append(item.get("text", ""))
                return "\n".join(text_parts) if text_parts else ""
            if isinstance(content, str):
                return content
            if isinstance(content, (int, float, bool)):
                return json.dumps(content, ensure_ascii=False)
            if isinstance(content, (bytes, bytearray, memoryview)):
                return bytes(content).decode("utf-8", errors="replace")
            raise ValueError(
                f"Unsupported response.content type: {type(content).__name__}. "
                "Automatic string serialization is disabled."
            )
        elif isinstance(response, dict):
            if "content" in response:
                response_content = response.get("content")
                if isinstance(response_content, str):
                    return response_content
                if isinstance(response_content, list):
                    text_parts = [
                        item.get("text", "")
                        for item in response_content
                        if isinstance(item, dict) and item.get("type") == "text"
                    ]
                    return "\n".join(text_parts) if text_parts else ""
                if response_content is None:
                    return ""
                raise ValueError(
                    f"Unsupported response['content'] type: {type(response_content).__name__}. "
                    "Automatic string serialization is disabled."
                )
            return json.dumps(response, ensure_ascii=False)
        raise ValueError(
            f"Unsupported LLM response type: {type(response).__name__}. Automatic string serialization is disabled."
        )

    def _build_user_prompt(self, context: dict, validation_history: list[dict]) -> str:
        """사용자 프롬프트 생성"""
        prompt_parts = []

        # 1. 사용자 요청
        prompt_parts.append(f"""## 사용자 요청
{context["user_request"]}
""")

        # 2. 유사 템플릿 (있으면)
        similar_templates = context.get("similar_templates", [])
        if similar_templates:
            templates_json = json.dumps(
                [
                    {"name": t["name"], "category": t["category"], "quality": t["quality_score"]}
                    for t in similar_templates
                ],
                indent=2,
                ensure_ascii=False,
            )
            prompt_parts.append(f"""## 참고: 유사한 성공 템플릿
{templates_json}

위 템플릿들의 구조를 참고하되, 사용자 요청에 맞게 조정하세요.
""")

        # 3. 사용 가능한 도구 (카테고리별 정리)
        available_tools = context.get("available_tools", [])
        if available_tools:
            tools_projection, tools_metadata = self._project_tool_catalog(available_tools)
            context.setdefault("catalog_prompt_projection", {})["tools"] = tools_metadata

            prompt_parts.append(f"""## 사용 가능한 도구

**자기 개선 도구 (필수)**: get_my_structure, update_my_config, add_node_to_me, remove_node_from_me, modify_my_edge

**카테고리/도구명**:
{tools_projection or "(catalog prompt budget 안에 포함된 도구 없음)"}

**Catalog projection receipt**: source={tools_metadata["source_count"]}, included={tools_metadata["included_count"]}, omitted={tools_metadata["omitted_count"]}, budget_chars={tools_metadata["budget_chars"]}, used_chars={tools_metadata["used_chars"]}

llm_node에서 사용: llm_config.tools = ["도구명1", "도구명2"]
tool_node에서 사용: tool_name = "도구명"
""")

        # 4. 사용자 프로세서 (있으면)
        user_processors = context.get("user_processors", [])
        if user_processors:
            processor_roster, processor_details, processor_metadata = self._project_processor_catalog(user_processors)
            context.setdefault("catalog_prompt_projection", {})["processors"] = processor_metadata
            prompt_parts.append(f"""## 사용자의 기존 프로세서 (processor 노드에서 참조 가능)
{processor_roster or "(catalog prompt budget 안에 포함된 프로세서 없음)"}

### 프로세서 설명 (예산 내 전체 설명만 포함; 중간 자르기 없음)
{processor_details or "(포함된 설명 없음)"}

**Catalog projection receipt**: source={processor_metadata["source_count"]}, included={processor_metadata["included_count"]}, omitted={processor_metadata["omitted_count"]}, descriptions_omitted={processor_metadata["descriptions_omitted_count"]}, budget_chars={processor_metadata["budget_chars"]}, used_chars={processor_metadata["used_chars"]}
""")

        # 5. 노드/엣지 가이드
        prompt_parts.append(context.get("node_type_guide", ""))
        prompt_parts.append(context.get("edge_type_guide", ""))

        # 6. 검증 실패 피드백 (있으면)
        if validation_history:
            last_attempt = validation_history[-1]
            if "issues" in last_attempt:
                issues_json = json.dumps(last_attempt["issues"], indent=2, ensure_ascii=False)
                prompt_parts.append(f"""
## ⚠️ 이전 시도의 오류 (반드시 수정 필요!)
{issues_json}

위 오류들을 수정하여 다시 생성해주세요.
""")
            elif "error" in last_attempt:
                prompt_parts.append(f"""
## ⚠️ 이전 시도 오류
{last_attempt["error"]}

올바른 JSON 형식으로 다시 생성해주세요.
""")

        return "\n".join(prompt_parts)

    def _parse_json(self, raw_output: str) -> dict:
        """LLM 출력에서 JSON 추출"""
        # ```json ... ``` 블록 추출
        json_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw_output)
        if json_match:
            json_str = json_match.group(1)
        else:
            # 블록 없으면 전체를 JSON으로 시도
            json_str = raw_output

        # JSON 파싱 시도
        json_str = json_str.strip()

        # { 시작점 찾기
        start_idx = json_str.find("{")
        if start_idx == -1:
            raise ValueError("No JSON object found in output")

        # } 끝점 찾기 (중첩 고려)
        depth = 0
        end_idx = start_idx
        for i, char in enumerate(json_str[start_idx:], start_idx):
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    end_idx = i
                    break

        json_str = json_str[start_idx : end_idx + 1]
        return json.loads(json_str)

    async def _predict_quality(self, graph: dict | None, context: dict) -> dict[str, Any]:
        """
        품질 예측 (개선된 로직)

        그래프 구조를 종합적으로 분석하여 품질 점수 산출:
        1. 노드 수 평가 (복잡도 적절성)
        2. 엣지 수 평가 (연결성)
        3. 엣지 타입 다양성 (로직 복잡도)
        4. 노드 타입 다양성 (기능 다양성)
        5. 템플릿 품질 반영 (유사 템플릿 기반)
        """
        prediction = {"estimated_score": 0.5, "confidence": "medium", "factors": []}

        if not graph or not graph.get("nodes"):
            prediction["estimated_score"] = 0.1
            prediction["confidence"] = "high"
            prediction["factors"].append("Graph generation failed or empty")
            return prediction

        nodes = graph.get("nodes", {})
        edges = graph.get("edges", [])
        node_count = len(nodes)
        edge_count = len(edges)

        # 시작 점수
        score = 0.5

        # 1. 노드 수 평가 (최소 2개 이상 권장)
        if node_count == 1:
            score = 0.45
            prediction["factors"].append("Single-node graph (limited functionality)")
        elif node_count <= 3:
            score = 0.65
            prediction["factors"].append(f"Simple graph ({node_count} nodes)")
        elif node_count <= 7:
            score = 0.8
            prediction["factors"].append(f"Well-structured graph ({node_count} nodes)")
        else:
            score = 0.85
            prediction["factors"].append(f"Complex graph ({node_count} nodes)")

        # 2. 엣지 수 평가 (연결성)
        if edge_count == 0 and node_count > 1:
            score *= 0.5  # 연결 없음 - 심각한 문제
            prediction["factors"].append("WARNING: No edges connecting nodes")
            prediction["confidence"] = "high"
        elif edge_count >= node_count - 1:
            score *= 1.05  # 좋은 연결성
            prediction["factors"].append(f"Good connectivity ({edge_count} edges)")

        # 3. 엣지 타입 다양성 (의사결정 로직)
        edge_types = set(e.get("type", EdgeType.LINEAR.value) for e in edges)
        advanced_types = edge_types & {
            EdgeType.CONDITIONAL.value,
            EdgeType.SELECTIVE.value,
            EdgeType.PARALLEL.value,
            EdgeType.CYCLIC.value,
        }
        if advanced_types:
            score *= 1.1
            prediction["factors"].append(f"Advanced logic: {', '.join(advanced_types)}")

        # 4. 노드 타입 다양성 (기능 다양성)
        node_types = {}
        for node_id, node_data in nodes.items():
            node_type = node_data.get("type", "unknown")
            node_types[node_type] = node_types.get(node_type, 0) + 1

        if len(node_types) > 1:
            score *= 1.08
            types_str = ", ".join(f"{k}({v})" for k, v in node_types.items())
            prediction["factors"].append(f"Diverse node types: {types_str}")
        else:
            prediction["factors"].append(f"Single node type: {list(node_types.keys())[0]}")

        # 5. 도구 사용 평가 (기능성)
        nodes_with_tools = 0
        has_self_improve = False
        self_modify_tools = {
            "get_my_structure",
            "update_my_config",
            "add_node_to_me",
            "remove_node_from_me",
            "modify_my_edge",
        }

        for node_id, node_data in nodes.items():
            llm_config = node_data.get("llm_config", {})
            tools = llm_config.get("tools", [])
            enable_recursion = llm_config.get("enable_tool_recursion", False)

            if tools and enable_recursion:
                nodes_with_tools += 1
                # 자기 개선 도구 체크
                if set(tools) & self_modify_tools:
                    has_self_improve = True

        if nodes_with_tools > 0:
            tool_ratio = nodes_with_tools / node_count
            score *= 1 + tool_ratio * 0.15  # 최대 15% 보너스
            prediction["factors"].append(f"Tool-enabled nodes: {nodes_with_tools}/{node_count}")
        else:
            score *= 0.85  # 도구 없으면 15% 페널티
            prediction["factors"].append("WARNING: No tool-enabled nodes")

        if has_self_improve:
            score *= 1.1  # 자기 개선 가능하면 10% 보너스
            prediction["factors"].append("Self-improvement capability: enabled")
        else:
            prediction["factors"].append("Self-improvement capability: disabled")

        # 6. 템플릿 품질 반영 (유사 템플릿 기반)
        similar = context.get("similar_templates", [])
        if similar:
            avg_template_quality = sum(t.get("quality_score", 0.5) for t in similar) / len(similar)
            # 현재 점수(60%) + 템플릿 품질(40%) 가중 평균
            score = (score * 0.6) + (avg_template_quality * 0.4)
            prediction["factors"].append(
                f"Influenced by {len(similar)} similar templates (avg: {avg_template_quality:.2f})"
            )
            prediction["confidence"] = "high"

        # 7. 점수 정규화
        score = min(max(score, 0.0), 1.0)
        prediction["estimated_score"] = round(score, 2)

        return prediction


async def generate_graph_from_request(
    db, user_request: str, user_id: UUID, provider: str = "openai", model: str = "gpt-4o"
) -> GenerationResult:
    """
    편의 함수: 그래프 생성 실행

    Args:
        db: 데이터베이스 세션
        user_request: 자연어 요청
        user_id: 사용자 ID
        provider: LLM 프로바이더
        model: 모델 이름

    Returns:
        GenerationResult
    """
    generator = GraphGenerator(db)
    return await generator.generate(user_request=user_request, user_id=user_id, provider=provider, model=model)
