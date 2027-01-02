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
build_epub(Path(sys.argv[1])/'bad.epub',[Chapter('b.xhtml','Test','<p>VI:</p><hr/><p>Later.</p>')])
build_epub(Path(sys.argv[1])/'extra.epub',[Chapter('doc.xhtml','Other','<p>Sun.</p>')])
build_epub(Path(sys.argv[1])/'scope.epub',[Chapter('one.xhtml','One','<p>A.</p>'),Chapter('two.xhtml','Two','<p>B.</p>')])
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
    from yomiflow.engines.translate.rules import add_rule
    add_rule(db,series_id=None,pattern="Mưa",replacement="not locked")
    add_rule(db,series_id=v.series_id,pattern="Again",replacement="Again once")
"#,
    );
    cli(&["translate", "1"], false);
    let run = cli(&["--dry-run", "translate", "1"], true);
    assert_eq!(run["stats"]["segments_written"], 1);
    assert_eq!(run["stats"]["segments_locked"], 1);
    let resumed = cli(&["--dry-run", "translate", "1"], true);
    assert_eq!(resumed["stats"]["segments_written"], 0);
    assert_eq!(resumed["stats"]["scenes_reused"], 1);
    python(
        r#"
from pathlib import Path
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store import repo
from yomiflow.content.bible.model import Bible
import sys
with open_db(Path(sys.argv[1])/'yomiflow.db') as db:
    turn=repo.get_scene_turns(db,[1])[1]
    assert turn.snapshot_hash == Bible(series="Test").digest()
    assert turn.response == "[1] Mưa.\n[2] Again."
    assert db.execute("SELECT text,raw_text FROM translation WHERE segment_id=2").fetchone()[:] == ("Again once.","Again.")
    db.execute("UPDATE replace_rule SET replacement='Again twice' WHERE pattern='Again'")
    assert repo.discard_dry_run(db, volume_id=1)==1
    assert not repo.get_scene_turns(db,[1])
    assert repo.get_translations(db,[1])[1].human_locked
    db.execute("UPDATE translation_cache SET notes='⟦2#1|a>b⟧ ⟦2#tn|extra⟧'")
"#,
    );
    let cache = cli(&["--dry-run", "translate", "1"], true);
    assert_eq!(cache["stats"]["segments_cached"], 1);
    assert_eq!(cache["stats"]["segments_written"], 0);
    assert_eq!(cache["volume_cost"]["calls"], 1);
    assert_eq!(cache["volume_cost"]["cost_usd"], 0.);
    assert_eq!(run["volume_cost"], cache["volume_cost"]);
    assert_eq!(cli(&["list"], true)[0]["dry_run"], 1);
    cli(&["--dry-run", "refine", "1", "--chapters", "999"], false);
    let session = cli(
        &[
            "--dry-run",
            "refine",
            "1",
            "--mode",
            "session",
            "--chapters",
            "1",
        ],
        true,
    );
    assert_eq!(session["stats"]["scenes"], 1);
    assert_eq!(
        cli(&["--dry-run", "refine", "1"], true)["stats"]["scenes_reused"],
        1
    );
    assert_eq!(
        cli(&["--dry-run", "refine", "1", "--force"], true)["stats"]["scenes"],
        1
    );
    let both = cli(
        &[
            "--dry-run",
            "refine",
            "1",
            "--mode",
            "both",
            "--policy",
            "dialogue",
        ],
        true,
    );
    assert_eq!(both["stats"]["scenes_reused"], 1);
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
    cli(&["import", "bad.epub", "--series", "New"], true);
    let partial = cli(&["--dry-run", "translate", "2"], false);
    assert_eq!(partial["stats"]["segments_failed"], 1);
    assert_eq!(partial["stats"]["segments_written"], 1);
    python(
        r#"
from pathlib import Path
from yomiflow.infra.store.db import open_db
import sys
with open_db(Path(sys.argv[1])/'yomiflow.db') as db:
    assert db.execute("SELECT notes FROM translation WHERE segment_id=2").fetchone()[0]=='⟦2#1|a>b⟧'
    assert db.execute("SELECT text,raw_text FROM translation WHERE segment_id=2").fetchone()[:] == ("Again twice.","Again.")
    assert db.execute("SELECT text FROM translation WHERE segment_id=1").fetchone()[0]=='Mưa.'
    assert db.execute("SELECT count(*) FROM translation_attempt WHERE valid=0").fetchone()[0]==1
    assert db.execute("SELECT status FROM volume WHERE id=2").fetchone()[0]=='translating'
    assert db.execute("SELECT text FROM translation WHERE segment_id=4").fetchone()[0]=='Later.'
"#,
    );
    cli(&["import", "scope.epub", "--series", "Scope"], true);
    cli(&["--dry-run", "translate", "3"], true);
    python(
        r#"
from pathlib import Path
from yomiflow.infra.store.db import open_db
import sys
with open_db(Path(sys.argv[1])/'yomiflow.db') as db:
    db.execute("UPDATE translation SET model='other' WHERE segment_id IN (SELECT s.id FROM segment s JOIN chapter c ON c.id=s.chapter_id WHERE c.volume_id=3 AND c.ordinal=2)")
"#,
    );
    cli(&["--dry-run", "refine", "3"], false);
    cli(&["--dry-run", "refine", "3", "--chapters", "2"], false);
    assert_eq!(
        cli(&["--dry-run", "refine", "3", "--chapters", "1"], true)["stats"]["scenes"],
        1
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

#[test]
fn local_reference_matches_the_python_file_format() {
    let tmp = tempfile::tempdir().unwrap();
    let root = tmp.path();
    let python = |script: &str| {
        assert!(
            Command::new("uv")
                .current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
                .env("PYTHONPATH", "tests")
                .args(["run", "--locked", "python", "-c", script])
                .arg(root)
                .status()
                .unwrap()
                .success()
        );
    };
    python(
        r#"
from pathlib import Path
from support.ref_builder import make_chapters,write_en,write_vi
import sys
d=Path(sys.argv[1])
book=make_chapters(109,chapters=4)
write_en(d/'source.epub',book)
write_vi(d/'ref.epub',book,front_page=True,merge_first=True,drop=3)
write_vi(d/'other.epub',make_chapters(22,chapters=1,paras=2))
"#,
    );
    let run = |args: &[&str], ok: bool| {
        let mut command = Command::new(env!("CARGO_BIN_EXE_yomiflow"));
        if !args.contains(&"add") && !args.contains(&"import") {
            command.env("YOMIFLOW_BOOK_PYTHON", root.join("absent"));
        }
        let out = command
            .current_dir(root)
            .args(["--json", "--data-dir", "."])
            .args(args)
            .output()
            .unwrap();
        let v: Value = serde_json::from_slice(&out.stdout).unwrap();
        assert_eq!(out.status.success(), ok, "{v}");
        v["data"].clone()
    };
    run(&["import", "source.epub", "--series", "Test"], true);
    assert!(run(&["reference", "1"], true).is_null());
    let view = run(&["reference", "1", "add", "ref.epub"], true);
    assert_eq!(view["stats"]["chapters_matched"], 3);
    assert_eq!(view["stale"], false);
    let saved = root.join("references/volume-1.json");
    let first = std::fs::read(&saved).unwrap();
    for file in ["other.epub", "source.epub"] {
        run(&["reference", "1", "add", file], false);
        assert_eq!(std::fs::read(&saved).unwrap(), first);
    }
    let status = run(&["reference", "1"], true);
    assert_eq!(status, view);
    std::fs::write(root.join("view.json"), status.to_string()).unwrap();
    python(
        r#"
from pathlib import Path
from yomiflow.infra.store.db import open_db
from yomiflow.engines.align.reader import read_reference
from yomiflow.engines.align.store import load_alignment,build_alignment
from yomiflow.engines.align.learn import learn_pairs,estimate_tokens
import sys,json
d=Path(sys.argv[1])
with open_db(d/"yomiflow.db") as db:
    got=load_alignment(d,1)
    want=build_alignment(db,1,read_reference(d/"ref.epub"),file_name="ref.epub")
    assert got.model_dump(exclude={"added_at"})==want.model_dump(exclude={"added_at"})
    view=json.loads((d/"view.json").read_bytes())
    assert (view["learn_calls"],view["learn_input_tokens"])==estimate_tokens(learn_pairs(db,want))[:2]
    assert db.execute("SELECT COUNT(*) FROM llm_call").fetchone()[0]==0
    db.execute("""INSERT INTO event(volume_id,kind,payload)
                  VALUES(1,'reference.learned','{"at":"2026-01-01"}')""")
"#,
    );
    assert_eq!(run(&["reference", "1"], true)["learned_at"], "2026-01-01");
    let safe = root.join("safe.json");
    std::fs::rename(&saved, &safe).unwrap();
    std::fs::create_dir(&saved).unwrap();
    python(
        r#"
from pathlib import Path
from yomiflow.infra.store.db import open_db
import sys
with open_db(Path(sys.argv[1])/"yomiflow.db") as db:
    db.execute("INSERT INTO event(volume_id,kind) VALUES(1,'reference.reply')")
"#,
    );
    run(&["reference", "1", "remove"], false);
    python(
        r#"
from pathlib import Path
from yomiflow.infra.store.db import open_db
import sys
with open_db(Path(sys.argv[1])/"yomiflow.db") as db:
    assert db.execute("SELECT count(*) FROM event WHERE kind='reference.reply'").fetchone()[0]==1
"#,
    );
    std::fs::remove_dir(&saved).unwrap();
    std::fs::copy(root.join("ref.epub"), &saved).unwrap();
    run(
        &["reference", "1", "add", "references/volume-1.json"],
        false,
    );
    assert_eq!(
        std::fs::read(&saved).unwrap(),
        std::fs::read(root.join("ref.epub")).unwrap()
    );
    std::fs::rename(&safe, &saved).unwrap();
    python(
        r#"
from pathlib import Path
from yomiflow.infra.store.db import open_db
import sys
with open_db(Path(sys.argv[1])/"yomiflow.db") as db:
    db.execute("INSERT INTO event(volume_id,kind) VALUES(1,'reset.notebook')")
    db.execute("UPDATE volume SET archived_at='2026-01-02' WHERE id=1")
"#,
    );
    assert!(run(&["reference", "1"], true)["learned_at"].is_null());
    run(&["reference", "1", "add", "ref.epub"], false);
    assert_eq!(run(&["reference", "1", "remove"], true)["removed"], true);
    assert_eq!(run(&["reference", "1", "remove"], true)["removed"], false);
    assert!(!saved.exists());
}

// The executable search path contains only the scripted fixture. A missing
// fixture can never select a subscription installed on a developer's machine.
#[cfg(unix)]
#[test]
fn explicit_helium_cli_drops_only_echo_and_resumes_without_a_second_prompt() {
    let dir = tempfile::tempdir().unwrap();
    let status = Command::new("uv")
        .current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
        .env("PYTHONPATH","tests")
        .args(["run","--locked","python","-c",r#"
from pathlib import Path
from support.epub_builder import Chapter,build_epub
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
import fcntl,os,json,shlex,subprocess,sys,signal,time

folder=Path(sys.argv[1])
exe=sys.argv[2]
dbpath=folder/'yomiflow.db'
build_epub(folder/'in.epub',[Chapter('p.xhtml','Example','<p>Hello.</p><p>No change.</p>')])
env={**os.environ,'PATH':str(folder)}
base=[exe,'--data-dir',str(folder),'--json']
def cli(*args,code=0):
    p=subprocess.run([*base,*args],cwd=folder,env=env,capture_output=True,timeout=30)
    assert p.returncode==code,(p.returncode,p.stdout,p.stderr)
    r=json.loads(p.stdout)
    assert r['exit_code']==code
    if code==1 and 'refine' in args and r['data']:
        assert 'giữ nguyên' in r['error']['message'] and 'chạy lại' not in r['error']['message']
    return r['data']
cli('import','in.epub','--series','Sample')
env['YOMIFLOW_BOOK_PYTHON']=str(folder/'missing-worker')
with open_db(dbpath) as db:
    repo.set_human_translation(db,segment_id=2,text='Giữ nguyên.')
    db.execute("INSERT INTO llm_call(volume_id,purpose,provider,model,cost_usd) VALUES(1,'previous','other','other',0.25)")
args=['--model','agy:gemini-helium-low','--budget','1','translate','1']
cli('--dry-run',*args)
cli('--model',args[1],'translate','1',code=2)
cli('--model','agy:gemini-helium-high',*args[2:],code=2)
for usd,code in [('nan',2),('1.01',2),('0.24',4)]:
    cli(*args[:3],usd,*args[4:],code=code)
for lock in ['volume-1.lock','agy.lock']:
    with (folder/'locks'/lock).open('ab') as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        cli(*args,code=1)
assert cli('list')[0]['dry_run']==1
fake=Path('tests/support/fake_acp_agent.py').resolve()
with os.fdopen(os.open(folder/'agy',os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o700),'w') as script:
    script.write('#!/bin/sh\n[ "$1" = acp ] || exit 2\n')
    script.write('read mode < "$PATH/mode"\necho $$ > "$PATH/started"\n')
    script.write('exec '+shlex.join([sys.executable,'-I',str(fake)])+' "$mode" "$PATH" --helium\n')
def mode(b):
    (folder/'mode').write_text(b+'\n')
mode('hang')
p=subprocess.Popen([*base,*args],cwd=folder,env=env,stdout=subprocess.PIPE)
try:
    for _ in range(200):
        if (folder/'started').exists() and (folder/'started').read_text().strip().isdigit(): break
        time.sleep(.025)
    child=int((folder/'started').read_text())
    p.send_signal(signal.SIGINT)
    out,_=p.communicate(timeout=10)
    assert p.returncode==130 and json.loads(out)['exit_code']==130
    try: os.kill(child,0)
    except ProcessLookupError: pass
    else: raise AssertionError('child left running')
finally:
    if p.poll() is None: p.kill();p.wait()
mode('quota')
cli(*args,code=5)
mode('blocked-midway')
cli(*args,code=1)
with open_db(dbpath) as db:
    assert not repo.get_scene_turns(db,[1])
    assert list(repo.get_translations(db,[1,2]))==[2]
    assert db.execute("SELECT status FROM volume").fetchone()[0]=='translating'
    assert db.execute("SELECT count(*) FROM llm_call WHERE error_code='agent_quota'").fetchone()[0]==1
    assert db.execute("SELECT input_tokens FROM llm_call WHERE error_code='agent_refused'").fetchone()[0]==150
mode('ok')
r=cli(*args)
assert r['stats']['segments_written']==1 and r['subscription']['remaining_quota'] is None
mode('quota')
r=cli(*args)
assert r['stats']['scenes_reused']==1 and r['stats']['segments_written']==0
with open_db(dbpath) as db:
    lines=repo.get_translations(db,[1,2])
    assert lines[2].human_locked and lines[2].text=='Giữ nguyên.'
    assert lines[1].model=='gemini-helium-low' and lines[1].text=='Xin chào'
    assert repo.get_scene_turns(db,[1])[1].model==lines[1].model
    calls=db.execute("SELECT input_tokens,cache_hit_tokens,cache_miss_tokens,output_tokens,reasoning_tokens FROM llm_call WHERE provider='agy' AND error IS NULL").fetchall()
    assert [tuple(row) for row in calls]==[(150,50,100,20,5)]
    assert db.execute('SELECT count(DISTINCT model) FROM translation_cache').fetchone()[0]==2
edit=[*args[:4],'refine','--mode','editor','1']
cli('refine','1',code=2)
cli('--dry-run','refine','1',code=2)
cli(*edit[:3],'0.20',*edit[4:],code=4)
cli(*edit,code=5)
mode('editor')
assert cli(*edit)['stats']['edits_accepted']==1
mode('quota')
assert cli(*edit)['stats']['scenes_reused']==1
with open_db(dbpath) as db:
    lines=repo.get_translations(db,[1,2])
    assert lines[1].text=='Chào bạn.' and lines[1].cache_key==''
    assert lines[2].human_locked and lines[2].text=='Giữ nguyên.'
    assert 'Xin chào' in repo.get_scene_turns(db,[1])[1].response
    assert db.execute("SELECT count(*) FROM event WHERE kind='refine.scene'").fetchone()[0]==1
    assert db.execute("SELECT count(*) FROM event WHERE kind='qa.checked'").fetchone()[0]==1
    db.execute("UPDATE translation SET notes='⟦1#1|A>B⟧' WHERE segment_id=1")
mode('editor-reject')
assert cli(*edit,code=1)['stats']['edits_rejected']==1
mode('quota')
assert cli(*edit)['stats']['scenes_reused']==1
with open_db(dbpath) as db:
    assert repo.get_translations(db,[1])[1].text=='Chào bạn.'
both=[*args[:4],'refine','1','--mode','both']
mode('review-both')
result=cli(*both)
assert result['stats']['scenes']==2 and result['stats']['edits_accepted']==1
mode('quota')
assert cli(*both)['stats']['scenes_reused']==1
with open_db(dbpath) as db:
    assert repo.get_translations(db,[1])[1].text=='Xin chào bạn.'
    db.execute("UPDATE translation SET flag='restart' WHERE segment_id=1")
cli(*args,code=5)
with open_db(dbpath) as db:
    assert repo.get_translations(db,[1])[1].text=='Xin chào bạn.'
    assert db.execute("SELECT status FROM volume").fetchone()[0]=='translating'
    db.execute("UPDATE translation SET flag='stale' WHERE segment_id=1")
    db.execute("DELETE FROM scene_turn WHERE scene_id=1")
    db.execute("DELETE FROM translation_cache WHERE model='gemini-helium-low'")
mode('unmetered-answer')
# This answer has a valid number but is not for the requested segment.
with open_db(dbpath) as db:
    db.execute("UPDATE segment SET ordinal=3 WHERE id=1")
cli(*args,code=1)
with open_db(dbpath) as db:
    assert not repo.get_scene_turns(db,[1])
    assert db.execute("SELECT status FROM volume").fetchone()[0]=='translating'
mode('quota')
cli(*args,code=5)
# A failed second batch must not undo work already paid for.
del env['YOMIFLOW_BOOK_PYTHON']
body='<p>Rain.</p>'+('<p>'+'Cloud. '*310+'</p>')*12
build_epub(folder/'long.epub',[Chapter('long.xhtml','Long',body)])
cli('import','long.epub','--series','Long')
with open_db(dbpath) as db:
    scene=db.execute('SELECT min(scene_id) FROM segment WHERE volume_id=2').fetchone()[0]
    db.execute('UPDATE segment SET scene_id=? WHERE volume_id=2',(scene,))
    db.execute("INSERT INTO translation(segment_id,text,origin,model) SELECT id,'Mưa.','llm','gemini-helium-low' FROM segment WHERE volume_id=2")
mode('editor-partial')
cli(*edit[:-1],'2',code=5)
with open_db(dbpath) as db:
    assert db.execute("SELECT t.text FROM translation t JOIN segment s ON t.segment_id=s.id WHERE s.volume_id=2 AND s.ordinal=1").fetchone()[0]=='Mưa rơi.'
    assert db.execute("SELECT count(*) FROM event WHERE volume_id=2 AND kind='refine.scene'").fetchone()[0]==0
    assert db.execute("SELECT count(*) FROM event WHERE volume_id=2 AND kind='refine.unresolved'").fetchone()[0]==1
"#])
        .arg(dir.path()).arg(env!("CARGO_BIN_EXE_yomiflow")).status().unwrap();
    assert!(status.success());
}
