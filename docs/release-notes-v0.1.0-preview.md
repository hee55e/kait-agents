# KAIT v0.1.0-preview — Release Notes

First public source preview of KAIT OS: build your own AI team and run it on your own machine.

## What this preview is

A runnable source tree. Clone it, run the Windows launcher, and you have the engine, Studio, the Desktop shell, the browser connector, the CLI and the supporting packages. No hosted KAIT account and no paid API are needed to try the mock graph.

## Included

| Component | Path | What it does |
| --- | --- | --- |
| Engine | `kait_os_main/` | Runs graphs, routes work between agents, executes tools, calls LLM providers |
| Studio | `kait_studio/` | Visual agent editor and chat |
| Desktop | `kait_desktop/` | Electron shell hosting Studio and the local engine |
| Browser extension | `kait_browser_extension/` | Chrome 125+ MV3 "KAIT Browser Connector" |
| CLI | `kait_cli/` | Terminal frontend for the engine API |
| SDK | `kait_sdk/` | Python request builders and models |
| Rust tools | `kait_rust_tools/` | Native helper crates, including the browser connector host and validate CLI |
| Plugins | `kait_plugins/kait.contextops/` | ContextOps plugin |
| Compatibility shell | `kait_core/`, `kait_core_desktop/` | Thin consumer shell and Electron host on the KAIT Core compatibility profile |
| Shared surface | `kait_surface/` | Surface contract, parsers and catalog shared by Studio and KAIT Chat |

Also included: the Windows launcher scripts (`Start-KAIT.cmd`, `Stop-KAIT.ps1`, `Restart-KAIT.ps1`), two public contract tests under `tests/`, and the docs in this folder plus the root README.

## Not included

- The native installer, signed package creation and the mobile ingress service.
- Private development history, operator data, internal benchmarks and private tests.
- Prebuilt optional driver wheels (Browser-Use, CUA), account-specific presets and external skill bundles.
- The optional DeepSeek tokenizer table; token counts may fall back to an estimate.
- Provider logos; these are replaced with original generic connector tiles.

## Known limitations

- **Windows only.** macOS and Linux are not verified yet.
- **Mock is not inference.** `mock-model` returns a fixed reply that proves the graph round trip. Connect a real provider for actual model output; provider charges may apply.
- **Optional features need setup.** Voice, memory/RAG and document parsing have their own dependencies in `kait_os_main/requirements-optional.txt`.
- **Source preview, not a signed build.** Review the startup scripts before running and keep services on loopback.

## Getting started

```powershell
git clone https://github.com/hee55e/kait-agents.git
cd kait-agents
.\Start-KAIT.cmd -LocalOnly -DisableMobilePublic -NoHotReload
```

Open Studio at `http://127.0.0.1:3001` and check the engine at `http://127.0.0.1:17801/health`. For a browser-only run add `-NoDesktop`.

Next: [README](../README.md) · [Architecture](architecture.md) · [Troubleshooting](troubleshooting.md) · [Contributing](../CONTRIBUTING.md) · [Security](../SECURITY.md)
