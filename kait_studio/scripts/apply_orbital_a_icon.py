from __future__ import annotations

"""Deprecated compatibility entrypoint for Studio icon generation.

The old implementation generated an unrelated orbital-A app icon and could overwrite
KAIT Studio public assets with the wrong brand mark. Keep this shim so any manual
or historical invocation now routes to the canonical KAIT mark generator instead.
"""

from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
CANONICAL_GENERATOR = ROOT / 'KAIT DOCS' / 'brand' / 'kait-mark' / 'scripts' / 'generate_kait_mark_assets.py'


def main() -> None:
    subprocess.run([sys.executable, str(CANONICAL_GENERATOR)], cwd=ROOT, check=True)


if __name__ == '__main__':
    main()
