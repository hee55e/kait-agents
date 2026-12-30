from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NotRequired, TypedDict, cast
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[2]
PRODUCER_PATH = Path("kait_os_main/core/common/observability/execution_trace.py")
DEFAULT_SINGLE_RECORDS = 2048
DEFAULT_MULTI_PROCESSES = 4
DEFAULT_MULTI_RECORDS_PER_PROCESS = 2048
DEFAULT_TIMEOUT_SECONDS = 20.0
ABSOLUTE_P99_ENQUEUE_MS = 25.0
ABSOLUTE_MIN_THROUGHPUT_RPS = 200.0
RELATIVE_MAX_P99_MULTIPLIER = 2.5
RELATIVE_MIN_THROUGHPUT_RATIO = 0.5


class WorkerResult(TypedDict):
    worker_id: int
    attempted: int
    writer_health: dict[str, int | bool] | None
    duration_s: float
    started_monotonic: float
    ended_monotonic: float
    drain_ms: float
    rss_growth_bytes: int
    cpu_seconds: float
    enqueue_ms: dict[str, float]


class ScenarioResult(TypedDict):
    scenario: str
    process_count: int
    records_per_process: int
    attempted: int
    written: int
    missing_count: int
    unexpected_count: int
    duplicate_count: int
    invalid_jsonl_count: int
    unicode_preserved: bool
    subprocess_wall_duration_s: float
    producer_end_to_end_duration_s: float
    end_to_end_throughput_rps: float
    enqueue_ms: dict[str, float]
    process_errors: list[dict[str, int | str]]
    worker_results: list[WorkerResult]
    sink_bytes: int
    cap_marker_count: NotRequired[int]


class SubjectResult(TypedDict):
    label: str
    source: str
    source_sha256: str
    ok: bool
    failures: list[str]
    scenarios: dict[str, ScenarioResult]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, math.ceil((percentile / 100.0) * len(ordered)) - 1)
    return round(ordered[index], 6)


def _isolated_environment(*, sink: Path, queue_size: int, max_file_bytes: str = "0") -> dict[str, str]:
    env = os.environ.copy()
    for name in (
        "KAIT_ENGINE_PROBLEM_TRACE_FILE",
        "KAIT_ENGINE_PROBLEM_TRACE_RUN_FILE",
        "KAIT_ENGINE_OBSERVABILITY_TRACE_FILE",
        "KAIT_ENGINE_OBSERVABILITY_TRACE_RUN_FILE",
        "KAIT_ENGINE_OBSERVABILITY_TRACE_ENABLED",
        "KAIT_ENGINE_OBSERVABILITY_TRACE_QUEUE_SIZE",
        "KAIT_ENGINE_OBSERVABILITY_TRACE_MAX_FILE_BYTES",
        "KAIT_RUN_ID",
        "KAIT_PROCESS_NAME",
        "KAIT_ROOT",
    ):
        env.pop(name, None)
    env.update(
        {
            "DASHBOARD_LOG_SHARED_SINK": "disabled",
            "KAIT_ENGINE_PROBLEM_TRACE_FILE": "disabled",
            "KAIT_ENGINE_PROBLEM_TRACE_RUN_FILE": "disabled",
            "KAIT_ENGINE_OBSERVABILITY_TRACE_FILE": str(sink),
            "KAIT_ENGINE_OBSERVABILITY_TRACE_ENABLED": "true",
            "KAIT_ENGINE_OBSERVABILITY_TRACE_QUEUE_SIZE": str(queue_size),
            "KAIT_ENGINE_OBSERVABILITY_TRACE_MAX_FILE_BYTES": max_file_bytes,
            "KAIT_RUN_ID": "logging-producer-contract",
            "KAIT_ROOT": str(sink.parent),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return env


def _load_producer(source: Path):
    module_name = f"_kait_logging_producer_benchmark_{uuid4().hex}"
    spec = importlib.util.spec_from_file_location(module_name, source)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load producer source: {source}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _worker(args: argparse.Namespace) -> int:
    source = Path(args.source).resolve()
    sink = Path(args.sink).resolve()
    result_path = Path(args.result).resolve()

    # Environment is finalized before the producer module is imported because
    # queue capacity is intentionally resolved at import time.
    worker_env = _isolated_environment(
        sink=sink,
        queue_size=args.queue_size,
        max_file_bytes=args.max_file_bytes,
    )
    for name, value in worker_env.items():
        os.environ[name] = value
    os.environ["KAIT_PROCESS_NAME"] = f"benchmark-worker-{args.worker_id}"
    repo_root_text = str(REPO_ROOT)
    if repo_root_text not in sys.path:
        sys.path.insert(0, repo_root_text)

    producer = _load_producer(source)
    if args.slow_writer_ms > 0:
        writer_seam = "_write_trace_lines_to_files" if hasattr(producer, "_write_trace_lines_to_files") else "_write_trace_line_to_files"
        original_write = getattr(producer, writer_seam)

        def _slow_write(file_paths, line):
            time.sleep(args.slow_writer_ms / 1000.0)
            original_write(file_paths, line)

        setattr(producer, writer_seam, _slow_write)

    import psutil

    process = psutil.Process()
    memory_before = process.memory_info().rss
    cpu_before = process.cpu_times()
    result_path.with_suffix(".ready").touch()
    barrier = result_path.parent / "start.barrier"
    deadline = time.monotonic() + DEFAULT_TIMEOUT_SECONDS
    while not barrier.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("benchmark start barrier")
        time.sleep(0.002)
    latencies_ms: list[float] = []
    started = time.perf_counter()
    for index in range(args.records):
        event_id = f"{args.scenario}:{args.worker_id}:{index}"
        payload = "한글🚢" + ("x" * (index % 97))
        enqueue_started = time.perf_counter_ns()
        producer.emit_execution_trace(
            "benchmark.logging_producer",
            status="info",
            event_id=event_id,
            worker_id=args.worker_id,
            record_index=index,
            unicode_payload=payload,
            variable_values=list(range(index % 11)),
        )
        latencies_ms.append((time.perf_counter_ns() - enqueue_started) / 1_000_000.0)
    drain_started = time.perf_counter()
    producer.close_execution_trace_handles()
    ended = time.perf_counter()
    duration_s = ended - started
    cpu_after = process.cpu_times()

    result = {
        "worker_id": args.worker_id,
        "attempted": args.records,
        "writer_health": producer.get_execution_trace_writer_health() if hasattr(producer, "get_execution_trace_writer_health") else None,
        "duration_s": round(duration_s, 6),
        "started_monotonic": started,
        "ended_monotonic": ended,
        "drain_ms": round((ended - drain_started) * 1000, 3),
        "rss_growth_bytes": process.memory_info().rss - memory_before,
        "cpu_seconds": round(cpu_after.user + cpu_after.system - cpu_before.user - cpu_before.system, 6),
        "enqueue_ms": {
            "p50": _percentile(latencies_ms, 50),
            "p95": _percentile(latencies_ms, 95),
            "p99": _percentile(latencies_ms, 99),
            "max": round(max(latencies_ms, default=0.0), 6),
        },
    }
    result_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return 0


def _read_jsonl(path: Path) -> tuple[list[dict[str, object]], list[str]]:
    payloads: list[dict[str, object]] = []
    invalid: list[str] = []
    if not path.exists() or path.is_dir():
        return payloads, invalid
    for raw_line in path.read_bytes().splitlines():
        if not raw_line.strip():
            continue
        try:
            line = raw_line.decode("utf-8")
            value = json.loads(line)
        except (UnicodeDecodeError, json.JSONDecodeError):
            invalid.append(raw_line[:200].decode("utf-8", errors="replace"))
            continue
        if isinstance(value, dict):
            payloads.append(value)
        else:
            invalid.append(line[:200])
    return payloads, invalid


def _run_processes(
    *,
    source: Path,
    temp_root: Path,
    scenario: str,
    process_count: int,
    records_per_process: int,
    queue_size: int,
    max_file_bytes: str = "0",
    slow_writer_ms: float = 0.0,
    sink_as_directory: bool = False,
) -> ScenarioResult:
    scenario_root = temp_root / scenario
    scenario_root.mkdir(parents=True, exist_ok=False)
    sink = scenario_root / "trace.jsonl"
    if sink_as_directory:
        sink.mkdir()

    commands: list[list[str]] = []
    result_paths: list[Path] = []
    processes: list[subprocess.Popen[str]] = []
    wall_started = time.perf_counter()
    for worker_id in range(process_count):
        result_path = scenario_root / f"worker-{worker_id}.json"
        result_paths.append(result_path)
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--worker",
            "--source",
            str(source),
            "--sink",
            str(sink),
            "--result",
            str(result_path),
            "--scenario",
            scenario,
            "--worker-id",
            str(worker_id),
            "--records",
            str(records_per_process),
            "--queue-size",
            str(queue_size),
            "--max-file-bytes",
            max_file_bytes,
            "--slow-writer-ms",
            str(slow_writer_ms),
        ]
        commands.append(command)
        processes.append(
            subprocess.Popen(
                command,
                cwd=REPO_ROOT,
                env=_isolated_environment(sink=sink, queue_size=queue_size, max_file_bytes=max_file_bytes),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        )

    process_errors: list[dict[str, int | str]] = []
    ready_deadline = time.monotonic() + DEFAULT_TIMEOUT_SECONDS
    while not all(path.with_suffix(".ready").exists() for path in result_paths):
        if any(process.poll() is not None for process in processes) or time.monotonic() >= ready_deadline:
            break
        time.sleep(0.005)
    (scenario_root / "start.barrier").touch()
    deadline = time.monotonic() + DEFAULT_TIMEOUT_SECONDS
    for worker_id, process in enumerate(processes):
        remaining = max(0.1, deadline - time.monotonic())
        try:
            stdout, stderr = process.communicate(timeout=remaining)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate(timeout=5)
            process_errors.append({"worker_id": worker_id, "error": "timeout", "stdout": stdout, "stderr": stderr})
            continue
        if process.returncode != 0:
            process_errors.append(
                {
                    "worker_id": worker_id,
                    "error": f"exit_{process.returncode}",
                    "stdout": stdout[-2000:],
                    "stderr": stderr[-2000:],
                }
            )
    wall_duration_s = time.perf_counter() - wall_started

    # These are this executable's own worker outputs, never arbitrary trace rows.
    worker_results = [cast(WorkerResult, json.loads(path.read_text(encoding="utf-8"))) for path in result_paths if path.exists()]
    payloads, invalid_lines = _read_jsonl(sink)
    event_ids = [str(payload.get("event_id")) for payload in payloads if payload.get("event_id") is not None]
    expected_ids = {
        f"{scenario}:{worker_id}:{index}"
        for worker_id in range(process_count)
        for index in range(records_per_process)
    }
    observed_ids = set(event_ids)
    attempted = process_count * records_per_process
    enqueue_values = [
        float(result["enqueue_ms"][percentile])
        for result in worker_results
        for percentile in ("p50", "p95", "p99")
    ]
    aggregate_p99 = max((float(result["enqueue_ms"]["p99"]) for result in worker_results), default=0.0)
    producer_duration_s = (
        max(result["ended_monotonic"] for result in worker_results)
        - min(result["started_monotonic"] for result in worker_results)
    ) if worker_results else 0.0
    throughput = len(event_ids) / producer_duration_s if producer_duration_s > 0 else 0.0
    benchmark_payloads = [
        payload for payload in payloads if payload.get("phase") == "benchmark.logging_producer"
    ]

    return {
        "scenario": scenario,
        "process_count": process_count,
        "records_per_process": records_per_process,
        "attempted": attempted,
        "written": len(event_ids),
        "missing_count": len(expected_ids - observed_ids),
        "unexpected_count": len(observed_ids - expected_ids),
        "duplicate_count": len(event_ids) - len(observed_ids),
        "invalid_jsonl_count": len(invalid_lines),
        "unicode_preserved": all(
            "한글🚢" in str(payload.get("unicode_payload", "")) for payload in benchmark_payloads
        ),
        "subprocess_wall_duration_s": round(wall_duration_s, 6),
        "producer_end_to_end_duration_s": round(producer_duration_s, 6),
        "end_to_end_throughput_rps": round(throughput, 3),
        "enqueue_ms": {
            "worker_p50_max": max((float(result["enqueue_ms"]["p50"]) for result in worker_results), default=0.0),
            "worker_p95_max": max((float(result["enqueue_ms"]["p95"]) for result in worker_results), default=0.0),
            "worker_p99_max": aggregate_p99,
            "observed_summary_value_count": len(enqueue_values),
        },
        "process_errors": process_errors,
        "worker_results": worker_results,
        "sink_bytes": sink.stat().st_size if sink.exists() and sink.is_file() else 0,
    }


def _evaluate_normal(result: ScenarioResult) -> list[str]:
    failures: list[str] = []
    for field in ("missing_count", "unexpected_count", "duplicate_count", "invalid_jsonl_count"):
        if result[field] != 0:
            failures.append(f"{result['scenario']}.{field}={result[field]}")
    if result["written"] != result["attempted"]:
        failures.append(f"{result['scenario']}.written={result['written']} expected={result['attempted']}")
    if not result["unicode_preserved"]:
        failures.append(f"{result['scenario']}.unicode_preserved=false")
    if result["process_errors"]:
        failures.append(f"{result['scenario']}.process_errors")
    if result["enqueue_ms"]["worker_p99_max"] > ABSOLUTE_P99_ENQUEUE_MS:
        failures.append(f"{result['scenario']}.enqueue_p99_above_{ABSOLUTE_P99_ENQUEUE_MS}ms")
    if result["end_to_end_throughput_rps"] < ABSOLUTE_MIN_THROUGHPUT_RPS:
        failures.append(f"{result['scenario']}.throughput_below_{ABSOLUTE_MIN_THROUGHPUT_RPS}rps")
    return failures


def _run_subject(*, label: str, source: Path, temp_root: Path, quick: bool) -> SubjectResult:
    single_records = 96 if quick else DEFAULT_SINGLE_RECORDS
    multi_records = 48 if quick else DEFAULT_MULTI_RECORDS_PER_PROCESS
    multi_processes = 2 if quick else DEFAULT_MULTI_PROCESSES
    subject_root = temp_root / label
    subject_root.mkdir()

    single = _run_processes(
        source=source,
        temp_root=subject_root,
        scenario="single",
        process_count=1,
        records_per_process=single_records,
        queue_size=8192,
    )
    multi = _run_processes(
        source=source,
        temp_root=subject_root,
        scenario="multi",
        process_count=multi_processes,
        records_per_process=multi_records,
        queue_size=8192,
    )
    pressure = _run_processes(
        source=source,
        temp_root=subject_root,
        scenario="queue_pressure",
        process_count=1,
        records_per_process=64,
        queue_size=4,
        slow_writer_ms=20.0,
    )
    capped = _run_processes(
        source=source,
        temp_root=subject_root,
        scenario="file_cap",
        process_count=1,
        records_per_process=32,
        queue_size=128,
        max_file_bytes="1024",
    )
    write_failure = _run_processes(
        source=source,
        temp_root=subject_root,
        scenario="write_failure",
        process_count=1,
        records_per_process=16,
        queue_size=32,
        sink_as_directory=True,
    )

    failures = _evaluate_normal(single) + _evaluate_normal(multi)
    if not (0 < pressure["written"] < pressure["attempted"]):
        failures.append("queue_pressure.did_not_exercise_bounded_drop")
    if pressure["invalid_jsonl_count"] or pressure["duplicate_count"] or pressure["process_errors"]:
        failures.append("queue_pressure.integrity_or_process_failure")
    if pressure["enqueue_ms"]["worker_p99_max"] > ABSOLUTE_P99_ENQUEUE_MS:
        failures.append("queue_pressure.enqueue_blocked")
    health = pressure["worker_results"][0].get("writer_health") if pressure["worker_results"] else None
    if health is not None and health["queue_dropped"] != pressure["missing_count"]:
        failures.append("queue_pressure.loss_accounting_mismatch")
    cap_payloads, cap_invalid = _read_jsonl(subject_root / "file_cap" / "trace.jsonl")
    cap_markers = [payload for payload in cap_payloads if payload.get("phase") == "execution_trace.file_capped"]
    if len(cap_markers) != 1 or cap_invalid or capped["sink_bytes"] >= 2048:
        failures.append("file_cap.contract_failed")
    if write_failure["process_errors"] or write_failure["subprocess_wall_duration_s"] >= DEFAULT_TIMEOUT_SECONDS:
        failures.append("write_failure.not_fail_open_or_bounded")

    return {
        "label": label,
        "source": str(source),
        "source_sha256": _sha256(source),
        "ok": not failures,
        "failures": failures,
        "scenarios": {
            "single": single,
            "multi": multi,
            "queue_pressure": pressure,
            "file_cap": {**capped, "cap_marker_count": len(cap_markers)},
            "write_failure": write_failure,
        },
    }


def _relative_comparison(baseline: SubjectResult, candidate: SubjectResult) -> dict[str, object]:
    failures: list[str] = []
    rows: dict[str, dict[str, float]] = {}
    for scenario in ("single", "multi"):
        baseline_result = baseline["scenarios"][scenario]
        candidate_result = candidate["scenarios"][scenario]
        baseline_p99 = float(baseline_result["enqueue_ms"]["worker_p99_max"])
        candidate_p99 = float(candidate_result["enqueue_ms"]["worker_p99_max"])
        baseline_throughput = float(baseline_result["end_to_end_throughput_rps"])
        candidate_throughput = float(candidate_result["end_to_end_throughput_rps"])
        p99_limit = max(1.0, baseline_p99 * RELATIVE_MAX_P99_MULTIPLIER)
        throughput_floor = baseline_throughput * RELATIVE_MIN_THROUGHPUT_RATIO
        rows[scenario] = {
            "baseline_enqueue_p99_ms": baseline_p99,
            "candidate_enqueue_p99_ms": candidate_p99,
            "candidate_enqueue_p99_limit_ms": round(p99_limit, 6),
            "baseline_throughput_rps": baseline_throughput,
            "candidate_throughput_rps": candidate_throughput,
            "candidate_throughput_floor_rps": round(throughput_floor, 3),
        }
        if candidate_p99 > p99_limit:
            failures.append(f"{scenario}.relative_enqueue_p99_regression")
        if candidate_throughput < throughput_floor:
            failures.append(f"{scenario}.relative_throughput_regression")
    return {"ok": not failures, "failures": failures, "scenarios": rows}


def _materialize_revision(revision: str, destination: Path) -> dict[str, str]:
    command = ["git", "show", f"{revision}:{PRODUCER_PATH.as_posix()}"]
    completed = subprocess.run(command, cwd=REPO_ROOT, capture_output=True, check=True)
    destination.write_bytes(completed.stdout)
    commit = subprocess.run(
        ["git", "rev-parse", revision],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    blob = subprocess.run(
        ["git", "rev-parse", f"{revision}:{PRODUCER_PATH.as_posix()}"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return {"requested_revision": revision, "commit": commit, "blob": blob, "sha256": _sha256(destination)}


def _main(args: argparse.Namespace) -> int:
    temp_path = Path(tempfile.mkdtemp(prefix="kait-logging-producer-contract-"))
    result: dict[str, object] = {}
    try:
        dependencies = [
            "kait_os_main/core/common/observability/jsonl_writer.py",
            "kait_os_main/core/common/payload_sanitizer.py",
            "kait_os_main/utils/logger.py",
        ]
        dependency_hashes = {name: _sha256(REPO_ROOT / name) for name in dependencies}
        baseline_source = temp_path / "execution_trace.baseline.py"
        baseline_provenance = _materialize_revision(args.baseline_revision, baseline_source)
        baseline = _run_subject(label="baseline", source=baseline_source, temp_root=temp_path, quick=args.quick)
        result = {
            "schema": "kait.logging-producer-contract.v1",
            "repo_root": str(REPO_ROOT),
            "producer_path": PRODUCER_PATH.as_posix(),
            "baseline_provenance": baseline_provenance,
            "bounds": {
                "single_records": 96 if args.quick else DEFAULT_SINGLE_RECORDS,
                "multi_processes": 2 if args.quick else DEFAULT_MULTI_PROCESSES,
                "multi_records_per_process": 48 if args.quick else DEFAULT_MULTI_RECORDS_PER_PROCESS,
                "queue_pressure_records": 64,
                "process_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
                "absolute_enqueue_p99_ms": ABSOLUTE_P99_ENQUEUE_MS,
                "absolute_min_throughput_rps": ABSOLUTE_MIN_THROUGHPUT_RPS,
            },
            "baseline": baseline,
        }
        overall_ok = baseline["ok"]
        if args.compare_current:
            candidate_source = temp_path / "execution_trace.candidate.py"
            shutil.copy2(REPO_ROOT / PRODUCER_PATH, candidate_source)
            candidate = _run_subject(label="candidate", source=candidate_source, temp_root=temp_path, quick=args.quick)
            comparison = _relative_comparison(baseline, candidate)
            result["candidate"] = candidate
            result["comparison"] = comparison
            result["relative_thresholds"] = {
                "max_enqueue_p99_multiplier": RELATIVE_MAX_P99_MULTIPLIER,
                "min_throughput_ratio": RELATIVE_MIN_THROUGHPUT_RATIO,
                "minimum_p99_allowance_ms": 1.0,
            }
            # The baseline is expected to reproduce the repaired correctness bug;
            # never require the known-broken baseline to pass for a valid repair.
            overall_ok = candidate["ok"] and comparison["ok"]
        result["dependency_hashes"] = dependency_hashes
        result["dependency_generation_stable"] = all(_sha256(REPO_ROOT / name) == digest for name, digest in dependency_hashes.items())
        result["ok"] = overall_ok and result["dependency_generation_stable"]
    except Exception as exc:
        result = {"schema": "kait.logging-producer-contract.v1", "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    finally:
        shutil.rmtree(temp_path, ignore_errors=False)
        result["temp_cleanup_verified"] = not temp_path.exists()

    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result.get("ok") and result.get("temp_cleanup_verified") else 1


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Bounded isolated performance/integrity contract for the execution trace log producer."
    )
    parser.add_argument("--baseline-revision", default="HEAD")
    parser.add_argument("--compare-current", action="store_true")
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--source", help=argparse.SUPPRESS)
    parser.add_argument("--sink", help=argparse.SUPPRESS)
    parser.add_argument("--result", help=argparse.SUPPRESS)
    parser.add_argument("--scenario", default="worker", help=argparse.SUPPRESS)
    parser.add_argument("--worker-id", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--records", type=int, default=1, help=argparse.SUPPRESS)
    parser.add_argument("--queue-size", type=int, default=8192, help=argparse.SUPPRESS)
    parser.add_argument("--max-file-bytes", default="0", help=argparse.SUPPRESS)
    parser.add_argument("--slow-writer-ms", type=float, default=0.0, help=argparse.SUPPRESS)
    return parser.parse_args()


if __name__ == "__main__":
    parsed = _parse_args()
    if parsed.worker:
        raise SystemExit(_worker(parsed))
    raise SystemExit(_main(parsed))
