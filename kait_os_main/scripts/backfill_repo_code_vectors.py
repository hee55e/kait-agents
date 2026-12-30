"""레포 코드 벡터 전량 백필 — 명시 호출.

빌드 발행 시 continuation이 도는 경로와 별개로, 이미 발행된 스냅샷을 지금
임베딩한다. 빌드가 자동으로 히스토리를 재임베딩하면 안 되므로 이 경로는
사람이(또는 오너 지시로) 한 번 명시 호출한다.

사용:
    venv\\Scripts\\python.exe scripts/backfill_repo_code_vectors.py <user_id> [batch]
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kait_os_main.core.common.repo_code_search_embedding import (  # noqa: E402
    index_repo_code_search_embeddings,
    repo_code_embedding_stats,
    repo_code_entries_from_snapshot,
)

STORAGE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    ".kait-runtime", "cache", "discovery-project-index",
)


def open_current_snapshot():
    with open(os.path.join(STORAGE, "current.json"), encoding="utf-8") as handle:
        generation = json.load(handle)["generation"]
    path = os.path.join(STORAGE, generation + ".sqlite3")
    connection = sqlite3.connect(
        "file:" + path.replace("\\", "/") + "?mode=ro&immutable=1", uri=True, timeout=0.1
    )
    connection.row_factory = sqlite3.Row
    return connection, generation


async def main() -> int:
    if len(sys.argv) < 2:
        print("usage: backfill_repo_code_vectors.py <user_id> [batch_size]")
        return 2
    user_id = sys.argv[1]
    batch_size = int(sys.argv[2]) if len(sys.argv) > 2 else 200

    connection, generation = open_current_snapshot()
    try:
        entries = repo_code_entries_from_snapshot(connection)
    finally:
        connection.close()

    print(f"generation={generation} entries={len(entries)} batch={batch_size}", flush=True)
    if not entries:
        return 1

    before = await repo_code_embedding_stats(user_id=user_id)
    print(f"before: {before}", flush=True)

    started = time.monotonic()
    written = 0
    for start in range(0, len(entries), batch_size):
        chunk = entries[start:start + batch_size]
        try:
            count = await index_repo_code_search_embeddings(chunk, user_id=user_id)
        except Exception as error:  # noqa: BLE001 - keep the pass going, report the batch
            print(f"batch {start}-{start + len(chunk)} FAILED {type(error).__name__}: {error}", flush=True)
            continue
        written += count
        elapsed = time.monotonic() - started
        done = start + len(chunk)
        rate = done / elapsed if elapsed else 0
        eta = (len(entries) - done) / rate if rate else 0
        print(
            f"[{done}/{len(entries)}] written={written} "
            f"elapsed={elapsed:.0f}s rate={rate:.1f}/s eta={eta:.0f}s",
            flush=True,
        )

    after = await repo_code_embedding_stats(user_id=user_id)
    print(f"after: {after}", flush=True)
    print(f"DONE written={written} total_elapsed={time.monotonic() - started:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
