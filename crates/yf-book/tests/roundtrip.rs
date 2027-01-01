use std::{path::Path, process::Command};
use yf_domain::{ExportLine, source_hash};

#[test]
fn preserve_source_and_refuse_bad_placeholders_before_publish() {
    let dir = tempfile::tempdir().unwrap();
    let src = dir.path().join("source.epub");
    let out = dir.path().join("out.epub");
    let run = |script: &str| {
        let status = Command::new("uv")
            .current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
            .env("PYTHONPATH", "tests")
            .args(["run", "--locked", "python", "-c", script])
            .arg(&src)
            .arg(&out)
            .status()
            .unwrap();
        assert!(status.success())
    };
    run(r#"
from pathlib import Path
from support.epub_builder import Chapter,build_epub
import sys
build_epub(Path(sys.argv[1]),[Chapter('part.xhtml','Chapter',"<p>A <em>quiet</em> night.</p>")])
"#);
    let contents = std::fs::read(&src).unwrap();
    let book = yf_book::import(&src).unwrap();
    let mut rows: Vec<_> = book
        .chapters
        .iter()
        .flat_map(|c| &c.scenes)
        .flat_map(|s| &s.segments)
        .map(|s| ExportLine {
            doc_path: s.doc_path.clone(),
            doc_index: s.doc_index,
            hash: source_hash(&s.source),
            text: None,
        })
        .collect();
    assert_eq!(rows.len(), 1);
    std::fs::write(&out, b"previous").unwrap();
    rows[0].text = Some("Missing emphasis".into());
    assert!(yf_book::export(&src, &out, "en", book.pipeline, &rows).is_err());
    assert_eq!(std::fs::read(&out).unwrap(), b"previous");
    rows[0].text = Some("Một đêm <t1>yên tĩnh</t1>.".into());
    let report = yf_book::export(&src, &out, "en", book.pipeline, &rows).unwrap();
    assert_eq!(report["applied"], 1);
    assert_eq!(contents, std::fs::read(&src).unwrap());
    run(r#"
import sys,zipfile
from yomiflow.content.epub.validate import validate_epub
assert not validate_epub(sys.argv[2])
with zipfile.ZipFile(sys.argv[2]) as z:
    doc=next(n for n in z.namelist() if n.endswith('part.xhtml'))
    assert '<em>yên tĩnh</em>' in z.read(doc).decode()
"#);
}
