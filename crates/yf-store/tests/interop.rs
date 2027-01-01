//! Offline differential test only; the production store has no Python dependency.
use std::{path::Path, process::Command};
use yf_store::{Error, Machine, Origin, Store};

fn reference(folder: &Path, script: &str) {
    let result = Command::new("uv")
        .args(["run", "--locked", "python", "-c", script])
        .current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
        .env("PYTHONPATH", "tests")
        .arg(folder)
        .status()
        .unwrap();
    assert!(result.success());
}

#[test]
fn python_and_rust_round_trip() {
    let tmp = tempfile::tempdir().unwrap();
    reference(
        tmp.path(),
        r#"
from pathlib import Path
import sys
from support.yf_helpers import fixture_volume
from yomiflow.infra.store import repo
_, db, volume=fixture_volume(Path(sys.argv[1]))
first,second,*_=repo.list_segments(db,volume_id=volume)
assert (first.id,second.id)==(1,2)
repo.set_human_translation(db,segment_id=first.id,text='Giữ lại')
db.close()
"#,
    );
    let mut store = Store::open(&tmp.path().join("state.db")).unwrap();
    let line = || Machine {
        text: "Sau",
        raw: Some("Trước"),
        model: "test",
        origin: Origin::Model,
        key: Some("key"),
        notes: "",
        flag: None,
    };
    assert!(matches!(store.machine(1, line()), Err(Error::Locked)));
    store.machine(2, line()).unwrap();
    store.edit(3, "Sửa tay").unwrap();
    store.backup(&tmp.path().join("backup.db")).unwrap();
    let restored =
        Store::restore(&tmp.path().join("backup.db"), &tmp.path().join("copy.db")).unwrap();
    assert_eq!(restored.volumes(false).unwrap().len(), 1);
    reference(
        tmp.path(),
        r#"
from pathlib import Path
import sys
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import HumanLockedError
with open_db(Path(sys.argv[1])/'copy.db') as db:
    lines=repo.get_translations(db,[1,2,3])
    assert lines[1].text=='Giữ lại' and lines[1].human_locked
    assert lines[2].text=='Sau' and lines[2].raw_text=='Trước'
    assert repo.cache_get(db,'key').text=='Trước'
    assert lines[3].text=='Sửa tay' and lines[3].human_locked
    try:
        repo.write_machine_translation(db,segment_id=3,text='lost',origin='llm',model='m',cache_key=None)
    except HumanLockedError:
        pass
    else:
        raise AssertionError('lock bypassed')
    repo.set_human_translation(db,segment_id=2,text='Mới')
"#,
    );
    let mut restored = restored;
    assert!(matches!(restored.machine(2, line()), Err(Error::Locked)));
}
