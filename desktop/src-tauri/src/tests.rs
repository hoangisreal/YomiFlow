//! Startup plumbing without a window: READY parsing, the stderr ring buffer, and (on Unix) a
//! real child that dies like a sidecar with a broken config.toml.

use std::io::Cursor;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use super::*;

#[test]
fn parse_ready_takes_only_the_ready_line() {
    assert_eq!(parse_ready("READY 4321"), Some(Ok(4321)));
    assert_eq!(parse_ready("READY  4321 "), Some(Ok(4321)));
    assert_eq!(parse_ready("INFO starting"), None);
    assert!(matches!(parse_ready("READY 99999"), Some(Err(_))));
}

#[test]
fn stderr_tail_keeps_the_last_lines() {
    let mut tail = StderrTail::default();
    for i in 0..STDERR_TAIL_LINES + 5 {
        tail.push(format!("line {i}"));
    }
    let lines = tail.snapshot();
    assert_eq!(lines.len(), STDERR_TAIL_LINES);
    assert_eq!(lines.first().map(String::as_str), Some("line 5"));
    assert_eq!(lines.last(), Some(&format!("line {}", STDERR_TAIL_LINES + 4)));
}

#[test]
fn capture_stderr_survives_bad_utf8_and_signals_eof() {
    let tail = Arc::new(Mutex::new(StderrTail::default()));
    let done = capture_stderr(Cursor::new(b"ok\n\xff bad\r\nlast".to_vec()), Arc::clone(&tail));
    // Disconnected = the reader hit EOF and kept nothing back.
    assert!(done.recv_timeout(Duration::from_secs(5)).is_err());
    assert_eq!(tail.lock().unwrap().snapshot(), ["ok", "\u{fffd} bad", "last"]);
}

#[test]
fn watch_stdout_reports_ready_or_early_exit() {
    let ready = watch_stdout(Cursor::new(b"noise\nREADY 4321\nmore\n".to_vec()));
    assert_eq!(wait_ready(&ready, Duration::from_secs(5)), Ok(4321));
    // No READY before EOF: the sidecar died, and that must not wait out READY_TIMEOUT.
    let ready = watch_stdout(Cursor::new(b"noise\n".to_vec()));
    let err = wait_ready(&ready, Duration::from_secs(5)).unwrap_err();
    assert!(err.contains("exited before reporting READY"), "{err}");
}

#[test]
fn startup_error_appends_the_stderr_tail() {
    assert_eq!(startup_error("boom", &[]), "boom");
    let lines = ["a".to_owned(), "config error: x".to_owned()];
    assert_eq!(startup_error("boom", &lines), "boom\n--- sidecar stderr ---\na\nconfig error: x");
}

#[test]
fn sidecar_wait_ready_blocks_until_finish() {
    let state = Arc::new(Sidecar::default());
    let waiter = {
        let state = Arc::clone(&state);
        std::thread::spawn(move || state.wait_ready())
    };
    std::thread::sleep(Duration::from_millis(50));
    state.finish(Err("nope".into()));
    assert_eq!(waiter.join().unwrap(), Err("nope".into()));
    assert_eq!(state.wait_ready(), Err("nope".into()));
}

/// A child that reads the token, complains like `sidecar.py` on a bad config.toml, exits 2.
#[cfg(unix)]
#[test]
fn failed_start_reports_exit_status_and_stderr() {
    let mut cmd = Command::new("sh");
    cmd.args(["-c", "read t; echo 'config error: unknown key modle' >&2; exit 2"]);
    let Launch { child, stdin, ready, stderr_done, tail } = launch(cmd, "tok").unwrap();
    drop(stdin);
    let reason = wait_ready(&ready, Duration::from_secs(10)).unwrap_err();
    let err = failure(child, &reason, &stderr_done, &tail);
    assert!(err.starts_with("sidecar exited before reporting READY"), "{err}");
    assert!(err.contains("exit status: 2"), "{err}");
    assert!(err.ends_with("config error: unknown key modle"), "{err}");
}

#[cfg(unix)]
#[test]
fn ready_child_hands_over_its_port() {
    let mut cmd = Command::new("sh");
    cmd.args(["-c", "read t; [ \"$t\" = tok ] && echo READY 4321; cat >/dev/null"]);
    let Launch { mut child, stdin, ready, .. } = launch(cmd, "tok").unwrap();
    assert_eq!(wait_ready(&ready, Duration::from_secs(10)), Ok(4321));
    // Closing stdin is the shutdown signal, as in stop_sidecar.
    drop(stdin);
    assert!(child.wait().unwrap().success());
}


#[test]
fn only_installs_that_can_replace_themselves_offer_install() {
    // (portable zip, Linux, running as an AppImage) → installs itself
    assert!(installs_itself(false, false, false)); // Windows installer, macOS app
    assert!(!installs_itself(true, false, false)); // Windows portable zip
    assert!(installs_itself(false, true, true)); // Linux AppImage ($APPIMAGE set)
    assert!(!installs_itself(false, true, false)); // Linux .deb: no updater entry for it
}

#[test]
fn classify_update_error_maps_common_failures() {
    assert_eq!(classify_update_error("error sending request for url (https://...)"), "offline");
    assert_eq!(classify_update_error("dns error: failed to lookup address"), "offline");
    assert_eq!(classify_update_error("operation timed out"), "offline");
    assert_eq!(classify_update_error("certificate verify failed"), "offline");
    assert_eq!(classify_update_error("network error (os error 54)"), "offline");
    assert_eq!(classify_update_error("network path not found (os error 53)"), "offline");
    assert_eq!(classify_update_error("signature verification failed"), "signature");
    assert_eq!(classify_update_error("minisign: invalid sig"), "signature");
    assert_eq!(classify_update_error("No space left on device (os error 28)"), "disk_space");
    assert_eq!(classify_update_error("Permission denied (os error 13)"), "permission");
    assert_eq!(classify_update_error("Access is denied. (os error 5)"), "permission");
    assert_eq!(classify_update_error("HTTP status code 503"), "http");
    assert_eq!(classify_update_error("404 Not Found"), "not_found");
    assert_eq!(classify_update_error("read 1500 bytes unexpectedly"), "unknown");
    assert_eq!(classify_update_error("something unexpected"), "unknown");
    assert_eq!(
        format_update_error("minisign: invalid sig"),
        "UPDATE_ERR:signature:minisign: invalid sig"
    );
}
