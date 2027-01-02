//! Replay only on a disposable copy of the clean reference input.
use std::{
    fs::File,
    io::{BufRead, BufReader},
    path::PathBuf,
};
fn main() -> Result<(), Box<dyn std::error::Error>> {
    let folder = PathBuf::from(std::env::args_os().nth(1).ok_or("missing folder")?);
    let tmp = tempfile::tempdir_in(&folder)?;
    let mode = std::env::args_os().nth(2);
    if mode.as_deref().and_then(|v| v.to_str()) == Some("prescan") {
        yf_store::Store::restore(
            &folder.join("scan-input.db"),
            &tmp.path().join("yomiflow.db"),
        )?;
        // Stop after the cast and the first part. The resumed process gets only
        // the remaining replies, so a repeated request is a hard replay miss.
        let mut stream = BufReader::new(File::open(folder.join("scan.jsonl"))?);
        let mut prefix = String::new();
        stream.read_line(&mut prefix)?;
        stream.read_line(&mut prefix)?;
        let mut first = yf_provider::Replay::read("mock", prefix.as_bytes())?;
        let interrupted = yf_app::App::open(tmp.path())?.replay_prescan(1, &mut first);
        if !matches!(
            interrupted,
            Err(yf_app::Error::Provider(yf_provider::Error::Missing))
        ) || !first.exhausted()
        {
            return Err("expected interruption after first map part".into());
        }
        let mut tape = yf_provider::Replay::read("mock", stream)?;
        yf_app::App::open(tmp.path())?.replay_prescan(1, &mut tape)?;
        if !tape.exhausted() {
            return Err("unused prescan responses".into());
        }
        let mut reopened = yf_app::App::open(tmp.path())?;
        reopened.replay_prescan(1, &mut tape)?;
        reopened.backup(Some(&folder.join("scan-rust.db")))?;
        return Ok(());
    }
    if let Some(mode @ ("editor" | "session")) = mode.as_deref().and_then(|v| v.to_str()) {
        yf_store::Store::restore(&folder.join("yomiflow.db"), &tmp.path().join("yomiflow.db"))?;
        let mut tape = yf_provider::Replay::read(
            "echo",
            BufReader::new(File::open(folder.join(format!("{mode}.jsonl")))?),
        )?;
        let kind = if mode == "editor" {
            yf_app::Mode::Editor
        } else {
            yf_app::Mode::Session
        };
        let first = yf_app::App::open(tmp.path())?.replay_editor(1, &mut tape, kind)?;
        if !tape.exhausted() {
            return Err("unused editor responses".into());
        }
        // A new process must resume with no replies left to spend.
        let second = yf_app::App::open(tmp.path())?.replay_editor(1, &mut tape, kind)?;
        println!("{}", serde_json::json!([first["stats"], second["stats"]]));
        yf_app::App::open(tmp.path())?.backup(Some(&folder.join(format!("{mode}.db"))))?;
        return Ok(());
    }
    yf_store::Store::restore(&folder.join("input.db"), &tmp.path().join("yomiflow.db"))?;
    let mut app = yf_app::App::open(tmp.path())?;
    let mut tape = yf_provider::Replay::read(
        "echo",
        BufReader::new(File::open(folder.join("echo.jsonl"))?),
    )?;
    let rounds = match std::env::args_os()
        .nth(2)
        .as_deref()
        .and_then(|s| s.to_str())
    {
        Some("0") => 0,
        Some("2") => 2,
        _ => return Err("expected repair rounds: 0 or 2".into()),
    };
    let stats = app.replay(1, &mut tape, rounds)?;
    if !tape.exhausted() {
        return Err("unused responses".into());
    }
    app.backup(Some(&folder.join("rust.db")))?;
    println!("{stats}");
    Ok(())
}
