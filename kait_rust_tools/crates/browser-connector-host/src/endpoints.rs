//! The endpoint files KAIT's hub writes (`kait_os_main/services/browser/user_chrome_relay/endpoint_file.py`
//! is the writer and owns the format). The helper only reads them and forwards four display-safe
//! fields; nothing here is a secret - authenticating the hub is the control protocol's job.
//!
//! Layout: `<root>/endpoints/<install_id>.json`, at most 4096 bytes:
//! `{"schema":1,"install_id","ws","boot_id","pid","client_name","started_at","heartbeat_at"}`.
//! An entry is dropped when it is malformed, when its heartbeat is older than 90 seconds or more
//! than 60 seconds in the future (a crashed KAIT left it behind, or the clock is wrong), or when its
//! address is not `ws://127.0.0.1|localhost:<port>/connector`. The rules match `parse_endpoint`
//! and `EndpointRecord.fresh` in Python; `tests/fixtures/endpoint_vectors.json` pins both sides.
//! Where the two could differ on inputs the hub never writes, the helper is the stricter one.

use serde_json::{Map, Value, json};
use std::fs;
use std::io::{self, Read};
use std::path::{Path, PathBuf};

pub const ENDPOINT_SCHEMA: u64 = 1;
pub const MAX_ENDPOINT_FILE_BYTES: u64 = 4096;
pub const STALE_AFTER_S: i64 = 90;
pub const MAX_FUTURE_S: i64 = 60;
/// At most this many running KAIT installations are reported.
pub const MAX_ENDPOINTS: usize = 8;
pub const CONNECTOR_WS_PATH: &str = "/connector";
pub const MAX_WS_URL_CHARS: usize = 256;
pub const MAX_CLIENT_NAME_CHARS: usize = 40;

/// One running KAIT hub, as forwarded to the extension.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct Endpoint {
    pub install_id: String,
    pub ws: String,
    pub boot_id: String,
    pub client_name: String,
    pub heartbeat_at: u64,
}

impl Endpoint {
    /// What the extension receives. The heartbeat is not forwarded: the list changes only when a
    /// KAIT starts, stops or goes stale, so the helper stays quiet while nothing changes.
    pub fn to_message(&self) -> Value {
        json!({
            "install_id": self.install_id,
            "ws": self.ws,
            "boot_id": self.boot_id,
            "client_name": self.client_name,
        })
    }

    /// Fresh at `now` (Unix seconds): heartbeat at most 90 s old and at most 60 s in the future.
    pub fn fresh(&self, now: i64) -> bool {
        let age = i128::from(now) - i128::from(self.heartbeat_at);
        (-i128::from(MAX_FUTURE_S)..=i128::from(STALE_AFTER_S)).contains(&age)
            && valid_hub_ws_url(&self.ws)
    }
}

/// 22 characters of base64url (the ids the hub creates with `new_identifier()`).
pub fn is_identifier(value: &str) -> bool {
    value.len() == 22
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}

/// Loopback, explicit port, `/connector` and nothing else.
pub fn valid_hub_ws_url(value: &str) -> bool {
    if value.len() > MAX_WS_URL_CHARS || value.bytes().any(|b| b <= b' ' || b == 0x7f || b == b'\\')
    {
        return false;
    }
    let Some(scheme_end) = value.find("://") else {
        return false;
    };
    if !value[..scheme_end].eq_ignore_ascii_case("ws") {
        return false;
    }
    let mut rest = &value[scheme_end + 3..];
    // An empty query or fragment ("...?" / "...#") carries nothing; anything in them is refused.
    if let Some(hash) = rest.find('#') {
        if hash + 1 != rest.len() {
            return false;
        }
        rest = &rest[..hash];
    }
    if let Some(question) = rest.find('?') {
        if question + 1 != rest.len() {
            return false;
        }
        rest = &rest[..question];
    }
    let Some(slash) = rest.find('/') else {
        return false;
    };
    let (authority, path) = rest.split_at(slash);
    if path != CONNECTOR_WS_PATH || authority.contains('@') {
        return false;
    }
    let Some(colon) = authority.rfind(':') else {
        return false;
    };
    let (host, port) = (&authority[..colon], &authority[colon + 1..]);
    if !(host.eq_ignore_ascii_case("127.0.0.1") || host.eq_ignore_ascii_case("localhost")) {
        return false;
    }
    if port.is_empty() || port.len() > 5 || !port.bytes().all(|b| b.is_ascii_digit()) {
        return false;
    }
    matches!(port.parse::<u32>(), Ok(number) if (1..=65535).contains(&number))
}

fn non_negative_integer(document: &Map<String, Value>, key: &str) -> Option<u64> {
    match document.get(key) {
        Some(Value::Number(number)) => number.as_u64(),
        _ => None,
    }
}

fn text<'a>(document: &'a Map<String, Value>, key: &str) -> Option<&'a str> {
    document.get(key).and_then(Value::as_str)
}

/// One endpoint file, or None when it is oversized or malformed (freshness is checked separately).
pub fn parse_endpoint(data: &[u8]) -> Option<Endpoint> {
    if data.len() as u64 > MAX_ENDPOINT_FILE_BYTES {
        return None;
    }
    let document: Value = serde_json::from_slice(data).ok()?;
    let document = document.as_object()?;
    if !matches!(document.get("schema"), Some(Value::Number(n)) if n.as_u64() == Some(ENDPOINT_SCHEMA))
    {
        return None;
    }
    let install_id = text(document, "install_id").filter(|v| is_identifier(v))?;
    let boot_id = text(document, "boot_id").filter(|v| is_identifier(v))?;
    let ws = text(document, "ws").filter(|v| valid_hub_ws_url(v))?;
    let client_name = text(document, "client_name")?;
    let name_chars = client_name.chars().count();
    if name_chars == 0 || name_chars > MAX_CLIENT_NAME_CHARS {
        return None;
    }
    non_negative_integer(document, "pid")?;
    non_negative_integer(document, "started_at")?;
    let heartbeat_at = non_negative_integer(document, "heartbeat_at")?;
    Some(Endpoint {
        install_id: install_id.to_owned(),
        ws: ws.to_owned(),
        boot_id: boot_id.to_owned(),
        client_name: client_name.to_owned(),
        heartbeat_at,
    })
}

#[derive(Debug)]
pub enum ScanError {
    /// The folder exists but cannot be listed (permissions): automatic reconnect cannot work.
    Unreadable(io::Error),
}

fn read_capped(path: &Path) -> Option<Vec<u8>> {
    let file = fs::File::open(path).ok()?;
    let mut data = Vec::new();
    file.take(MAX_ENDPOINT_FILE_BYTES + 1)
        .read_to_end(&mut data)
        .ok()?;
    Some(data)
}

/// The fresh, valid endpoints in `directory`, sorted by installation, at most [`MAX_ENDPOINTS`].
///
/// A missing folder is not an error: no KAIT has run a hub for this user yet (or it cleaned up).
/// A file only counts under its own name (`<install_id>.json`); temporary files the hub writes
/// before moving them into place (`.<install_id>.<boot_id>.tmp`) never do.
pub fn scan(directory: &Path, now: i64) -> Result<Vec<Endpoint>, ScanError> {
    let entries = match fs::read_dir(directory) {
        Ok(entries) => entries,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(error) => return Err(ScanError::Unreadable(error)),
    };
    let mut found: Vec<Endpoint> = Vec::new();
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(name) = name.to_str() else {
            continue;
        };
        let Some(stem) = name.strip_suffix(".json") else {
            continue;
        };
        if !is_identifier(stem)
            || !entry
                .file_type()
                .map(|kind| kind.is_file())
                .unwrap_or(false)
        {
            continue;
        }
        let Some(data) = read_capped(&entry.path()) else {
            continue;
        };
        if let Some(endpoint) = parse_endpoint(&data)
            && endpoint.install_id == stem
            && endpoint.fresh(now)
        {
            found.push(endpoint);
        }
    }
    found.sort();
    found.dedup_by(|a, b| a.install_id == b.install_id);
    found.truncate(MAX_ENDPOINTS);
    Ok(found)
}

/// Where this helper finds the endpoint folder.
///
/// 1. Its own location: KAIT copies the helper to `<root>/host/<16 hex>/kait-browser-host.exe`
///    (content addressed), so a registered helper always watches the folder of the KAIT that
///    registered it - also a test registration in a throwaway root.
/// 2. `KAIT_BROWSER_CONNECTOR_DIR` (the same override the hub honours).
/// 3. The per-user default: `%LOCALAPPDATA%\KAIT\BrowserConnector` on Windows,
///    `~/Library/Application Support/KAIT/BrowserConnector` on macOS,
///    `${XDG_STATE_HOME:-~/.local/state}/kait/browser-connector` elsewhere.
pub fn connector_root(
    executable: Option<&Path>,
    env: &dyn Fn(&str) -> Option<String>,
) -> Option<PathBuf> {
    if let Some(root) = executable.and_then(root_from_executable) {
        return Some(root);
    }
    if let Some(value) = env("KAIT_BROWSER_CONNECTOR_DIR")
        .map(|v| v.trim().to_owned())
        .filter(|v| !v.is_empty())
    {
        return Some(PathBuf::from(value));
    }
    let home = env("USERPROFILE")
        .or_else(|| env("HOME"))
        .filter(|v| !v.is_empty())
        .map(PathBuf::from);
    if cfg!(windows) {
        let local = env("LOCALAPPDATA")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .or_else(|| home.map(|h| h.join("AppData").join("Local")))?;
        return Some(local.join("KAIT").join("BrowserConnector"));
    }
    if cfg!(target_os = "macos") {
        return Some(
            home?
                .join("Library")
                .join("Application Support")
                .join("KAIT")
                .join("BrowserConnector"),
        );
    }
    let state = env("XDG_STATE_HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .or_else(|| home.map(|h| h.join(".local").join("state")))?;
    Some(state.join("kait").join("browser-connector"))
}

/// `<root>/host/<16 lowercase hex>/<executable>` -> `<root>`, else None.
pub fn root_from_executable(executable: &Path) -> Option<PathBuf> {
    let version_dir = executable.parent()?;
    let digest = version_dir.file_name()?.to_str()?;
    if digest.len() != 16
        || !digest
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return None;
    }
    let host_dir = version_dir.parent()?;
    if host_dir.file_name()?.to_str()? != "host" {
        return None;
    }
    host_dir.parent().map(Path::to_path_buf)
}

pub fn endpoints_directory(root: &Path) -> PathBuf {
    root.join("endpoints")
}

#[cfg(test)]
mod tests {
    use super::*;

    const INSTALL: &str = "AAAAAAAAAAAAAAAAAAAAAA";
    const BOOT: &str = "BBBBBBBBBBBBBBBBBBBBBB";

    fn file(ws: &str, heartbeat: u64) -> String {
        format!(
            r#"{{"schema":1,"install_id":"{INSTALL}","ws":"{ws}","boot_id":"{BOOT}","pid":7,"client_name":"KAIT","started_at":1,"heartbeat_at":{heartbeat}}}"#
        )
    }

    #[test]
    fn the_hub_address_must_be_loopback_connector_with_a_port() {
        for good in [
            "ws://127.0.0.1:5/connector",
            "ws://localhost:65535/connector",
            "WS://LOCALHOST:80/connector",
        ] {
            assert!(valid_hub_ws_url(good), "{good}");
        }
        for bad in [
            "wss://127.0.0.1:5/connector",
            "http://127.0.0.1:5/connector",
            "ws://127.0.0.2:5/connector",
            "ws://example.com:5/connector",
            "ws://[::1]:5/connector",
            "ws://127.0.0.1/connector",
            "ws://127.0.0.1:0/connector",
            "ws://127.0.0.1:65536/connector",
            "ws://127.0.0.1:5/extension",
            "ws://127.0.0.1:5/connector/",
            "ws://127.0.0.1:5/connector?x=1",
            "ws://127.0.0.1:5/connector#x",
            "ws://user@127.0.0.1:5/connector",
            "ws://127.0.0.1:5 /connector",
        ] {
            assert!(!valid_hub_ws_url(bad), "{bad}");
        }
    }

    #[test]
    fn a_heartbeat_ages_out_after_90_seconds_and_may_lead_by_60() {
        let endpoint = parse_endpoint(file("ws://127.0.0.1:5/connector", 1000).as_bytes()).unwrap();
        assert!(endpoint.fresh(1090) && !endpoint.fresh(1091));
        assert!(endpoint.fresh(940) && !endpoint.fresh(939));
    }

    #[test]
    fn scan_reads_only_named_fresh_files_and_ignores_a_missing_folder() {
        let dir = std::env::temp_dir().join(format!("kait-host-scan-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        assert!(scan(&dir, 1000).unwrap().is_empty());
        fs::create_dir_all(&dir).unwrap();
        fs::write(
            dir.join(format!("{INSTALL}.json")),
            file("ws://127.0.0.1:5/connector", 1000),
        )
        .unwrap();
        // Same content under another name, a temporary file and a stale one: none of them count.
        fs::write(
            dir.join("CCCCCCCCCCCCCCCCCCCCCC.json"),
            file("ws://127.0.0.1:6/connector", 1000),
        )
        .unwrap();
        fs::write(
            dir.join(format!(".{INSTALL}.{BOOT}.tmp")),
            file("ws://127.0.0.1:7/connector", 1000),
        )
        .unwrap();
        let found = scan(&dir, 1000).unwrap();
        assert_eq!(found.len(), 1);
        assert_eq!(found[0].ws, "ws://127.0.0.1:5/connector");
        assert!(scan(&dir, 2000).unwrap().is_empty());
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn the_root_comes_from_the_content_addressed_copy() {
        let exe = Path::new(
            "C:/Users/x/AppData/Local/KAIT/BrowserConnector/host/0123456789abcdef/kait-browser-host.exe",
        );
        assert_eq!(
            root_from_executable(exe).unwrap(),
            Path::new("C:/Users/x/AppData/Local/KAIT/BrowserConnector")
        );
        assert!(
            root_from_executable(Path::new("C:/repo/target/release/kait-browser-host.exe"))
                .is_none()
        );
        assert!(
            root_from_executable(Path::new(
                "C:/x/host/0123456789ABCDEF/kait-browser-host.exe"
            ))
            .is_none()
        );
        let none = |_: &str| None;
        let from_exe = connector_root(Some(exe), &none).unwrap();
        assert!(from_exe.ends_with("BrowserConnector"));
        let env =
            |key: &str| (key == "KAIT_BROWSER_CONNECTOR_DIR").then(|| "D:/throwaway".to_owned());
        assert_eq!(
            connector_root(
                Some(Path::new("C:/repo/target/release/kait-browser-host.exe")),
                &env
            )
            .unwrap(),
            Path::new("D:/throwaway")
        );
        // The content-addressed location wins over the environment.
        assert_eq!(
            connector_root(Some(exe), &env).unwrap(),
            Path::new("C:/Users/x/AppData/Local/KAIT/BrowserConnector")
        );
    }
}
