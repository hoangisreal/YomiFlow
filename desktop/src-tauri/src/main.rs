// Release builds on Windows: no console window behind the app.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

//! YomiFlow desktop shell (docs/adr/0011-local-api-and-sidecar.md).
//!
//! Owns the Python sidecar: picks a random token, hands it over on the child's stdin (never
//! argv, which other local users can read), waits for `READY <port>`, then gives port+token to
//! the WebView. Shutdown closes the child's stdin, which makes the sidecar exit; if the shell
//! crashes, the OS closes the pipe for us, so the sidecar never outlives the shell.
//!
//! Startup never blocks the window: Tauri runs `setup` on the event loop after the window
//! exists and panics if it fails, so waiting for READY there froze the window for up to
//! READY_TIMEOUT and a sidecar that died (bad config.toml) closed the app without a word. A
//! thread waits instead; `sidecar_info` hands the page either port+token or the reason, with
//! the sidecar's last stderr lines.

use std::collections::VecDeque;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use tauri::{AppHandle, Emitter, Manager, RunEvent};
use tauri_plugin_notification::NotificationExt;
use tauri_plugin_updater::{Update, Updater, UpdaterExt};

const READY_TIMEOUT: Duration = Duration::from_secs(60);
const SHUTDOWN_GRACE: Duration = Duration::from_secs(5);
/// How long a sidecar that failed to start gets to exit by itself before it is killed.
const FAILED_EXIT_GRACE: Duration = Duration::from_secs(1);
/// After the child is gone its stderr reaches EOF almost at once; bounded in case a
/// grandchild still holds the pipe.
const STDERR_FLUSH_WAIT: Duration = Duration::from_secs(2);
/// Enough for a Python traceback's tail or a `config error:` line, short enough for the page.
const STDERR_TAIL_LINES: usize = 20;

/// Port and token once the sidecar passed its health check.
#[derive(Clone, Debug, PartialEq)]
struct Ready {
    port: u16,
    token: String,
}

#[derive(Default)]
struct Sidecar {
    child: Mutex<Option<Child>>,
    stdin: Mutex<Option<ChildStdin>>,
    /// None while starting; set exactly once by the startup thread.
    startup: Mutex<Option<Result<Ready, String>>>,
    started: Condvar,
}

impl Sidecar {
    fn finish(&self, outcome: Result<Ready, String>) {
        *self.startup.lock().unwrap() = Some(outcome);
        self.started.notify_all();
    }

    /// Blocks until startup ended. Bounded: the startup thread always calls `finish` within
    /// READY_TIMEOUT plus the health check and the failure cleanup.
    fn wait_ready(&self) -> Result<Ready, String> {
        let guard = self.startup.lock().unwrap();
        let guard = self.started.wait_while(guard, |s| s.is_none()).unwrap();
        guard
            .clone()
            .expect("wait_while returned before startup finished")
    }
}

#[derive(serde::Serialize)]
struct SidecarInfo {
    port: u16,
    token: String,
    /// Set by CI: the page runs its self-test and reports through `smoke_done`.
    smoke: Option<String>,
}

/// Waits for the sidecar, then hands port+token to the page; on failure the error is the
/// reason plus the sidecar's last stderr lines, for the page to show.
#[tauri::command]
async fn sidecar_info(app: AppHandle) -> Result<SidecarInfo, String> {
    // Async + spawn_blocking: a sync command runs on the main thread, and waiting there would
    // freeze the window exactly as the old blocking setup did.
    let ready = tauri::async_runtime::spawn_blocking(move || app.state::<Sidecar>().wait_ready())
        .await
        .map_err(|e| e.to_string())??;
    Ok(SidecarInfo {
        port: ready.port,
        token: ready.token,
        smoke: std::env::var("YOMIFLOW_SMOKE").ok(),
    })
}

#[tauri::command]
fn smoke_done(app: AppHandle, ok: bool, detail: String) {
    // CI smoke-tests the release binary, so this cannot be compiled out; outside a smoke
    // run it must not let the page quit the app.
    let Ok(mode) = std::env::var("YOMIFLOW_SMOKE") else {
        return;
    };
    println!("SMOKE {} {}", if ok { "OK" } else { "FAIL" }, detail);
    // "hold" keeps the app open so the CI harness can kill the shell and check for orphans.
    if mode != "hold" {
        app.exit(if ok { 0 } else { 1 });
    }
}

#[derive(serde::Serialize)]
struct UpdateInfo {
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
struct CachedUpdate {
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
fn update_status(app: AppHandle) -> UpdateInfo {
    base_update_info(&app)
}

#[tauri::command]
async fn update_check(app: AppHandle) -> Result<UpdateInfo, String> {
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
async fn update_install(app: AppHandle) -> Result<(), String> {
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

/// System notification when a job ends, only if the window is not in front (the page shows
/// its own message otherwise). Returns whether one was shown.
#[tauri::command]
fn notify(app: AppHandle, title: String, body: String) -> Result<bool, String> {
    let focused = app
        .get_webview_window("main")
        .and_then(|w| w.is_focused().ok())
        .unwrap_or(false);
    if focused {
        return Ok(false);
    }
    app.notification()
        .builder()
        .title(title)
        .body(body)
        .show()
        .map_err(|e| e.to_string())?;
    Ok(true)
}

fn new_token() -> String {
    let mut buf = [0u8; 32];
    getrandom::fill(&mut buf).expect("OS random source unavailable");
    buf.iter().map(|b| format!("{b:02x}")).collect()
}

fn sidecar_command(app: &AppHandle) -> Result<Command, String> {
    // Dev only: run the sidecar from the uv venv instead of the frozen build. Release builds
    // never honour it, so an inherited env var cannot swap in another program.
    #[cfg(debug_assertions)]
    if let Ok(python) = std::env::var("YOMIFLOW_SIDECAR_PYTHON") {
        let mut cmd = Command::new(python);
        cmd.args(["-m", "yomiflow.interfaces.sidecar"]);
        return Ok(cmd);
    }
    let exe = if cfg!(windows) {
        "yomiflow-sidecar.exe"
    } else {
        "yomiflow-sidecar"
    };
    let dir: PathBuf = app
        .path()
        .resource_dir()
        .map_err(|e| format!("no resource dir: {e}"))?
        .join("sidecar");
    Ok(Command::new(dir.join(exe)))
}

/// Ring buffer of the sidecar's last stderr lines, for the startup error.
#[derive(Default)]
struct StderrTail {
    lines: VecDeque<String>,
}

impl StderrTail {
    fn push(&mut self, line: String) {
        if self.lines.len() >= STDERR_TAIL_LINES {
            self.lines.pop_front();
        }
        self.lines.push_back(line);
    }

    fn snapshot(&self) -> Vec<String> {
        self.lines.iter().cloned().collect()
    }
}

/// Lines of a pipe, decoded lossily: a strict UTF-8 reader would stop at the first odd byte
/// (a Windows codepage message) and stop draining, and a full pipe then blocks the sidecar.
fn lossy_lines(r: impl Read) -> impl Iterator<Item = String> {
    let mut reader = BufReader::new(r);
    std::iter::from_fn(move || {
        let mut buf = Vec::new();
        match reader.read_until(b'\n', &mut buf) {
            Ok(0) | Err(_) => None,
            Ok(_) => Some(
                String::from_utf8_lossy(&buf)
                    .trim_end_matches(['\r', '\n'])
                    .to_owned(),
            ),
        }
    })
}

/// `READY <port>` → Some(port or why it is unusable); any other line → None.
fn parse_ready(line: &str) -> Option<Result<u16, String>> {
    let port = line.strip_prefix("READY ")?;
    Some(
        port.trim()
            .parse::<u16>()
            .map_err(|e| format!("bad READY line {line:?}: {e}")),
    )
}

/// Reads stdout until the READY line and sends it; the channel closes without a message if the
/// sidecar exits first, so an early death is noticed at once instead of after READY_TIMEOUT.
fn watch_stdout(stdout: impl Read + Send + 'static) -> Receiver<Result<u16, String>> {
    let (tx, rx) = mpsc::channel();
    std::thread::spawn(move || {
        let mut lines = lossy_lines(stdout);
        for line in lines.by_ref() {
            if let Some(ready) = parse_ready(&line) {
                let _ = tx.send(ready);
                break;
            }
        }
        drop(tx);
        // Keep draining so a chatty sidecar never blocks on a full pipe.
        for _ in lines {}
    });
    rx
}

/// Copies stderr to the shell's own stderr (the dev console; release GUI builds have none) and
/// keeps the tail. The returned channel closes when stderr reaches EOF.
fn capture_stderr(
    stderr: impl Read + Send + 'static,
    tail: Arc<Mutex<StderrTail>>,
) -> Receiver<()> {
    let (done_tx, done_rx) = mpsc::channel::<()>();
    std::thread::spawn(move || {
        for line in lossy_lines(stderr) {
            // Ignore write errors: losing the echo must not stop the draining.
            let _ = writeln!(std::io::stderr(), "{line}");
            tail.lock().unwrap().push(line);
        }
        drop(done_tx);
    });
    done_rx
}

fn wait_ready(ready: &Receiver<Result<u16, String>>, timeout: Duration) -> Result<u16, String> {
    match ready.recv_timeout(timeout) {
        Ok(port) => port,
        Err(RecvTimeoutError::Timeout) => Err(format!(
            "sidecar did not report READY within {}s",
            timeout.as_secs()
        )),
        Err(RecvTimeoutError::Disconnected) => Err("sidecar exited before reporting READY".into()),
    }
}

/// The message the page shows: the reason, then what the sidecar last said on stderr.
fn startup_error(reason: &str, tail: &[String]) -> String {
    if tail.is_empty() {
        return reason.to_owned();
    }
    format!("{reason}\n--- sidecar stderr ---\n{}", tail.join("\n"))
}

/// Stops a sidecar that failed to start and explains why, with its last stderr lines.
fn failure(
    mut child: Child,
    reason: &str,
    stderr_done: &Receiver<()>,
    tail: &Mutex<StderrTail>,
) -> String {
    let mut reason = reason.to_owned();
    let deadline = Instant::now() + FAILED_EXIT_GRACE;
    let mut status = None;
    while status.is_none() && Instant::now() < deadline {
        status = child.try_wait().ok().flatten();
        if status.is_none() {
            std::thread::sleep(Duration::from_millis(50));
        }
    }
    match status {
        // The exit code tells "config error" (2) from a crash.
        Some(status) => reason = format!("{reason} ({status})"),
        None => {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
    // Err(Timeout) only if a grandchild keeps the pipe open: show what arrived so far.
    let _ = stderr_done.recv_timeout(STDERR_FLUSH_WAIT);
    startup_error(&reason, &tail.lock().unwrap().snapshot())
}

/// A started sidecar whose READY line is still to come.
struct Launch {
    child: Child,
    stdin: ChildStdin,
    ready: Receiver<Result<u16, String>>,
    stderr_done: Receiver<()>,
    tail: Arc<Mutex<StderrTail>>,
}

/// Spawns the sidecar and hands it the token; never waits for READY.
fn launch(mut cmd: Command, token: &str) -> Result<Launch, String> {
    // stderr piped, not inherited: release builds on Windows have no console, so inherited
    // output went nowhere and a failed start left nothing to show or report.
    cmd.stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("cannot start sidecar: {e}"))?;
    println!("SIDECAR_PID {}", child.id());
    let (Some(stdin), Some(stdout), Some(stderr)) =
        (child.stdin.take(), child.stdout.take(), child.stderr.take())
    else {
        let _ = child.kill();
        let _ = child.wait();
        return Err("sidecar pipes missing".into());
    };
    let tail = Arc::new(Mutex::new(StderrTail::default()));
    let stderr_done = capture_stderr(stderr, Arc::clone(&tail));
    let ready = watch_stdout(stdout);
    let mut stdin = stdin;
    if let Err(e) = writeln!(stdin, "{token}").and_then(|()| stdin.flush()) {
        drop(stdin);
        return Err(failure(
            child,
            &format!("cannot send token: {e}"),
            &stderr_done,
            &tail,
        ));
    }
    Ok(Launch {
        child,
        stdin,
        ready,
        stderr_done,
        tail,
    })
}

/// Logs a failed start; in a CI smoke run also fails fast instead of idling to its timeout.
fn report_failure(err: &str) {
    let _ = writeln!(std::io::stderr(), "sidecar failed to start: {err}");
    if std::env::var("YOMIFLOW_SMOKE").is_ok() {
        println!("SMOKE FAIL sidecar: {}", err.lines().next().unwrap_or(""));
        // The child is already reaped on every failure path, so nothing is orphaned.
        std::process::exit(1);
    }
}

/// Spawns the sidecar (fast) and waits for READY + health on a thread, so the window shows
/// and stays responsive; the outcome lands in the managed `Sidecar` for `sidecar_info`.
fn start_sidecar(app: AppHandle) {
    let state = app.state::<Sidecar>();
    let token = new_token();
    let launched = sidecar_command(&app).and_then(|cmd| {
        // Dev only: `tauri dev` loads the page from devUrl (Vite), not tauri://localhost, so
        // the sidecar's CORS must allow that origin or every fetch fails ("Load failed" on
        // WebKitGTK).
        #[cfg(debug_assertions)]
        let mut cmd = cmd;
        #[cfg(debug_assertions)]
        if let Some(url) = app.config().build.dev_url.as_ref() {
            cmd.env("YOMIFLOW_DEV_ORIGIN", url.origin().ascii_serialization());
        }
        launch(cmd, &token)
    });
    let Launch {
        child,
        stdin,
        ready,
        stderr_done,
        tail,
    } = match launched {
        Ok(l) => l,
        Err(e) => {
            report_failure(&e);
            state.finish(Err(e));
            return;
        }
    };
    // Stored before setup returns, so the exit handler can always reach the child.
    *state.child.lock().unwrap() = Some(child);
    *state.stdin.lock().unwrap() = Some(stdin);
    let app = app.clone();
    std::thread::spawn(move || {
        let state = app.state::<Sidecar>();
        let outcome = wait_ready(&ready, READY_TIMEOUT)
            .and_then(|port| health_check(port, &token).map(|()| Ready { port, token }))
            .map_err(|reason| {
                state.stdin.lock().unwrap().take();
                match state.child.lock().unwrap().take() {
                    Some(child) => failure(child, &reason, &stderr_done, &tail),
                    // The app is quitting and stop_sidecar already took the child.
                    None => reason,
                }
            });
        if let Err(e) = &outcome {
            report_failure(e);
        }
        state.finish(outcome);
    });
}

/// Plain HTTP/1.1 GET so the shell needs no HTTP client crate for one request.
fn health_check(port: u16, token: &str) -> Result<(), String> {
    let mut stream =
        TcpStream::connect(("127.0.0.1", port)).map_err(|e| format!("connect: {e}"))?;
    stream.set_read_timeout(Some(Duration::from_secs(10))).ok();
    write!(
        stream,
        "GET /api/v1/health HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {token}\r\n\
         Connection: close\r\n\r\n"
    )
    .map_err(|e| e.to_string())?;
    let mut resp = String::new();
    stream
        .read_to_string(&mut resp)
        .map_err(|e| e.to_string())?;
    if resp.starts_with("HTTP/1.1 200") {
        Ok(())
    } else {
        Err(format!(
            "health check failed: {}",
            resp.lines().next().unwrap_or("")
        ))
    }
}

fn stop_sidecar(app: &AppHandle) {
    let Some(state) = app.try_state::<Sidecar>() else {
        return;
    };
    // Closing stdin is the shutdown signal; kill only if it ignores it.
    state.stdin.lock().unwrap().take();
    let Some(mut child) = state.child.lock().unwrap().take() else {
        return;
    };
    let deadline = std::time::Instant::now() + SHUTDOWN_GRACE;
    while std::time::Instant::now() < deadline {
        if let Ok(Some(_)) = child.try_wait() {
            return;
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    let _ = child.kill();
    let _ = child.wait();
}

fn main() {
    if std::env::var("YOMIFLOW_SMOKE").is_ok() {
        // CI must never hang on a broken WebView.
        std::thread::spawn(|| {
            std::thread::sleep(Duration::from_secs(120));
            println!("SMOKE FAIL timeout");
            std::process::exit(3);
        });
    }
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_notification::init())
        .invoke_handler(tauri::generate_handler![
            sidecar_info,
            smoke_done,
            update_status,
            update_check,
            update_install,
            notify
        ])
        .setup(|app| {
            // Never fails and never waits: a setup error makes Tauri panic, which closed the
            // app silently; `sidecar_info` reports a failed start to the page instead.
            app.manage(Sidecar::default());
            app.manage(CachedUpdate::default());
            start_sidecar(app.handle().clone());
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building YomiFlow");
    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            stop_sidecar(handle);
        }
    });
}

#[cfg(test)]
mod tests;
