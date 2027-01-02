//! Bound both sides of the pipe: an agent can hang before reading stdin, too.
use super::*;
use std::{
    io::{BufRead, BufReader, Read, Write},
    process::{Child, Command, Stdio},
    sync::{
        Mutex,
        mpsc::{self, Receiver, RecvTimeoutError, SyncSender},
    },
    thread,
};

pub(super) const MAX_BYTES: usize = 8 * 1024 * 1024;

#[cfg(windows)]
fn attach(child: &Child) -> Result<std::os::windows::io::OwnedHandle> {
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use windows_sys::Win32::System::JobObjects::*;
    use windows_sys::Win32::{
        Foundation::INVALID_HANDLE_VALUE,
        System::{Diagnostics::ToolHelp::*, Threading::*},
    };
    // SAFETY: private, unnamed job, owned until shutdown. Both handles remain live
    // during the calls, and the buffer is the exact structure requested.
    unsafe {
        let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
        if handle.is_null() {
            return Err(Error::Unavailable);
        }
        let job = OwnedHandle::from_raw_handle(handle);
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        if SetInformationJobObject(
            handle,
            JobObjectExtendedLimitInformation,
            (&raw const limits).cast(),
            size_of_val(&limits) as u32,
        ) == 0
            || AssignProcessToJobObject(handle, child.as_raw_handle()) == 0
        {
            return Err(Error::Unavailable);
        }
        // std::process closes the primary thread handle. Resume only the
        // suspended child's own thread, after the job contains the process.
        let snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
        if snapshot == INVALID_HANDLE_VALUE {
            return Err(Error::Unavailable);
        }
        let _snapshot = OwnedHandle::from_raw_handle(snapshot);
        let mut entry = THREADENTRY32 {
            dwSize: std::mem::size_of::<THREADENTRY32>() as u32,
            ..Default::default()
        };
        let mut found = Thread32First(snapshot, &mut entry);
        while found != 0 {
            if entry.th32OwnerProcessID == child.id() {
                let thread = OpenThread(
                    THREAD_SUSPEND_RESUME | THREAD_QUERY_LIMITED_INFORMATION,
                    0,
                    entry.th32ThreadID,
                );
                if thread.is_null() {
                    return Err(Error::Unavailable);
                }
                let _thread = OwnedHandle::from_raw_handle(thread);
                if GetProcessIdOfThread(thread) == child.id() && ResumeThread(thread) == 1 {
                    return Ok(job);
                }
                return Err(Error::Unavailable);
            }
            found = Thread32Next(snapshot, &mut entry);
        }
        Err(Error::Unavailable)
    }
}

struct Tree {
    child: Child,
    #[cfg(windows)]
    job: std::os::windows::io::OwnedHandle,
}
impl Drop for Tree {
    fn drop(&mut self) {
        #[cfg(unix)]
        // SAFETY: the child leads its own group and has not been reaped, so
        // its id cannot have been recycled for another process group.
        unsafe {
            libc::killpg(self.child.id() as libc::pid_t, libc::SIGKILL);
        }
        #[cfg(windows)]
        {
            use std::os::windows::io::AsRawHandle;
            // SAFETY: this job handle stays alive until after the wait.
            unsafe {
                windows_sys::Win32::System::JobObjects::TerminateJobObject(
                    self.job.as_raw_handle(),
                    1,
                );
            }
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
        #[cfg(windows)]
        {
            use std::os::windows::io::AsRawHandle;
            use windows_sys::Win32::System::JobObjects::{
                JOBOBJECT_BASIC_ACCOUNTING_INFORMATION, JobObjectBasicAccountingInformation,
                QueryInformationJobObject,
            };
            // A launcher may exit before its worker releases the cwd. Termination
            // of the rest of the job is asynchronous; wait before TempDir drops.
            let deadline = Instant::now() + Duration::from_secs(2);
            let mut info = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION::default();
            while Instant::now() < deadline {
                // SAFETY: the job is owned through this drop; the output buffer
                // and its exact size match the requested accounting class.
                let ok = unsafe {
                    QueryInformationJobObject(
                        self.job.as_raw_handle(),
                        JobObjectBasicAccountingInformation,
                        (&raw mut info).cast(),
                        size_of_val(&info) as u32,
                        std::ptr::null_mut(),
                    )
                };
                if ok == 0 || info.ActiveProcesses == 0 {
                    break;
                }
                thread::sleep(Duration::from_millis(5));
            }
        }
    }
}
type Owner = Arc<Mutex<Option<Tree>>>;
fn stop(owner: &Owner) {
    // Keep the mutex through Tree::drop. A reader and the session owner
    // can both start shutdown, but only the latter removes the directory.
    let mut tree = owner.lock().unwrap_or_else(|e| e.into_inner());
    drop(tree.take());
}

pub(super) struct Pipe {
    owner: Owner,
    configuring: Arc<Mutex<Option<String>>>,
    tx: SyncSender<Vec<u8>>,
    rx: Receiver<Result<Value>>,
    work: Option<tempfile::TempDir>,
}
impl Drop for Pipe {
    fn drop(&mut self) {
        stop(&self.owner);
        #[cfg(windows)]
        if let Some(work) = self.work.take() {
            close_work(work);
        }
    }
}

#[cfg(windows)]
fn close_work(work: tempfile::TempDir) {
    // Windows can still have a handle open after the job reports no active
    // processes. TempDir::drop would silently discard the sharing violation.
    let path = work.path().to_owned();
    if work.close().is_ok() {
        return;
    }
    // Never repeat a recursive removal by path after relinquishing ownership.
    // Retry only the empty cwd, and only while the OS reports it busy.
    let deadline = Instant::now() + Duration::from_secs(2);
    while Instant::now() < deadline {
        match std::fs::remove_dir(&path) {
            Err(e) if matches!(e.raw_os_error(), Some(5 | 32 | 145)) => {
                thread::sleep(Duration::from_millis(10))
            }
            _ => break,
        }
    }
}

fn frame(input: &mut impl BufRead, configuring: &Mutex<Option<String>>) -> Result<Value> {
    let mut line = Vec::new();
    input
        .take(MAX_BYTES as u64)
        .read_until(b'\n', &mut line)
        .map_err(|_| Error::Disconnected)?;
    if line.is_empty() {
        return Err(Error::Disconnected);
    }
    if line.last() != Some(&b'\n') {
        return Err(Error::Invalid);
    }
    let v: Value = serde_json::from_slice(&line).map_err(|_| Error::Invalid)?;
    if v["jsonrpc"] != "2.0" {
        return Err(Error::Invalid);
    }
    // No client methods or permissions. Monitor even between requests:
    // a late tool call must tear down the process without another prompt.
    if let Some(method) = v["method"].as_str() {
        if v.get("id").is_some() || method != "session/update" {
            return Err(Error::Forbidden);
        }
        let update = &v["params"]["update"];
        match update["sessionUpdate"].as_str() {
            Some("tool_call" | "tool_call_update")
                if update["kind"] != "think"
                    || update.get("rawInput").is_some_and(|x| !x.is_null())
                    || update["locations"]
                        .as_array()
                        .is_some_and(|v| !v.is_empty()) =>
            {
                return Err(Error::Forbidden);
            }
            Some("current_mode_update") => return Err(Error::Route),
            Some("config_option_update") => {
                // AGY notifies the initial high level asynchronously after
                // selecting the model. Only that new session may be in flux.
                let id = v["params"]["sessionId"].as_str().ok_or(Error::Route)?;
                let setup = configuring.lock().map_err(|_| Error::Route)?.as_deref() == Some(id);
                if !matches_helium(update, setup)? {
                    return Err(Error::Route);
                }
            }
            _ => {}
        }
    } else if v["result"].get("configOptions").is_some() && matches_helium(&v["result"], false)? {
        // Close the window in wire order, before reading the next event.
        configuring.lock().map_err(|_| Error::Route)?.take();
    }
    Ok(v)
}

impl Pipe {
    pub fn cwd(&self) -> Result<&str> {
        self.work
            .as_ref()
            .and_then(|dir| dir.path().to_str())
            .ok_or(Error::Invalid)
    }
    #[cfg(test)]
    pub fn stopped(&self) -> bool {
        self.owner.lock().unwrap().is_none()
    }
    pub fn open(mut command: Command) -> Result<Self> {
        let work = tempfile::tempdir().map_err(|_| Error::Unavailable)?;
        command
            .env_clear()
            .current_dir(work.path())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        for name in [
            "HOME",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "SYSTEMROOT",
            "WINDIR",
            "PATH",
            "TMPDIR",
            "TEMP",
            "TMP",
            "LANG",
            "LC_ALL",
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
            "XDG_RUNTIME_DIR",
        ] {
            if let Some(v) = std::env::var_os(name) {
                command.env(name, v);
            }
        }
        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt;
            command.process_group(0);
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(windows_sys::Win32::System::Threading::CREATE_SUSPENDED);
        }
        let mut child = command.spawn().map_err(|_| Error::Unavailable)?;
        #[cfg(windows)]
        let job = attach(&child).inspect_err(|_| {
            let _ = child.kill();
            let _ = child.wait();
        })?;
        let mut stdin = child.stdin.take().unwrap();
        let mut stdout = BufReader::new(child.stdout.take().unwrap());
        let owner = Arc::new(Mutex::new(Some(Tree {
            child,
            #[cfg(windows)]
            job,
        })));
        let (tx, writes) = mpsc::sync_channel::<Vec<u8>>(1);
        let (reads, rx) = mpsc::sync_channel(2);
        let configuring = Arc::new(Mutex::new(None));
        let pipe = Self {
            owner: owner.clone(),
            configuring: configuring.clone(),
            tx,
            rx,
            work: Some(work),
        };
        let writer = owner.clone();
        let active = Arc::new(AtomicBool::new(false));
        let writing = active.clone();
        thread::Builder::new()
            .spawn(move || {
                for bytes in writes {
                    writing.store(true, Ordering::Release);
                    if stdin.write_all(&bytes).is_err() {
                        stop(&writer);
                        break;
                    }
                }
            })
            .map_err(|_| Error::Unavailable)?;
        thread::Builder::new()
            .spawn(move || {
                loop {
                    let item = frame(&mut stdout, &configuring);
                    if let Ok(packet) = &item {
                        if packet.get("method").is_none() {
                            active.store(false, Ordering::Release);
                        } else if !active.load(Ordering::Acquire) {
                            // frame already checked permissions. Do not queue
                            // stale words or block supervision between RPCs.
                            continue;
                        }
                    }
                    let failed = item.is_err();
                    if failed {
                        stop(&owner);
                    }
                    if reads.send(item).is_err() || failed {
                        break;
                    }
                }
            })
            .map_err(|_| Error::Unavailable)?;
        Ok(pipe)
    }
    pub fn send(&self, packet: &Value) -> Result<()> {
        if packet["method"] == "session/set_config_option"
            && matches!(
                packet["params"]["value"].as_str(),
                Some(HELIUM | HELIUM_LOW)
            )
        {
            *self.configuring.lock().map_err(|_| Error::Route)? = Some(
                packet["params"]["sessionId"]
                    .as_str()
                    .ok_or(Error::Route)?
                    .to_owned(),
            );
        }
        let mut bytes = serde_json::to_vec(packet).map_err(|_| Error::Invalid)?;
        bytes.push(b'\n');
        if bytes.len() > MAX_BYTES {
            return Err(Error::Invalid);
        }
        self.tx.try_send(bytes).map_err(|_| Error::Disconnected)
    }
    pub fn next(&self, deadline: &Deadline) -> Result<Value> {
        loop {
            match self
                .rx
                .recv_timeout(deadline.remaining()?.min(Duration::from_millis(25)))
            {
                Ok(result) => return result,
                Err(RecvTimeoutError::Disconnected) => return Err(Error::Disconnected),
                Err(RecvTimeoutError::Timeout) => {}
            }
        }
    }
}

#[cfg(all(test, windows))]
#[test]
fn cleanup_waits_for_a_delayed_directory_handle() {
    use std::{fs::OpenOptions, os::windows::fs::OpenOptionsExt};
    let work = tempfile::tempdir().unwrap();
    let path = work.path().to_owned();
    // FILE_FLAG_BACKUP_SEMANTICS opens a directory; deny FILE_SHARE_DELETE.
    let handle = OpenOptions::new()
        .read(true)
        .custom_flags(0x0200_0000)
        .share_mode(3)
        .open(&path)
        .unwrap();
    assert!(std::fs::remove_dir(&path).is_err());
    let release = thread::spawn(move || {
        thread::sleep(Duration::from_millis(100));
        drop(handle);
    });
    close_work(work);
    assert!(!path.exists());
    release.join().unwrap();
}
