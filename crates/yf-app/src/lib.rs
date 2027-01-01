//! Application services shared by native entry points.
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    io,
    path::{Path, PathBuf},
};
use thiserror::Error;
use yf_domain::{ExportLine, Language, cache_key};
use yf_provider::{Echo, Message, Provider, Request, Role};
use yf_store::{Machine, Origin, Scope, Store, Volume, lock};
use yf_translate::{
    parse,
    prompt::{Chapter, Notebook, context_hash, scene_request},
    valid_line,
};

#[derive(Debug, Error)]
pub enum Error {
    #[error(transparent)]
    Store(#[from] yf_store::Error),
    #[error(transparent)]
    Book(#[from] yf_book::Error),
    #[error(transparent)]
    Provider(#[from] yf_provider::Error),
    #[error("file operation failed")]
    Io(#[from] io::Error),
    #[error("volume_not_found")]
    Missing,
    #[error("invalid book data")]
    Invalid,
    #[error("invalid input file")]
    BadInput,
    #[error("live translation unavailable")]
    Offline,
}
type Result<T> = std::result::Result<T, Error>;

pub struct App {
    dir: PathBuf,
    store: Store,
}
fn digest(path: &Path) -> io::Result<String> {
    let mut hash = Sha256::new();
    use std::io::Read;
    let mut file = File::open(path)?;
    let mut bytes = [0; 65536];
    loop {
        let n = file.read(&mut bytes)?;
        if n == 0 {
            break;
        }
        hash.update(&bytes[..n]);
    }
    Ok(hash.finalize().iter().map(|b| format!("{b:02x}")).collect())
}

impl App {
    pub fn open(dir: &Path) -> Result<Self> {
        fs::create_dir_all(dir)?;
        let dir = dir.canonicalize()?;
        let store = Store::open(&dir.join("yomiflow.db"))?;
        Ok(Self { dir, store })
    }
    fn active(&self, id: i64) -> Result<Volume> {
        self.store
            .volumes(false)?
            .into_iter()
            .find(|v| v.id == id)
            .ok_or(Error::Missing)
    }
    pub fn list(&self, all: bool) -> Result<Value> {
        Ok(json!(self.store.volumes(all)?))
    }

    pub fn backup(&self, path: Option<&Path>) -> Result<Value> {
        let default = self.dir.join("backups").join(format!(
            "yomiflow-{}.db",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_millis()
        ));
        let output = path.unwrap_or(&default);
        self.store.backup(output)?;
        Ok(json!({"path":output}))
    }

    pub fn import(&mut self, source: &Path, series: &str, number: Option<i64>) -> Result<Value> {
        let folder = self.dir.join("books");
        fs::create_dir_all(&folder)?;
        let mut staged = tempfile::Builder::new()
            .suffix(".epub")
            .tempfile_in(&folder)?;
        io::copy(
            &mut File::open(source).map_err(|_| Error::BadInput)?,
            &mut staged,
        )?;
        staged.as_file().sync_all()?;
        let sha = digest(staged.path())?;
        let book = yf_book::import(staged.path()).map_err(|e| match e {
            yf_book::Error::Book => Error::BadInput,
            other => Error::Book(other),
        })?;
        let path = folder.join(format!("{}.epub", &sha[..16]));
        let vid = self.store.import(
            &book,
            series,
            number,
            path.to_str().ok_or(Error::Invalid)?,
            &sha,
            || match staged.persist_noclobber(&path) {
                Ok(_) => Ok(true),
                Err(e) if e.error.kind() == io::ErrorKind::AlreadyExists => {
                    if path.is_symlink() || digest(&path)? != sha {
                        return Err(yf_store::Error::Invalid);
                    }
                    Ok(false)
                }
                Err(e) => Err(e.error.into()),
            },
        )?;
        let count: usize = book
            .chapters
            .iter()
            .flat_map(|ch| &ch.scenes)
            .map(|s| s.segments.len())
            .sum();
        Ok(
            json!({"volume_id":vid,"chapters":book.chapters.len(),"segments":count,"source_lang":book.language,"coverage_gaps":book.gaps}),
        )
    }

    pub fn export(&self, id: i64, output: Option<&Path>) -> Result<Value> {
        let _lock = lock(&self.dir, Scope::Volume(id))?;
        let v = self.active(id)?;
        let name = Path::new(&v.source_path)
            .file_name()
            .ok_or(Error::Invalid)?;
        let path = self.dir.join("books").join(name);
        if path.is_symlink() || digest(&path)? != v.source_sha256 {
            return Err(Error::Invalid);
        }
        let default = self.dir.join("out").join(format!("volume-{id}.epub"));
        let output = output.unwrap_or(&default);
        if output.try_exists()? {
            return Err(io::Error::from(io::ErrorKind::AlreadyExists).into());
        }
        let rows = self.store.lines(id)?;
        let dry = rows.iter().filter(|s| s.echo).count();
        let missing = rows.iter().filter(|s| s.translation.is_none()).count();
        let lines = rows
            .into_iter()
            .map(|s| ExportLine {
                doc_path: s.doc_path,
                doc_index: s.doc_index,
                hash: s.hash,
                text: if s.echo {
                    None
                } else {
                    s.translation
                        .as_deref()
                        .map(|text| yf_translate::export_text(&s.source, text, s.locked))
                },
            })
            .collect::<Vec<_>>();
        if !output
            .extension()
            .is_some_and(|s| s.eq_ignore_ascii_case("epub"))
        {
            return Err(Error::Invalid);
        }
        let dir = output
            .parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(Path::new("."));
        fs::create_dir_all(dir)?;
        let staged = tempfile::Builder::new()
            .suffix(".epub")
            .tempfile_in(dir)?
            .into_temp_path();
        let mut result =
            yf_book::export(&path, &staged, &v.source_lang, v.pipeline_version, &lines)?;
        staged.persist_noclobber(output).map_err(|e| e.error)?;
        result["output"] = json!(output.canonicalize()?);
        result["dry_run"] = json!(dry);
        result["untranslated"] = json!(missing);
        Ok(result)
    }

    pub fn translate(&mut self, id: i64, dry_run: bool) -> Result<Value> {
        if !dry_run {
            return Err(Error::Offline);
        }
        let _lock = lock(&self.dir, Scope::Volume(id))?;
        let volume = self.active(id)?;
        let lang = Language::normalize(&volume.source_lang).ok_or(Error::Invalid)?;
        let notebook = Notebook::default();
        let system = notebook.system(lang, false);
        let version = notebook.version(lang, false);
        let mut written = 0;
        let mut scenes = 0;
        let mut locked = 0;
        let lines = self.store.lines(id)?;
        for chapter in lines.chunk_by(|a, b| a.chapter == b.chapter) {
            let input: Vec<_> = chapter
                .iter()
                .enumerate()
                .map(|(i, s)| {
                    (
                        s.ordinal,
                        s.source.as_str(),
                        i > 0 && chapter[i - 1].scene != s.scene,
                    )
                })
                .collect();
            let message = Chapter {
                title: &chapter[0].title,
                part: 1,
                parts: 1,
                lang,
                edges: "",
                narrator: None,
                narrators: &[],
                previous: &[],
                lines: &input,
            }
            .message();
            let mut history = vec![
                Message {
                    role: Role::System,
                    content: system.clone(),
                },
                Message {
                    role: Role::User,
                    content: message.clone(),
                },
                Message {
                    role: Role::Assistant,
                    content: "Đã đọc.".into(),
                },
            ];
            let mut occurrences = std::collections::HashMap::<&str, usize>::new();
            let prefix = context_hash(&system, &message, "", 0);
            for scene in chapter.chunk_by(|a, b| a.scene == b.scene) {
                scenes += 1;
                let mut need = Vec::new();
                for s in scene {
                    let n = occurrences.entry(&s.source).or_default();
                    let context = if *n == 0 {
                        prefix.clone()
                    } else {
                        format!("{prefix}#{n}")
                    };
                    *n += 1;
                    if s.locked {
                        locked += 1
                    }
                    if s.translation.is_none() {
                        need.push((s, cache_key(&s.source, &version, "echo", &context)))
                    }
                }
                if need.is_empty() {
                    continue;
                }
                let ids = need.iter().map(|(s, _)| s.ordinal).collect::<Vec<_>>();
                let ask = scene_request(scene[0].scene as usize, &ids, &[], "", "");
                history.push(Message {
                    role: Role::User,
                    content: ask,
                });
                let request = Request::text("echo", history);
                let response = Echo.complete(&request)?;
                history = request.messages;
                let parsed = parse(&response.text);
                for (s, key) in need {
                    let text = parsed.lines.get(&s.ordinal).ok_or(Error::Invalid)?;
                    if !valid_line(&s.source, text) {
                        return Err(Error::Invalid);
                    }
                    if self.store.machine(
                        s.id,
                        Machine {
                            text,
                            raw: None,
                            model: "echo",
                            origin: Origin::Model,
                            key: Some(&key),
                            notes: "",
                            flag: None,
                        },
                    )? {
                        written += 1;
                    }
                }
                history.push(Message {
                    role: Role::Assistant,
                    content: response.text,
                });
            }
        }
        Ok(
            json!({"stats":{"scenes":scenes,"segments_written":written,"segments_locked":locked,"segments_failed":0}}),
        )
    }
}
