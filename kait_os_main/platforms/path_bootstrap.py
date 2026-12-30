from __future__ import annotations

import sys
from pathlib import Path


def ensure_project_root_on_path(*, current_file: str) -> Path:
    here = Path(current_file).resolve()
    kait_root = here.parents[2]  # .../kait_os_main
    if str(kait_root) not in sys.path:
        sys.path.insert(0, str(kait_root))
    return kait_root
