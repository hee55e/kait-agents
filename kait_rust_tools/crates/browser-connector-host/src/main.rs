//! `kait-browser-host.exe`: started by Chrome/Edge for `chrome.runtime.connectNative` /
//! `sendNativeMessage` (the browser passes the caller's origin and, on Windows,
//! `--parent-window=<hwnd>`; neither is needed here - the browser already checked
//! `allowed_origins`). stdin/stdout carry the framed messages; nothing else is printed.

use browser_connector_host::endpoints::connector_root;
use browser_connector_host::framing::{FrameError, read_frame, write_frame};
use browser_connector_host::host::{Host, SCAN_INTERVAL_MS, error, parse_request};
use serde_json::Value;
use std::io::{self, Write};
use std::process::ExitCode;
use std::sync::mpsc::{self, RecvTimeoutError};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

enum Event {
    Request(Vec<u8>),
    Closed(FrameError),
}

fn now_s() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

fn send(out: &mut impl Write, messages: Vec<Value>) -> io::Result<()> {
    for message in messages {
        write_frame(out, message.to_string().as_bytes())?;
    }
    Ok(())
}

fn main() -> ExitCode {
    let executable = std::env::current_exe().ok();
    let env = |key: &str| std::env::var(key).ok();
    let root = connector_root(executable.as_deref(), &env);

    let (sender, events) = mpsc::channel::<Event>();
    thread::spawn(move || {
        let stdin = io::stdin();
        let mut input = stdin.lock();
        loop {
            match read_frame(&mut input) {
                Ok(frame) => {
                    if sender.send(Event::Request(frame)).is_err() {
                        return;
                    }
                }
                Err(reason) => {
                    let _ = sender.send(Event::Closed(reason));
                    return;
                }
            }
        }
    });

    let stdout = io::stdout();
    let mut out = stdout.lock();
    let Some(root) = root else {
        // No per-user folder can be named on this system: say so, then end (the extension shows
        // automatic reconnect as not working).
        let _ = send(&mut out, vec![error("endpoints_dir_unreadable")]);
        return ExitCode::from(2);
    };
    let mut host = Host::new(&root);
    loop {
        let outgoing = match events.recv_timeout(Duration::from_millis(SCAN_INTERVAL_MS)) {
            Ok(Event::Request(frame)) => host.on_request(parse_request(&frame), now_s()),
            Ok(Event::Closed(FrameError::Eof)) | Err(RecvTimeoutError::Disconnected) => {
                return ExitCode::SUCCESS;
            }
            Ok(Event::Closed(_)) => return ExitCode::from(1),
            Err(RecvTimeoutError::Timeout) => host.on_tick(now_s()),
        };
        if send(&mut out, outgoing).is_err() {
            // The browser closed its end.
            return ExitCode::SUCCESS;
        }
    }
}
