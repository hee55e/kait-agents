"""Legacy compatibility entrypoint for direct execution.

The unified runtime entrypoint is `kait_os_main.run`.
"""


import sys
from kait_os_main.run import main
from kait_os_main.core.permissions.capability_profile import PROFILE_SERVER


if __name__ == "__main__":
    # Keep legacy contract: direct execution starts from server profile,
    # while honoring explicit `--profile` CLI overrides.
    main(list(sys.argv[1:]), default_profile=PROFILE_SERVER)
