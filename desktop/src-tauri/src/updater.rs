//! App updates: check, download, install, and the stable error codes the page translates.

use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_updater::{Update, Updater, UpdaterExt};

use crate::sidecar::stop_sidecar;

#[derive(serde::Serialize)]
pub(crate) struct UpdateInfo {
    /// False until a release build carries the signing public key and an endpoint.
    enabled: bool,
    /// Portable zip (Windows): it cannot install itself, the page offers a download link.
    portable: bool,
    /// Cannot install an update itself (the portable zip, or a Linux .deb): the page says a
    /// new version exists and links to the releases page instead of offering to install.
    manual: bool,
    current: String,
    /// Newer version on offer, if any.
    version: Option<String>,
    notes: Option<String>,
    date: Option<String>,
}

fn updater_enabled(app: &AppHandle) -> bool {
    let Some(cfg) = app.config().plugins.0.get("updater") else {
        return false;
    };
    let has_key = cfg["pubkey"].as_str().is_some_and(|k| !k.trim().is_empty());
    let has_endpoint = cfg["endpoints"].as_array().is_some_and(|e| !e.is_empty());
    has_key && has_endpoint
}

/// The release workflow drops a `portable` marker next to the exe in the Windows zip.
fn is_portable() -> bool {
    std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(|dir| dir.join("portable").is_file()))
        .unwrap_or(false)
}

/// Whether this copy can replace itself with an update. The portable zip cannot (it would
/// install a second copy). On Linux only the AppImage can: latest.json has no .deb entry, and
/// installing the AppImage over a .deb install would leave the package behind.
fn installs_itself(portable: bool, linux: bool, appimage: bool) -> bool {
    !portable && (!linux || appimage)
}

fn can_self_install() -> bool {
    // The AppImage runtime sets $APPIMAGE to the image's path; a .deb install never has it.
    let appimage = std::env::var_os("APPIMAGE").is_some_and(|p| !p.is_empty());
    installs_itself(is_portable(), cfg!(target_os = "linux"), appimage)
}

#[derive(Clone, serde::Serialize)]
struct UpdateProgress {
    /// "downloading" while chunks arrive, "installing" once verification/install starts.
    stage: &'static str,
    downloaded: u64,
    total: Option<u64>,
}

/// Keeps the last `Update` returned by `update_check` so `update_install` does not hit the
/// network with a second `.check()` call, and guards against concurrent `update_install` calls.
#[derive(Default)]
pub(crate) struct CachedUpdate {
    update: Mutex<Option<Update>>,
    installing: AtomicBool,
}

struct InstallGuard<'a>(&'a AtomicBool);

impl Drop for InstallGuard<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

/// Checks for `"os error <code>"` as a whole token (so `"os error 54"` never matches code 5).
fn contains_os_error(s: &str, code: u32) -> bool {
    let needle = format!("os error {code}");
    let mut start = 0;
    while let Some(pos) = s[start..].find(&needle) {
        let end = start + pos + needle.len();
        let next = s[end..].chars().next();
        if !next.is_some_and(|c| c.is_ascii_digit()) {
            return true;
        }
        start = end;
    }
    false
}

/// Removes `http://...` and `https://...` URLs so hostnames like `status.example.com` or path
/// segments like `/404/` never fool HTTP status classification.
fn strip_urls(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut rest = s;
    while let Some(pos) = rest
        .find("http://")
        .into_iter()
        .chain(rest.find("https://"))
        .min()
    {
        out.push_str(&rest[..pos]);
        let after = &rest[pos..];
        let end = after
            .find(|c: char| c.is_whitespace() || matches!(c, ')' | '"' | '\'' | ']' | '>'))
            .unwrap_or(after.len());
        rest = &after[end..];
    }
    out.push_str(rest);
    out
}

/// Checks for a 3-digit HTTP status code token when preceded by HTTP/status context
/// (ignoring `http(s)://` URLs that happen to contain `"status"` or digits like `/404/`).
fn contains_http_status(s: &str, codes: &[&str]) -> bool {
    let clean = strip_urls(s);
    let has_http_ctx =
        clean.contains("status") || clean.contains("http ") || clean.contains("http/");
    if !has_http_ctx {
        return false;
    }
    codes.iter().any(|code| {
        let mut start = 0;
        while let Some(pos) = clean[start..].find(code) {
            let abs = start + pos;
            let end = abs + code.len();
            let before_ok = clean[..abs]
                .chars()
                .next_back()
                .is_none_or(|c| !c.is_ascii_digit());
            let after_ok = clean[end..]
                .chars()
                .next()
                .is_none_or(|c| !c.is_ascii_digit());
            if before_ok && after_ok {
                return true;
            }
            start = end;
        }
        false
    })
}

/// Maps raw updater/network/minisign/io error strings to stable codes so the UI can show
/// localized messages instead of raw Rust errors.
fn classify_update_error(raw: &str) -> &'static str {
    let s = raw.to_ascii_lowercase();
    if s.contains("no space left")
        || s.contains("disk full")
        || s.contains("not enough space")
        || contains_os_error(&s, 28)
        || contains_os_error(&s, 112)
    {
        "disk_space"
    } else if s.contains("signature")
        || s.contains("minisign")
        || s.contains("invalid sig")
        || s.contains("pubkey")
        || s.contains("public key")
    {
        "signature"
    } else if s.contains("permission denied")
        || s.contains("access is denied")
        || s.contains("read-only")
        || contains_os_error(&s, 13)
        || contains_os_error(&s, 5)
    {
        "permission"
    } else if s.contains("404 not found") || contains_http_status(&s, &["404"]) {
        "not_found"
    } else if contains_http_status(&s, &["500", "502", "503", "504"]) || s.contains("status code") {
        "http"
    } else if s.contains("error sending request")
        || s.contains("failed to lookup")
        || s.contains("dns error")
        || s.contains("connection refused")
        || s.contains("connection reset")
        || s.contains("connection closed")
        || s.contains("connection aborted")
        || s.contains("failed to connect")
        || s.contains("network is unreachable")
        || s.contains("certificate verify")
        || s.contains("tls")
        || s.contains("timed out")
        || s.contains("timeout")
        || s.contains("offline")
        || contains_os_error(&s, 53)
        || contains_os_error(&s, 54)
    {
        "offline"
    } else {
        "unknown"
    }
}

fn coded_update_error(code: &str, detail: impl ToString) -> String {
    format!("UPDATE_ERR:{code}:{}", detail.to_string())
}

fn format_update_error(raw: impl ToString) -> String {
    let text = raw.to_string();
    coded_update_error(classify_update_error(&text), text)
}

fn build_updater(app: &AppHandle) -> Result<Updater, String> {
    let handle = app.clone();
    app.updater_builder()
        // Windows runs the installer and exits right after: free the sidecar's files first.
        // This replaces the plugin's default hook, so do its cleanup too.
        .on_before_exit(move || {
            stop_sidecar(&handle);
            handle.cleanup_before_exit();
        })
        .build()
        .map_err(format_update_error)
}

fn base_update_info(app: &AppHandle) -> UpdateInfo {
    UpdateInfo {
        enabled: updater_enabled(app),
        portable: is_portable(),
        manual: !can_self_install(),
        current: app.package_info().version.to_string(),
        version: None,
        notes: None,
        date: None,
    }
}

/// Local-only metadata (current version, portable/manual flags) with no network call.
#[tauri::command]
pub(crate) fn update_status(app: AppHandle) -> UpdateInfo {
    base_update_info(&app)
}

#[tauri::command]
pub(crate) async fn update_check(app: AppHandle) -> Result<UpdateInfo, String> {
    let mut info = base_update_info(&app);
    if !info.enabled {
        return Ok(info);
    }
    let update = build_updater(&app)?
        .check()
        .await
        .map_err(format_update_error)?;
    let cached = app.state::<CachedUpdate>();
    if let Some(u) = update {
        info.version = Some(u.version.clone());
        info.notes = u.body.clone();
        info.date = u.date.map(|d| d.to_string());
        *cached.update.lock().unwrap() = Some(u);
    } else {
        *cached.update.lock().unwrap() = None;
    }
    Ok(info)
}

/// Download, verify (minisign) and install the newer release, then restart. Only on the
/// user's click: the page asks first, nothing installs in the background.
#[tauri::command]
pub(crate) async fn update_install(app: AppHandle) -> Result<(), String> {
    if !updater_enabled(&app) || !can_self_install() {
        return Err(coded_update_error(
            "unsupported",
            "self-install is unavailable for this build",
        ));
    }
    let state = app.state::<CachedUpdate>();
    if state
        .installing
        .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
        .is_err()
    {
        return Err(coded_update_error(
            "busy",
            "update install already in progress",
        ));
    }
    let _guard = InstallGuard(&state.installing);
    let cached = state.update.lock().unwrap().take();
    let update = match cached {
        Some(u) => u,
        None => build_updater(&app)?
            .check()
            .await
            .map_err(format_update_error)?
            .ok_or_else(|| coded_update_error("no_update", "no newer version available"))?,
    };
    let downloaded = Arc::new(AtomicU64::new(0));
    let total_seen = Arc::new(AtomicU64::new(0));
    let downloaded_cb = Arc::clone(&downloaded);
    let total_cb = Arc::clone(&total_seen);
    let app_chunk = app.clone();
    let app_done = app.clone();
    let mut last_emit: Option<Instant> = None;
    let result = update
        .download_and_install(
            move |chunk_len, content_len| {
                let done =
                    downloaded_cb.fetch_add(chunk_len as u64, Ordering::Relaxed) + chunk_len as u64;
                if let Some(t) = content_len {
                    total_cb.store(t, Ordering::Relaxed);
                }
                let finished = content_len.is_some_and(|t| done >= t);
                if finished || last_emit.is_none_or(|t| t.elapsed() >= Duration::from_millis(80)) {
                    last_emit = Some(Instant::now());
                    let _ = app_chunk.emit(
                        "update-progress",
                        UpdateProgress {
                            stage: "downloading",
                            downloaded: done,
                            total: content_len,
                        },
                    );
                }
            },
            move || {
                let total_raw = total_seen.load(Ordering::Relaxed);
                let _ = app_done.emit(
                    "update-progress",
                    UpdateProgress {
                        stage: "installing",
                        downloaded: downloaded.load(Ordering::Relaxed),
                        total: (total_raw > 0).then_some(total_raw),
                    },
                );
            },
        )
        .await;
    if let Err(e) = result {
        // Only restore if no newer check wrote to the slot while downloading.
        let mut slot = state.update.lock().unwrap();
        if slot.is_none() {
            *slot = Some(update);
        }
        return Err(format_update_error(e));
    }
    stop_sidecar(&app);
    app.restart();
}

#[cfg(test)]
mod tests;
