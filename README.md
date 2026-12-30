![KAIT OS](docs/brand/kait.png)

# KAIT OS

**Build an AI as a graph. Run it on your PC.** Connect a model and tools in Studio, then switch to chat to try the graph you just built.

[한국어](README.ko.md) · [First graph](#first-graph-without-a-paid-api) · [Engine](kait_os_main/) · [Studio](kait_studio/src/) · [Desktop](kait_desktop/src/) · [Grok integration](kait_os_main/core/llm_direct/providers/grok/) · [License](LICENSE)

**Windows source preview** · Try your first graph without an API key using the mock provider.

## Run on Windows

Install Python 3.11+ and Node.js 22 with npm. Use a new folder on a machine without a running KAIT instance. Review the startup scripts before running. If you already cloned the repository, run only the last line from its root. The first run downloads dependencies and creates a local environment. No hosted KAIT account is required.

```powershell
git clone https://github.com/hee55e/kait-community.git
cd kait-community
.\Start-KAIT.cmd -LocalOnly -DisableMobilePublic -NoHotReload
```

Add `-NoDesktop` for Studio in a browser. Open `http://127.0.0.1:3001` and check the engine at `http://127.0.0.1:17801/health`. Use unused ports if either address is occupied. Do not run the launcher alongside another installation on the same ports.

## First graph without a paid API

Create a local account, open Studio and create an AI with an LLM processor. Select the mock provider and `mock-model`, save the graph, then send a message. `Mock response from mock-model` proves a round trip through the graph, **not** inference. For inference, configure your own supported model separately. Provider charges may apply. Never commit credentials, chat records, user data or generated files.

## Modify it

Start with `kait_os_main/run.py` for the engine, `kait_studio/src/` for the editor and `kait_desktop/src/` for the shell. In a bootstrapped checkout, `npm run build` in `kait_studio` builds the web client; `npm run build:ts` in `kait_desktop` compiles the shell. Edit a local copy, not a live deployment. Keep services on loopback. Give agents only the tools and files you intend them to use.

## Distribution

Source preview, not a signed installer. The private development history, operator data, internal benchmarks, private tests and prebuilt optional driver wheels are not part of this distribution. Optional integrations may require separate setup. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Third-party files retain their own notices, including [Translate Web Pages](kait_desktop/assets/vendor/twp/LICENSE) and [editor dependencies](kait_studio/public/third-party-notices.txt).

### Source preview boundaries

Use the local Windows command above. The separate native installer, mobile ingress service and signed package creation are not included. Electron and its profile publisher remain available from source. Provider logos are replaced with original generic connector tiles. The optional DeepSeek tokenizer table is not bundled; token counts may fall back to an estimate. Browser-Use and CUA prebuilt drivers, presets tied to individual accounts, and external skill bundles are excluded. No credentials or paid inference are required for the mock example.
