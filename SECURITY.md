# Security Policy

KAIT runs on your machine and handles files, a browser connection and provider credentials. Please report vulnerabilities privately so they can be fixed before details are public.

## Reporting a vulnerability

**Do not open a public issue for a security problem.**

Use GitHub's private vulnerability reporting on this repository:

1. Open the repository's **Security** tab.
2. Choose **Report a vulnerability**.
3. Describe the affected component, the steps to reproduce and the impact.

Private reporting is enabled for this repository, so the report stays visible only to the maintainers until a fix is ready. If the Security tab does not offer the form, open a minimal public issue that asks for a private channel **without** including exploit details, credentials or personal data.

Please include:

- the component (engine, Studio, Desktop, browser extension, CLI, Rust tools) and version or commit;
- what an attacker can do and what access they need;
- a minimal reproduction, if possible;
- any suggested fix.

## Scope

In scope:

- the engine (`kait_os_main/`), Studio (`kait_studio/`), Desktop (`kait_desktop/`), the browser extension (`kait_browser_extension/`), the CLI (`kait_cli/`) and the Rust tools (`kait_rust_tools/`);
- credential handling, the local browser connector channel, tool execution boundaries and the local HTTP/WebSocket surface.

Out of scope:

- vulnerabilities in third-party models, providers or services you connect to;
- issues that require an already-compromised machine or a deliberately modified local build;
- missing hardening that has no demonstrated impact.

## What to expect

Maintainers aim to acknowledge a report, confirm the issue and agree on a disclosure timeline with you. Please give a reasonable window for a fix before publishing details.

## Handling secrets

Never paste API keys, tokens, chat records or personal data into an issue, a pull request or a commit. KAIT keeps credentials on your machine; `.env*`, key files and runtime data are ignored by git. If a secret was committed by accident, rotate it first, then tell the maintainers privately.

## Supported versions

This is a source preview. Security fixes land on `main`; there are no long-term support branches yet.
