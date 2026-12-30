# 파일명: tools/handlers/self_modify_handler.py
"""
Self-Modify Tools Handler

Phase 5: Self-Modification
AI가 자신의 구조를 수정하기 위한 도구 핸들러
"""

import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.common.enums import EdgeType
from kait_os_main.tools.handlers.common.coercion import coerce_bool, coerce_int

logger = logging.getLogger(__name__)

SUPPORTED_SELF_NODE_TYPES = {
    "llm_node",
    "tool_node",
    "processor",
    "script_node",
    "api_node",
    "merge_node",
}
SUPPORTED_EDGE_ACTIONS = {"add", "remove", "update"}
SUPPORTED_EDGE_TYPES = {edge.value for edge in EdgeType}
BLOCKED_CONFIG_PATH_TOKENS = {"entry_node_id", "ai_instance_id", "user_id"}


class SelfModifyHandler:
    """
    Self-Modification 도구 핸들러

    지원 도구:
    - update_my_config: 노드 설정 수정
    - add_node_to_me: 새 노드 추가
    - remove_node_from_me: 노드 제거
    - modify_my_edge: 엣지 수정
    - get_my_structure: 구조 조회
    """

    @staticmethod
    def _normalize_text(value: Any) -> str:
        return str(value or "").strip()

    def _validate_args_dict(self, args: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if not isinstance(args, dict):
            return None, self._format_error("args must be an object", error_type="validation_error")
        return args, None

    def _require_context(self, context: dict[str, Any] | None) -> tuple[Any, str | None, dict[str, Any] | None]:
        if not context:
            return None, None, self._format_error("실행 컨텍스트가 필요합니다.", error_type="validation_error")

        db = context.get("db")
        ai_instance_id = context.get("ai_instance_id")
        if not db or not ai_instance_id:
            return None, None, self._format_error(
                "DB 세션과 AI Instance ID가 필요합니다.",
                error_type="validation_error",
            )
        return db, str(ai_instance_id), None

    async def execute_update_my_config(
        self, args: dict[str, Any], context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """
        현재 AI Instance의 노드 설정 수정

        Args:
            args: {
                "target_node_id": str,
                "config_path": str,
                "new_value": any,
                "reason": str
            }
            context: {
                "db": AsyncSession,
                "ai_instance_id": str,
                "user_id": str
            }
        """
        try:
            args, error = self._validate_args_dict(args)
            if error:
                return error
            assert args is not None

            # 필수 인자 검증
            target_node_id = self._normalize_text(args.get("target_node_id"))
            config_path = self._normalize_text(args.get("config_path"))
            new_value = args.get("new_value")
            reason = self._normalize_text(args.get("reason"))

            if not target_node_id or not config_path:
                return self._format_error("target_node_id와 config_path는 필수입니다.", error_type="validation_error")
            if not reason:
                return self._format_error("reason은 필수입니다.", error_type="validation_error")

            # 컨텍스트 검증
            db, ai_instance_id, error = self._require_context(context)
            if error:
                return error
            assert ai_instance_id is not None

            # 차단된 경로 검사
            if any(blocked in config_path for blocked in BLOCKED_CONFIG_PATH_TOKENS):
                return self._format_error(
                    f"'{config_path}'는 수정할 수 없는 경로입니다.",
                    error_type="validation_error",
                )

            # 서비스 임포트
            from kait_os_main.services.execution.sandbox_executor import SandboxExecutor
            from kait_os_main.services.quality.modification_tracker import ModificationDelta, ModificationTracker
            from kait_os_main.services.quality.quality_gate import QualityGate

            # ModificationDelta 생성
            modification = ModificationDelta(
                type="update_config",
                target_path=f"nodes.{target_node_id}.{config_path}",
                old_value=None,  # 트래커에서 자동 설정
                new_value=new_value,
                metadata={"node_id": target_node_id, "config_path": config_path},
            )

            # 샌드박스 테스트
            sandbox = SandboxExecutor(db)
            sandbox_result = await sandbox.test_modification(
                ai_instance_id=UUID(ai_instance_id), modification=modification
            )

            if not sandbox_result.success:
                return self._format_result(
                    {
                        "success": False,
                        "status": "sandbox_failed",
                        "message": f"샌드박스 테스트 실패: {sandbox_result.reason}",
                        "validation_issues": [
                            {"code": i.code, "message": i.message} for i in sandbox_result.validation_issues[:3]
                        ]
                        if sandbox_result.validation_issues
                        else [],
                    }
                )

            # 수정 제안 등록
            tracker = ModificationTracker(db)
            proposal = await tracker.propose_modification(
                ai_instance_id=UUID(ai_instance_id), modification=modification, reason=reason, suggested_by="ai"
            )

            if not proposal.success:
                return self._format_result({"success": False, "status": "proposal_failed", "message": proposal.message})

            # 샌드박스 결과 업데이트
            await tracker.update_sandbox_results(
                modification_id=proposal.modification_id,
                test_results=sandbox_result.to_dict(),
                quality_after_sandbox=sandbox_result.quality_comparison.after
                if sandbox_result.quality_comparison
                else 0.5,
            )

            # Quality Gate 평가
            gate = QualityGate(db)

            from sqlalchemy.future import select

            from kait_os_main.db_models.modification import GraphModification

            result = await db.execute(
                select(GraphModification).where(GraphModification.modification_id == proposal.modification_id)
            )
            mod_record = result.scalar_one_or_none()

            if not mod_record:
                return self._format_error("수정 기록을 찾을 수 없습니다.")

            decision = await gate.evaluate(modification=mod_record, sandbox_result=sandbox_result)

            # 결정 처리
            if decision.approved is True:
                # 자동 승인 → 적용
                await tracker.approve_modification(
                    modification_id=proposal.modification_id, approval_method=decision.method.value
                )
                apply_result = await tracker.apply_modification(proposal.modification_id)
                if not apply_result.success:
                    return self._format_result({
                        "success": False,
                        "modification_id": str(proposal.modification_id),
                        "status": "apply_failed",
                        "message": apply_result.message or "Modification could not be applied.",
                    })

                return self._format_result(
                    {
                        "success": apply_result.success,
                        "modification_id": str(proposal.modification_id),
                        "status": "applied",
                        "message": f"설정이 성공적으로 수정되었습니다: {config_path}",
                        "quality_before": sandbox_result.quality_comparison.before
                        if sandbox_result.quality_comparison
                        else None,
                        "quality_after": sandbox_result.quality_comparison.after
                        if sandbox_result.quality_comparison
                        else None,
                    }
                )

            elif decision.approved is False:
                # 거부
                await tracker.reject_modification(
                    modification_id=proposal.modification_id, reason=decision.reason.value
                )

                return self._format_result(
                    {
                        "success": False,
                        "modification_id": str(proposal.modification_id),
                        "status": "rejected",
                        "message": f"수정이 거부되었습니다: {decision.reason.value}",
                        "details": decision.details,
                    }
                )

            else:
                # 대기 (HITL 필요)
                return self._format_result(
                    {
                        "success": True,
                        "modification_id": str(proposal.modification_id),
                        "status": "pending_approval",
                        "message": "인간 승인이 필요합니다.",
                        "prompt": decision.prompt,
                    }
                )

        except Exception as e:
            logger.error(f"[SelfModify] update_my_config failed: {e}", exc_info=True)
            return self._format_error(f"설정 수정 중 오류: {str(e)}")

    async def execute_add_node_to_me(
        self, args: dict[str, Any], context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """현재 AI Instance에 새 노드 추가"""
        try:
            args, error = self._validate_args_dict(args)
            if error:
                return error
            assert args is not None

            node_id = self._normalize_text(args.get("node_id"))
            node_type = self._normalize_text(args.get("node_type"))
            node_config = args.get("node_config", {})
            connect_from = self._normalize_text(args.get("connect_from")) or None
            connect_to = self._normalize_text(args.get("connect_to")) or None
            edge_type = self._normalize_text(args.get("edge_type") or EdgeType.LINEAR.value).lower()
            reason = self._normalize_text(args.get("reason"))

            if not node_id or not node_type:
                return self._format_error("node_id와 node_type은 필수입니다.", error_type="validation_error")
            if node_type not in SUPPORTED_SELF_NODE_TYPES:
                return self._format_error(
                    f"지원하지 않는 node_type입니다: {node_type}",
                    error_type="validation_error",
                )
            if not isinstance(node_config, dict):
                return self._format_error("node_config는 object여야 합니다.", error_type="validation_error")
            if not reason:
                return self._format_error("reason은 필수입니다.", error_type="validation_error")
            if edge_type not in SUPPORTED_EDGE_TYPES:
                return self._format_error(
                    f"지원하지 않는 edge_type입니다: {edge_type}",
                    error_type="validation_error",
                )

            db, ai_instance_id, error = self._require_context(context)
            if error:
                return error
            assert ai_instance_id is not None

            # The validated node_type owns identity; config must not override it.
            if "type" in node_config and node_config["type"] != node_type:
                return self._format_error("node_config.type must match node_type", error_type="validation_error")
            node_data = {**node_config, "type": node_type}

            from kait_os_main.services.execution.sandbox_executor import SandboxExecutor
            from kait_os_main.services.quality.modification_tracker import ModificationDelta, ModificationTracker
            from kait_os_main.services.quality.quality_gate import QualityGate

            # ModificationDelta 생성
            modification = ModificationDelta(
                type="add_node",
                target_path=f"nodes.{node_id}",
                new_value=node_data,
                metadata={
                    "node_id": node_id,
                    "connect_from": connect_from,
                    "connect_to": connect_to,
                    "edge_type": edge_type,
                },
            )

            # 샌드박스 테스트
            sandbox = SandboxExecutor(db)
            sandbox_result = await sandbox.test_modification(
                ai_instance_id=UUID(ai_instance_id), modification=modification
            )

            if not sandbox_result.success:
                return self._format_result(
                    {
                        "success": False,
                        "status": "sandbox_failed",
                        "message": f"샌드박스 테스트 실패: {sandbox_result.reason}",
                        "validation_issues": [
                            {"code": i.code, "message": i.message} for i in sandbox_result.validation_issues[:3]
                        ]
                        if sandbox_result.validation_issues
                        else [],
                    }
                )

            # 수정 제안 및 처리
            tracker = ModificationTracker(db)
            proposal = await tracker.propose_modification(
                ai_instance_id=UUID(ai_instance_id), modification=modification, reason=reason, suggested_by="ai"
            )

            if not proposal.success:
                return self._format_result({"success": False, "status": "proposal_failed", "message": proposal.message})

            # 샌드박스 결과 업데이트
            await tracker.update_sandbox_results(
                modification_id=proposal.modification_id,
                test_results=sandbox_result.to_dict(),
                quality_after_sandbox=sandbox_result.quality_comparison.after
                if sandbox_result.quality_comparison
                else 0.5,
            )

            # Quality Gate 평가
            gate = QualityGate(db)

            from sqlalchemy.future import select

            from kait_os_main.db_models.modification import GraphModification

            result = await db.execute(
                select(GraphModification).where(GraphModification.modification_id == proposal.modification_id)
            )
            mod_record = result.scalar_one_or_none()

            decision = await gate.evaluate(modification=mod_record, sandbox_result=sandbox_result)

            if decision.approved is True:
                await tracker.approve_modification(
                    modification_id=proposal.modification_id, approval_method=decision.method.value
                )
                apply_result = await tracker.apply_modification(proposal.modification_id)
                if not apply_result.success:
                    return self._format_result({
                        "success": False,
                        "modification_id": str(proposal.modification_id),
                        "status": "apply_failed",
                        "message": apply_result.message or "Modification could not be applied.",
                    })

                # 엣지 추가 (connect_from/connect_to가 있는 경우)
                if apply_result.success and (connect_from or connect_to):
                    await self._add_edges_for_new_node(db, ai_instance_id, node_id, connect_from, connect_to, edge_type)

                return self._format_result(
                    {
                        "success": apply_result.success,
                        "modification_id": str(proposal.modification_id),
                        "status": "applied",
                        "message": f"노드 '{node_id}'가 추가되었습니다.",
                        "node_added": {"node_id": node_id, "type": node_type},
                    }
                )

            elif decision.approved is False:
                await tracker.reject_modification(
                    modification_id=proposal.modification_id, reason=decision.reason.value
                )

                return self._format_result(
                    {
                        "success": False,
                        "modification_id": str(proposal.modification_id),
                        "status": "rejected",
                        "message": f"노드 추가가 거부되었습니다: {decision.reason.value}",
                    }
                )

            else:
                return self._format_result(
                    {
                        "success": True,
                        "modification_id": str(proposal.modification_id),
                        "status": "pending_approval",
                        "message": "인간 승인이 필요합니다.",
                        "prompt": decision.prompt,
                    }
                )

        except Exception as e:
            logger.error(f"[SelfModify] add_node_to_me failed: {e}", exc_info=True)
            return self._format_error(f"노드 추가 중 오류: {str(e)}")

    async def execute_remove_node_from_me(
        self, args: dict[str, Any], context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """현재 AI Instance에서 노드 제거"""
        try:
            args, error = self._validate_args_dict(args)
            if error:
                return error
            assert args is not None

            node_id = self._normalize_text(args.get("node_id"))
            reconnect_edges = coerce_bool(args.get("reconnect_edges", True), True)
            reason = self._normalize_text(args.get("reason"))

            if not node_id:
                return self._format_error("node_id는 필수입니다.", error_type="validation_error")
            if not reason:
                return self._format_error("reason은 필수입니다.", error_type="validation_error")

            db, ai_instance_id, error = self._require_context(context)
            if error:
                return error
            assert ai_instance_id is not None

            # entry_node 제거 차단
            from kait_os_main.crud.ai import crud_cognitive_architecture

            ai_instance = await crud_cognitive_architecture.get_ai_instance(db, UUID(ai_instance_id))
            if ai_instance:
                pipeline = ai_instance.cognitive_pipeline or {}
                if pipeline.get("entry_node_id") == node_id:
                    return self._format_error("entry_node는 제거할 수 없습니다.")

            from kait_os_main.services.execution.sandbox_executor import SandboxExecutor
            from kait_os_main.services.quality.modification_tracker import ModificationDelta, ModificationTracker
            from kait_os_main.services.quality.quality_gate import QualityGate

            modification = ModificationDelta(
                type="remove_node",
                target_path=f"nodes.{node_id}",
                old_value=None,  # 트래커에서 자동 설정
                metadata={"node_id": node_id, "reconnect_edges": reconnect_edges},
            )

            # 샌드박스 테스트
            sandbox = SandboxExecutor(db)
            sandbox_result = await sandbox.test_modification(
                ai_instance_id=UUID(ai_instance_id), modification=modification
            )

            if not sandbox_result.success:
                return self._format_result(
                    {
                        "success": False,
                        "status": "sandbox_failed",
                        "message": f"샌드박스 테스트 실패: {sandbox_result.reason}",
                    }
                )

            # 수정 제안 및 처리
            tracker = ModificationTracker(db)
            proposal = await tracker.propose_modification(
                ai_instance_id=UUID(ai_instance_id), modification=modification, reason=reason, suggested_by="ai"
            )

            if not proposal.success:
                return self._format_result({"success": False, "status": "proposal_failed", "message": proposal.message})

            # 샌드박스 결과 업데이트
            await tracker.update_sandbox_results(
                modification_id=proposal.modification_id,
                test_results=sandbox_result.to_dict(),
                quality_after_sandbox=sandbox_result.quality_comparison.after
                if sandbox_result.quality_comparison
                else 0.5,
            )

            # 노드 제거는 HITL 필요

            gate = QualityGate(db)

            from sqlalchemy.future import select

            from kait_os_main.db_models.modification import GraphModification

            result = await db.execute(
                select(GraphModification).where(GraphModification.modification_id == proposal.modification_id)
            )
            mod_record = result.scalar_one_or_none()

            decision = await gate.evaluate(modification=mod_record, sandbox_result=sandbox_result)

            if decision.approved is True:
                await tracker.approve_modification(
                    modification_id=proposal.modification_id, approval_method=decision.method.value
                )
                apply_result = await tracker.apply_modification(proposal.modification_id)
                if not apply_result.success:
                    return self._format_result({
                        "success": False,
                        "modification_id": str(proposal.modification_id),
                        "status": "apply_failed",
                        "message": apply_result.message or "Modification could not be applied.",
                    })

                return self._format_result(
                    {
                        "success": apply_result.success,
                        "modification_id": str(proposal.modification_id),
                        "status": "applied",
                        "message": f"노드 '{node_id}'가 제거되었습니다.",
                    }
                )

            elif decision.approved is False:
                await tracker.reject_modification(
                    modification_id=proposal.modification_id, reason=decision.reason.value
                )

                return self._format_result(
                    {
                        "success": False,
                        "modification_id": str(proposal.modification_id),
                        "status": "rejected",
                        "message": f"노드 제거가 거부되었습니다: {decision.reason.value}",
                    }
                )

            else:
                return self._format_result(
                    {
                        "success": True,
                        "modification_id": str(proposal.modification_id),
                        "status": "pending_approval",
                        "message": "노드 제거에는 인간 승인이 필요합니다.",
                        "prompt": decision.prompt,
                    }
                )

        except Exception as e:
            logger.error(f"[SelfModify] remove_node_from_me failed: {e}", exc_info=True)
            return self._format_error(f"노드 제거 중 오류: {str(e)}")

    async def execute_modify_my_edge(
        self, args: dict[str, Any], context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """현재 AI Instance의 엣지 수정"""
        try:
            args, error = self._validate_args_dict(args)
            if error:
                return error
            assert args is not None

            action = self._normalize_text(args.get("action")).lower()
            source = self._normalize_text(args.get("source"))
            target = self._normalize_text(args.get("target")) or None
            edge_type = self._normalize_text(args.get("edge_type") or EdgeType.LINEAR.value).lower()
            edge_data = args.get("edge_data", {})
            edge_index = args.get("edge_index")
            reason = self._normalize_text(args.get("reason"))

            if not action or not source:
                return self._format_error("action과 source는 필수입니다.", error_type="validation_error")
            if action not in SUPPORTED_EDGE_ACTIONS:
                return self._format_error(
                    f"지원하지 않는 action입니다: {action}",
                    error_type="validation_error",
                )
            if edge_type not in SUPPORTED_EDGE_TYPES:
                return self._format_error(
                    f"지원하지 않는 edge_type입니다: {edge_type}",
                    error_type="validation_error",
                )
            if not reason:
                return self._format_error("reason은 필수입니다.", error_type="validation_error")
            if edge_data is not None and not isinstance(edge_data, dict):
                return self._format_error("edge_data는 object여야 합니다.", error_type="validation_error")

            if action in {"add", "remove"} and not target and edge_type in {EdgeType.LINEAR.value, EdgeType.CYCLIC.value}:
                return self._format_error("linear/cyclic 엣지는 target이 필요합니다.", error_type="validation_error")

            if edge_index is not None:
                edge_index = coerce_int(edge_index, -1, minimum=-1)
                if edge_index < 0:
                    return self._format_error("edge_index는 0 이상의 정수여야 합니다.", error_type="validation_error")

            db, ai_instance_id, error = self._require_context(context)
            if error:
                return error
            assert ai_instance_id is not None

            from kait_os_main.services.execution.sandbox_executor import SandboxExecutor
            from kait_os_main.services.quality.modification_tracker import ModificationDelta, ModificationTracker
            from kait_os_main.services.quality.quality_gate import QualityGate

            # 엣지 데이터 구성
            edge_value = {"source": source, "type": edge_type}
            if target:
                edge_value["target"] = target
            if edge_data:
                edge_value["data"] = edge_data

            mod_type = f"{action}_edge"
            modification = ModificationDelta(
                type=mod_type,
                target_path="edges",
                new_value=edge_value if action in ["add", "update"] else None,
                metadata={"action": action, "source": source, "target": target, "edge_index": edge_index},
            )

            # 샌드박스 테스트
            sandbox = SandboxExecutor(db)
            sandbox_result = await sandbox.test_modification(
                ai_instance_id=UUID(ai_instance_id), modification=modification
            )

            if not sandbox_result.success:
                return self._format_result(
                    {
                        "success": False,
                        "status": "sandbox_failed",
                        "message": f"샌드박스 테스트 실패: {sandbox_result.reason}",
                    }
                )

            # 수정 제안 및 처리
            tracker = ModificationTracker(db)
            proposal = await tracker.propose_modification(
                ai_instance_id=UUID(ai_instance_id), modification=modification, reason=reason, suggested_by="ai"
            )

            if not proposal.success:
                return self._format_result({"success": False, "status": "proposal_failed", "message": proposal.message})

            # 샌드박스 결과 업데이트
            await tracker.update_sandbox_results(
                modification_id=proposal.modification_id,
                test_results=sandbox_result.to_dict(),
                quality_after_sandbox=sandbox_result.quality_comparison.after
                if sandbox_result.quality_comparison
                else 0.5,
            )

            # Quality Gate
            gate = QualityGate(db)

            from sqlalchemy.future import select

            from kait_os_main.db_models.modification import GraphModification

            result = await db.execute(
                select(GraphModification).where(GraphModification.modification_id == proposal.modification_id)
            )
            mod_record = result.scalar_one_or_none()

            decision = await gate.evaluate(modification=mod_record, sandbox_result=sandbox_result)

            if decision.approved is True:
                await tracker.approve_modification(
                    modification_id=proposal.modification_id, approval_method=decision.method.value
                )
                apply_result = await tracker.apply_modification(proposal.modification_id)
                if not apply_result.success:
                    return self._format_result({
                        "success": False,
                        "modification_id": str(proposal.modification_id),
                        "status": "apply_failed",
                        "message": apply_result.message or "Modification could not be applied.",
                    })

                return self._format_result(
                    {
                        "success": apply_result.success,
                        "modification_id": str(proposal.modification_id),
                        "status": "applied",
                        "message": f"엣지가 {action}되었습니다.",
                        "edge": edge_value,
                    }
                )

            elif decision.approved is False:
                await tracker.reject_modification(
                    modification_id=proposal.modification_id, reason=decision.reason.value
                )

                return self._format_result(
                    {
                        "success": False,
                        "modification_id": str(proposal.modification_id),
                        "status": "rejected",
                        "message": f"엣지 {action}이 거부되었습니다: {decision.reason.value}",
                    }
                )

            else:
                return self._format_result(
                    {
                        "success": True,
                        "modification_id": str(proposal.modification_id),
                        "status": "pending_approval",
                        "message": "인간 승인이 필요합니다.",
                        "prompt": decision.prompt,
                    }
                )

        except Exception as e:
            logger.error(f"[SelfModify] modify_my_edge failed: {e}", exc_info=True)
            return self._format_error(f"엣지 수정 중 오류: {str(e)}")

    async def execute_get_my_structure(
        self, args: dict[str, Any], context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """현재 AI Instance의 그래프 구조 조회"""
        try:
            args, error = self._validate_args_dict(args)
            if error:
                return error
            assert args is not None

            include_config = coerce_bool(args.get("include_config", True), True)
            include_history = coerce_bool(args.get("include_history", False), False)
            history_limit = coerce_int(args.get("history_limit", 5), 5, minimum=1, maximum=100)

            db, ai_instance_id, error = self._require_context(context)
            if error:
                return error
            assert ai_instance_id is not None

            from kait_os_main.crud.ai import crud_cognitive_architecture

            ai_instance = await crud_cognitive_architecture.get_ai_instance(db, UUID(ai_instance_id))

            if not ai_instance:
                return self._format_error(f"AI Instance를 찾을 수 없습니다: {ai_instance_id}")

            pipeline = ai_instance.cognitive_pipeline or {"nodes": {}, "edges": [], "entry_node_id": None}

            # 노드 정보 구성
            nodes_info = {}
            for node_id, node_data in pipeline.get("nodes", {}).items():
                if include_config:
                    nodes_info[node_id] = node_data
                else:
                    nodes_info[node_id] = {"type": node_data.get("type")}

            result = {
                "ai_instance_id": str(ai_instance_id),
                "name": ai_instance.name,
                "nodes": nodes_info,
                "edges": pipeline.get("edges", []),
                "entry_node_id": pipeline.get("entry_node_id"),
                "node_count": len(nodes_info),
                "edge_count": len(pipeline.get("edges", [])),
            }

            # 수정 이력 포함
            if include_history:
                from kait_os_main.services.quality.modification_tracker import ModificationTracker

                tracker = ModificationTracker(db)
                history = await tracker.get_modification_history(
                    ai_instance_id=UUID(ai_instance_id), limit=history_limit
                )
                result["modification_history"] = history

            return self._format_result(result)

        except Exception as e:
            logger.error(f"[SelfModify] get_my_structure failed: {e}", exc_info=True)
            return self._format_error(f"구조 조회 중 오류: {str(e)}")

    async def _add_edges_for_new_node(
        self, db, ai_instance_id: str, node_id: str, connect_from: str | None, connect_to: str | None, edge_type: str
    ):
        """새 노드에 엣지 연결"""
        import copy

        from kait_os_main.crud.ai import crud_cognitive_architecture

        try:
            ai_instance = await crud_cognitive_architecture.get_ai_instance(db, UUID(ai_instance_id))
            if not ai_instance:
                return

            pipeline = copy.deepcopy(ai_instance.cognitive_pipeline or {})
            edges = pipeline.get("edges", [])

            if connect_from:
                edges.append({"source": connect_from, "target": node_id, "type": edge_type})

            if connect_to:
                edges.append({"source": node_id, "target": connect_to, "type": edge_type})

            pipeline["edges"] = edges

            await crud_cognitive_architecture.update_ai_instance(
                db=db, ai_instance_id=UUID(ai_instance_id), update_data={"cognitive_pipeline": pipeline}
            )

        except Exception as e:
            logger.warning(f"[SelfModify] Edge addition failed: {e}")

    def _format_result(self, data: dict[str, Any]) -> dict[str, Any]:
        """결과를 표준 dict 계약으로 정규화."""
        result = dict(data)
        if "success" not in result:
            result["success"] = True
        if "status" not in result:
            result["status"] = "ok" if result.get("success") else "error"
        return result

    def _format_error(self, message: str, *, error_type: str = "internal_error") -> dict[str, Any]:
        """에러 메시지를 표준 dict 계약으로 포맷."""
        return {
            "success": False,
            "status": "error",
            "error_type": error_type,
            "message": message,
        }
