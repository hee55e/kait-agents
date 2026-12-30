
from __future__ import annotations

import asyncio
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .artifacts import artifact_record
from .contracts import VideoEditingError
from .formatting import coerce_path as _path
from .formatting import local_identifier
from .process import require_success as _check
from .process import run_command as _run
from .serialization import read_json as _read_json
from .serialization import write_json as _write_json


class OverlayOperationsMixin:
    def _plan_overlays(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._project_dir(params)
        edl = self._load_edl(params, project_dir) if (params.get("edl") or params.get("edl_path") or (project_dir / "edl.json").exists()) else {"ranges": []}
        engine = str(params.get("engine") or params.get("overlay_engine") or "pil").strip().lower()
        count = max(1, int(params.get("count") or params.get("max_slots") or 3))
        slots = self._derive_overlay_slots(params, edl=edl, engine=engine, count=count, project_dir=project_dir)
        plan_path = project_dir / "animations" / "overlay_plan.json"
        _write_json(plan_path, {"slots": slots, "engine": engine, "project_dir": str(project_dir)})
        return {"project_dir": str(project_dir), "overlay_plan_path": str(plan_path), "slots": slots, "worker_tasks": self._worker_tasks(slots)}

    def _generate_overlays(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        slots = list(params.get("slots") or [])
        # Validate the entire explicit batch before creating any project or slot.
        for index, slot in enumerate(slots):
            local_identifier(slot.get("slot_id") or f"slot_{index:02d}", field="slot_id")
        project_dir = self._project_dir(params)
        slots = slots or self._plan_overlays(params, context)["slots"]
        generated: list[dict[str, Any]] = []
        for index, slot in enumerate(slots):
            engine = str(slot.get("engine") or params.get("engine") or "pil").strip().lower()
            slot_dir = project_dir / "animations" / local_identifier(slot.get("slot_id") or f"slot_{index:02d}", field="slot_id")
            slot_dir.mkdir(parents=True, exist_ok=True)
            if engine == "pil":
                generated.append(self._generate_pil_overlay(slot, slot_dir=slot_dir))
            elif engine == "manim":
                generated.append(self._scaffold_manim_overlay(slot, slot_dir=slot_dir))
            elif engine == "remotion":
                generated.append(self._scaffold_remotion_overlay(slot, slot_dir=slot_dir))
            else:
                raise VideoEditingError("unsupported overlay engine", error_code="invalid_overlay_engine", detail={"engine": engine})
        slots_path = project_dir / "animations" / "generated_overlay_slots.json"
        _write_json(slots_path, {"generated": generated})
        edl_path = _path(params.get("edl_path"), field="edl_path") or project_dir / "edl.json"
        merged_edl_path = None
        if bool(params.get("merge_into_edl", True)) and edl_path.exists():
            edl = _read_json(edl_path)
            overlays = list(edl.get("overlays") or [])
            overlays.extend(item["overlay"] for item in generated if item.get("overlay"))
            edl["overlays"] = overlays
            _write_json(edl_path, edl)
            merged_edl_path = str(edl_path)
        return {
            "project_dir": str(project_dir),
            "generated_overlay_slots_path": str(slots_path),
            "generated": generated,
            "worker_tasks": self._worker_tasks(generated),
            "merged_edl_path": merged_edl_path,
            "artifacts": [artifact_record(Path(item["overlay"]["path"]), role="overlay", title=item.get("title")) for item in generated if item.get("overlay") and Path(item["overlay"]["path"]).exists()],
        }

    def _submit_overlay_workers(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        job_id = local_identifier(params.get("job_id") or str(uuid.uuid4()), field="job_id")
        project_dir = self._project_dir(params)
        jobs_dir = project_dir / "animations" / "jobs"
        jobs_dir.mkdir(parents=True, exist_ok=True)
        status_path = jobs_dir / f"{job_id}.json"
        worker_params = {**params, "project_dir": str(project_dir), "job_id": job_id}
        worker_context = dict(context or {})
        self._write_overlay_job_status(status_path, job_id=job_id, status="queued", project_dir=project_dir)
        if self._should_use_arq_overlay_queue(params):
            self._submit_overlay_workers_to_arq(job_id=job_id, worker_params=worker_params, worker_context=worker_context, status_path=status_path)
            return {"project_dir": str(project_dir), "job_id": job_id, "status": "submitted", "status_path": str(status_path), "queue_mode": "arq"}

        async def _runner() -> None:
            self._write_overlay_job_status(status_path, job_id=job_id, status="running", project_dir=project_dir)
            try:
                loop = asyncio.get_running_loop()
                result = await loop.run_in_executor(None, lambda: self._execute_overlay_workers(worker_params, worker_context))
                from .completion import enrich_overlay_worker_completion
                result = await enrich_overlay_worker_completion(
                    result,
                    context=worker_context,
                    auto_ingest_assets=bool(worker_params.get("auto_ingest_assets", True)),
                    auto_provision_assets=bool(worker_params.get("auto_provision_assets", False)),
                )
                self._write_overlay_job_status(status_path, job_id=job_id, status="completed", project_dir=project_dir, result=result)
                await self._append_overlay_worker_fact_if_possible(worker_context, job_id=job_id, result=result, status="completed")
            except Exception as exc:  # pragma: no cover - defensive async boundary
                error = {"error": str(exc), "error_type": exc.__class__.__name__}
                self._write_overlay_job_status(status_path, job_id=job_id, status="failed", project_dir=project_dir, error=error)
                await self._append_overlay_worker_fact_if_possible(worker_context, job_id=job_id, result=error, status="failed")

        try:
            loop = asyncio.get_running_loop()
            loop.create_task(_runner(), name=f"video-overlay-workers:{job_id}")
            mode = "asyncio_task"
        except RuntimeError:
            def _thread_main() -> None:
                asyncio.run(_runner())
            threading.Thread(target=_thread_main, name=f"video-overlay-workers:{job_id}", daemon=True).start()
            mode = "thread"
        return {"project_dir": str(project_dir), "job_id": job_id, "status": "submitted", "status_path": str(status_path), "queue_mode": mode}

    def _should_use_arq_overlay_queue(self, params: dict[str, Any]) -> bool:
        if bool(params.get("force_local", False)):
            return False
        if str(params.get("queue_backend") or "").strip().lower() in {"local", "thread", "asyncio"}:
            return False
        if str(params.get("queue_backend") or "").strip().lower() == "arq":
            return True
        try:
            from kait_os_main.core.common.enums import ExecutionBackend
            from kait_os_main.core.execution.backend_resolver import resolve_execution_backend

            return resolve_execution_backend() == ExecutionBackend.ARQ
        except Exception:
            return False

    def _submit_overlay_workers_to_arq(self, *, job_id: str, worker_params: dict[str, Any], worker_context: dict[str, Any], status_path: Path) -> None:
        async def _enqueue() -> None:
            try:
                from kait_os_main.core.runtime.arq_queue import build_arq_queue_ready_at
                from kait_os_main.core.runtime.service_ports import get_arq_pool

                pool = await get_arq_pool()
                await pool.enqueue_job(
                    "video_overlay_worker_task",
                    worker_params,
                    worker_context,
                    build_arq_queue_ready_at(),
                    _queue_name="kait:graph",
                    _job_id=job_id,
                )
            except Exception as exc:
                project_dir = Path(str(worker_params.get("project_dir") or status_path.parent.parent.parent))
                self._write_overlay_job_status(
                    status_path,
                    job_id=job_id,
                    status="failed_to_enqueue",
                    project_dir=project_dir,
                    error={"error": str(exc), "error_type": exc.__class__.__name__},
                )

        try:
            loop = asyncio.get_running_loop()
            loop.create_task(_enqueue(), name=f"video-overlay-workers-arq-submit:{job_id}")
        except RuntimeError:
            asyncio.run(_enqueue())

    def _overlay_worker_status(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._project_dir(params, create=False)
        job_id = str(params.get("job_id") or "").strip()
        if not job_id:
            raise VideoEditingError("job_id is required", error_code="missing_job_id")
        job_id = local_identifier(job_id, field="job_id")
        status_path = project_dir / "animations" / "jobs" / f"{job_id}.json"
        if not status_path.exists():
            raise VideoEditingError("overlay worker job not found", error_code="job_not_found", detail={"job_id": job_id, "status_path": str(status_path)})
        return _read_json(status_path)

    def _write_overlay_job_status(self, status_path: Path, *, job_id: str, status: str, project_dir: Path, result: Any | None = None, error: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"job_id": job_id, "status": status, "project_dir": str(project_dir), "updated_at": datetime.now(UTC).isoformat()}
        if result is not None:
            payload["result"] = result
        if error is not None:
            payload["error"] = error
        _write_json(status_path, payload)

    async def _append_overlay_worker_fact_if_possible(self, context: dict[str, Any], *, job_id: str, result: Any, status: str) -> None:
        execution_id = context.get("parent_execution_id") or context.get("execution_id") or context.get("trace_id")
        if not execution_id:
            return
        try:
            from kait_os_main.core.runtime.service_ports import append_execution_journal_event_isolated

            await append_execution_journal_event_isolated(
                execution_id=execution_id,
                event_type="worker_fact",
                data={"kind": "video_overlay_workers", "job_id": job_id, "status": status, "result": result},
                session_id=context.get("session_id"),
                ai_instance_id=context.get("ai_instance_id") or context.get("current_ai_id"),
                user_id=context.get("user_id"),
                source="video_overlay_worker_fact",
                idempotency_key=f"video_overlay_workers:{job_id}:{status}",
            )
        except Exception:
            return

    def _execute_overlay_workers(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._project_dir(params)
        dry_run = bool(params.get("dry_run", False))
        force = bool(params.get("force", False))
        manifests = self._resolve_overlay_manifests(params, project_dir=project_dir)
        results: list[dict[str, Any]] = []
        for manifest_path in manifests:
            manifest = _read_json(manifest_path)
            engine = str(manifest.get("engine") or (manifest.get("slot") or {}).get("engine") or "").lower()
            overlay = dict(manifest.get("overlay") or {})
            output_path = _path(overlay.get("path"), field="overlay.path") or (manifest_path.parent / "render.mp4")
            if output_path.exists() and not force:
                results.append({"slot_manifest_path": str(manifest_path), "engine": engine, "status": "cached", "output_path": str(output_path), "command": None})
                continue
            if engine == "manim":
                result = self._execute_manim_overlay(manifest, manifest_path=manifest_path, output_path=output_path, dry_run=dry_run)
            elif engine == "remotion":
                result = self._execute_remotion_overlay(manifest, manifest_path=manifest_path, output_path=output_path, dry_run=dry_run)
            else:
                result = {"slot_manifest_path": str(manifest_path), "engine": engine, "status": "skipped", "reason": "engine does not require worker execution", "output_path": str(output_path)}
            if not dry_run and result.get("status") == "completed":
                manifest["requires_worker_render"] = False
                manifest["executed"] = True
                manifest["overlay"] = {**overlay, "path": str(output_path)}
                _write_json(manifest_path, manifest)
            results.append(result)
        summary_path = project_dir / "animations" / "executed_overlay_workers.json"
        _write_json(summary_path, {"results": results, "dry_run": dry_run})
        return {"project_dir": str(project_dir), "executed_overlay_workers_path": str(summary_path), "results": results, "dry_run": dry_run}

    def _resolve_overlay_manifests(self, params: dict[str, Any], *, project_dir: Path) -> list[Path]:
        raw_paths = params.get("slot_manifest_paths") or params.get("manifests") or []
        if isinstance(raw_paths, (str, Path)):
            raw_paths = [raw_paths]
        paths = [_path(path, field="slot_manifest_paths[]") for path in raw_paths]
        paths = [path for path in paths if path is not None]
        if paths:
            return paths
        generated_path = _path(params.get("generated_overlay_slots_path"), field="generated_overlay_slots_path") or (project_dir / "animations" / "generated_overlay_slots.json")
        if generated_path.exists():
            generated = _read_json(generated_path)
            paths = []
            for item in generated.get("generated") or []:
                candidate = item.get("slot_manifest_path") or item.get("worker_brief_path")
                if candidate:
                    path = Path(candidate).parent / "slot_manifest.json" if str(candidate).endswith(('.md', '.txt')) else _path(candidate, field="slot_manifest_path")
                    if path is not None and path.exists():
                        paths.append(path)
                elif item.get("slot") and item.get("slot", {}).get("slot_id"):
                    path = project_dir / "animations" / local_identifier(item["slot"]["slot_id"], field="slot_id") / "slot_manifest.json"
                    if path.exists():
                        paths.append(path)
            if paths:
                return paths
        return sorted((project_dir / "animations").glob("slot_*/slot_manifest.json"))

    def _execute_manim_overlay(self, manifest: dict[str, Any], *, manifest_path: Path, output_path: Path, dry_run: bool) -> dict[str, Any]:
        slot_dir = manifest_path.parent
        script_path = _path(manifest.get("script_path"), field="script_path") or (slot_dir / "script.py")
        command = ["manim", "-ql", str(script_path.name), "OverlayScene", "--media_dir", "media", "-o", "render"]
        if dry_run:
            return {"slot_manifest_path": str(manifest_path), "engine": "manim", "status": "dry_run", "command": command, "cwd": str(slot_dir), "output_path": str(output_path)}
        result = _run(command, timeout=3600, cwd=slot_dir)
        _check(result, name="manim overlay render")
        produced = self._discover_latest_mp4(slot_dir / "media")
        if produced is None:
            raise VideoEditingError("Manim completed but no mp4 output was found", error_code="overlay_worker_output_missing", detail={"slot_dir": str(slot_dir)})
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(produced.read_bytes())
        return {"slot_manifest_path": str(manifest_path), "engine": "manim", "status": "completed", "command": command, "cwd": str(slot_dir), "output_path": str(output_path), "source_output_path": str(produced)}

    def _execute_remotion_overlay(self, manifest: dict[str, Any], *, manifest_path: Path, output_path: Path, dry_run: bool) -> dict[str, Any]:
        slot_dir = manifest_path.parent
        self._ensure_remotion_scaffold(slot_dir, manifest)
        command = ["npx", "remotion", "render", "src/index.tsx", "Overlay", str(output_path.name), "--codec", "h264"]
        if dry_run:
            return {"slot_manifest_path": str(manifest_path), "engine": "remotion", "status": "dry_run", "command": command, "cwd": str(slot_dir), "output_path": str(output_path)}
        result = _run(command, timeout=3600, cwd=slot_dir)
        _check(result, name="remotion overlay render")
        produced = slot_dir / output_path.name
        if not produced.exists():
            raise VideoEditingError("Remotion completed but output mp4 was not found", error_code="overlay_worker_output_missing", detail={"slot_dir": str(slot_dir), "expected": str(produced)})
        if produced.resolve() != output_path.resolve():
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(produced.read_bytes())
        return {"slot_manifest_path": str(manifest_path), "engine": "remotion", "status": "completed", "command": command, "cwd": str(slot_dir), "output_path": str(output_path)}

    def _discover_latest_mp4(self, root: Path) -> Path | None:
        if not root.exists():
            return None
        mp4s = [path for path in root.rglob("*.mp4") if path.is_file()]
        return max(mp4s, key=lambda path: path.stat().st_mtime) if mp4s else None

    def _ensure_remotion_scaffold(self, slot_dir: Path, manifest: dict[str, Any]) -> None:
        src_dir = slot_dir / "src"
        src_dir.mkdir(parents=True, exist_ok=True)
        slot = manifest.get("slot") or {}
        title = str(slot.get("title") or manifest.get("title") or "Overlay").replace("`", "")
        text = str(slot.get("text") or "").replace("`", "")
        duration_seconds = max(0.1, float(slot.get("end") or 2.0) - float(slot.get("start") or 0.0))
        fps = 30
        duration_frames = max(1, int(duration_seconds * fps))
        width = int(slot.get("width") or 720)
        height = int(slot.get("height") or 220)
        (slot_dir / "package.json").write_text('{"scripts":{"render":"remotion render src/index.tsx Overlay render.mp4"},"dependencies":{"@remotion/cli":"latest","remotion":"latest","react":"latest","react-dom":"latest"},"devDependencies":{}}\n', encoding="utf-8")
        source = "\n".join([
            "import React from 'react';",
            "import {Composition, registerRoot} from 'remotion';",
            "",
            "const Overlay = () => (",
            "  <div style={{width: '100%', height: '100%', background: 'rgba(10,16,28,0.72)', color: 'white', fontFamily: 'Inter, Arial', display: 'flex', flexDirection: 'column', justifyContent: 'center', padding: 48, border: '4px solid #5aaaff', borderRadius: 28}}>",
            f"    <div style={{{{fontSize: 54, fontWeight: 800}}}}>{title}</div>",
            f"    <div style={{{{fontSize: 32, marginTop: 24, color: '#d2e4ff'}}}}>{text}</div>",
            "  </div>",
            ");",
            "",
            f"const Root = () => <Composition id=\"Overlay\" component={{Overlay}} durationInFrames={duration_frames} fps={fps} width={width} height={height} />;",
            "",
            "registerRoot(Root);",
            "",
        ])
        (src_dir / "index.tsx").write_text(source, encoding="utf-8")

    def _derive_overlay_slots(self, params: dict[str, Any], *, edl: dict[str, Any], engine: str, count: int, project_dir: Path) -> list[dict[str, Any]]:
        explicit = params.get("overlay_slots") or params.get("slots")
        if isinstance(explicit, list) and explicit:
            return [dict(slot, engine=slot.get("engine") or engine) for slot in explicit if isinstance(slot, dict)]
        ranges = list(edl.get("ranges") or [])
        slots: list[dict[str, Any]] = []
        for index, item in enumerate(ranges[:count]):
            start = sum(max(0.0, float(prev.get("end") or 0.0) - float(prev.get("start") or 0.0)) for prev in ranges[:index])
            duration = min(2.5, max(0.75, float(item.get("end") or 0.0) - float(item.get("start") or 0.0)))
            slots.append({"slot_id": f"slot_{index:02d}", "engine": engine, "start": round(start, 3), "end": round(start + duration, 3), "x": params.get("x", 96), "y": params.get("y", 96), "width": int(params.get("width") or 720), "height": int(params.get("height") or 220), "title": str(item.get("beat") or item.get("note") or f"Beat {index + 1}")[:80], "text": str(item.get("beat") or item.get("note") or "")[:160], "style": params.get("style") or "kinetic_caption"})
        if not slots:
            slots.append({"slot_id": "slot_00", "engine": engine, "start": 0.0, "end": 2.0, "x": 96, "y": 96, "width": 720, "height": 220, "title": "Overlay", "text": str(params.get("text") or "Overlay"), "style": params.get("style") or "title_card"})
        return slots

    def _generate_pil_overlay(self, slot: dict[str, Any], *, slot_dir: Path) -> dict[str, Any]:
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError as exc:
            raise VideoEditingError("Pillow is required for PIL overlay generation", error_code="missing_dependency", detail={"package": "pillow"}) from exc
        width = int(slot.get("width") or 720)
        height = int(slot.get("height") or 220)
        image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        try:
            title_font = ImageFont.truetype("DejaVuSans-Bold.ttf", 46)
            body_font = ImageFont.truetype("DejaVuSans.ttf", 28)
        except Exception:
            title_font = ImageFont.load_default()
            body_font = ImageFont.load_default()
        draw.rounded_rectangle((0, 0, width - 1, height - 1), radius=24, fill=(10, 16, 28, 210), outline=(90, 170, 255, 230), width=3)
        draw.text((28, 28), str(slot.get("title") or "Overlay")[:42], font=title_font, fill=(255, 255, 255, 255))
        draw.text((30, 104), str(slot.get("text") or "")[:120], font=body_font, fill=(210, 228, 255, 245))
        out = slot_dir / "overlay.png"
        image.save(out)
        overlay = self._overlay_record(slot, path=out)
        manifest = {"slot": slot, "overlay": overlay, "engine": "pil", "title": slot.get("title"), "slot_manifest_path": str(slot_dir / "slot_manifest.json")}
        _write_json(slot_dir / "slot_manifest.json", manifest)
        return manifest

    def _scaffold_manim_overlay(self, slot: dict[str, Any], *, slot_dir: Path) -> dict[str, Any]:
        script = slot_dir / "script.py"
        script.write_text(self._manim_script(slot), encoding="utf-8")
        brief = self._worker_brief(slot, engine="manim", expected_output="render.mp4")
        (slot_dir / "worker_brief.md").write_text(brief, encoding="utf-8")
        overlay = self._overlay_record(slot, path=slot_dir / "render.mp4")
        manifest = {"slot": slot, "overlay": overlay, "engine": "manim", "script_path": str(script), "worker_brief_path": str(slot_dir / "worker_brief.md"), "title": slot.get("title"), "requires_worker_render": True, "slot_manifest_path": str(slot_dir / "slot_manifest.json")}
        _write_json(slot_dir / "slot_manifest.json", manifest)
        return manifest

    def _scaffold_remotion_overlay(self, slot: dict[str, Any], *, slot_dir: Path) -> dict[str, Any]:
        (slot_dir / "README.md").write_text(self._worker_brief(slot, engine="remotion", expected_output="render.mp4"), encoding="utf-8")
        overlay = self._overlay_record(slot, path=slot_dir / "render.mp4")
        manifest = {"slot": slot, "overlay": overlay, "engine": "remotion", "worker_brief_path": str(slot_dir / "README.md"), "title": slot.get("title"), "requires_worker_render": True, "slot_manifest_path": str(slot_dir / "slot_manifest.json")}
        self._ensure_remotion_scaffold(slot_dir, manifest)
        _write_json(slot_dir / "slot_manifest.json", manifest)
        return manifest

    def _overlay_record(self, slot: dict[str, Any], *, path: Path) -> dict[str, Any]:
        return {"path": str(path), "start": float(slot.get("start") or 0.0), "end": float(slot.get("end") or 0.0), "x": slot.get("x", 0), "y": slot.get("y", 0), "width": slot.get("width"), "height": slot.get("height"), "slot_id": slot.get("slot_id"), "engine": slot.get("engine", "pil")}

    def _worker_tasks(self, slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
        tasks = []
        for slot in slots:
            engine = slot.get("engine") or slot.get("slot", {}).get("engine")
            manifest_path = slot.get("slot_manifest_path")
            if engine in {"manim", "remotion"} or slot.get("requires_worker_render"):
                task = {"kind": "overlay_render", "engine": engine, "slot_id": slot.get("slot_id") or slot.get("slot", {}).get("slot_id"), "instruction": "Render the overlay slot to render.mp4 in its slot directory.", "slot_manifest_path": manifest_path}
                if not manifest_path:
                    task["next_action"] = "generate_overlays"
                    task["executable"] = False
                else:
                    task["executable"] = True
                tasks.append(task)
        return tasks

    def _worker_brief(self, slot: dict[str, Any], *, engine: str, expected_output: str) -> str:
        return "# Overlay slot worker brief\n\n" + f"Engine: {engine}\nExpected output: `{expected_output}`\nTime window: {slot.get('start')} -> {slot.get('end')}\nCanvas: {slot.get('width')}x{slot.get('height')}\nTitle: {slot.get('title')}\nText: {slot.get('text')}\n\nRender a clean overlay animation for this slot. Keep it readable, short, and aligned to the declared time window.\n"

    def _manim_script(self, slot: dict[str, Any]) -> str:
        title = str(slot.get("title") or "Overlay").replace(chr(34), '\\"')
        text = str(slot.get("text") or "").replace(chr(34), '\\"')
        return "\n".join(["from manim import *", "", "class OverlayScene(Scene):", "    def construct(self):", f"        title = Text(\"{title}\", font_size=44).to_edge(UP)", f"        body = Text(\"{text}\", font_size=28).next_to(title, DOWN)", "        box = RoundedRectangle(corner_radius=0.25, width=12, height=3).set_fill(BLACK, opacity=0.72).set_stroke(BLUE, width=2)", "        group = VGroup(box, title, body)", "        self.play(FadeIn(box), Write(title), FadeIn(body), run_time=0.6)", "        self.wait(1.0)", "        self.play(FadeOut(group), run_time=0.4)", ""])
