use std::{path::Path, process::Command};
use yf_provider::{Message, Provider, Replay, Request, Role};
#[test]
fn consume_python_recordings_in_different_chapter_order() {
    let out = Command::new("uv")
        .current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
        .args([
            "run",
            "--locked",
            "python",
            "-c",
            r#"
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
from bench.parity.reference import Tape
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.types import Message,LLMRequest
with TemporaryDirectory() as d:
    path=Path(d)/'tape'
    tape=Tape(path,MockProvider(['Một','Hai','Ba']))
    for text in ('一','二','一'):
        tape.complete(LLMRequest(model='m',messages=(Message(role='user',content=text),)))
    sys.stdout.buffer.write(path.read_bytes())
"#,
        ])
        .output()
        .unwrap();
    assert!(out.status.success());
    let mut tape = Replay::read("mock", out.stdout.as_slice()).unwrap();
    for (src, expected) in [("二", "Hai"), ("一", "Một"), ("一", "Ba")] {
        let request = Request::text(
            "m",
            vec![Message {
                role: Role::User,
                content: src.into(),
            }],
        );
        assert_eq!(tape.complete(&request).unwrap().text, expected);
    }
    assert!(tape.exhausted());
}
