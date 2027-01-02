//! On-demand book I/O. Requests contain paths and book data, never credentials.
use serde::{Deserialize, de::DeserializeOwned};
use serde_json::{Value, json};
use std::{
    path::Path,
    process::{Command, Stdio},
};
use thiserror::Error;
use yf_domain::{Book, ExportLine};

#[derive(Debug, Error)]
pub enum Error {
    #[error("worker unavailable")]
    Worker(#[from] std::io::Error),
    #[error("invalid worker message")]
    Protocol,
    #[error("book_failed")]
    Book,
}
#[derive(Deserialize)]
struct Reply<T> {
    version: u32,
    result: T,
}

fn call<T: DeserializeOwned>(request: Value) -> Result<T, Error> {
    let python = if cfg!(windows) {
        ".venv/Scripts/python.exe"
    } else {
        ".venv/bin/python3"
    };
    let interpreter = if let Some(path) = std::env::var_os("YOMIFLOW_BOOK_PYTHON") {
        std::path::PathBuf::from(path)
    } else if cfg!(debug_assertions) {
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../..")
            .join(python)
    } else {
        std::env::current_exe()?
            .parent()
            .ok_or(Error::Protocol)?
            .join(python)
    };
    if !interpreter.is_absolute() {
        return Err(Error::Protocol);
    }
    let mut worker = Command::new(interpreter);
    worker.env_clear();
    for name in [
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "TMPDIR",
        "LANG",
        "LC_ALL",
    ] {
        if let Some(value) = std::env::var_os(name) {
            worker.env(name, value);
        }
    }
    let mut child = worker
        .args([
            "-I",
            "-c",
            include_str!("../../../python/book-worker/worker.py"),
        ])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()?;
    let sent = serde_json::to_writer(child.stdin.take().unwrap(), &request);
    let output = child.wait_with_output()?;
    if !output.status.success() {
        return Err(Error::Book);
    }
    sent.map_err(|_| Error::Protocol)?;
    let reply: Reply<T> = serde_json::from_slice(&output.stdout).map_err(|_| Error::Protocol)?;
    if reply.version != 1 {
        return Err(Error::Protocol);
    }
    Ok(reply.result)
}

#[derive(Deserialize)]
pub struct Reference {
    pub numbers: Vec<Option<u32>>,
    pub chapters: Vec<yf_domain::ReferenceChapter>,
}

pub fn reference(source: &Path, headings: &[&str]) -> Result<Reference, Error> {
    call(
        json!({"version":1,"operation":"reference","source":source.to_str().ok_or(Error::Protocol)?,
         "headings":headings}),
    )
}

pub fn import(source: &Path) -> Result<Book, Error> {
    call(json!({"version":1,"operation":"import","source":source.to_str().ok_or(Error::Protocol)?}))
}

pub fn export(
    source: &Path,
    output: &Path,
    lang: &str,
    pipeline: i64,
    lines: &[ExportLine],
) -> Result<Value, Error> {
    call(
        json!({"version":1,"operation":"export","source":source.to_str().ok_or(Error::Protocol)?,"output":output.to_str().ok_or(Error::Protocol)?,"lang":lang,
        "pipeline":pipeline,"lines":lines}),
    )
}
