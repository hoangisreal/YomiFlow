//! Startup plumbing, updater error classification, and sidecar lifecycle tests without a window:
//! READY parsing, lossy pipe decoding, stderr ring buffer, HTTP health check, error classification,
//! InstallGuard unwind safety, and (on Unix) real child processes.

use std::collections::HashSet;
use std::io::{Cursor, Read, Write};
use std::net::TcpListener;
use std::sync::atomic::AtomicBool;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use super::*;

#[test]
fn new_token_returns_unique_64_char_lowercase_hex() {
    let mut seen = HashSet::new();
    for _ in 0..8 {
        let tok = new_token();
        assert_eq!(tok.len(), 64);
        assert!(
            tok.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')),
            "{tok}"
        );
        assert!(seen.insert(tok), "duplicate token generated");
    }
}

#[test]
fn parse_ready_takes_only_valid_u16_ready_lines() {
    assert_eq!(parse_ready("READY 4321"), Some(Ok(4321)));
    assert_eq!(parse_ready("READY  4321 "), Some(Ok(4321)));
    assert_eq!(parse_ready("READY 0"), Some(Ok(0)));
    assert_eq!(parse_ready("READY 65535"), Some(Ok(65535)));
    assert_eq!(parse_ready("INFO starting"), None);
    assert_eq!(parse_ready("READY"), None);
    assert_eq!(parse_ready(""), None);
    assert!(matches!(parse_ready("READY 65536"), Some(Err(_))));
    assert!(matches!(parse_ready("READY 99999"), Some(Err(_))));
    assert!(matches!(parse_ready("READY -1"), Some(Err(_))));
    assert!(matches!(parse_ready("READY "), Some(Err(_))));
    assert!(matches!(parse_ready("READY abc"), Some(Err(_))));
}

#[test]
fn lossy_lines_handles_empty_crlf_trailing_line_and_bad_utf8() {
    assert!(lossy_lines(Cursor::new(b"" as &[u8]))
        .collect::<Vec<_>>()
        .is_empty());
    assert_eq!(
        lossy_lines(Cursor::new(b"first\r\nsecond\n\xfe\xffthird" as &[u8])).collect::<Vec<_>>(),
        vec!["first", "second", "\u{fffd}\u{fffd}third"]
    );
}

#[test]
fn stderr_tail_keeps_the_last_lines() {
    let mut tail = StderrTail::default();
    assert!(tail.snapshot().is_empty());
    for i in 0..STDERR_TAIL_LINES + 5 {
        tail.push(format!("line {i}"));
    }
    let lines = tail.snapshot();
    assert_eq!(lines.len(), STDERR_TAIL_LINES);
    assert_eq!(lines.first().map(String::as_str), Some("line 5"));
    assert_eq!(
        lines.last(),
        Some(&format!("line {}", STDERR_TAIL_LINES + 4))
    );
}

#[test]
fn capture_stderr_survives_bad_utf8_and_signals_eof() {
    let tail = Arc::new(Mutex::new(StderrTail::default()));
    let done = capture_stderr(
        Cursor::new(b"ok\n\xff bad\r\nlast".to_vec()),
        Arc::clone(&tail),
    );
    // Disconnected = the reader hit EOF and kept nothing back.
    assert!(done.recv_timeout(Duration::from_secs(5)).is_err());
    assert_eq!(
        tail.lock().unwrap().snapshot(),
        ["ok", "\u{fffd} bad", "last"]
    );
}

#[test]
fn watch_stdout_reports_ready_errors_early_exit_and_drains_tail() {
    let ready = watch_stdout(Cursor::new(b"noise\nREADY 4321\nmore\n".to_vec()));
    assert_eq!(wait_ready(&ready, Duration::from_secs(5)), Ok(4321));

    let bad = watch_stdout(Cursor::new(b"READY notaport\n".to_vec()));
    let err = wait_ready(&bad, Duration::from_secs(5)).unwrap_err();
    assert!(err.contains("bad READY line"), "{err}");

    // No READY before EOF: the sidecar died, and that must not wait out READY_TIMEOUT.
    let early = watch_stdout(Cursor::new(b"noise\n".to_vec()));
    let err = wait_ready(&early, Duration::from_secs(5)).unwrap_err();
    assert!(err.contains("exited before reporting READY"), "{err}");

    // Channel stays open past timeout: wait_ready must report timeout promptly.
    let (_tx, rx) = mpsc::channel::<Result<u16, String>>();
    let err = wait_ready(&rx, Duration::from_millis(20)).unwrap_err();
    assert!(err.contains("did not report READY within"), "{err}");

    // Ensure watch_stdout continues draining stdout to EOF after READY arrives.
    struct TrackingReader {
        inner: Cursor<Vec<u8>>,
        eof_tx: Option<mpsc::Sender<()>>,
    }
    impl Read for TrackingReader {
        fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
            let n = self.inner.read(buf)?;
            if n == 0 {
                if let Some(tx) = self.eof_tx.take() {
                    let _ = tx.send(());
                }
            }
            Ok(n)
        }
    }
    let (eof_tx, eof_rx) = mpsc::channel();
    let mut payload = b"READY 5000\n".to_vec();
    for i in 0..200 {
        payload.extend_from_slice(format!("post-ready log line {i}\n").as_bytes());
    }
    let ready = watch_stdout(TrackingReader {
        inner: Cursor::new(payload),
        eof_tx: Some(eof_tx),
    });
    assert_eq!(wait_ready(&ready, Duration::from_secs(5)), Ok(5000));
    assert_eq!(eof_rx.recv_timeout(Duration::from_secs(5)), Ok(()));
}

#[test]
fn startup_error_appends_the_stderr_tail() {
    assert_eq!(startup_error("boom", &[]), "boom");
    let lines = ["a".to_owned(), "config error: x".to_owned()];
    assert_eq!(
        startup_error("boom", &lines),
        "boom\n--- sidecar stderr ---\na\nconfig error: x"
    );
}

#[test]
fn sidecar_wait_ready_blocks_until_finish_for_both_ok_and_err() {
    let err_state = Arc::new(Sidecar::default());
    let waiter = {
        let state = Arc::clone(&err_state);
        std::thread::spawn(move || state.wait_ready())
    };
    std::thread::sleep(Duration::from_millis(30));
    err_state.finish(Err("nope".into()));
    assert_eq!(waiter.join().unwrap(), Err("nope".into()));
    assert_eq!(err_state.wait_ready(), Err("nope".into()));

    let ok_state = Arc::new(Sidecar::default());
    let ok_waiter = {
        let state = Arc::clone(&ok_state);
        std::thread::spawn(move || state.wait_ready())
    };
    std::thread::sleep(Duration::from_millis(30));
    let expected = Ready {
        port: 8765,
        token: "abc".into(),
    };
    ok_state.finish(Ok(expected.clone()));
    assert_eq!(ok_waiter.join().unwrap(), Ok(expected.clone()));
    assert_eq!(ok_state.wait_ready(), Ok(expected));
}

fn read_http_request(stream: &mut TcpStream) -> String {
    let mut buf = Vec::new();
    let mut chunk = [0u8; 256];
    while !buf.windows(4).any(|w| w == b"\r\n\r\n") {
        let n = stream.read(&mut chunk).unwrap();
        if n == 0 {
            break;
        }
        buf.extend_from_slice(&chunk[..n]);
    }
    String::from_utf8_lossy(&buf).into_owned()
}

#[test]
fn health_check_validates_bearer_header_status_and_connect_errors() {
    // 1. 200 OK with verified request path and Bearer token.
    let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
    let port = listener.local_addr().unwrap().port();
    let server = std::thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        let text = read_http_request(&mut stream);
        stream
            .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            .unwrap();
        stream.flush().unwrap();
        let _ = stream.shutdown(std::net::Shutdown::Write);
        // Wait for the client to finish reading and close so macOS never sends TCP RST on drop.
        let mut drain = [0u8; 64];
        while stream.read(&mut drain).unwrap_or(0) > 0 {}
        text
    });
    assert_eq!(health_check(port, "secret-token-42"), Ok(()));
    let req_text = server.join().unwrap();
    assert!(
        req_text.starts_with("GET /api/v1/health HTTP/1.1\r\n"),
        "{req_text}"
    );
    assert!(
        req_text.contains("Authorization: Bearer secret-token-42\r\n"),
        "{req_text}"
    );

    // 2. Non-200 response returns a descriptive error with the status line.
    let bad_listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
    let bad_port = bad_listener.local_addr().unwrap().port();
    let bad_server = std::thread::spawn(move || {
        let (mut stream, _) = bad_listener.accept().unwrap();
        let _ = read_http_request(&mut stream);
        stream
            .write_all(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\n\r\n")
            .unwrap();
        stream.flush().unwrap();
        let _ = stream.shutdown(std::net::Shutdown::Write);
        let mut drain = [0u8; 64];
        while stream.read(&mut drain).unwrap_or(0) > 0 {}
    });
    let err = health_check(bad_port, "wrong").unwrap_err();
    bad_server.join().unwrap();
    assert!(err.contains("health check failed"), "{err}");
    assert!(err.contains("401"), "{err}");

    // 3. Closed loopback port fails with a connect error.
    let unused = TcpListener::bind(("127.0.0.1", 0)).unwrap();
    let closed_port = unused.local_addr().unwrap().port();
    drop(unused);
    let err = health_check(closed_port, "tok").unwrap_err();
    assert!(err.starts_with("connect:"), "{err}");
}

#[test]
fn install_guard_resets_flag_on_normal_drop_and_panic_unwind() {
    let flag = AtomicBool::new(true);
    {
        let _guard = InstallGuard(&flag);
        assert!(flag.load(Ordering::Acquire));
    }
    assert!(!flag.load(Ordering::Acquire));

    flag.store(true, Ordering::Release);
    let panicked = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        let _guard = InstallGuard(&flag);
        panic!("simulated install panic");
    }));
    assert!(panicked.is_err());
    assert!(!flag.load(Ordering::Acquire));
}

/// A child that reads the token, complains like `sidecar.py` on a bad config.toml, exits 2.
#[cfg(unix)]
#[test]
fn failed_start_reports_exit_status_and_stderr() {
    let mut cmd = Command::new("sh");
    cmd.args([
        "-c",
        "read t; echo 'config error: unknown key modle' >&2; exit 2",
    ]);
    let Launch {
        child,
        stdin,
        ready,
        stderr_done,
        tail,
    } = launch(cmd, "tok").unwrap();
    drop(stdin);
    let reason = wait_ready(&ready, Duration::from_secs(10)).unwrap_err();
    let err = failure(child, &reason, &stderr_done, &tail);
    assert!(
        err.starts_with("sidecar exited before reporting READY"),
        "{err}"
    );
    assert!(err.contains("exit status: 2"), "{err}");
    assert!(err.ends_with("config error: unknown key modle"), "{err}");
}

#[cfg(unix)]
#[test]
fn ready_child_hands_over_its_port() {
    let mut cmd = Command::new("sh");
    cmd.args([
        "-c",
        "read t; [ \"$t\" = tok ] && echo READY 4321; cat >/dev/null",
    ]);
    let Launch {
        mut child,
        stdin,
        ready,
        ..
    } = launch(cmd, "tok").unwrap();
    assert_eq!(wait_ready(&ready, Duration::from_secs(10)), Ok(4321));
    // Closing stdin is the shutdown signal, as in stop_sidecar.
    drop(stdin);
    assert!(child.wait().unwrap().success());
}

#[cfg(unix)]
#[test]
fn failure_kills_unresponsive_child_after_grace_period() {
    let mut cmd = Command::new("sh");
    cmd.args(["-c", "read t; echo 'stuck child' >&2; exec sleep 30"]);
    let Launch {
        child,
        stdin,
        ready,
        stderr_done,
        tail,
    } = launch(cmd, "tok").unwrap();
    drop(stdin);
    let reason = wait_ready(&ready, Duration::from_millis(50)).unwrap_err();
    let err = failure(child, &reason, &stderr_done, &tail);
    assert!(err.contains("did not report READY"), "{err}");
    assert!(err.contains("stuck child"), "{err}");
}

#[test]
fn launch_reports_missing_executable_cleanly() {
    let cmd = Command::new("/nonexistent/yomiflow-missing-sidecar-binary");
    let err = launch(cmd, "tok").err().expect("missing binary must fail");
    assert!(err.starts_with("cannot start sidecar:"), "{err}");
}

#[test]
fn only_installs_that_can_replace_themselves_offer_install() {
    // Full truth table for (portable, linux, appimage) -> installs_itself.
    for portable in [false, true] {
        for linux in [false, true] {
            for appimage in [false, true] {
                let expected = !portable && (!linux || appimage);
                assert_eq!(
                    installs_itself(portable, linux, appimage),
                    expected,
                    "portable={portable}, linux={linux}, appimage={appimage}"
                );
            }
        }
    }
}

#[test]
fn contains_os_error_respects_whole_token_boundaries_and_retries_later_matches() {
    assert!(contains_os_error("access denied (os error 5)", 5));
    assert!(contains_os_error("os error 28", 28));
    assert!(!contains_os_error("connection reset (os error 54)", 5));
    assert!(contains_os_error("connection reset (os error 54)", 54));
    // First occurrence is 54 (not 5), second occurrence is 5 -> must still match 5.
    assert!(contains_os_error(
        "first (os error 54) then (os error 5)",
        5
    ));
    assert!(!contains_os_error("no error code here", 5));
}

#[test]
fn contains_http_status_requires_context_and_word_boundaries() {
    assert!(contains_http_status("http 404 not found", &["404"]));
    assert!(contains_http_status(
        "unexpected status 503",
        &["500", "503"]
    ));
    assert!(!contains_http_status("read 404 bytes", &["404"]));
    assert!(!contains_http_status("http code 5001", &["500"]));
    assert!(!contains_http_status("status 1500", &["500"]));
    assert!(contains_http_status(
        "http 5001 then status 502",
        &["500", "502"]
    ));
}

#[test]
fn classify_update_error_maps_all_failure_categories() {
    let cases = [
        // disk_space
        ("No space left on device (os error 28)", "disk_space"),
        ("write failed: disk full", "disk_space"),
        ("There is not enough space on the disk (os error 112)", "disk_space"),
        ("io error (os error 112)", "disk_space"),
        // signature
        ("signature verification failed", "signature"),
        ("minisign: invalid sig", "signature"),
        ("bad pubkey format", "signature"),
        ("missing public key", "signature"),
        // permission
        ("Permission denied (os error 13)", "permission"),
        ("Access is denied. (os error 5)", "permission"),
        ("cannot write to read-only file system", "permission"),
        // offline
        ("error sending request for url (https://...)", "offline"),
        ("error sending request for url (https://example.com/500/latest.json)", "offline"),
        ("error sending request for url (https://status.example.com/500/latest.json)", "offline"),
        ("dns error: failed to lookup address", "offline"),
        ("connection refused", "offline"),
        ("connection reset by peer", "offline"),
        ("connection closed before message completed", "offline"),
        ("connection aborted", "offline"),
        ("failed to connect to host", "offline"),
        ("network is unreachable", "offline"),
        ("certificate verify failed", "offline"),
        ("TLS handshake eof", "offline"),
        ("operation timed out", "offline"),
        ("request timeout", "offline"),
        ("device is offline", "offline"),
        ("network path not found (os error 53)", "offline"),
        ("network error (os error 54)", "offline"),
        // not_found
        ("404 Not Found", "not_found"),
        ("HTTP status 404", "not_found"),
        // http
        ("HTTP status code 503", "http"),
        (
            "HTTP status server error (503 Service Unavailable) for url (https://example.com/releases/404/latest.json)",
            "http",
        ),
        ("HTTP 500 Internal Server Error", "http"),
        ("status 502 Bad Gateway", "http"),
        ("status 504 Gateway Timeout", "http"),
        ("unexpected status code 418", "http"),
        // unknown
        ("read 1500 bytes unexpectedly", "unknown"),
        ("something unexpected", "unknown"),
        ("", "unknown"),
    ];
    for (raw, expected) in cases {
        assert_eq!(classify_update_error(raw), expected, "input: {raw:?}");
    }
    // Priority: disk_space and signature beat generic offline/http wording.
    assert_eq!(
        classify_update_error("no space left while timeout occurred"),
        "disk_space"
    );
    assert_eq!(
        classify_update_error("invalid signature after HTTP 500"),
        "signature"
    );
    assert_eq!(
        coded_update_error("busy", "already running"),
        "UPDATE_ERR:busy:already running"
    );
    assert_eq!(
        format_update_error("minisign: invalid sig"),
        "UPDATE_ERR:signature:minisign: invalid sig"
    );
}
