# Changelog

All notable changes to KAIT are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions use [Semantic Versioning](https://semver.org/).

## [v0.1.0-preview] — 2026-12-31

First public source preview of KAIT OS. See [docs/release-notes-v0.1.0-preview.md](docs/release-notes-v0.1.0-preview.md) for the full scope and known limits.

### Included

- Engine (`kait_os_main/`): graph execution, processors, UTCP tools, direct LLM providers, local SQLite profile (`client_local`).
- Studio (`kait_studio/`): visual agent editor and chat, with provider settings for OAuth accounts and API keys.
- Desktop (`kait_desktop/`): Electron shell that hosts Studio and wraps the local engine.
- Browser extension (`kait_browser_extension/`): MV3 "KAIT Browser Connector" for Chrome 125+.
- CLI (`kait_cli/`), SDK (`kait_sdk/`), Rust tools (`kait_rust_tools/`), the ContextOps plugin (`kait_plugins/kait.contextops/`).
- Compatibility shell packages `kait_core`, `kait_core_desktop` and the shared surface package `kait_surface`.
- Windows launcher scripts: `Start-KAIT.cmd`, `Stop-KAIT.ps1`, `Restart-KAIT.ps1`.
- Public contract tests for restart and approval projection (`tests/`).
- Documentation: README (English/Korean), `SECURITY.md`, `CONTRIBUTING.md`, `docs/architecture.md`, `docs/troubleshooting.md`, `docs/FORM-restart.md`.

### Excluded from this preview

- Private development history, operator data, internal benchmarks and private tests.
- The native installer, signed package creation and the mobile ingress service.
- Prebuilt optional driver wheels (Browser-Use, CUA), account-specific presets and external skill bundles.
- The optional DeepSeek tokenizer table (token counts may fall back to an estimate).
- Provider logos (replaced with original generic connector tiles).

### Known limitations

- Windows is the only tested target; macOS and Linux are unverified.
- `mock-model` returns a fixed reply that proves the graph round trip, not inference.
- Optional integrations may need separate setup and their own dependencies.

[v0.1.0-preview]: https://github.com/hee55e/kait-agents/releases/tag/v0.1.0-preview
