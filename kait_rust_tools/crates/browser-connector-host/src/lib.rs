//! KAIT Browser Connector helper (`kait-browser-host.exe`), native messaging host
//! `com.kait.browser_connector`.
//!
//! Standard shape (Claude Code's `com.anthropic.claude_code_browser_extension`, OpenAI's
//! `com.openai.codexextension`): a local app and its browser extension find each other through a
//! native messaging host registered per user. This helper does exactly one thing: it tells the
//! extension where the KAIT hubs on this computer listen right now (the endpoint files the hub
//! writes), so the extension reconnects on its own after KAIT restarts - no page, no click. It
//! never reads or sends a secret, never talks to KAIT, and exits when the browser closes the port.
//!
//! KAIT registers it (HKCU only, `kait_os_main/services/browser/connector_host_registration.py`)
//! the first time the owner pairs a browser and repairs it at engine start while a pairing exists.

pub mod endpoints;
pub mod framing;
pub mod host;
