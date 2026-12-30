"""Where this machine keeps the KAIT Browser Connector extension folder.

The owner installs the connector with "Load unpacked", so the folder has to still be
there the next time their browser starts: Chrome and Edge re-read the unpacked
directory on every launch and disable the extension once it is gone. That rules out
the engine's own bundle as the shipping home. Both packagers build a single file
(``platforms/client/kait_engine.spec`` hands ``a.datas`` to ``EXE`` with no ``COLLECT``;
``platforms/client/build_nuitka.py`` passes ``--onefile`` by default), so anything listed
in ``client_profile.json`` ``data_dirs`` is unpacked into a per-run ``_MEIxxxx`` temp
directory that is deleted when the engine exits and is named differently next run.

The sellable build therefore ships the folder as an Electron extra resource
(``kait_desktop/package.json`` -> ``resources/kait_browser_extension``): installed once,
upgraded with the app, same absolute path on every run. The engine executable is the
sibling ``resources/engine/kait_engine.exe`` resource, which is what makes the packaged
candidate below resolvable; ``test_browser_connector_extension_packaging_contract`` pins
those two declarations to each other.

This module resolves the folder for every layout the engine actually runs in and reports
a typed failure instead of a path when the folder is not on this machine -- an install
step naming a folder the owner does not have is worse than admitting it was not shipped.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path

from kait_os_main.core.system.path_provider import (
    get_bundle_root,
    get_package_root,
    is_packaged_runtime,
)

BROWSER_CONNECTOR_EXTENSION_DIRNAME = "kait_browser_extension"
BROWSER_CONNECTOR_EXTENSION_DIR_ENV = "KAIT_BROWSER_EXTENSION_DIR"
# electron-builder copies the source folder to this path inside the app's resources
# directory (``extraResources[].to`` in kait_desktop/package.json).
PACKAGED_DESKTOP_RESOURCE_PATH = BROWSER_CONNECTOR_EXTENSION_DIRNAME


class BrowserConnectorExtensionMissingError(RuntimeError):
    """The connector folder is not on this machine, so there is no path to hand the owner."""

    def __init__(self, checked: Sequence[Path]) -> None:
        self.checked = tuple(checked)
        super().__init__(
            "The KAIT Browser Connector extension folder was not found in this installation"
        )


def _is_extension_directory(candidate: Path) -> bool:
    # manifest.json is what the browser itself requires of an unpacked extension,
    # so it is the only honest test for "this folder can be loaded".
    return (candidate / "manifest.json").is_file()


def browser_connector_extension_candidates() -> tuple[Path, ...]:
    """Directories to try, in order, for this machine's connector extension folder."""
    candidates: list[Path] = []

    override = os.environ.get(BROWSER_CONNECTOR_EXTENSION_DIR_ENV, "").strip()
    if override:
        candidates.append(Path(override).expanduser())

    if is_packaged_runtime():
        # sys.executable is the real .exe in both one-file packagers, not the temp
        # extraction directory, so it is the anchor for the installed layout.
        executable_dir = Path(sys.executable).absolute().parent
        # Packaged Desktop: resources/engine/kait_engine.exe beside resources/<folder>.
        candidates.append(executable_dir.parent / BROWSER_CONNECTOR_EXTENSION_DIRNAME)
        # An engine shipped in the same directory as the folder.
        candidates.append(executable_dir / BROWSER_CONNECTOR_EXTENSION_DIRNAME)
        # A one-directory bundle that carries the folder itself.
        candidates.append(get_bundle_root() / BROWSER_CONNECTOR_EXTENSION_DIRNAME)

    # Source checkout: the folder sits beside kait_os_main in the repository root.
    candidates.append(get_package_root().parent / BROWSER_CONNECTOR_EXTENSION_DIRNAME)

    ordered: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        ordered.append(candidate)
    return tuple(ordered)


def resolve_browser_connector_extension_directory() -> Path | None:
    """The folder the owner can hand to "Load unpacked", or None when it was not shipped."""
    for candidate in browser_connector_extension_candidates():
        if _is_extension_directory(candidate):
            return candidate
    return None


def require_browser_connector_extension_directory() -> Path:
    """Same as :func:`resolve_browser_connector_extension_directory`, as a typed failure."""
    directory = resolve_browser_connector_extension_directory()
    if directory is None:
        raise BrowserConnectorExtensionMissingError(browser_connector_extension_candidates())
    return directory
