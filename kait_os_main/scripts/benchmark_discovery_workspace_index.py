#!/usr/bin/env python3
"""Benchmark the canonical Discovery Workspace Index against live baselines.

The benchmark keeps three paths distinct:
- production-default: public Discovery / grep with ripgrep when available;
- scan-only negative control: Python fallback with the workspace index disabled;
- candidate: the same public surfaces with one prebuilt shared WorkspaceIndexService.

It does not claim cold-disk measurements because the operating-system page cache
is not flushed. Fresh-service build timings are reported separately.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from kait_os_main.core.filesystem import (  # noqa: E402
    FileService,
    WorkspaceIndexService,
    build_exclude_matcher,
    build_workspace_index_policy_fingerprint,
    reset_workspace_index_service_for_tests,
)
from kait_os_main.tools.handlers.filesystem.discovery import (  # noqa: E402
    _DISCOVERY_HIDDEN_EXCLUDE_PATTERNS,
    discovery,
)
from kait_os_main.tools.handlers.filesystem.search import public as search_public  # noqa: E402
from kait_os_main.tools.handlers.filesystem.search.common import (  # noqa: E402
    normalize_exclude_patterns,
    workspace_index_exclude_patterns,
)


TimedCall = Callable[[], Awaitable[dict[str, Any]]]


def _p95(samples: list[float]) -> float:
    if not samples:
        return 0.0
    ordered = sorted(samples)
    index = max(0, math.ceil(len(ordered) * 0.95) - 1)
    return round(ordered[index], 3)


def _median(samples: list[float]) -> float:
    return round(statistics.median(samples), 3) if samples else 0.0


def _stats(samples: list[float]) -> dict[str, Any]:
    return {
        "runs": len(samples),
        "median_ms": _median(samples),
        "p95_ms": _p95(samples),
        "min_ms": round(min(samples), 3) if samples else 0.0,
        "max_ms": round(max(samples), 3) if samples else 0.0,
    }


async def _measure(call: TimedCall, *, runs: int, primer: bool = True) -> tuple[list[float], dict[str, Any]]:
    if primer:
        await call()
    samples: list[float] = []
    last: dict[str, Any] = {}
    for _ in range(max(1, runs)):
        started = time.perf_counter()
        last = await call()
        samples.append((time.perf_counter() - started) * 1000.0)
    return samples, last


def _json_bytes(payload: Any) -> int:
    return len(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8"))


def _assert_success(payload: dict[str, Any], label: str) -> None:
    if payload.get("success") is not True:
        raise RuntimeError(f"{label} failed: {payload}")


def _tree_paths(tree: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    stack = [tree]
    while stack:
        node = stack.pop()
        path = str(node.get("path") or "")
        if path:
            paths.append(path)
        children = node.get("children")
        if isinstance(children, list):
            stack.extend(item for item in children if isinstance(item, dict))
    return sorted(paths, key=lambda item: (item.casefold(), item))


def _surface_signature(action: str, payload: dict[str, Any]) -> Any:
    _assert_success(payload, action)
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    if action == "names":
        return tuple(sorted(str(item) for item in data.get("matches") or []))
    if action == "list":
        return tuple(
            sorted(
                (str(item.get("name") or ""), str(item.get("type") or ""))
                for item in data.get("items") or []
                if isinstance(item, dict)
            )
        )
    if action == "tree":
        tree = data.get("tree") if isinstance(data.get("tree"), dict) else {}
        return tuple(_tree_paths(tree))
    if action == "grep":
        return tuple(
            sorted(
                (
                    str(item.get("file") or ""),
                    int(item.get("line_number") or 0),
                    str(item.get("content") or "").rstrip("\r"),
                )
                for item in data.get("matches") or []
                if isinstance(item, dict)
            )
        )
    raise ValueError(action)


def _context(root: Path) -> dict[str, Any]:
    return {
        "user_id": "workspace-index-benchmark",
        "filesystem_config": {
            "allowed_paths": [str(root)],
            "read_only": False,
        },
    }


def _policy(root: Path) -> tuple[list[str], str, Any]:
    patterns = normalize_exclude_patterns(False, [])
    for pattern in _DISCOVERY_HIDDEN_EXCLUDE_PATTERNS:
        if pattern not in patterns:
            patterns.append(pattern)
    build_patterns = workspace_index_exclude_patterns(patterns)
    matcher = build_exclude_matcher(build_patterns, root)
    fingerprint = build_workspace_index_policy_fingerprint(
        exclude_patterns=build_patterns,
        root_quarantine_patterns=getattr(build_patterns, "root_quarantine_patterns", ()),
        policy_root=root,
    )
    return build_patterns, fingerprint, matcher


def _build_fixture(root: Path, *, files: int, token: str) -> dict[str, int]:
    extensions = (".py", ".txt", ".json", ".md")
    token_files = 0
    for index in range(max(100, files)):
        directory = root / f"pkg_{index % 48:02d}" / f"layer_{(index // 48) % 6:02d}"
        directory.mkdir(parents=True, exist_ok=True)
        extension = extensions[index % len(extensions)]
        target = directory / f"unit_{index:05d}{extension}"
        has_token = extension == ".py" and index % 19 == 0
        if has_token:
            token_files += 1
        text = f"index={index}\n{token if has_token else 'ordinary payload'}\n"
        target.write_text(text, encoding="utf-8")

    excluded = (
        root / "node_modules" / "pkg" / "ignored.py",
        root / "generated" / "ignored.py",
        root / ".git" / "objects" / "ignored.py",
    )
    for target in excluded:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"{token} excluded\n", encoding="utf-8")
    return {"files": max(100, files), "token_files": token_files, "excluded_files": len(excluded)}


def _discovery_params(action: str, root: Path) -> dict[str, Any]:
    common: dict[str, Any] = {
        "action": action,
        "path": str(root),
        "recursive": True,
        "max_depth": 8,
        "options": {
            "guardrails": {"max_results": 1000, "time_budget_ms": 30000},
            "output": {"view": "full", "max_output_chars": 2_000_000},
        },
    }
    if action == "names":
        common["name_pattern"] = "*.py"
    if action == "tree":
        common["max_depth"] = 6
    return common


def _content_params(root: Path, token: str) -> dict[str, Any]:
    return {
        "action": "content",
        "path": str(root),
        "content_pattern": token,
        "recursive": True,
        "file_types": "py",
        "output_mode": "matches",
        "options": {
            "guardrails": {"max_results": 1000, "time_budget_ms": 30000},
            "output": {"view": "full", "max_output_chars": 2_000_000},
        },
    }


async def _run_surface_benchmark(
    *,
    root: Path,
    token: str,
    scratch: Path,
    warm_runs: int,
    include_mutations: bool,
) -> dict[str, Any]:
    context = _context(root)
    file_service = FileService.from_context(context)
    patterns, fingerprint, matcher = _policy(root)
    original_rg_available = search_public.is_rg_available

    disabled = WorkspaceIndexService(db_path=scratch / "disabled.sqlite3", enabled=False)
    reset_workspace_index_service_for_tests(disabled)

    baseline_results: dict[str, dict[str, Any]] = {}
    baseline_timings: dict[str, dict[str, Any]] = {}
    for action in ("names", "list", "tree"):
        params = _discovery_params(action, root)
        samples, result = await _measure(
            lambda params=params: discovery(params, context),
            runs=warm_runs,
        )
        baseline_results[action] = result
        baseline_timings[action] = _stats(samples)

    production_grep_samples, production_grep = await _measure(
        lambda: discovery(_content_params(root, token), context),
        runs=max(3, min(warm_runs, 10)),
    )
    baseline_results["grep_rg"] = production_grep
    baseline_timings["grep_rg"] = _stats(production_grep_samples)

    search_public.is_rg_available = lambda: False
    scan_grep_samples, scan_grep = await _measure(
        lambda: discovery(_content_params(root, token), context),
        runs=max(3, min(warm_runs, 10)),
    )
    baseline_results["grep_scan"] = scan_grep
    baseline_timings["grep_scan"] = _stats(scan_grep_samples)
    search_public.is_rg_available = original_rg_available

    candidate = WorkspaceIndexService(db_path=scratch / "candidate.sqlite3")
    build_started = time.perf_counter()
    built = await candidate.request_build(
        file_service=file_service,
        root=root,
        policy_fingerprint=fingerprint,
        exclude_predicate=matcher.matches,
        wait=True,
    )
    build_ms = (time.perf_counter() - build_started) * 1000.0
    if not built.fresh:
        raise RuntimeError(f"candidate build is not fresh: {built}")
    reset_workspace_index_service_for_tests(candidate)

    candidate_results: dict[str, dict[str, Any]] = {}
    candidate_timings: dict[str, dict[str, Any]] = {}
    for action in ("names", "list", "tree"):
        params = _discovery_params(action, root)
        samples, result = await _measure(
            lambda params=params: discovery(params, context),
            runs=warm_runs,
        )
        candidate_results[action] = result
        candidate_timings[action] = _stats(samples)

    search_public.is_rg_available = lambda: False
    indexed_grep_samples, indexed_grep = await _measure(
        lambda: discovery(_content_params(root, token), context),
        runs=max(3, min(warm_runs, 10)),
    )
    search_public.is_rg_available = original_rg_available
    candidate_results["grep_index"] = indexed_grep
    candidate_timings["grep_index"] = _stats(indexed_grep_samples)

    semantic_equal = {
        action: _surface_signature(action, baseline_results[action])
        == _surface_signature(action, candidate_results[action])
        for action in ("names", "list", "tree")
    }
    semantic_equal["grep_rg_vs_scan"] = _surface_signature("grep", production_grep) == _surface_signature("grep", scan_grep)
    semantic_equal["grep_scan_vs_index"] = _surface_signature("grep", scan_grep) == _surface_signature("grep", indexed_grep)

    mutation_receipts: list[dict[str, Any]] = []
    ghost_path_blocked = True
    if include_mutations:
        mutation_dir = root / "benchmark_mutations"
        mutation_dir.mkdir(exist_ok=True)
        for index in range(15):
            target = mutation_dir / f"created_{index:02d}.py"
            target.write_text(f"{token} mutation {index}\n", encoding="utf-8")
            names = await discovery(
                {
                    **_discovery_params("names", root),
                    "name_pattern": target.name,
                    "options": {
                        "guardrails": {"max_results": 10, "time_budget_ms": 30000},
                        "output": {"view": "full", "max_output_chars": 2_000_000},
                    },
                },
                context,
            )
            search_public.is_rg_available = lambda: False
            grep_result = await discovery(_content_params(root, token), context)
            search_public.is_rg_available = original_rg_available
            names_signature = _surface_signature("names", names)
            grep_signature = _surface_signature("grep", grep_result)
            mutation_receipts.append(
                {
                    "path": str(target),
                    "names_found": str(target.resolve()) in names_signature,
                    "grep_found": any(row[0] == str(target.resolve()) for row in grep_signature),
                    "grep_candidate_source": str((grep_result.get("data") or {}).get("candidate_source") or ""),
                }
            )
            await candidate.request_build(
                file_service=file_service,
                root=root,
                policy_fingerprint=fingerprint,
                exclude_predicate=matcher.matches,
                wait=True,
            )

        deleted = mutation_dir / "created_00.py"
        deleted.unlink()
        deleted_result = await discovery(
            {
                **_discovery_params("names", root),
                "name_pattern": deleted.name,
                "options": {
                    "guardrails": {"max_results": 10, "time_budget_ms": 30000},
                    "output": {"view": "full", "max_output_chars": 2_000_000},
                },
            },
            context,
        )
        ghost_path_blocked = str(deleted.resolve()) not in _surface_signature("names", deleted_result)

    output_bytes = {
        "baseline_names": _json_bytes(baseline_results["names"]),
        "candidate_names": _json_bytes(candidate_results["names"]),
        "baseline_list": _json_bytes(baseline_results["list"]),
        "candidate_list": _json_bytes(candidate_results["list"]),
        "baseline_tree": _json_bytes(baseline_results["tree"]),
        "candidate_tree": _json_bytes(candidate_results["tree"]),
    }
    db_bytes = sum(
        path.stat().st_size
        for path in (candidate.db_path, Path(f"{candidate.db_path}-wal"), Path(f"{candidate.db_path}-shm"))
        if path.exists()
    )
    entry_count = max(1, int(built.entry_count))
    candidate_source = str((indexed_grep.get("data") or {}).get("candidate_source") or "")

    search_public.is_rg_available = original_rg_available
    reset_workspace_index_service_for_tests(None)
    candidate.delete_storage()
    disabled.delete_storage()

    return {
        "root": str(root),
        "entry_count": int(built.entry_count),
        "build_ms": round(build_ms, 3),
        "db_bytes": int(db_bytes),
        "db_bytes_per_entry": round(db_bytes / entry_count, 3),
        "production_rg_available": bool(original_rg_available()),
        "baseline": baseline_timings,
        "candidate": candidate_timings,
        "candidate_source": candidate_source,
        "semantic_equal": semantic_equal,
        "mutation_receipts": mutation_receipts,
        "ghost_path_blocked": ghost_path_blocked,
        "output_bytes": output_bytes,
    }


async def _fresh_service_names(
    *,
    root: Path,
    scratch: Path,
    runs: int,
) -> dict[str, Any]:
    context = _context(root)
    file_service = FileService.from_context(context)
    _, fingerprint, matcher = _policy(root)
    samples: list[float] = []
    for index in range(max(1, runs)):
        service = WorkspaceIndexService(db_path=scratch / f"fresh_{index}.sqlite3")
        reset_workspace_index_service_for_tests(service)
        started = time.perf_counter()
        snapshot = await service.request_build(
            file_service=file_service,
            root=root,
            policy_fingerprint=fingerprint,
            exclude_predicate=matcher.matches,
            wait=True,
        )
        result = await discovery(_discovery_params("names", root), context)
        samples.append((time.perf_counter() - started) * 1000.0)
        if not snapshot.fresh:
            raise RuntimeError(f"fresh service build failed: {snapshot}")
        _assert_success(result, "fresh names")
        reset_workspace_index_service_for_tests(None)
        service.delete_storage()
    return _stats(samples)


def _ratio(candidate: float, baseline: float) -> float:
    if baseline <= 0:
        return 1.0
    return candidate / baseline


def _score(report: dict[str, Any]) -> dict[str, Any]:
    fixture = report["fixture"]
    real = report["real"]
    cold_ratio = _ratio(report["fresh_service_names"]["p95_ms"], fixture["baseline"]["names"]["p95_ms"])
    names_ratios = [
        _ratio(fixture["candidate"]["names"]["p95_ms"], fixture["baseline"]["names"]["p95_ms"]),
        _ratio(real["candidate"]["names"]["p95_ms"], real["baseline"]["names"]["p95_ms"]),
    ]
    list_tree_ratios = [
        _ratio(fixture["candidate"]["list"]["p95_ms"], fixture["baseline"]["list"]["p95_ms"]),
        _ratio(fixture["candidate"]["tree"]["p95_ms"], fixture["baseline"]["tree"]["p95_ms"]),
    ]
    grep_ratios = [
        _ratio(fixture["candidate"]["grep_index"]["p95_ms"], fixture["baseline"]["grep_scan"]["p95_ms"]),
        _ratio(real["candidate"]["grep_index"]["p95_ms"], real["baseline"]["grep_scan"]["p95_ms"]),
    ]

    categories: dict[str, float] = {}
    categories["cold"] = 8.0 if cold_ratio <= 0.9 else (4.0 if cold_ratio <= 1.25 else 0.0)
    categories["warm_names"] = 15.0 if max(names_ratios) <= 0.8 else (7.5 if max(names_ratios) <= 1.0 else 0.0)
    categories["tree_list"] = 14.0 if max(list_tree_ratios) <= 0.8 else (7.0 if min(list_tree_ratios) < 1.0 else 0.0)
    categories["content_pruning"] = 20.0 if max(grep_ratios) <= 0.8 else (10.0 if min(grep_ratios) < 1.0 else 0.0)
    categories["absence"] = 16.0 if report["hard_gates"]["absence_and_ghost"] else 0.0

    output_ratios = []
    for key in ("names", "list", "tree"):
        output_ratios.append(
            _ratio(fixture["output_bytes"][f"candidate_{key}"], fixture["output_bytes"][f"baseline_{key}"])
        )
    categories["output"] = 7.0 if max(output_ratios) <= 1.1 else (3.5 if max(output_ratios) <= 1.25 else 0.0)
    categories["footprint_build"] = 8.0 if fixture["db_bytes_per_entry"] <= 1024 and fixture["build_ms"] <= 10000 else 4.0
    categories["stale_reconcile"] = 12.0 if report["hard_gates"]["mutations"] else 0.0

    primary_wins = [
        cold_ratio < 1.0,
        names_ratios[0] < 1.0,
        names_ratios[1] < 1.0,
        list_tree_ratios[0] < 1.0,
        list_tree_ratios[1] < 1.0,
        grep_ratios[0] < 1.0,
        grep_ratios[1] < 1.0,
    ]
    total = round(sum(categories.values()), 1)
    passed = bool(report["hard_gates"]["all"] and total >= 75.0 and sum(primary_wins) >= 5)
    return {
        "categories": categories,
        "total": total,
        "primary_p95_wins": sum(primary_wins),
        "primary_p95_cases": len(primary_wins),
        "passed": passed,
        "ratios": {
            "cold": round(cold_ratio, 3),
            "fixture_names": round(names_ratios[0], 3),
            "real_names": round(names_ratios[1], 3),
            "fixture_list": round(list_tree_ratios[0], 3),
            "fixture_tree": round(list_tree_ratios[1], 3),
            "fixture_python_grep": round(grep_ratios[0], 3),
            "real_python_grep": round(grep_ratios[1], 3),
            "fixture_index_vs_production_rg": round(
                _ratio(fixture["candidate"]["grep_index"]["p95_ms"], fixture["baseline"]["grep_rg"]["p95_ms"]),
                3,
            ),
            "real_index_vs_production_rg": round(
                _ratio(real["candidate"]["grep_index"]["p95_ms"], real["baseline"]["grep_rg"]["p95_ms"]),
                3,
            ),
            "max_output_bytes": round(max(output_ratios), 3),
        },
    }


async def _main(args: argparse.Namespace) -> dict[str, Any]:
    real_root = Path(args.real_root).expanduser().resolve()
    if not real_root.is_dir():
        raise SystemExit(f"real root does not exist: {real_root}")

    original_rg_available = search_public.is_rg_available
    try:
        with tempfile.TemporaryDirectory(prefix="kait-workspace-index-benchmark-", ignore_cleanup_errors=True) as temp_value:
            temp_root = Path(temp_value)
            fixture_root = temp_root / "fixture"
            fixture_root.mkdir()
            fixture_meta = _build_fixture(fixture_root, files=args.fixture_files, token=args.fixture_token)

            fixture = await _run_surface_benchmark(
                root=fixture_root,
                token=args.fixture_token,
                scratch=temp_root / "fixture_index",
                warm_runs=args.warm_runs,
                include_mutations=True,
            )
            real = await _run_surface_benchmark(
                root=real_root,
                token=args.real_token,
                scratch=temp_root / "real_index",
                warm_runs=max(3, min(args.warm_runs, args.real_warm_runs)),
                include_mutations=False,
            )
            fresh_service_names = await _fresh_service_names(
                root=fixture_root,
                scratch=temp_root / "fresh_index",
                runs=args.cold_runs,
            )
    finally:
        search_public.is_rg_available = original_rg_available
        reset_workspace_index_service_for_tests(None)

    semantic_keys = ("names", "list", "tree", "grep_scan_vs_index")
    semantic = all(fixture["semantic_equal"][key] for key in semantic_keys) and all(
        real["semantic_equal"][key] for key in semantic_keys
    )
    mutations = all(
        row["names_found"] and row["grep_found"] and row["grep_candidate_source"] == "live_filesystem"
        for row in fixture["mutation_receipts"]
    )
    absence_and_ghost = bool(fixture["ghost_path_blocked"])
    report: dict[str, Any] = {
        "schema": "kait.discovery.workspace_index_benchmark.v1",
        "measurement_note": "Fresh-service timings; OS page cache was not flushed, so these are not cold-disk claims.",
        "fixture_meta": fixture_meta,
        "fixture": fixture,
        "real": real,
        "fresh_service_names": fresh_service_names,
        "hard_gates": {
            "semantic": semantic,
            "mutations": mutations,
            "absence_and_ghost": absence_and_ghost,
            "candidate_sources": fixture["candidate_source"] == "workspace_index" and real["candidate_source"] == "workspace_index",
        },
    }
    report["hard_gates"]["all"] = all(report["hard_gates"].values())
    report["score"] = _score(report)
    return report


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--real-root", default=str(REPO_ROOT / "kait_os_main"))
    parser.add_argument("--fixture-files", type=int, default=1200)
    parser.add_argument("--fixture-token", default="DISCOVERY_WORKSPACE_INDEX_BENCH_TOKEN")
    parser.add_argument("--real-token", default="WorkspaceIndexService")
    parser.add_argument("--cold-runs", type=int, default=7)
    parser.add_argument("--warm-runs", type=int, default=30)
    parser.add_argument("--real-warm-runs", type=int, default=10)
    parser.add_argument("--output", default="")
    return parser.parse_args()


if __name__ == "__main__":
    parsed = _parse_args()
    benchmark = asyncio.run(_main(parsed))
    rendered = json.dumps(benchmark, ensure_ascii=False, indent=2, sort_keys=True)
    if parsed.output:
        output = Path(parsed.output).expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    raise SystemExit(0 if benchmark["score"]["passed"] else 2)
