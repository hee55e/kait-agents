# 파일명: kait_os_main/core/context/filters/system_prompt_filter.py

import logging
from typing import Any

from kait_os_main.schemas.context import ContextPart

from kait_os_main.core.context.filters.base import BaseContextFilter

logger = logging.getLogger(__name__)


class SystemPromptFilter(BaseContextFilter):
    """
    프로세서 유닛의 config에 정의된 system_prompt를 컨텍스트에 추가하는 필터.

    사용법:
    1. ProcessorUnit 생성 시 config에 system_prompt 필드 추가:
       {
         "provider": "google",
         "model": "gemini-2.0-flash-exp",
         "system_prompt": "You are a helpful assistant...",
         ...
       }

    2. 이 필터가 perception_pipeline에 포함되어 있으면 자동으로 적용됨
    """
    filter_type = "system_prompt"

    @staticmethod
    def requires_database_for(*, pipeline_state, **_):
        from kait_os_main.core.agents.worker_contract import extract_worker_contract_from_pipeline_state

        contract = extract_worker_contract_from_pipeline_state(pipeline_state)
        return bool(contract and (contract.skills_preload or contract.skills_preload_receipts))

    def __init__(self, db_connection):
        super().__init__(db_connection)

    async def apply(self, processor, pipeline_state: dict[str, Any], user_id: str = None) -> list[ContextPart]:
        """
        프로세서의 config에서 system_prompt를 읽어 컨텍스트에 추가합니다.

        Args:
            processor: ProcessorUnit 객체
            pipeline_state: 현재 파이프라인 상태
            user_id: 사용자 ID (ContextBuilder 호환용)

        Returns:
            ContextPart 리스트 (system_prompt가 있으면 1개, 없으면 빈 리스트)
        """
        if not processor:
            logger.debug("[SystemPromptFilter] No processor provided, skipping")
            return []

        # config에서 system_prompt 읽기
        config = processor.config if hasattr(processor, "config") else {}
        system_prompt = config.get("system_prompt", "").strip() if isinstance(config, dict) else ""

        # A subagent worker turn replaces the processor system prompt with the
        # agent definition body. The contract is server-owned pipeline state,
        # so request filter params cannot impersonate it.
        from kait_os_main.core.agents.worker_contract import extract_worker_contract_from_pipeline_state

        worker_contract = extract_worker_contract_from_pipeline_state(pipeline_state)
        if worker_contract is not None:
            system_prompt = worker_contract.system_prompt
            logger.info(
                "[SystemPromptFilter] Subagent worker '%s' system prompt replaces processor '%s' (%s chars)",
                worker_contract.agent_type,
                getattr(processor, "name", "unknown"),
                len(system_prompt),
            )
            parts = [
                ContextPart(
                    type="system_prompt",
                    content=system_prompt,
                    metadata={"source_filter": "system_prompt_filter", "subagent_worker": worker_contract.agent_type},
                )
            ]
            # Preloaded Skill bodies (Claude Code `skills:` parity): full bodies,
            # sentinel-bounded, before the first provider call. Reloaded from
            # their source and digest-verified; a mismatch is surfaced, never
            # silently swapped or truncated. Grants no tool.
            if worker_contract.skills_preload or worker_contract.skills_preload_receipts:
                from kait_os_main.services.execution.subagent_worker_skills import (
                    SKILL_PRELOAD_SOURCE_FILTER,
                    load_worker_skill_preload_parts,
                )

                db = getattr(self, "db", None) or getattr(self, "db_connection", None)
                preload_parts = await load_worker_skill_preload_parts(
                    db,
                    user_id=user_id or (pipeline_state or {}).get("user_id"),
                    request_metadata=(pipeline_state or {}).get("request_metadata"),
                    processor_config=getattr(processor, "config", None),
                    parent_processor_id=worker_contract.parent_processor_id,
                    declared_names=worker_contract.skills_preload,
                    receipts=list(worker_contract.skills_preload_receipts),
                )
                refused = [str(entry.get("name")) for entry in preload_parts if not entry.get("ok")]
                if refused and isinstance(pipeline_state, dict):
                    # A required preload that cannot be loaded verbatim makes the
                    # turn fail truthfully before the first provider call (see
                    # LLM execution setup), instead of a "successful" worker
                    # that silently lacked its Skill.
                    pipeline_state["subagent_worker_preload_refused"] = [
                        {"name": entry.get("name"), "reason": entry.get("error")}
                        for entry in preload_parts
                        if not entry.get("ok")
                    ]
                for entry in preload_parts:
                    if entry.get("ok"):
                        content = str(entry.get("content") or "")
                    else:
                        content = (
                            f'<skill_preload_refused name="{entry.get("name")}" reason="{entry.get("error")}">'
                            "This preloaded Skill was refused at load time; it is not available in this turn."
                            "</skill_preload_refused>"
                        )
                    parts.append(
                        ContextPart(
                            type="system_prompt",
                            content=content,
                            metadata={
                                "source_filter": SKILL_PRELOAD_SOURCE_FILTER,
                                "skill_preload": entry.get("name"),
                                "skill_preload_ok": bool(entry.get("ok")),
                            },
                        )
                    )
            return parts

        if not system_prompt:
            logger.debug(f"[SystemPromptFilter] No system_prompt found in processor '{processor.name}' config")
            return []

        logger.info(
            f"[SystemPromptFilter] Adding system prompt for processor '{processor.name}' ({len(system_prompt)} chars)"
        )

        return [ContextPart(type="system_prompt", content=system_prompt, metadata={"source_filter": "system_prompt_filter"})]
