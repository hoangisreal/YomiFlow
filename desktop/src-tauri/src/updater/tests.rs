//! Error classification, who may install itself, and InstallGuard's unwind safety.

use super::*;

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
