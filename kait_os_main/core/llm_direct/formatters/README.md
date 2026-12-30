# LLM Formatters

This directory contains protocol-level message formatters that transform KAIT
messages into provider-specific request shapes (OpenAI-style, Anthropic-style,
Gemini-style, etc.). Providers should own transport/auth/endpoint concerns only.

## Why formatters are separate

KAIT supports multiple transports for the same protocol (e.g., Google SDK vs.
Antigravity gateway). Keeping formatters independent prevents duplication and
keeps protocol logic consistent across transports.

## Registry + manifests

Formatters are discovered via `FormatterRegistry` using manifests:

- Location pattern: `kait_os_main/core/llm_direct/formatters/**/manifest.json`
- Required keys: `formatter`, `entry_point`, `class_name`

Example manifest:

```json
{
  "formatter": "google",
  "entry_point": "formatter.py",
  "class_name": "GoogleMessageFormatter",
  "display_name": "Gemini Formatter"
}
```

Formatter names are canonical: the registry does exact lookup only and does not
resolve aliases. Provider manifests must reference the canonical formatter name.
Provider *name* aliases are a separate concern owned by `ProviderRegistry`
(`providers/registry.py`), not by this directory.

## Provider integration

Providers reference a formatter by name in their own manifest:

```json
{
  "provider": "google",
  "formatter": "google"
}
```

`BaseLLMProvider._init_formatter()` resolves the formatter name and creates the
instance via `FormatterRegistry`.

## Adding a new formatter

1. Create a package under `formatters/<name>/`:
   - `formatter.py` (class extends `BaseMessageFormatter`)
   - `manifest.json`
   - `__init__.py`
2. Add or update provider manifests to reference `"formatter": "<name>"`.

## Large formatters

`formatter.py` stays the single manifest entry point. When a formatter outgrows
the backend line budget, keep the public `format_*` surface in `formatter.py`
and move per-concern helpers into `formatters/<name>/formatter_parts/` as mixins
(`core/` for media/attachment resolution, `execution/` for request-shape
translation), then register the package in
`kait_os_main/tests/split_parts_manifest.py`. The OpenAI formatter is the
reference layout.

## Backward compatibility

Deprecated imports under `providers/*/formatter.py` are kept as shims that re-export
the formatter class from this directory.
