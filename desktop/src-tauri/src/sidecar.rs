//! The Python sidecar: start it, wait for `READY <port>`, stop it.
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
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use tauri::{AppHandle, Manager};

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
pub(crate) struct Sidecar {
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
pub(crate) struct SidecarInfo {
    port: u16,
    token: String,
    /// Set by CI: the page runs its self-test and reports through `smoke_done`.
    smoke: Option<String>,
}

/// Waits for the sidecar, then hands port+token to the page; on failure the error is the
/// reason plus the sidecar's last stderr lines, for the page to show.
#[tauri::command]
pub(crate) async fn sidecar_info(app: AppHandle) -> Result<SidecarInfo, String> {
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
pub(crate) fn start_sidecar(app: AppHandle) {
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

pub(crate) fn stop_sidecar(app: &AppHandle) {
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

#[cfg(test)]
mod tests;
