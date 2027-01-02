![KAIT OS](docs/brand/kait.png)

# KAIT OS

**Build your own AI team. Run it on your own machine.**

Give each agent a role, a model and a set of tools. Use Studio to design the graph and chat with the agents you build. KAIT runs locally; cloud providers can still receive data.

[한국어](README.ko.md) · [Why KAIT](#why-kait) · [Install](#run-on-windows) · [First graph](#first-graph-without-a-paid-api) · [Connect a model](#connect-a-real-model) · [Source map](#source-map) · [Grok](kait_os_main/core/llm_direct/providers/grok/) · [Apache 2.0](LICENSE)

![Add a processor to Atlas, save the graph and get a reply in Studio](docs/demo.gif)

*15 seconds · Captured in Studio. One agent, one mock processor, no API key. This checks the graph, not model inference.*

## Why KAIT

Agent frameworks such as LangGraph and CrewAI give you a library: you write code that chains prompts and tools, then deploy and operate it yourself. KAIT is a local application that runs the same idea as a graph you can see and edit. An agent is a graph of processors — model, tools, context filters, skills, recursion, compaction — composed in Studio instead of glue code. Agents can delegate to each other as peers (AI Network), and runs, approvals and delegation leases are durable, so a restart does not silently drop an in-flight handoff. Everything runs on your machine with SQLite by default, and providers are pluggable manifests, so the same graph can use a hosted model, a local OpenAI-compatible server or the offline mock.

## Run on Windows

**OS support:** Windows is the tested target (launcher and Desktop app). The engine and Studio also run from source on Linux — verified in an isolated guest through account creation, a mock LLM node and a chat round trip. macOS is not verified yet — contributions welcome (see [CONTRIBUTING.md](CONTRIBUTING.md)).

Install Python 3.11+ and Node.js 22 with npm. Use a new folder on a machine without a running KAIT instance. Review the startup scripts before running. Then two steps:

1. Get the repository: `git clone https://github.com/hee55e/kait-agents.git` (or download the ZIP and extract it).
2. Open the `kait-agents` folder in File Explorer and **double-click `Start-KAIT.cmd`**.

That is the whole start step. Run with no arguments, the launcher picks local mode on a fresh checkout (SQLite in `.kait-runtime/local-data`, no database server needed), keeps mobile public access off, waits for the engine and Studio, and opens the KAIT Desktop window. The first run downloads dependencies into `.venv`, `kait_studio/node_modules` and `kait_desktop/node_modules`, so it needs internet access and takes a few minutes. No hosted KAIT account is required.

Running `Start-KAIT.cmd` again restarts the processes this folder started (pass `-ReuseRunning` to keep an existing run). To stop everything this checkout started, open PowerShell in the folder and run `\Stop-KAIT.ps1`. Studio is at `http://127.0.0.1:3001` and the engine at `http://127.0.0.1:17801/health`. Do not run the launcher alongside another installation on the same ports.

Optional flags go after `Start-KAIT.cmd` in a terminal, or at the end of a shortcut's target:

| Flag | Effect |
| --- | --- |
| `-NoDesktop` | Skip the Desktop window; open Studio yourself at `http://127.0.0.1:3001` |
| `-NoHotReload` | Turn off hot reload (on by default in the Development profile) |
| `-LocalOnly` | Force local mode (already chosen automatically when no database is configured) |
| `-DisableMobilePublic` | Force mobile public access off (off by default) |
| `-IncludeDevDependencies` | Also install developer tooling (pytest, black, mypy, mkdocs) from `kait_os_main/requirements-dev.txt`; off by default so a first run stays fast |
| `-BackendPort 17821 -FrontendPort 3021` | Use other ports when 17801 or 3001 is taken |

For a desktop shortcut, right-click `Start-KAIT.cmd` and choose **Send to → Desktop (create shortcut)**. It starts exactly like a double-click.

## First graph without a paid API

Create a local account, open Studio and create an AI with an LLM processor. Select the mock provider and `mock-model`, save the graph, then send a message. `Mock response from mock-model` proves a round trip through the graph, **not** inference. For inference, configure your own supported model separately. Provider charges may apply. Never commit credentials, chat records, user data or generated files.

## Connect a real model

1. Start KAIT as above and open Studio (`http://127.0.0.1:3001`).
2. Click your avatar in the header and open **Settings → Providers** (한국어 UI: **설정 → 공급자**).
3. Connect an account (OAuth sign-in) or paste an API key for the provider you want. The list comes from the provider manifests under `kait_os_main/core/llm_direct/providers/`.
4. Create an AI with an LLM processor, pick the provider and model, save the graph and send a message.

| Provider | How to connect |
| --- | --- |
| OpenAI | Sign in with ChatGPT (device code), OAuth, or API key (`OPENAI_API_KEY`) |
| Anthropic (Claude) | OAuth account or API key (`ANTHROPIC_API_KEY`) |
| Google (Gemini) | OAuth account or API key (`GOOGLE_API_KEY`) |
| xAI Grok | OAuth account or API key (`XAI_API_KEY`) |
| DeepSeek | API key (`DEEPSEEK_API_KEY`) |
| Moonshot AI Kimi | API key (`MOONSHOT_API_KEY`) |
| KAIT Provider | OAuth account or API key (`KAIT_API_KEY`) |
| Custom (OpenAI-compatible) | Base URL and model; no key needed for a local server such as Ollama (`http://localhost:11434/v1`), LM Studio (`http://localhost:1234/v1`) or vLLM (`http://localhost:8000/v1`) |
| Mock | No credentials; `mock-model` only checks the graph round trip |

Credentials stay on your machine and are never committed. Raw environment variables remain available as an advanced fallback in the same panel. Built-in transport adapters that are hidden from the picker are not listed here.

## From one agent to a team

“Draft the release notes.” Instead of giving one agent access to everything, split the work by role.

![Example team design: Atlas delegates research, writing and review, then returns one draft](docs/brand/team.png)

**Example design, not a bundled team.** Give Atlas a changelog. Ask a researcher for source links, a writer for a draft and a reviewer for caveats. Atlas brings their work together. You decide what ships.

Create an AI for each role and grant only the tools it needs. Give the coordinator [AI Network](kait_os_main/utcp/categories/ai_os_runtime/agent/ai_network.json) to find peers (`lookup`), delegate work (`delegate`) and collect results (`fetch_result`). Configure a real model for each working agent; the mock only tests the connection.

## Source map

| Component | What to explore |
| --- | --- |
| [Engine](kait_os_main/) | Run graphs and route work between agents |
| [Studio](kait_studio/src/) | Edit agents and chat with them |
| [Desktop](kait_desktop/src/) | Open Studio in the Electron shell |
| [Browser extension](kait_browser_extension/) | Connect the browser to KAIT |
| [CLI](kait_cli/) | Run commands from a terminal |
| [SDK](kait_sdk/) | Build requests with Python models |
| [Rust tools](kait_rust_tools/) | Inspect the native tool crates |
| [Plugins](kait_plugins/) | Explore the ContextOps plugin |

## Modify it

Start with `kait_os_main/run.py` for the engine, `kait_studio/src/` for the editor and `kait_desktop/src/` for the shell. In a bootstrapped checkout, `npm run build` in `kait_studio` builds the web client; `npm run build:ts` in `kait_desktop` compiles the shell. Edit a local copy, not a live deployment. Keep services on loopback. Give agents only the tools and files you intend them to use.

## Distribution

Source preview, not a signed installer. The private development history, operator data, internal benchmarks, private tests and prebuilt optional driver wheels are not part of this distribution. Optional integrations may require separate setup. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Third-party files retain their own notices, including [Translate Web Pages](kait_desktop/assets/vendor/twp/LICENSE) and [editor dependencies](kait_studio/public/third-party-notices.txt).

### Source preview boundaries

Use the local Windows command above. The separate native installer, mobile ingress service and signed package creation are not included. Electron and its profile publisher remain available from source. Provider logos are replaced with original generic connector tiles. The optional DeepSeek tokenizer table is not bundled; token counts may fall back to an estimate. Browser-Use and CUA prebuilt drivers, presets tied to individual accounts, and external skill bundles are excluded. No credentials or paid inference are required for the mock example.
