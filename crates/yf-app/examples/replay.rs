//! Replay only on a disposable copy of the clean reference input.
use std::{fs::File, io::BufReader, path::PathBuf};
fn main() -> Result<(), Box<dyn std::error::Error>> {
    let folder = PathBuf::from(std::env::args_os().nth(1).ok_or("missing folder")?);
    let tmp = tempfile::tempdir_in(&folder)?;
    let mode = std::env::args_os().nth(2);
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
