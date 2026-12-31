# Architecture

KAIT is a local-first AI OS: a Python engine runs agent graphs, and several surfaces (Studio, Desktop, browser extension, CLI) talk to it. This page shows how the pieces connect and which port each one uses.

## Flow at a glance

```mermaid
flowchart LR
    subgraph Surfaces
        Studio["Studio (kait_studio)<br/>Vite dev server :3001"]
        Desktop["Desktop (kait_desktop)<br/>Electron shell"]
        CLI["CLI (kait_cli)<br/>python -m kait_os_main.cli"]
        Ext["Browser extension<br/>KAIT Browser Connector (MV3)"]
    end

    subgraph Engine["Engine (kait_os_main) — FastAPI :17801"]
        API["REST + SSE routers<br/>/api/v1/*, /health"]
        Graph["Graph executor<br/>core/orchestration/graph"]
        Proc["Processors<br/>LLM, tools, filters, skills"]
        LLM["Direct LLM providers<br/>core/llm_direct/providers"]
        UTCP["UTCP tools<br/>kait_os_main/utcp"]
        DB[("SQLite<br/>db/kait.db")]
    end

    Studio -->|"HTTP /api, /files (Vite proxy)"| API
    Desktop -->|"loads Studio URL"| Studio
    Desktop -->|"KAIT_ENGINE_PORT"| API
    CLI -->|"HTTP + SSE"| API
    Ext -->|"control channel + relay ws://127.0.0.1:port/extension"| API
    API --> Graph --> Proc
    Proc --> LLM
    Proc --> UTCP
    Graph --> DB
```

## Ports and addresses

| Service | Default address | Where it is set |
| --- | --- | --- |
| Engine (backend) | `http://127.0.0.1:17801` | `Start-KAIT.ps1 -BackendPort`, `python -m kait_os_main.run --port` |
| Studio (Vite) | `http://127.0.0.1:3001` | `Start-KAIT.ps1 -FrontendPort`; `kait_studio/vite.config.js` |
| Desktop engine discovery | tries `17800–17805`, then `17801` | `kait_desktop/src/main.ts` (`KAIT_ENGINE_PORT` overrides) |
| Desktop folder-client engine | tries `17810–17812` | `kait_desktop/src/main.ts` |
| Engine health | `http://127.0.0.1:17801/health` | `kait_os_main/contracts/api_routes.py` (`HEALTH_PATH`) |

Studio's Vite server proxies `/api` (including WebSocket upgrades) and `/files` to `VITE_BACKEND_URL`, which defaults to `http://127.0.0.1:17801`. The Desktop shell loads Studio from `VITE_DEV_URL` (default `http://127.0.0.1:3001`) and passes the engine port through `KAIT_ENGINE_PORT`.

## Components

### Engine — `kait_os_main/`

The FastAPI backend. Entry point is `kait_os_main/run.py` with profiles `client_local`, `server` and `cloud_strict`; the Windows launcher uses `client_local` (single process, SQLite, in-process execution). Key areas:

- `routers/` — REST and SSE endpoints grouped by domain (`ai`, `conversation`, `execution`, `providers`, `tools`, `connectors`, `vfs`, `viewport`, `system`, …).
- `core/orchestration/graph/` — the execution graph: nodes are processors, edges are `linear`, `conditional`, `selective`, `parallel`, `cyclic`, `await`, `error`, `interrupt` or `routing`. See `GRAPH_SSOT.md` there.
- `core/llm_direct/` — direct model calls. Provider manifests under `providers/` are the single source of truth for supported models, auth methods and config options.
- `utcp/` — tool definitions (Universal Tool Calling Protocol) grouped by category, including `ai_os_runtime` (for example the `ai_network` delegation tool).
- `services/` — business logic, including execution durability, browser relay and recovery.
- `db_models/` — SQLAlchemy models; `platforms/` holds client/cloud/launcher profiles.

### Studio — `kait_studio/`

React + Vite editor and chat surface. `src/components/settings/providers/ProvidersSettingsSection.tsx` manages provider accounts and API keys; `src/api/` holds the typed API clients. `npm run build` produces the web bundle, `npm run type-check` and `npm run lint` check it.

### Desktop — `kait_desktop/`

Electron shell (`src/main.ts`). It hosts Studio in a window, discovers or starts the local engine, and exposes desktop features (tray, file associations, notifications). `npm run build:ts` compiles it.

### Browser extension — `kait_browser_extension/`

Manifest V3 extension "KAIT Browser Connector" (Chrome 125+). Permissions: `debugger`, `tabs`, `storage`, `tabGroups`, `nativeMessaging`, `alarms`. Its network policy only allows loopback WebSockets (`ws://127.0.0.1:*`, `ws://localhost:*`).

- **Discovery:** the Rust native-messaging helper `browser-connector-host` (binary `kait-browser-host`) tells the extension where the local KAIT hub listens. It carries discovery information only, never a secret.
- **Control channel:** the extension pairs with the hub and receives session offers.
- **Data plane:** one WebSocket relay per session at `ws://127.0.0.1:<port>/extension`, protocol 2. The canonical wire protocol is `kait_os_main/services/browser/user_chrome_relay/protocol.py`; `kait_browser_extension/src/protocol.js` mirrors it.

### CLI — `kait_cli/`

Terminal frontend for the engine API. Run it as `python -m kait_os_main.cli` (wrapper `kait_os_main/cli.py`). It defaults to `--base-url http://localhost:17801`, accepts `--token` or `--email`/`--password` login, and supports `--message` for a single turn. Slash commands live in `kait_cli/commands/`. `kait-ai.cmd` starts the separate AI manager CLI (`kait_os_main.ai_manager_cli`).

### SDK — `kait_sdk/`

Python request builders and models (`builders.py`, `models.py`). The engine also carries a client SDK under `kait_os_main/kait_sdk/` (`KAITClient`) that the CLI uses.

### Rust tools — `kait_rust_tools/`

Native helper crates:

- `browser-connector-host` — native messaging helper for the browser extension (binary `kait-browser-host`).
- `validate-cli`, `validate-core`, `validate-invariants`, `validate-schema` — the `kait-validate` binary, invoked by the UTCP `cli` handler (`kait_os_main/utcp/categories/ai_os_runtime/engineering/validate.json`). Install with `cargo install --path crates/validate-cli --force`.
- `native-exec-core` — contract document for native execution.

### Plugins — `kait_plugins/`

`kait.contextops` is the bundled plugin, declared by `kait.plugin.json` with a context filter and a handler.

### Compatibility and shared packages

| Package | Role |
| --- | --- |
| `kait_core` | `kait-core-renderer` — dependency-free KAIT Client consumer shell on the KAIT Core compatibility profile. Not the main Studio. |
| `kait_core_desktop` | `kait-core-desktop` — thin Electron host for that shell (product name "KAIT Core"). Not the main Desktop. |
| `kait_surface` | `@kait/surface` — shared assistant-declared surface contract, parsers and catalog factory. Studio imports it through a path alias so both apps compile one copy. |

## Runtime data

In the local profile the launcher keeps everything inside the checkout under `.kait-runtime/` (database, logs, process state). Outside that profile the engine uses the app data root: `KAIT_DATA_DIR` if set, otherwise `%LOCALAPPDATA%\KAIT` on Windows or `~/.kait`. See [troubleshooting.md](troubleshooting.md#data-locations) for the exact paths and reset steps.
