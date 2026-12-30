from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT.parent))

from kait_os_main.scripts.source_path_policy import DEFAULT_IGNORED_DIR_NAMES, iter_python_files  # noqa: E402
WRITE_RE = re.compile(
    r"\b(INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+(?:public\.)?(\"?(?:chat_messages|execution_event_journal)\"?)(?=\s|\(|$)",
    re.IGNORECASE,
)

# These are the intended owner boundaries for durable conversation/history facts.
_ALLOWED_WRITE_OWNER_PREFIXES = {
    "services/execution/journal_writer.py",
    "services/conversation/",
    "crud/",
    "db_models/",
    "tests/",
    "scripts/audit_identity_persistence_writes.py",
    # Writes ONLY the derived analytics projection columns (is_conversation_turn,
    # analytics_client, witnessed_*_tokens, analytics_rules_version) — never content,
    # ordering, metadata or any durable conversation fact. It exists to repair a cache
    # of a derivation for rows written before the projection, and the dashboard falls
    # back to deriving from metadata whenever that cache is absent or stale, so this
    # script can never be the reason a number is right or wrong.
    "scripts/backfill_message_analytics_projection.py",
    # Same class of writer as the backfill script above, and its shared owner: the
    # scheduled self-heal runs the identical batched statements. It writes ONLY
    # derived projection columns on chat_messages and token_ledger — never content,
    # ordering, metadata or any durable conversation fact — and every reader falls
    # back to deriving the same answer when the projection is absent or stale, so it
    # can never be the reason a number is right or wrong.
    "services/system/projection_self_heal.py",
}

def _is_allowed_owner(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix) for prefix in _ALLOWED_WRITE_OWNER_PREFIXES)


def scan_identity_persistence_writes(root: Path = PACKAGE_ROOT) -> dict[str, Any]:
    write_sites: list[dict[str, Any]] = []
    read_errors: list[dict[str, str]] = []
    for path in iter_python_files(
        root, ignored_dir_names=DEFAULT_IGNORED_DIR_NAMES | {".tox", "htmlcov"}
    ):
        rel = path.relative_to(root).as_posix()
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception as exc:
            read_errors.append({"path": rel, "error_type": type(exc).__name__, "error": str(exc)})
            continue
        for lineno, line in enumerate(lines, start=1):
            match = WRITE_RE.search(line)
            if match:
                write_sites.append(
                    {
                        "path": rel,
                        "line": lineno,
                        "operation": match.group(1).upper(),
                        "table": match.group(2),
                        "allowed_owner": _is_allowed_owner(rel),
                    }
                )
    unexpected = [row for row in write_sites if not row["allowed_owner"]]
    return {
        "ok": not unexpected and not read_errors,
        "write_site_count": len(write_sites),
        "unexpected_write_site_count": len(unexpected),
        "write_sites": write_sites,
        "unexpected_write_sites": unexpected,
        "read_errors": read_errors,
        "allowed_owner_prefixes": sorted(_ALLOWED_WRITE_OWNER_PREFIXES),
    }


def main() -> None:
    result = scan_identity_persistence_writes()
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    if not result["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
