# kait-validate Deployment

## Purpose
`kait-validate` is the first Rust-based validate exemplar for KAIT. The current KAIT integration uses the existing UTCP `cli` handler and expects the command name `kait-validate` to be available on PATH.

## Current UTCP integration point
- Manual: `kait_os_main/utcp/categories/ai_os_runtime/engineering/validate.json`
- Provider type: `cli`
- Command name: `kait-validate`
- Param style: `json_stdin`
- Output format: `json`

## Recommended local install
From `kait_rust_tools/`:

```powershell
cargo install --path crates/validate-cli --force
```

This installs the binary to:

```text
%USERPROFILE%\.cargo\bin\kait-validate.exe
```

If PATH has not been reloaded yet in the current shell, use:

```powershell
$env:PATH = "$env:USERPROFILE\.cargo\bin;" + $env:PATH
```

## Build-only path
If you do not want to install globally yet:

```powershell
cargo build -p validate-cli
```

Binary output:

```text
kait_rust_tools\target\debug\kait-validate.exe
```

## Smoke test
```powershell
$input = '{"target":"fixtures/clean_sample.json"}'
$input | kait-validate
```

## CLI UX
```powershell
kait-validate --help
kait-validate --input-file input.json
kait-validate input.json
```

## KAIT runtime note
The current Python `cli` handler now resolves bare command names through the effective PATH and also checks local cargo-bin fallbacks such as `%USERPROFILE%\.cargo\bin`. That closes the common long-lived-process seam where KAIT was started before PATH was refreshed.

## Next hardening steps
1. Add a dedicated Rust-native provider type only after multiple Rust tools exist.
2. Keep `validate.result.v0` as the result schema SSOT.
3. Keep the Rust workspace under `kait_rust_tools/` as the exemplar pattern for later Rust migrations.
