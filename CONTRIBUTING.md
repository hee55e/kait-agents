# Contributing to KAIT

Thanks for helping. KAIT is a source preview; small, focused changes are the easiest to review and merge.

## Before you start

- Read [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) and [SECURITY.md](SECURITY.md).
- For a security problem, follow [SECURITY.md](SECURITY.md) instead of opening a public issue.
- For a larger change, open an issue first so the approach can be agreed before you write code.

## Local setup (Windows)

The supported target is Windows (launcher and Desktop app). The engine and Studio were also run from source on Linux in an isolated guest; macOS is not verified yet. A portability fix is welcome as a focused change.

Requirements: Python 3.11+ (3.12 is the primary target), Node.js 22 with npm, and Git.

The normal start is a double-click of `Start-KAIT.cmd` in the repository root. It bootstraps everything on first run. For development, run it from a terminal with hot reload off and no Desktop window (open Studio at `http://127.0.0.1:3001`):

```powershell
.\Start-KAIT.cmd -NoDesktop -NoHotReload
```

It creates a root `.venv`, installs the engine (`pip install -e .`), restores `kait_studio` with `npm ci`, and restores `kait_desktop` with `npm ci` plus the Electron binary download. Developer tooling (`kait_os_main/requirements-dev.txt`: pytest, black, mypy, mkdocs) is opt-in so a first run stays fast; add `-IncludeDevDependencies` to the launch command, or install it by hand as below.

To set up by hand from the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m pip install -r kait_os_main\requirements-dev.txt
Push-Location kait_studio; npm ci; Pop-Location
```

Optional features have their own dependency list in `kait_os_main/requirements-optional.txt`; install it only when you work on that feature.

## Running tests

The public tree ships contract tests under `tests/` and `kait_os_main/tests/system/`. Run them from the repository root with the dev dependencies installed:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests kait_os_main/tests/system
```

`docs/FORM-restart.md` describes the manual restart integration test `tests/test_restart_approval_projection.py` supports. The internal test runner (`workbench/`) is not part of this distribution.

For the web client:

```powershell
Push-Location kait_studio
npm run type-check
npm run lint
Pop-Location
```

For the Electron shell:

```powershell
Push-Location kait_desktop
npm run build:ts
Pop-Location
```

## Pull requests

Keep each pull request to one problem:

- describe what breaks or is missing and how you verified the fix;
- include tests when behavior changes, or say why a test is not practical;
- do not mix refactors, formatting sweeps or unrelated fixes into a behavior change;
- do not commit credentials, `.env` files, chat records, user data, generated runtime files or `node_modules`;
- keep services on loopback and do not widen tool or file permissions without need.

If you change a provider manifest or a runtime contract, update the matching code and test together. Documentation-only changes are welcome too; keep claims tied to what the code actually does.

## Commit and review

Write clear commit messages that say what changed and why. A maintainer reviews the diff and may ask for a narrower scope. By contributing you agree that your contribution is licensed under [Apache 2.0](LICENSE).
