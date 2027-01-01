//! Replay only on a disposable copy of the clean reference input.
use std::{fs::File, io::BufReader, path::PathBuf};
fn main() -> Result<(), Box<dyn std::error::Error>> {
    let folder = PathBuf::from(std::env::args_os().nth(1).ok_or("missing folder")?);
    let tmp = tempfile::tempdir_in(&folder)?;
    yf_store::Store::restore(&folder.join("input.db"), &tmp.path().join("yomiflow.db"))?;
    let mut app = yf_app::App::open(tmp.path())?;
    let mut tape = yf_provider::Replay::read(
        "echo",
        BufReader::new(File::open(folder.join("echo.jsonl"))?),
    )?;
    let stats = app.replay(1, &mut tape)?;
    if !tape.exhausted() {
        return Err("unused responses".into());
    }
    app.backup(Some(&folder.join("rust.db")))?;
    println!("{stats}");
    Ok(())
}
