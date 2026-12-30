from __future__ import annotations

from typing import Any


from .serialization import write_json as _write_json

class PipelineOperationsMixin:
    def _full_pipeline(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._project_dir(params)
        stages = []
        stages.append({"stage": "inventory", "result": self._inventory({**params, "project_dir": str(project_dir)}, context)})
        if bool(params.get("transcribe", True)):
            stages.append({"stage": "transcribe_batch", "result": self._transcribe_batch({**params, "project_dir": str(project_dir)}, context)})
        stages.append({"stage": "pack", "result": self._pack({**params, "project_dir": str(project_dir)}, context)})
        if not bool(params.get("confirmed", False)):
            preview_path = project_dir / "edl.preview.json"
            draft_result = self._draft_edl({**params, "project_dir": str(project_dir), "output": str(preview_path)}, context)
            strategy_path = project_dir / "strategy_draft.json"
            _write_json(strategy_path, {"requires_confirmation": True, "edl_preview_path": str(preview_path), "edl_preview": draft_result.get("edl")})
            draft_result["edl_preview_path"] = draft_result.pop("edl_path")
            draft_result["strategy_draft_path"] = str(strategy_path)
            stages.append({"stage": "draft_strategy", "result": draft_result})
            payload = {"project_dir": str(project_dir), "status": "awaiting_strategy_confirmation", "requires_confirmation": True, "confirmation_message": "Review generated strategy draft, then call full_pipeline with confirmed=true to write edl.json and render.", "stages": stages}
            return self._compact_full_pipeline_payload(payload) if self._full_pipeline_compact(params) else payload
        stages.append({"stage": "draft_edl", "result": self._draft_edl({**params, "project_dir": str(project_dir)}, context)})
        if bool(params.get("generate_overlays", False)):
            stages.append({"stage": "generate_overlays", "result": self._generate_overlays({**params, "project_dir": str(project_dir)}, context)})
        if bool(params.get("execute_overlay_workers", False)):
            stages.append({"stage": "execute_overlay_workers", "result": self._execute_overlay_workers({**params, "project_dir": str(project_dir)}, context)})
        rendered = self._render({**params, "project_dir": str(project_dir)}, context)
        stages.append({"stage": "render", "result": rendered})
        stages.append({"stage": "self_eval", "result": self._self_eval({**params, "project_dir": str(project_dir), "output": rendered["output_path"]}, context)})
        payload = {"project_dir": str(project_dir), "status": "completed", "requires_confirmation": False, "stages": stages}
        return self._compact_full_pipeline_payload(payload) if self._full_pipeline_compact(params) else payload

    def _full_pipeline_compact(self, params: dict[str, Any]) -> bool:
        view = str(params.get("result_view") or params.get("response_mode") or "").strip().lower()
        if view == "compact":
            return True
        if bool(params.get("compact_result", False)):
            return True
        return params.get("include_stage_details") is False

    def _compact_full_pipeline_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        stage_statuses: list[dict[str, Any]] = []
        artifacts: list[dict[str, Any]] = []
        studio_segments: list[dict[str, Any]] = []
        compact: dict[str, Any] = {
            "project_dir": payload.get("project_dir"),
            "status": payload.get("status"),
            "requires_confirmation": payload.get("requires_confirmation"),
            "result_view": "compact",
        }
        if payload.get("confirmation_message"):
            compact["confirmation_message"] = payload["confirmation_message"]

        for stage in payload.get("stages") or []:
            name = stage.get("stage")
            result = stage.get("result")
            summary: dict[str, Any] = {"stage": name, "ok": isinstance(result, dict)}
            if isinstance(result, dict):
                for key in (
                    "status", "requires_confirmation", "range_count", "duration_estimate",
                    "transcript_count", "phrase_count", "partial_success", "output_path",
                    "rendered_video", "passed", "edl_path", "edl_preview_path", "strategy_draft_path", "takes_packed_path", "phrase_index_path",
                ):
                    if key in result:
                        summary[key] = result[key]
                if isinstance(result.get("videos"), list):
                    summary["video_count"] = len(result["videos"])
                if isinstance(result.get("transcribed"), list):
                    summary["transcribed_count"] = len(result["transcribed"])
                if isinstance(result.get("failures"), list):
                    summary["failure_count"] = len(result["failures"])
                if isinstance(result.get("issues"), list):
                    summary["issue_count"] = len(result["issues"])
                if result.get("warnings"):
                    summary["warnings"] = result["warnings"]
                artifacts.extend(item for item in result.get("artifacts") or [] if isinstance(item, dict))
                studio_segments.extend(item for item in result.get("studio_segments") or [] if isinstance(item, dict))
            stage_statuses.append(summary)

        compact["stage_statuses"] = stage_statuses
        for summary in stage_statuses:
            if summary.get("edl_path") and "edl_path" not in compact:
                compact["edl_path"] = summary["edl_path"]
            if summary.get("edl_preview_path") and "edl_preview_path" not in compact:
                compact["edl_preview_path"] = summary["edl_preview_path"]
            if summary.get("strategy_draft_path") and "strategy_draft_path" not in compact:
                compact["strategy_draft_path"] = summary["strategy_draft_path"]
            if summary.get("output_path") and "output_path" not in compact:
                compact["output_path"] = summary["output_path"]
            if "passed" in summary and "self_eval_passed" not in compact:
                compact["self_eval_passed"] = summary["passed"]
        if artifacts:
            compact["artifacts"] = artifacts
        if studio_segments:
            compact["studio_segments"] = studio_segments
        return compact
