"""A bounded, incremental tail of the shared diagnostic index, never a message store."""
from __future__ import annotations

import json
import os
import threading
from collections import deque
from datetime import datetime

from kait_os_main.core.common.observability.assistant_occurrence_trace_loader import (
    resolve_current_observability_trace_paths,
)
from kait_os_main.core.common.observability.cache_events import WIRE, index_record
from kait_os_main.core.common.observability.execution_trace import cache_index_path
from kait_os_main.core.common.observability.trace_reader import resolve_trace_segments

_LIMIT = 20000
_READ_BYTES = 32 * 1024 * 1024
_LINE = 32 * 1024


def millis(stamp):
    try:
        dt = datetime.fromisoformat(stamp)
        return int(dt.timestamp() * 1000) if dt.utcoffset() is not None else None
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def sources():
    # No path from the caller. Before the first upgraded writer starts, use a
    # bounded slice of the launcher's existing traces, never both sources.
    current = os.environ.get("KAIT_ENGINE_OBSERVABILITY_TRACE_RUN_FILE")
    if current:
        index = [p for p in resolve_trace_segments([cache_index_path(current)]) if p.is_file()]
        if index:
            return tuple(index[-8:]), False
    return tuple(resolve_current_observability_trace_paths()[-5:]), True


class MonitorIndex:
    def __init__(self):
        self.lock = threading.Lock()
        self._clear()

    def _clear(self):
        self.rows = deque(maxlen=_LIMIT)
        self.positions = {}
        self.lost = False
        self.invalid = 0

    def _record(self, data, legacy):
        if legacy and WIRE.encode() not in data and b'execution_trace.' not in data:
            return
        try:
            event = json.loads(data)
            if not isinstance(event, dict):
                self.invalid += 1
                return
            phase = event.get("phase")
            if phase in ("execution_trace.file_capped", "execution_trace.writer_health") or event.get("retained_segments_pruned"):
                self.lost = True
            if legacy and phase != WIRE:
                return
            row = index_record(event)
            if not row:
                if phase == WIRE or (not legacy and not str(phase).startswith("execution_trace.")):
                    self.invalid += 1
                return
            stamp = millis(row.pop("timestamp"))
            if stamp is None or not 0 < stamp < 253402300800000:
                self.invalid += 1
                return
            row["end"] = stamp
            if "observed_ms" in row and not row.get("start_ms", 0) <= row["observed_ms"] <= stamp:
                row.pop("observed_ms")
                self.invalid += 1
            if not 0 < row.get("start_ms", 0) <= stamp + 1000:
                row["start_ms"] = stamp
            if legacy:
                row["provider"] = "codex_ws"
                row["legacy"] = True
            if len(self.rows) == _LIMIT:
                self.lost = True
            self.rows.append(row)
        except (ValueError, TypeError, OverflowError, RecursionError):
            self.invalid += 1

    def snapshot(self, paths, legacy):
        with self.lock:
            files = {}
            missing = False
            for path in paths:
                try:
                    if path.is_symlink() or not path.is_file():
                        missing = True
                        continue
                    info = path.stat()
                    files[(str(path), info.st_ino, legacy)] = (path, info.st_size)
                except OSError:
                    missing = True
            if any(k not in files or files[k][1] < pos for k, pos in self.positions.items()):
                self._clear()
                self.lost = True
            remaining = _READ_BYTES
            offsets = {}
            for key, (_, size) in reversed(files.items()):
                pos = max(self.positions.get(key, 0), size - remaining)
                if pos > self.positions.get(key, 0):
                    self.lost = True
                remaining -= size - pos
                offsets[key] = pos
            partial = False
            for key, (path, size) in files.items():
                pos = offsets[key]
                if pos == size:
                    self.positions[key] = pos
                    continue
                try:
                    with path.open("rb") as src:
                        if os.fstat(src.fileno()).st_ino != key[1]:
                            missing = True
                            continue
                        src.seek(pos)
                        data = src.read(size - pos)
                    if len(data) != size - pos:
                        missing = True
                        continue
                    skip = pos > self.positions.get(key, 0)
                    last = data.rfind(b"\n") + 1
                    partial |= last < len(data)
                    if not last:
                        if len(data) > _LINE:
                            self.invalid += 1
                            self.positions[key] = size
                        continue
                    self.positions[key] = pos + last
                    for i, line in enumerate(data[:last].split(b"\n")):
                        if not line or (not i and skip):
                            continue
                        if len(line) > _LINE:
                            if not legacy or WIRE.encode() in line:
                                self.invalid += 1
                            continue
                        self._record(line, legacy)
                except OSError:
                    missing = True
            return list(self.rows), {
                "source": ("legacy" if legacy else "index") if files else "absent",
                "partial": bool(missing or partial or self.lost or self.invalid or not files or legacy),
            }


_index = MonitorIndex()


def read_observations():
    return _index.snapshot(*sources())
