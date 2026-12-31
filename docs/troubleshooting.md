# Troubleshooting

Common problems when running KAIT from source on Windows, and how to reset it cleanly.

## Port conflicts

The defaults are engine `17801` and Studio `3001`. A plain double-click of `Start-KAIT.cmd` uses them. If either is taken, the launcher fails instead of silently picking another port (Studio runs with `--strictPort`).

Pick free ports and pass them to the launcher from a terminal in the repository root:

```powershell
.\Start-KAIT.cmd -LocalOnly -DisableMobilePublic -NoHotReload -BackendPort 17821 -FrontendPort 3021
```

Then open `http://127.0.0.1:3021` and check `http://127.0.0.1:17821/health`.

`Start-KAIT.ps1` forwards the ports to the engine (`--port`), Studio (`--port --strictPort`) and the Desktop shell (`KAIT_ENGINE_PORT`, `VITE_DEV_URL`).

To stop only the processes this checkout started:

```powershell
.\Stop-KAIT.ps1 -Ports 17821,3021
```

`Stop-KAIT.ps1` reads `.kait-runtime/start-kait-state.json`, checks listeners on the given ports and matches command lines against this checkout's root, so a listener from another checkout on the same port is left alone. `Restart-KAIT.ps1` runs stop then start and accepts the same `-Ports`.

If the port is held by something else, find and stop that program yourself, or choose another port.

## Installation failures

Requirements: Python 3.11+ (3.12 is the primary target), Node.js 22 with npm, and Git.

The first run of `Start-KAIT.cmd` (double-click or terminal) creates a root `.venv`, installs the engine (`pip install -e .`) plus `kait_os_main/requirements-dev.txt`, restores `kait_studio` with `npm ci`, and restores `kait_desktop` with `npm ci` followed by the Electron binary download. If it stops:

- **"Backend Python environment is missing and no Python 3.11+ interpreter was found on PATH."** Install Python 3.11+ and reopen the terminal, or set it up by hand from the repository root:
  ```powershell
  python -m venv .venv
  .\.venv\Scripts\python.exe -m pip install -e .
  .\.venv\Scripts\python.exe -m pip install -r kait_os_main\requirements-dev.txt
  ```
- **`pip install` fails.** Check network access and the Python version. Re-run the same command; it resumes installed packages. If a partially installed environment is in the way, delete `.venv` and let the launcher recreate it.
- **`npm ci` fails.** Check Node.js is 22 and npm is on PATH. Delete `kait_studio/node_modules` (or `kait_desktop/node_modules`) and re-run.
- **Electron or Desktop fails.** Try `-NoDesktop` to run Studio in a browser and check whether the engine and Studio work on their own. The Desktop dependencies are installed separately from Studio; if the Electron binary is still missing, check `kait_desktop/node_modules/electron`.
- **Optional features fail.** Voice, memory/RAG and document parsing have their own dependencies in `kait_os_main/requirements-optional.txt`; install them only when you need that feature.

Error details are written to the runtime log:

```text
.kait-runtime/logs/engine-problems.latest.jsonl
.kait-runtime/logs/engine-problems-<runId>.jsonl
```

`scripts/Watch-KAIT-Problems.ps1` follows the problem trace.

## Data locations

KAIT writes runtime data in two possible places.

**Local profile (the default for the launcher when no database is configured).** Everything stays inside the checkout:

| What | Path |
| --- | --- |
| SQLite database | `.kait-runtime/local-data/db/kait.db` |
| Logs | `.kait-runtime/logs/` |
| Process state | `.kait-runtime/start-kait-state.json` |

The launcher sets `KAIT_DATA_DIR` to `.kait-runtime/local-data`, `DATABASE_URL` to that SQLite file, `REDIS_URL=redis://127.0.0.1:1/0` and runs the engine with `--profile client_local`.

**App data root (outside the local profile, or when the engine is started directly).** The root is resolved in this order:

1. `KAIT_DATA_DIR`, if set;
2. otherwise `%LOCALAPPDATA%\KAIT` on Windows, or `~/.kait` when `LOCALAPPDATA` is not set.

The database is `<app data root>/db/kait.db` and user storage is `<app data root>/storage` (`KAIT_USER_STORAGE_PATH` overrides storage). The Desktop folder client keeps its own data under `%LOCALAPPDATA%\KAIT\LauncherClient` (`desktop` for Electron user data, `workspace` for the engine data directory).

Other state:

- CLI login state: `~/.kait/cli_auth_state.json` (`KAIT_CLI_AUTH_STATE_PATH` overrides).
- Provider accounts, API keys and OAuth tokens: stored in the local data directory, not in the repository.
- `.env` files (`kait_os_main/.env.example` is the template) are ignored by git.

## Full reset or uninstall

Stop KAIT first:

```powershell
.\Stop-KAIT.ps1
```

Then delete only what you want to reset. **This is permanent.** The database holds your local account, agents, chats, approvals and provider credentials. Back up anything you need first.

| To reset | Delete |
| --- | --- |
| Local-profile data, logs and process state | `.kait-runtime` in the checkout |
| App-data database and storage | `%LOCALAPPDATA%\KAIT` (or `~/.kait` when `LOCALAPPDATA` is unset) |
| CLI login state | `~/.kait/cli_auth_state.json` |
| Python environment | `.venv` |
| Studio dependencies | `kait_studio/node_modules` |
| Desktop dependencies | `kait_desktop/node_modules` |
| Local environment overrides | any `.env` you created |

To remove the checkout itself, delete the repository folder after stopping KAIT and clearing the paths above. The browser extension keeps its pairing state in its own browser storage; remove the extension from the browser (or disconnect it from the KAIT connect page) to clear that.

After a reset, the next `Start-KAIT.cmd` run recreates the environment and a fresh database.
