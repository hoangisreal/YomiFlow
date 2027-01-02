//! v0.7 SQLite repository. Share migrations, not a second copy of the schema.
use rusqlite::{Connection, OpenFlags, OptionalExtension, TransactionBehavior, params};
use serde::Serialize;
mod library;
mod qa;
pub use library::{
    Call, Correction, EditorBatch, EditorProgress, Line, ScanChapter, SourceChapter, draft_hash,
};
use std::{
    fs::{self, File, OpenOptions},
    io,
    path::Path,
    time::Duration,
};
use thiserror::Error;
use yf_domain::nfc;

#[derive(Debug, Error)]
pub enum Error {
    #[error("db_too_new")]
    TooNew,
    #[error("invalid database")]
    Invalid,
    #[error("human_locked")]
    Locked,
    #[error("resource busy")]
    Busy,
    #[error("SQLite: {0}")]
    Sql(#[from] rusqlite::Error),
    #[error("I/O: {0}")]
    Io(#[from] io::Error),
}
pub type Result<T> = std::result::Result<T, Error>;

const MIGRATIONS: &[&str] = &[
    include_str!("../../../src/yomiflow/infra/store/migrations/0001_init.sql"),
    include_str!("../../../src/yomiflow/infra/store/migrations/0002_pipeline_version.sql"),
    include_str!("../../../src/yomiflow/infra/store/migrations/0003_qa_fingerprint.sql"),
    include_str!("../../../src/yomiflow/infra/store/migrations/0004_volume_archive.sql"),
    include_str!("../../../src/yomiflow/infra/store/migrations/0005_replace_rule.sql"),
    include_str!("../../../src/yomiflow/infra/store/migrations/0006_job_outcome.sql"),
    include_str!("../../../src/yomiflow/infra/store/migrations/0007_qa_rule_off.sql"),
    include_str!("../../../src/yomiflow/infra/store/migrations/0008_qa_issue_autoincrement.sql"),
    include_str!("../../../src/yomiflow/infra/store/migrations/0009_batch_job.sql"),
    include_str!("../../../src/yomiflow/infra/store/migrations/0010_job_log.sql"),
    include_str!("../../../src/yomiflow/infra/store/migrations/0011_call_errors.sql"),
    include_str!("../../../src/yomiflow/infra/store/migrations/0012_series_position.sql"),
];

fn private(path: &Path, fresh: bool) -> io::Result<File> {
    let mut options = OpenOptions::new();
    options
        .read(true)
        .write(true)
        .create(true)
        .create_new(fresh);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    options.open(path)
}

pub enum Scope {
    Volume(i64),
    Series(i64),
    Agy,
}

pub fn lock(folder: &Path, scope: Scope) -> Result<File> {
    let dir = folder.join("locks");
    fs::create_dir_all(&dir)?;
    let name = match scope {
        Scope::Agy => "agy.lock".to_owned(),
        Scope::Volume(id) => format!("volume-{id}.lock"),
        Scope::Series(id) => format!("series-{id}.lock"),
    };
    let file = private(&dir.join(name), false)?;
    file.try_lock().map_err(|err| match err {
        fs::TryLockError::WouldBlock => Error::Busy,
        fs::TryLockError::Error(e) => Error::Io(e),
    })?;
    Ok(file)
}

pub struct Store(Connection);

fn version(db: &Connection) -> Result<usize> {
    let current = db.query_row("PRAGMA user_version", [], |r| r.get::<_, u32>(0))? as usize;
    if current > MIGRATIONS.len() {
        return Err(Error::TooNew);
    }
    Ok(current)
}

fn schema(db: &Connection) -> Result<()> {
    db.prepare(
        "SELECT v.series_id,g.source_hash,t.human_locked,a.valid,b.data FROM volume v,
        segment g,translation t,translation_attempt a,bible b LIMIT 0",
    )?;
    let guards: i64 = db.query_row(
        "SELECT count(*) FROM sqlite_master WHERE type='trigger'
        AND name IN ('translation_locked_no_machine_update','translation_locked_no_delete',
        'translation_attempt_no_update','translation_attempt_no_delete')",
        [],
        |r| r.get(0),
    )?;
    if guards != 4 {
        return Err(Error::Invalid);
    }
    if version(db)? == MIGRATIONS.len() {
        db.prepare("SELECT s.position,v.pipeline_version,t.raw_text FROM series s,volume v,translation t LIMIT 0")?;
    }
    Ok(())
}

fn verify(db: &Connection) -> Result<()> {
    if version(db)? == 0
        || db.query_row("PRAGMA quick_check", [], |r| r.get::<_, String>(0))? != "ok"
        || db.prepare("PRAGMA foreign_key_check")?.exists([])?
    {
        return Err(Error::Invalid);
    }
    schema(db)
}

fn check_sidecars(destination: &Path) -> Result<()> {
    for suffix in ["-wal", "-shm", "-journal"] {
        let mut name = destination.as_os_str().to_owned();
        name.push(suffix);
        if Path::new(&name).try_exists()? {
            return Err(Error::Busy);
        }
    }
    Ok(())
}

fn same_bytes(one: &Path, two: &Path) -> io::Result<bool> {
    use std::io::Read;
    let (mut a, mut b) = (File::open(one)?, File::open(two)?);
    if a.metadata()?.len() != b.metadata()?.len() {
        return Ok(false);
    }
    let (mut x, mut y) = ([0; 8192], [0; 8192]);
    loop {
        let n = a.read(&mut x)?;
        if n == 0 {
            return Ok(true);
        }
        b.read_exact(&mut y[..n])?;
        if x[..n] != y[..n] {
            return Ok(false);
        }
    }
}

fn before_migration(db: &Connection, path: &Path, current: usize) -> Result<()> {
    let base =
        path.with_added_extension(format!("pre-migration-v{current}-to-v{}", MIGRATIONS.len()));
    let prefix = base.file_name().ok_or(Error::Invalid)?.to_string_lossy();
    let mut latest = 0u64;
    let mut previous = None;
    for file in fs::read_dir(
        base.parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(Path::new(".")),
    )? {
        let file = file?;
        let name = file.file_name();
        let Some(suffix) = name
            .to_string_lossy()
            .strip_prefix(prefix.as_ref())
            .and_then(|s| s.strip_suffix(".bak"))
            .map(str::to_owned)
        else {
            continue;
        };
        let number = if suffix.is_empty() {
            1
        } else {
            suffix
                .strip_prefix('.')
                .and_then(|n| n.parse().ok())
                .unwrap_or(0)
        };
        if number > latest {
            latest = number;
            previous = Some(file.path())
        }
    }
    let ext = if latest == 0 {
        "bak".to_string()
    } else {
        format!("{}.bak", latest.checked_add(1).ok_or(Error::Invalid)?)
    };
    copy(db, &base.with_added_extension(ext), previous.as_deref())
}

fn copy(db: &Connection, destination: &Path, previous: Option<&Path>) -> Result<()> {
    check_sidecars(destination)?;
    let dir = destination
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    fs::create_dir_all(dir)?;
    let tmp = tempfile::NamedTempFile::new_in(dir)?;
    db.backup("main", tmp.path(), None::<fn(rusqlite::backup::Progress)>)?;
    {
        let copy = Connection::open_with_flags(tmp.path(), OpenFlags::SQLITE_OPEN_READ_ONLY)?;
        verify(&copy)?;
    }
    tmp.as_file().sync_all()?;
    if let Some(old) = previous
        && check_sidecars(old).is_ok()
        && same_bytes(old, tmp.path()).unwrap_or(false)
    {
        return Ok(());
    }
    check_sidecars(destination)?;
    tmp.persist_noclobber(destination).map_err(|e| e.error)?;
    #[cfg(unix)]
    File::open(dir)?.sync_all()?;
    Ok(())
}

impl Store {
    pub fn open(path: &Path) -> Result<Self> {
        if let Some(dir) = path.parent() {
            fs::create_dir_all(dir)?;
        }
        // Never open and close an existing database outside SQLite: on POSIX that
        // can release another connection's locks. Share Python's migration gate.
        let gate = private(&path.with_added_extension("migrate.lock"), false)?;
        let started = std::time::Instant::now();
        loop {
            match gate.try_lock() {
                Ok(()) => break,
                Err(fs::TryLockError::Error(err)) => return Err(err.into()),
                Err(fs::TryLockError::WouldBlock) if started.elapsed().as_secs() < 300 => {
                    std::thread::sleep(Duration::from_millis(50))
                }
                Err(_) => return Err(Error::Busy),
            }
        }
        if !path.try_exists()? {
            check_sidecars(path)?;
            private(path, true)?;
        }
        let mut db = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
        db.busy_timeout(Duration::from_secs(30))?;
        db.pragma_update(None, "foreign_keys", true)?;
        if version(&db)? < MIGRATIONS.len() {
            let current = version(&db)?;
            if current == 0 && db.prepare("SELECT 1 FROM sqlite_master")?.exists([])? {
                return Err(Error::Invalid);
            }
            if current > 0 && current < MIGRATIONS.len() {
                before_migration(&db, path, current)?;
            }
            for (i, sql) in MIGRATIONS.iter().enumerate().skip(current) {
                let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
                tx.execute_batch(sql)?;
                tx.pragma_update(None, "user_version", i as u32 + 1)?;
                tx.commit()?;
            }
        }
        schema(&db)?;
        for attempt in 1..=20 {
            match db.pragma_update(None, "journal_mode", "WAL") {
                Ok(()) => break,
                Err(rusqlite::Error::SqliteFailure(err, _))
                    if attempt < 20
                        && (err.code == rusqlite::ErrorCode::DatabaseBusy
                            || err.extended_code.get() == rusqlite::ffi::SQLITE_IOERR_TRUNCATE) =>
                {
                    std::thread::sleep(Duration::from_millis(50 * attempt))
                }
                Err(e) => return Err(e.into()),
            }
        }
        Ok(Self(db))
    }

    pub fn backup(&self, destination: &Path) -> Result<()> {
        copy(&self.0, destination, None)
    }

    /// Restore alongside, never over an open library or a backup.
    pub fn restore(source: &Path, destination: &Path) -> Result<Self> {
        let db = Connection::open_with_flags(source, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
        verify(&db)?;
        copy(&db, destination, None)?;
        Self::open(destination)
    }

    pub fn volumes(&self, archived: bool) -> Result<Vec<Volume>> {
        let mut stmt = self.0.prepare(
            "SELECT v.id,v.series_id,s.name,v.ordinal,v.title,
            v.source_path,v.source_sha256,v.status,v.created_at,v.pipeline_version,v.archived_at,
            coalesce((SELECT json_extract(payload,'$.lang') FROM event WHERE volume_id=v.id
                     AND kind='source.lang' ORDER BY id DESC LIMIT 1),'en'),
            coalesce((SELECT sum(cost_usd) FROM llm_call WHERE volume_id=v.id),0),
            (SELECT count(*) FROM segment g JOIN translation t ON t.segment_id=g.id
             WHERE g.volume_id=v.id AND t.model='echo' AND t.human_locked=0)
            FROM volume v JOIN series s ON s.id=v.series_id WHERE ? OR v.archived_at IS NULL
            ORDER BY s.name,v.archived_at IS NOT NULL,v.ordinal",
        )?;
        Ok(stmt
            .query_map([archived], |r| {
                Ok(Volume {
                    id: r.get(0)?,
                    series_id: r.get(1)?,
                    series_name: r.get(2)?,
                    ordinal: r.get(3)?,
                    title: r.get(4)?,
                    source_path: r.get(5)?,
                    source_sha256: r.get(6)?,
                    status: r.get(7)?,
                    created_at: r.get(8)?,
                    pipeline_version: r.get(9)?,
                    archived_at: r.get(10)?,
                    source_lang: r.get(11)?,
                    cost_usd: r.get(12)?,
                    dry_run: r.get(13)?,
                })
            })?
            .collect::<rusqlite::Result<_>>()?)
    }

    pub fn cached(&self, key: &str) -> Result<Option<(String, String)>> {
        Ok(self
            .0
            .query_row(
                "SELECT text, notes FROM translation_cache WHERE cache_key=?",
                [key],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()?)
    }

    pub fn machine(&mut self, id: i64, line: Machine<'_>) -> Result<bool> {
        let tx = self
            .0
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let wrote = Self::write_machine(&tx, id, line)?;
        tx.commit()?;
        Ok(wrote)
    }
    fn write_machine(tx: &rusqlite::Transaction<'_>, id: i64, line: Machine<'_>) -> Result<bool> {
        let current = tx
            .query_row(
                "SELECT human_locked,model FROM translation WHERE segment_id=?",
                [id],
                |r| Ok((r.get::<_, bool>(0)?, r.get::<_, Option<String>>(1)?)),
            )
            .optional()?;
        if let Some((locked, model)) = current {
            if locked {
                return Err(Error::Locked);
            }
            if line.model == "echo" && model.as_deref() != Some("echo") {
                return Ok(false);
            }
        }
        let (text, raw) = machine_text(line.text, line.raw);
        let origin = match line.origin {
            Origin::Model => "llm",
            Origin::Fallback => "fallback",
            Origin::Cache => "cache",
        };
        let changed=tx.execute("INSERT INTO translation(segment_id,text,origin,model,cache_key,notes,flag,raw_text)
            VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(segment_id) DO UPDATE SET text=excluded.text,
            origin=excluded.origin,model=excluded.model,cache_key=excluded.cache_key,notes=excluded.notes,
            flag=excluded.flag,raw_text=excluded.raw_text,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
            WHERE translation.human_locked=0",params![id,text,origin,line.model,line.key,line.notes,line.flag,raw])?;
        if changed != 1 {
            return Err(Error::Locked);
        }
        tx.execute(
            "INSERT INTO translation_attempt(segment_id,text,origin,model,cache_key,valid)
            VALUES (?,?,?,?,?,1)",
            params![id, text, origin, line.model, line.key],
        )?;
        if let Some(key) = line
            .key
            .filter(|k| !k.is_empty() && matches!(line.origin, Origin::Model))
        {
            tx.execute(
                "INSERT INTO translation_cache(cache_key,text,notes,model) VALUES(?,?,?,?)
               ON CONFLICT(cache_key) DO UPDATE SET text=excluded.text,notes=excluded.notes WHERE translation_cache.model=excluded.model",
                params![key, raw.as_ref().unwrap_or(&text), line.notes, line.model],
            )?;
        }

        Ok(true)
    }

    pub fn edit(&mut self, id: i64, value: &str) -> Result<()> {
        let tx = self
            .0
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let text = nfc(value);
        tx.execute(
            "INSERT INTO translation_attempt(segment_id,text,origin,valid) VALUES (?,?,'human',1)",
            params![id, text],
        )?;
        tx.execute(
            "INSERT INTO translation(segment_id,text,origin,human_locked,locked_at)
            VALUES(?,?,'human',1,strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            ON CONFLICT(segment_id) DO UPDATE SET text=excluded.text,origin='human',human_locked=1,
            locked_at=excluded.locked_at,model=NULL,cache_key=NULL,flag=NULL,raw_text=NULL,
            updated_at=excluded.locked_at",
            params![id, text],
        )?;
        tx.execute(
            "INSERT INTO human_override(series_id,source_hash,text)
            SELECT v.series_id,g.source_hash,? FROM segment g JOIN volume v ON v.id=g.volume_id
            WHERE g.id=? AND length(g.plain_text)>=40
            ON CONFLICT(series_id,source_hash) DO UPDATE SET text=excluded.text",
            params![text, id],
        )?;
        tx.commit()?;
        Ok(())
    }
}

pub enum Origin {
    Model,
    Fallback,
    Cache,
}
fn machine_text(text: &str, raw: Option<&str>) -> (String, Option<String>) {
    let text = nfc(text);
    let raw = raw.map(nfc).filter(|raw| raw != &text);
    (text, raw)
}

pub struct Machine<'a> {
    pub text: &'a str,
    pub raw: Option<&'a str>,
    pub model: &'a str,
    pub origin: Origin,
    pub key: Option<&'a str>,
    pub notes: &'a str,
    pub flag: Option<&'a str>,
}

#[derive(Serialize)]
pub struct Volume {
    pub id: i64,
    pub series_id: i64,
    pub series_name: String,
    pub ordinal: i64,
    pub title: String,
    pub source_path: String,
    pub source_sha256: String,
    pub status: String,
    pub created_at: String,
    pub pipeline_version: i64,
    pub archived_at: Option<String>,
    pub source_lang: String,
    pub cost_usd: f64,
    pub dry_run: i64,
}

#[cfg(test)]
mod tests {
    use super::*;
    fn seed(db: &Store) {
        db.0.execute_batch("INSERT INTO series(name) VALUES('Test');
        INSERT INTO volume(series_id,ordinal,title,source_path,source_sha256) VALUES(1,1,'Test','test.epub','x');
        INSERT INTO chapter(volume_id,ordinal,doc_path,title,token_estimate) VALUES(1,1,'x','T',10);
        INSERT INTO scene(chapter_id,ordinal,token_estimate) VALUES(1,1,10);
        INSERT INTO segment(volume_id,chapter_id,scene_id,ordinal,doc_path,doc_index,kind,source_text,plain_text,source_hash)
        VALUES(1,1,1,1,'x',0,'text','Test','Test','x');").unwrap();
    }

    fn machine(model: &str) -> Machine<'_> {
        Machine {
            text: "filtered",
            raw: Some("raw"),
            model,
            origin: Origin::Model,
            key: Some("k"),
            notes: "",
            flag: None,
        }
    }

    #[test]
    fn editor_next_batch_uses_normalized_sqlite_values() {
        let dir = tempfile::tempdir().unwrap();
        let mut db = Store::open(&dir.path().join("test.db")).unwrap();
        seed(&db);
        db.0.execute("INSERT INTO segment(volume_id,chapter_id,scene_id,ordinal,doc_path,doc_index,kind,source_text,plain_text,source_hash)
        VALUES(1,1,1,2,'x',1,'text','More','More','y')",[]).unwrap();
        for id in [1, 2] {
            db.machine(id, machine("echo")).unwrap();
        }
        let mut progress = EditorProgress::new(&db.lines(1).unwrap());
        let first = EditorBatch {
            range: 0..1,
            edits: std::collections::HashMap::from([(
                1,
                Correction::Accept {
                    text: "a\u{301}".into(),
                    raw: "á".into(),
                    notes: String::new(),
                },
            )]),
            ..Default::default()
        };
        db.checkpoint_editor(1, &mut progress, "pass", "echo", &first)
            .unwrap();
        assert!(db.reviewed_drafts(1, "pass").unwrap().is_empty());
        let next = EditorBatch {
            range: 1..2,
            ..Default::default()
        };
        db.checkpoint_editor(1, &mut progress, "pass", "echo", &next)
            .unwrap();
        let lines = db.lines(1).unwrap();
        assert_eq!(lines[0].translation.as_deref(), Some("á"));
        assert!(lines[0].raw.is_none());
        assert!(
            db.reviewed_drafts(1, "pass")
                .unwrap()
                .contains(&(1, draft_hash(&lines)))
        );
    }
    #[test]
    fn editor_checkpoint_rejects_changed_drafts_and_partial_coverage() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("test.db");
        let mut db = Store::open(&path).unwrap();
        seed(&db);
        db.machine(1, machine("echo")).unwrap();
        let scene = db.lines(1).unwrap();
        let mut progress = EditorProgress::new(&scene);
        let batch = EditorBatch {
            range: 0..1,
            ..Default::default()
        };
        assert!(
            db.checkpoint_editor(1, &mut progress, "pass", "echo", &EditorBatch::default())
                .is_err()
        );
        let mut user = Store::open(&path).unwrap();
        user.edit(1, "Tự sửa.").unwrap();
        assert!(matches!(
            db.checkpoint_editor(1, &mut progress, "pass", "echo", &batch),
            Err(Error::Busy)
        ));
        assert_eq!(
            db.lines(1).unwrap()[0].translation.as_deref(),
            Some("Tự sửa.")
        );
        assert!(db.reviewed_drafts(1, "pass").unwrap().is_empty());
        assert_eq!(
            db.0.query_row(
                "SELECT count(*) FROM event WHERE kind='refine.unresolved'",
                [],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
            0
        );
    }

    #[test]
    fn checkpoint_sees_an_edit_after_scene_load_and_never_replaces_a_live_turn() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("test.db");
        let mut editor = Store::open(&path).unwrap();
        seed(&editor);
        let mut writer = Store::open(&path).unwrap();
        assert!(writer.lines(1).unwrap()[0].translation.is_none());
        editor.edit(1, "new edit").unwrap();
        writer.save_turn(1, "ask", "snapshot", "echo").unwrap();
        assert_eq!(writer.turn(1).unwrap().unwrap().1, "[1] new edit");
        editor
            .0
            .execute("UPDATE scene_turn SET model='live',response='original'", [])
            .unwrap();
        writer.save_turn(1, "ask", "snapshot", "echo").unwrap();
        assert_eq!(writer.turn(1).unwrap().unwrap().1, "original");
    }
    #[test]
    fn forgetting_reference_replies_cannot_reuse_the_last_event_id() {
        let dir = tempfile::tempdir().unwrap();
        let mut db = Store::open(&dir.path().join("test.db")).unwrap();
        seed(&db);
        db.0.execute_batch(
            "INSERT INTO event(volume_id,kind,payload) VALUES
            (1,'reference.reply','{}'),(1,'reference.reply','{\"text\":\"test\"}')",
        )
        .unwrap();
        let last = db.0.last_insert_rowid();
        assert!(
            db.forget_reference_replies(1, || Err(io::ErrorKind::PermissionDenied.into()))
                .is_err()
        );
        assert_eq!(
            db.0.query_row(
                "SELECT count(*) FROM event WHERE kind='reference.reply'",
                [],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
            2
        );
        db.forget_reference_replies(1, || Ok(true)).unwrap();
        db.0.execute("INSERT INTO event(volume_id,kind) VALUES(1,'stop')", [])
            .unwrap();
        assert!(db.0.last_insert_rowid() > last);
        assert_eq!(
            db.0.query_row(
                "SELECT count(*) FROM event WHERE kind='reference.reply' OR payload!='{}'",
                [],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
            0
        );
    }

    #[test]
    fn lock_blocks_an_already_open_writer_and_survives_restore() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("test.db");
        let mut db = Store::open(&path).unwrap();
        seed(&db);
        let mut writer = Store::open(&path).unwrap();
        assert!(writer.machine(1, machine("m")).unwrap());
        assert!(!writer.machine(1, machine("echo")).unwrap());
        db.edit(1, "a\u{306}\u{301}").unwrap();
        assert!(matches!(
            writer.machine(1, machine("m")),
            Err(Error::Locked)
        ));
        let dest = dir.path().join("save.db");
        db.backup(&dest).unwrap();
        db.edit(1, "later").unwrap();
        assert!(db.backup(&dest).is_err());
        assert!(Store::restore(&dest, &path).is_err());
        let copy = Store::restore(&dest, &dir.path().join("restore.db")).unwrap();
        assert_eq!(copy.cached("k").unwrap(), Some(("raw".into(), "".into())));
        assert_eq!(
            copy.0
                .query_row("SELECT text FROM translation WHERE human_locked", [], |r| r
                    .get::<_, String>(0))
                .unwrap(),
            "ắ"
        );
        assert_eq!(
            copy.0
                .query_row("SELECT count(*) FROM translation_attempt", [], |r| r
                    .get::<_, i64>(0))
                .unwrap(),
            2
        );
    }

    #[test]
    fn failed_cache_write_rolls_back_line_and_attempt() {
        let dir = tempfile::tempdir().unwrap();
        let mut db = Store::open(&dir.path().join("test.db")).unwrap();
        seed(&db);
        db.0.execute_batch("CREATE TRIGGER fail BEFORE INSERT ON translation_cache BEGIN SELECT raise(ABORT,'failure'); END;").unwrap();
        assert!(db.machine(1, machine("m")).is_err());
        assert!(
            !db.0
                .prepare("SELECT * FROM translation")
                .unwrap()
                .exists([])
                .unwrap()
        );
        assert!(
            !db.0
                .prepare("SELECT * FROM translation_attempt")
                .unwrap()
                .exists([])
                .unwrap()
        );
    }

    #[test]
    fn orphaned_wal_blocks_restore() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("library.db");
        Store::open(&path).unwrap();
        let dest = dir.path().join("restored.db");
        fs::write(dir.path().join("restored.db-wal"), b"unrelated").unwrap();
        assert!(Store::restore(&path, &dest).is_err());
        assert!(!dest.exists());
    }

    #[test]
    fn reject_incomplete_schema_before_migration() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("other.db");
        let db = Connection::open(&path).unwrap();
        db.execute_batch(
            "CREATE TABLE volume(id);CREATE TABLE series(id); PRAGMA user_version=11;",
        )
        .unwrap();
        assert!(Store::open(&path).is_err());
        assert_eq!(version(&db).unwrap(), 11);
    }

    #[test]
    fn simultaneous_first_opens() {
        let dir = tempfile::tempdir().unwrap();
        let path = &dir.path().join("library.db");
        std::thread::scope(|scope| {
            for _ in 0..8 {
                scope.spawn(|| {
                    let db = Store::open(path).unwrap();
                    assert!(db.volumes(false).unwrap().is_empty());
                });
            }
        })
    }

    #[test]
    fn backups_keep_changed_retries_and_do_not_fill_gaps() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("v.db");
        let db = Connection::open(&path).unwrap();
        db.execute_batch(MIGRATIONS[0]).unwrap();
        db.pragma_update(None, "user_version", 1).unwrap();
        before_migration(&db, &path, 1).unwrap();
        before_migration(&db, &path, 1).unwrap();
        let base = path.with_added_extension("pre-migration-v1-to-v12");
        assert!(!base.with_added_extension("2.bak").exists());
        fs::rename(
            base.with_added_extension("bak"),
            base.with_added_extension("3.bak"),
        )
        .unwrap();
        db.execute("INSERT INTO series(name) VALUES('New')", [])
            .unwrap();
        before_migration(&db, &path, 1).unwrap();
        assert!(base.with_added_extension("4.bak").exists());
    }

    #[test]
    fn migrate_real_v1_then_refuse_future() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("test.db");
        {
            let db = Connection::open(&path).unwrap();
            db.execute_batch(MIGRATIONS[0]).unwrap();
            db.pragma_update(None, "user_version", 1).unwrap();
        }
        let db = Store::open(&path).unwrap();
        assert_eq!(version(&db.0).unwrap(), 12);
        let original =
            Connection::open(path.with_added_extension("pre-migration-v1-to-v12.bak")).unwrap();
        assert_eq!(version(&original).unwrap(), 1);
        db.0.pragma_update(None, "user_version", 13).unwrap();
        assert!(matches!(Store::open(&path), Err(Error::TooNew)));
    }

    #[test]
    fn volume_and_series_locks_are_distinct() {
        let dir = tempfile::tempdir().unwrap();
        let first = lock(dir.path(), Scope::Volume(1)).unwrap();
        let _series = lock(dir.path(), Scope::Series(1)).unwrap();
        assert!(matches!(
            lock(dir.path(), Scope::Volume(1)),
            Err(Error::Busy)
        ));
        drop(first);
        assert!(lock(dir.path(), Scope::Volume(1)).is_ok());
    }
}
