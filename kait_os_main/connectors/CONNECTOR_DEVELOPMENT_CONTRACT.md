# Connector Development Contract (SSOT Guardrail)

## 1) Scope
- This contract applies to all connector changes under `kait_os_main/connectors/**` and connector auth/config flows.
- Code is SSOT. This document defines process and quality gates.

## 2) Mandatory Research Rule
- Before implementing provider-specific behavior, verify current official docs first.
- Use only official provider sources for auth/scope/redirect requirements.
- Record the exact URL(s) used for decisions in PR/commit notes.
- Do not implement assumptions based on memory when provider behavior is uncertain.

## 3) No-Hallucination Rule
- Never introduce fake API names, fake env keys, or imaginary endpoints.
- Every env key must map to a real provider requirement or an actual runtime contract.
- If uncertain, fail with explicit actionable error (what key is missing, where to set it).

## 4) OAuth / Redirect Invariants
- `redirect_uri` handling must be deterministic and explicit.
- If a provider requires exact redirect matching, preflight must block start when redirect is missing.
- Error messages must expose required keys (`*_CLIENT_ID`, `*_CLIENT_SECRET`, `*_OAUTH_REDIRECT_URI`, etc.).
- Do not silently seed incorrect redirect URIs that can cause repeated mismatch loops.
- Provider-specific OAuth behavior must be declared in connector manifest fields (policy flags/mappings), not hardcoded with `if connector_id == ...` in shared routers.

## 5) Handler / Architecture Rules
- Prefer existing protocol handlers (HTTP/MCP/REST/OAuth handlers) before creating new handlers.
- New handler creation is last resort and must include clear reason in code comments and tests.
- Keep single responsibility per file/section; do not pack unrelated logic in one module.

## 6) UX/Runtime Rules
- Connector auth failures must surface concrete next action (exact redirect URL/scope/key).
- Popup/OAuth flow must not rely on ambiguous generic errors.
- Connector status endpoints must never 500 on missing optional fields; return structured flags.

## 7) Test Gate (Required)
- Add/adjust contract tests for:
  - auth mode resolution
  - redirect URI resolution/preflight
  - credentials status schema stability
  - connector sync event emission
- Do not merge connector changes without passing connector-related tests.

## 8) Slack-Specific Baseline
- Slack OAuth requires exact redirect URL match.
- Keep Slack redirect URI configurable via `SLACK_OAUTH_REDIRECT_URI`.
- For Slack, do not proceed with OAuth start when redirect URI is unresolved.
- Use HTTPS redirect URI for Slack and register exactly the same value in Slack OAuth settings and user credentials.
- Recommended callback path for KAIT backend is `https://<YOUR_BACKEND_HOST>/api/v1/connectors/auth/universal-callback`.
