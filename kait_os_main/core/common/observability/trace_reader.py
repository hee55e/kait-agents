"""Snapshot-bounded JSONL reads with explicit source-integrity accounting.

A readable file is not proof of complete telemetry or successful execution.
This reader never repairs evidence or synthesizes runtime events from bad lines.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from kait_os_main.utils.json_utils import JSONValue

MAX_TRACE_LINE_BYTES = 4 * 1024 * 1024
_SEGMENT_SUFFIX = re.compile(r"\.segment-([0-9]{4,})\.jsonl$")


@dataclass(slots=True)
class TraceReadStats:
    files_read: int = 0
    files_unavailable: int = 0
    duplicate_files: int = 0
    bytes_read: int = 0
    lines_read: int = 0
    records_read: int = 0
    blank_lines: int = 0
    malformed_lines: int = 0
    invalid_utf8_lines: int = 0
    non_object_lines: int = 0
    oversized_lines: int = 0
    unterminated_lines: int = 0
    partial_tail_lines: int = 0
    source_changed: int = 0
    capped_markers: int = 0
    writer_loss_markers: int = 0
    segment_open_markers: int = 0
    segment_gaps: int = 0
    segment_prune_markers: int = 0

    def as_dict(self) -> dict[str, int | str]:
        incomplete = any((self.files_unavailable, self.malformed_lines,
                          self.non_object_lines, self.oversized_lines,
                          self.unterminated_lines, self.source_changed,
                          self.capped_markers, self.writer_loss_markers,
                          self.segment_gaps, self.segment_prune_markers))
        status = "incomplete" if incomplete else "readable" if self.records_read else "no_data"
        return {**asdict(self), "status": status}


def _segment_index(path: Path) -> int | None:
    match = _SEGMENT_SUFFIX.search(os.path.normcase(path.name))
    return int(match.group(1)) if match else None


def resolve_trace_segments(paths: Iterable[str | Path]) -> list[Path]:
    """Expand a legacy run path to the bounded retained segment sequence."""
    resolved: list[Path] = []
    for raw_path in paths:
        path = Path(raw_path)
        index = _segment_index(path)
        if index is not None:
            resolved.append(path)
            continue
        stem = path.name[:-6] if path.name.lower().endswith(".jsonl") else path.name
        try:
            segments = sorted(
                (item for item in path.parent.iterdir()
                 if os.path.normcase(item.name).startswith(os.path.normcase(stem))
                 and _SEGMENT_SUFFIX.fullmatch(os.path.normcase(item.name)[len(stem):])
                 and (_segment_index(item) or 0) > 0),
                key=lambda item: _segment_index(item) or 0,
            )
        except OSError:
            segments = []
        # Mixed legacy/new runs retain the base evidence rather than hiding it.
        if not segments or path.exists():
            resolved.append(path)
        resolved.extend(segments)
    return resolved

def _reject_nonfinite(value: str) -> None:
    raise ValueError(f"Non-finite JSON number: {value}")


def iter_trace_records(
    paths: Iterable[str | Path],
    *,
    stats: TraceReadStats,
    raw_field: str | None = None,
    max_line_bytes: int = MAX_TRACE_LINE_BYTES,
) -> Iterator[dict[str, JSONValue]]:
    """Read each physical source once, stopping at its captured byte boundary.

    A complete JSON object without newline remains compatible but is marked
    unterminated. Invalid tails, UTF-8, non-object and oversized rows are counted,
    not exposed as events. Raw evidence retains the legacy trimmed/BOM-free text.
    """
    if max_line_bytes < 1:
        raise ValueError("max_line_bytes must be positive")
    seen: set[tuple[int, int] | str] = set()
    segment_indexes: dict[str, set[int]] = {}
    decoder = json.JSONDecoder(parse_constant=_reject_nonfinite)
    for path in resolve_trace_segments(paths):
        try:
            with path.open("rb") as handle:
                before = os.fstat(handle.fileno())
                identity = (before.st_dev, before.st_ino) if before.st_ino else os.path.normcase(str(path.resolve()))
                if identity in seen:
                    stats.duplicate_files += 1
                    continue
                seen.add(identity)
                segment_index = _segment_index(path)
                if segment_index is not None:
                    run_key = _SEGMENT_SUFFIX.sub('', os.path.normcase(str(path.resolve())))
                    segment_indexes.setdefault(run_key, set()).add(segment_index)
                stats.files_read += 1
                remaining = before.st_size
                first_line = True
                while remaining:
                    raw = handle.readline(min(remaining, max_line_bytes + 1))
                    if not raw:
                        stats.source_changed += 1
                        break
                    remaining -= len(raw)
                    stats.bytes_read += len(raw)
                    stats.lines_read += 1
                    oversized = len(raw) > max_line_bytes
                    ended = raw.endswith(b"\n")
                    while not ended and remaining and oversized:
                        chunk = handle.readline(min(remaining, max_line_bytes + 1))
                        if not chunk:
                            stats.source_changed += 1
                            remaining = 0
                            break
                        remaining -= len(chunk)
                        stats.bytes_read += len(chunk)
                        ended = chunk.endswith(b"\n")
                    if not ended:
                        stats.unterminated_lines += 1
                    if oversized:
                        stats.oversized_lines += 1
                        first_line = False
                        continue
                    try:
                        text = raw.decode("utf-8-sig" if first_line else "utf-8").strip()
                    except UnicodeDecodeError:
                        stats.invalid_utf8_lines += 1
                        stats.malformed_lines += 1
                        first_line = False
                        continue
                    first_line = False
                    if not text:
                        stats.blank_lines += 1
                        continue
                    try:
                        record = decoder.decode(text)
                    except (ValueError, RecursionError):
                        if ended:
                            stats.malformed_lines += 1
                        else:
                            stats.partial_tail_lines += 1
                        continue
                    if not isinstance(record, dict):
                        stats.non_object_lines += 1
                        continue
                    stats.records_read += 1
                    if record.get("phase") == "execution_trace.file_capped":
                        stats.capped_markers += 1
                    if record.get("phase") == "execution_trace.writer_health":
                        stats.writer_loss_markers += 1
                    if record.get("phase") == "execution_trace.segment_opened":
                        stats.segment_open_markers += 1
                        pruned = record.get("retained_segments_pruned", 0)
                        if type(pruned) is int and pruned >= 0:
                            stats.segment_prune_markers += pruned
                        else:
                            stats.malformed_lines += 1
                    if raw_field:
                        record[raw_field] = text
                    yield record
                after = path.stat()
                if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino) or after.st_size < before.st_size:
                    stats.source_changed += 1
        except OSError:
            stats.files_unavailable += 1
    # Per-run unique indexes avoid false gaps from independent runs, duplicate
    # input paths or reverse input order. A missing retained prefix is loss too.
    stats.segment_gaps += sum(max(indexes) - len(indexes) for indexes in segment_indexes.values())


def source_integrity_summary(integrity: object) -> str:
    """Bounded presentation shared by existing diagnostics; no source payloads."""
    if not isinstance(integrity, Mapping):
        return "Source integrity: unknown (source readability was not checked)."
    return (
        f"Source integrity: {integrity['status']} "
        f"(records={integrity['records_read']}, malformed={integrity['malformed_lines']}, "
        f"partial_tail={integrity['partial_tail_lines']}, oversized={integrity['oversized_lines']}, "
        f"unavailable={integrity['files_unavailable']}, changed={integrity['source_changed']}, "
        f"capped={integrity['capped_markers']}, writer_loss={integrity.get('writer_loss_markers', 0)}, "
        f"segment_gaps={integrity.get('segment_gaps', 0)}, pruned={integrity.get('segment_prune_markers', 0)}). "
        "Readability is not execution success or losslessness."
    )
