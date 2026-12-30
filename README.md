![KAIT OS](docs/brand/kait.png)

# KAIT OS

**Build your own AI team. Run it on your own machine.**

Give each agent a role, a model and a set of tools. Use Studio to design the graph and chat with the agents you build. KAIT runs locally; cloud providers can still receive data.

[한국어](README.ko.md) · [Install](#run-on-windows) · [First graph](#first-graph-without-a-paid-api) · [Source map](#source-map) · [Grok](kait_os_main/core/llm_direct/providers/grok/) · [Apache 2.0](LICENSE)

![Add a processor to Atlas, save the graph and get a reply in Studio](docs/demo.gif)

*15 seconds · Captured in Studio. One agent, one mock processor, no API key. This checks the graph, not model inference.*

## Run on Windows

Install Python 3.11+ and Node.js 22 with npm. Use a new folder on a machine without a running KAIT instance. Review the startup scripts before running. If you already cloned the repository, run only the last line from its root. The first run downloads dependencies and creates a local environment. No hosted KAIT account is required.

```powershell
git clone https://github.com/hee55e/kait-agents.git
cd kait-agents
.\Start-KAIT.cmd -LocalOnly -DisableMobilePublic -NoHotReload
```

Add `-NoDesktop` for Studio in a browser. Open `http://127.0.0.1:3001` and check the engine at `http://127.0.0.1:17801/health`. Use unused ports if either address is occupied. Do not run the launcher alongside another installation on the same ports.

## First graph without a paid API

Create a local account, open Studio and create an AI with an LLM processor. Select the mock provider and `mock-model`, save the graph, then send a message. `Mock response from mock-model` proves a round trip through the graph, **not** inference. For inference, configure your own supported model separately. Provider charges may apply. Never commit credentials, chat records, user data or generated files.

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
