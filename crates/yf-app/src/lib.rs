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
use yf_provider::{Echo, Message, Provider, Replay, Request, Role};
use yf_store::{Line, Machine, Origin, Scope, Store, Volume, lock};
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
        self.offline(id, &mut Echo)
    }

    /// Replay v0.7 echo recordings only. All writes retain dry-run provenance.
    pub fn replay(&mut self, id: i64, tape: &mut Replay) -> Result<Value> {
        self.offline(id, tape)
    }

    fn offline(&mut self, id: i64, provider: &mut impl Provider) -> Result<Value> {
        let _lock = lock(&self.dir, Scope::Volume(id))?;
        let volume = self.active(id)?;
        let lang = Language::normalize(&volume.source_lang).ok_or(Error::Invalid)?;
        let notebook: Notebook = serde_json::from_str(
            self.store
                .notebook(volume.series_id)?
                .as_deref()
                .unwrap_or("{}"),
        )
        .map_err(|_| Error::Invalid)?;
        let ctx = notebook.context();
        let system = notebook.system(lang, false);
        let version = notebook.version(lang, false);
        let mut written = 0;
        let mut scenes = 0;
        let mut locked = 0;
        let lines = self.store.lines(id)?;
        for chapter in lines.chunk_by(|a, b| a.chapter == b.chapter) {
            let chunks = chapter
                .chunk_by(|a, b| a.scene == b.scene)
                .collect::<Vec<_>>();
            let costs = chunks.iter().map(|s| s[0].tokens).collect::<Vec<_>>();
            let parts = yf_translate::group_parts(&costs, 11000);
            let mut previous = Vec::new();
            let select = |rows: &[&Line]| {
                let text = rows
                    .iter()
                    .map(|s| s.plain.as_str())
                    .collect::<Vec<_>>()
                    .join(" ");
                ctx.select(
                    &text,
                    (volume.ordinal, chapter[0].chapter, rows[0].ordinal as i64),
                    rows.last().unwrap().ordinal as i64,
                )
            };
            for (i, range) in parts.iter().enumerate() {
                let part = &chunks[range.clone()];
                let rows = part.iter().flat_map(|sc| sc.iter()).collect::<Vec<_>>();
                let selected = select(&rows);
                let input = rows
                    .iter()
                    .enumerate()
                    .map(|(i, s)| {
                        (
                            s.ordinal,
                            s.source.as_str(),
                            i > 0 && rows[i - 1].scene != s.scene,
                        )
                    })
                    .collect::<Vec<_>>();
                let message = Chapter {
                    title: &chapter[0].title,
                    part: i + 1,
                    parts: parts.len(),
                    lang,
                    edges: &selected.edges,
                    narrator: selected.narrator,
                    narrators: &selected.narrators,
                    previous: &previous,
                    lines: &input,
                }
                .message();
                let prefix = context_hash(&system, &message, "", 0);
                let mut history = vec![
                    Message {
                        role: Role::System,
                        content: system.clone(),
                    },
                    Message {
                        role: Role::User,
                        content: message,
                    },
                    Message {
                        role: Role::Assistant,
                        content: "Đã đọc.".into(),
                    },
                ];
                let mut occurrences = std::collections::HashMap::<&str, usize>::new();
                previous.clear();
                for scene in part {
                    scenes += 1;
                    let mut need = Vec::new();
                    let mut keys = std::collections::HashMap::new();
                    for s in *scene {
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
                            need.push(s);
                            keys.insert(s.id, cache_key(&s.source, &version, "echo", &context));
                        }
                    }
                    let ask = |group: &[&Line], all: &[&Line]| {
                        let selected = select(all);
                        let ids = group.iter().map(|s| s.ordinal).collect::<Vec<_>>();
                        let utterances = group
                            .iter()
                            .flat_map(|s| s.utterances.iter().cloned())
                            .collect::<Vec<_>>();
                        let pairs = if selected.ids.len() >= 2 {
                            selected.edges.as_str()
                        } else {
                            ""
                        };
                        scene_request(scene[0].scene as usize, &ids, &utterances, pairs, "")
                    };
                    let all = scene.iter().collect::<Vec<_>>();
                    let whole = if need.is_empty() {
                        let unlocked = all
                            .iter()
                            .copied()
                            .filter(|s| !s.locked)
                            .collect::<Vec<_>>();
                        ask(&unlocked, &all)
                    } else {
                        ask(&need, &all)
                    };
                    let mut answers = std::collections::BTreeMap::new();
                    let costs = need
                        .iter()
                        .map(|s| (s.source.as_str(), s.utterances.len()))
                        .collect::<Vec<_>>();
                    let ends = yf_translate::batch_ends(&costs, lang, 16000, "off");
                    let history_len = history.len();
                    let mut start = 0;
                    for end in ends.iter().copied().chain([need.len()]) {
                        let batch = &need[start..end];
                        if batch.is_empty() {
                            continue;
                        }
                        start = end;
                        let content = if ends.is_empty() {
                            whole.clone()
                        } else {
                            ask(batch, batch)
                        };
                        history.push(Message {
                            role: Role::User,
                            content,
                        });
                        let mut request = Request::text("echo", history);
                        request.temperature = Some(1.);
                        request.max_output_tokens = Some(16000);
                        let response = provider.complete(&request)?;
                        history = request.messages;
                        if response.provider != "echo" {
                            return Err(yf_provider::Error::Route.into());
                        }
                        let mut parsed = parse(&response.text);
                        let mut turn = Vec::new();
                        for s in batch {
                            let raw = parsed.lines.remove(&s.ordinal).ok_or(Error::Invalid)?;
                            if !valid_line(&s.source, &raw) {
                                return Err(Error::Invalid);
                            }
                            turn.push(format!("[{}] {raw}", s.ordinal));
                            let text = yf_translate::export_text(&s.source, &raw, false);
                            if self.store.machine(
                                s.id,
                                Machine {
                                    text: &text,
                                    raw: None,
                                    model: "echo",
                                    origin: Origin::Model,
                                    key: Some(&keys[&s.id]),
                                    notes: "",
                                    flag: None,
                                },
                            )? {
                                written += 1;
                            }
                            answers.insert(s.ordinal, text);
                        }
                        history.push(Message {
                            role: Role::Assistant,
                            content: turn.join("\n"),
                        });
                    }
                    // Provider batch turns are local. Subsequent scenes see one cleaned turn.
                    history.truncate(history_len);
                    let mut rendered = Vec::new();
                    for s in *scene {
                        if let Some(text) =
                            s.translation.as_ref().or_else(|| answers.get(&s.ordinal))
                        {
                            rendered.push(format!("[{}] {text}", s.ordinal));
                            previous.push((s.ordinal, s.source.clone(), text.clone()));
                        }
                    }
                    if !rendered.is_empty() {
                        history.push(Message {
                            role: Role::User,
                            content: whole,
                        });
                        history.push(Message {
                            role: Role::Assistant,
                            content: rendered.join("\n"),
                        });
                    }
                }
                previous.drain(..previous.len().saturating_sub(20));
            }
        }
        Ok(
            json!({"stats":{"scenes":scenes,"segments_written":written,"segments_locked":locked,"segments_failed":0}}),
        )
    }
}
