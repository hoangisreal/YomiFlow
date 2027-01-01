use serde_json::Value;
use std::{path::Path, process::Command};
#[test]
fn offline_entry_points_and_round_trip() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let python = |code: &str| {
        let status = Command::new("uv")
            .current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
            .env("PYTHONPATH", "tests")
            .args(["run", "--locked", "python", "-c", code])
            .arg(root)
            .status()
            .unwrap();
        assert!(status.success());
    };
    python(
        r#"
from pathlib import Path
from support.epub_builder import Chapter,build_epub
import sys
build_epub(Path(sys.argv[1])/'in.epub',[Chapter('doc.xhtml','One','<p>Rain.</p><p>Again.</p>')])
build_epub(Path(sys.argv[1])/'extra.epub',[Chapter('doc.xhtml','Other','<p>Sun.</p>')])
"#,
    );
    let cli = |args: &[&str], success: bool| {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_yomiflow"));
        cmd.current_dir(root)
            .args(["--json", "--data-dir", "."])
            .args(args);
        if !args.iter().any(|a| matches!(*a, "import" | "export")) {
            cmd.env("YOMIFLOW_BOOK_PYTHON", root.join("does-not-exist"));
        }
        let output = cmd.output().unwrap();
        let result: Value = serde_json::from_slice(&output.stdout).unwrap();
        assert_eq!(output.status.success(), success, "{result}");
        assert_eq!(result["ok"], success);
        assert_eq!(result["event"], "result");
        assert_eq!(result["exit_code"], output.status.code().unwrap());
        result["data"].clone()
    };
    assert_eq!(
        cli(&["import", "in.epub", "--series", "Test"], true)["segments"],
        2
    );
    cli(&["import", "in.epub", "--series", "Test"], false);
    cli(&["import", "in.epub", "--series", "Test "], false);
    cli(
        &["import", "in.epub", "--series", "Test", "--volume", "0"],
        false,
    );
    cli(
        &["import", "extra.epub", "--series", "Test", "--volume", "1"],
        false,
    );
    assert_eq!(root.join("books").read_dir().unwrap().count(), 1);
    python(
        r#"
from pathlib import Path
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
import sys
with open_db(Path(sys.argv[1])/'yomiflow.db') as db:
    v,=repo.list_volumes(db)
    assert v.series_name=='Test' and v.ordinal==1
    repo.set_human_translation(db,segment_id=1,text='Mưa.')
"#,
    );
    cli(&["translate", "1"], false);
    let run = cli(&["--dry-run", "translate", "1"], true);
    assert_eq!(run["stats"]["segments_written"], 1);
    assert_eq!(run["stats"]["segments_locked"], 1);
    assert_eq!(
        cli(&["--dry-run", "translate", "1"], true)["stats"]["segments_written"],
        0
    );
    assert_eq!(cli(&["list"], true)[0]["dry_run"], 1);
    cli(&["backup", "-o", "saved.db"], true);
    cli(&["backup", "-o", "saved.db"], false);
    assert_eq!(cli(&["export", "1", "-o", "out.epub"], true)["applied"], 1);
    python(
        r#"
from pathlib import Path
from yomiflow.content.epub.validate import validate_epub
import sys,zipfile
out=Path(sys.argv[1])/'out.epub'
assert not validate_epub(out)
with zipfile.ZipFile(out) as z:
    doc=next(n for n in z.namelist() if n.endswith('doc.xhtml'))
    text=z.read(doc).decode()
    assert 'Mưa.' in text and 'Again.' in text
"#,
    );
}

#[test]
fn concurrent_exports_have_one_winner() {
    let dir = tempfile::tempdir().unwrap();
    let cli = |args: &[&str]| {
        Command::new(env!("CARGO_BIN_EXE_yomiflow"))
            .current_dir(dir.path())
            .args(["--data-dir", "."])
            .args(args)
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .spawn()
            .unwrap()
    };
    let built = Command::new("uv")
        .current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
        .env("PYTHONPATH", "tests")
        .args([
            "run",
            "--locked",
            "python",
            "-c",
            r#"
from pathlib import Path
from support.epub_builder import Chapter,build_epub
import sys
build_epub(Path(sys.argv[1])/'in.epub',[Chapter('p.xhtml','One','<p>Rain.</p>')])
"#,
        ])
        .arg(dir.path())
        .status()
        .unwrap();
    assert!(built.success());
    for series in ["One", "Two"] {
        assert!(
            cli(&["import", "in.epub", "--series", series])
                .wait()
                .unwrap()
                .success()
        );
    }
    let mut a = cli(&["export", "1", "-o", "same.epub"]);
    let mut b = cli(&["export", "2", "-o", "same.epub"]);
    assert_ne!(a.wait().unwrap().success(), b.wait().unwrap().success());
}
