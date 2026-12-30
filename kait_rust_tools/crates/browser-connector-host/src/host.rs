//! The helper's side of native protocol 1 (`kait_browser_extension/src/connector.js` `NativeHost`
//! is the other side; `connector_protocol.js` `NATIVE_PROTOCOL_VERSION` is the shared number).
//!
//! extension -> helper: `{"type":"watch","protocol":1}` (a long-lived `connectNative` port) or
//! `{"type":"ping","protocol":1}`.
//! helper -> extension: `hello{protocol, host_version}` once per watch, then
//! `endpoints{endpoints:[{install_id, ws, boot_id, client_name}]}` at once and whenever the list
//! changes (the folder is looked at every 500 ms); `pong{protocol, host_version}` per ping;
//! `error{code}` for `protocol_unsupported` and `endpoints_dir_unreadable`. Unknown request types
//! are ignored so a newer extension can probe an older helper.
//!
//! The helper never reads, holds or forwards a secret: endpoint files carry an address and a boot
//! id, and the extension authenticates KAIT itself (KAIT proves the pairing key first).

use crate::endpoints::{self, Endpoint, ScanError};
use serde_json::{Value, json};
use std::collections::BTreeSet;
use std::path::{Path, PathBuf};

pub const PROTOCOL_VERSION: u64 = 1;
pub const HOST_VERSION: &str = env!("CARGO_PKG_VERSION");
pub const SCAN_INTERVAL_MS: u64 = 500;

#[derive(Debug, PartialEq, Eq)]
pub enum Request {
    Watch,
    Ping,
    /// A known request for a protocol this helper does not speak.
    Unsupported,
    /// Not JSON, not an object, or an unknown type: ignored.
    Ignored,
}

pub fn parse_request(data: &[u8]) -> Request {
    let Ok(Value::Object(document)) = serde_json::from_slice::<Value>(data) else {
        return Request::Ignored;
    };
    let protocol = document.get("protocol").and_then(Value::as_u64);
    let request = match document.get("type").and_then(Value::as_str) {
        Some("watch") => Request::Watch,
        Some("ping") => Request::Ping,
        _ => return Request::Ignored,
    };
    if protocol != Some(PROTOCOL_VERSION) {
        return Request::Unsupported;
    }
    request
}

pub fn hello() -> Value {
    json!({"type": "hello", "protocol": PROTOCOL_VERSION, "host_version": HOST_VERSION})
}

pub fn pong() -> Value {
    json!({"type": "pong", "protocol": PROTOCOL_VERSION, "host_version": HOST_VERSION})
}

pub fn error(code: &str) -> Value {
    json!({"type": "error", "code": code})
}

pub fn endpoints_message(list: &[Endpoint]) -> Value {
    json!({"type": "endpoints", "endpoints": list.iter().map(Endpoint::to_message).collect::<Vec<_>>()})
}

/// What the folder says now: the endpoints, or that the folder cannot be read.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum View {
    Endpoints(Vec<Endpoint>),
    Unreadable,
}

/// The state of one helper process (one port from the extension).
pub struct Host {
    endpoints_dir: PathBuf,
    watching: bool,
    last: Option<View>,
    last_sent: Option<Value>,
    /// Installations reported last time that the previous look did not see (held once).
    missing_once: BTreeSet<String>,
}

impl Host {
    pub fn new(root: &Path) -> Self {
        Host {
            endpoints_dir: endpoints::endpoints_directory(root),
            watching: false,
            last: None,
            last_sent: None,
            missing_once: BTreeSet::new(),
        }
    }

    pub fn endpoints_dir(&self) -> &Path {
        &self.endpoints_dir
    }

    /// The folder now, with one rule on top: an endpoint that was reported is reported gone only
    /// when two looks in a row miss it. On Windows the hub's heartbeat rewrite (`os.replace`) can
    /// leave the file unopenable for an instant; without this the extension would see KAIT vanish
    /// and come back every 30 seconds. A new or changed endpoint is reported at once.
    fn look(&mut self, now: i64) -> View {
        let mut current = match endpoints::scan(&self.endpoints_dir, now) {
            Ok(list) => list,
            Err(ScanError::Unreadable(_)) => {
                self.missing_once.clear();
                return View::Unreadable;
            }
        };
        let mut still_missing = BTreeSet::new();
        if let Some(View::Endpoints(previous)) = &self.last {
            for endpoint in previous {
                let seen = current
                    .iter()
                    .any(|item| item.install_id == endpoint.install_id);
                if !seen && !self.missing_once.contains(&endpoint.install_id) {
                    still_missing.insert(endpoint.install_id.clone());
                    current.push(endpoint.clone());
                }
            }
        }
        self.missing_once = still_missing;
        current.sort();
        current.truncate(endpoints::MAX_ENDPOINTS);
        View::Endpoints(current)
    }

    /// Compared as sent, so a heartbeat rewrite (which is not forwarded) is not a change.
    fn report(&mut self, view: View, force: bool) -> Vec<Value> {
        let message = match &view {
            View::Endpoints(list) => endpoints_message(list),
            View::Unreadable => error("endpoints_dir_unreadable"),
        };
        self.last = Some(view);
        if !force && self.last_sent.as_ref() == Some(&message) {
            return Vec::new();
        }
        self.last_sent = Some(message.clone());
        vec![message]
    }

    /// Answer one request; `now` is Unix seconds.
    pub fn on_request(&mut self, request: Request, now: i64) -> Vec<Value> {
        match request {
            Request::Ping => vec![pong()],
            Request::Unsupported => vec![error("protocol_unsupported")],
            Request::Ignored => Vec::new(),
            Request::Watch => {
                let first = !self.watching;
                self.watching = true;
                let mut out = if first { vec![hello()] } else { Vec::new() };
                // A (repeated) watch always gets the current list, even when it did not change.
                let view = self.look(now);
                out.extend(self.report(view, true));
                out
            }
        }
    }

    /// The periodic look at the folder: a message only when something changed.
    pub fn on_tick(&mut self, now: i64) -> Vec<Value> {
        if !self.watching {
            return Vec::new();
        }
        let view = self.look(now);
        self.report(view, false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requests_are_matched_by_type_and_protocol() {
        assert_eq!(
            parse_request(br#"{"type":"watch","protocol":1}"#),
            Request::Watch
        );
        assert_eq!(
            parse_request(br#"{"type":"ping","protocol":1}"#),
            Request::Ping
        );
        assert_eq!(
            parse_request(br#"{"type":"ping","protocol":2}"#),
            Request::Unsupported
        );
        assert_eq!(parse_request(br#"{"type":"ping"}"#), Request::Unsupported);
        assert_eq!(
            parse_request(br#"{"type":"secret","protocol":1}"#),
            Request::Ignored
        );
        assert_eq!(parse_request(b"not json"), Request::Ignored);
        assert_eq!(parse_request(b"[1]"), Request::Ignored);
    }

    #[test]
    fn watch_says_hello_once_and_ticks_report_only_changes() {
        let root = std::env::temp_dir().join(format!("kait-host-state-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let mut host = Host::new(&root);
        assert!(
            host.on_tick(1000).is_empty(),
            "nothing is sent before a watch"
        );
        let first = host.on_request(Request::Watch, 1000);
        assert_eq!(first.len(), 2);
        assert_eq!(first[0]["type"], "hello");
        assert_eq!(first[1], json!({"type": "endpoints", "endpoints": []}));
        assert!(host.on_tick(1000).is_empty());
        std::fs::create_dir_all(host.endpoints_dir()).unwrap();
        let body = r#"{"schema":1,"install_id":"AAAAAAAAAAAAAAAAAAAAAA","ws":"ws://127.0.0.1:9/connector","boot_id":"BBBBBBBBBBBBBBBBBBBBBB","pid":1,"client_name":"KAIT","started_at":1000,"heartbeat_at":1000}"#;
        std::fs::write(
            host.endpoints_dir().join("AAAAAAAAAAAAAAAAAAAAAA.json"),
            body,
        )
        .unwrap();
        let changed = host.on_tick(1001);
        assert_eq!(changed.len(), 1);
        assert_eq!(
            changed[0]["endpoints"][0]["ws"],
            "ws://127.0.0.1:9/connector"
        );
        assert!(changed[0]["endpoints"][0].get("heartbeat_at").is_none());
        assert!(
            host.on_tick(1030).is_empty(),
            "a heartbeat alone is not a change"
        );
        let again = host.on_request(Request::Watch, 1030);
        assert_eq!(
            again.len(),
            1,
            "a second watch gets the list again but no second hello"
        );
        // The file is unreadable for one look (the hub replacing it): nothing is reported.
        let path = host.endpoints_dir().join("AAAAAAAAAAAAAAAAAAAAAA.json");
        std::fs::remove_file(&path).unwrap();
        assert!(
            host.on_tick(1031).is_empty(),
            "one missed look is not KAIT stopping"
        );
        std::fs::write(&path, body).unwrap();
        assert!(host.on_tick(1032).is_empty());
        // Stale for two looks in a row: gone.
        assert!(host.on_tick(1200).is_empty());
        let stale = host.on_tick(1200);
        assert_eq!(stale, vec![json!({"type": "endpoints", "endpoints": []})]);
        assert!(host.on_tick(1201).is_empty());
        assert_eq!(host.on_request(Request::Ping, 1200)[0]["type"], "pong");
        std::fs::remove_dir_all(&root).unwrap();
    }
}
