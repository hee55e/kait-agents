"""KAIT Agent CLI frontend entrypoint.

Usage:
    python -m kait_os_main.cli --help
"""

from __future__ import annotations

from kait_cli.main import main


if __name__ == "__main__":
    raise SystemExit(main())
