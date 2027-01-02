//! Application services shared by native entry points.
mod editor;
mod prescan;
pub use editor::{Mode, Policy, Refine};
mod reference;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io,
    path::{Path, PathBuf},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant},
};
use thiserror::Error;
use yf_domain::{ExportLine, Language, cache_key};
use yf_provider::{Agy, Echo, HELIUM_LOW, Message, Provider, Replay, Request, Response, Role};
use yf_store::{Call, Line, Machine, Origin, Scope, Store, Volume, lock};
use yf_translate::{
    LOST_NARRATION, LOST_SPEECH, ParsedLine, SHORT, check_line, has_translator_note,
    length_problem, lost_text, mend_line, parse,
    prompt::{
        Chapter, Notebook, Prompt, PromptContext, context_hash, repair_request, scene_request,
    },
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
    #[error("chapter_not_found")]
    UnknownChapter,
    #[error("draft model does not match the selected review route")]
    DraftModel,
    #[error("invalid book data")]
    Invalid,
    #[error("unsupported replacement rule")]
    Rule,
    #[error("invalid input file")]
    BadInput,
    #[error("use --dry-run or --model agy:gemini-helium-low --budget USD (0 to 1)")]
    Offline,
    #[error("budget_exceeded")]
    Budget,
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

fn answer(n: usize, text: &str, notes: &str) -> String {
    if notes.is_empty() {
        format!("[{n}] {text}")
    } else {
        format!("[{n}] {text} {notes}")
    }
}

fn exchange(history: &mut Vec<Message>, request: String, response: String) {
    if !response.trim().is_empty() {
        history.push(Message {
            role: Role::User,
            content: request,
        });
        history.push(Message {
            role: Role::Assistant,
            content: response,
        });
    }
}

#[derive(Clone, Copy)]
enum Route {
    Echo,
    Helium(f64),
}
impl Route {
    fn model(self) -> &'static str {
        match self {
            Self::Echo => "echo",
            Self::Helium(_) => HELIUM_LOW,
        }
    }
    fn provider(self) -> &'static str {
        match self {
            Self::Echo => "echo",
            Self::Helium(_) => "agy",
        }
    }
    fn volume_budget(self, store: &Store, id: i64) -> Result<()> {
        if let Self::Helium(limit) = self {
            let spent = store.spent(id)?;
            // Subscription-only route: no paid API fallback or USD reservation.
            if !spent.is_finite() || spent < 0. || spent > limit {
                return Err(Error::Budget);
            }
        }
        Ok(())
    }
}

struct Runner<'a> {
    route: Route,
    provider: &'a mut dyn Provider,
    store: &'a Store,
    volume: i64,
    scene: i64,
}
impl Runner<'_> {
    fn request(&self, messages: Vec<Message>) -> Request {
        let mut request = Request::text(self.route.model(), messages);
        request.temperature = Some(1.);
        request.max_output_tokens = Some(16000);
        request
    }
    fn complete(&mut self, request: &Request, purpose: &str) -> Result<Response> {
        self.route.volume_budget(self.store, self.volume)?;
        let started = Instant::now();
        let response = self.provider.complete(request).and_then(|r| {
            if r.provider != self.route.provider() || r.model != self.route.model() {
                Err(yf_provider::Error::Route)
            } else {
                Ok(r)
            }
        });
        let failed = response.as_ref().err().map(|e| e.to_string());
        let usage = match &response {
            Ok(r) => &r.usage,
            Err(_) => &self.provider.failed_usage(),
        };
        // Persist each call before any follow-up prompt, including rejected turns.
        self.store.record_call(Call {
            scene: self.scene,
            purpose,
            provider: self.route.provider(),
            model: self.route.model(),
            usage,
            latency_ms: response
                .as_ref()
                .map(|r| r.latency_ms)
                .unwrap_or_else(|_| started.elapsed().as_millis() as u64),
            error: failed.as_deref(),
        })?;
        Ok(response?)
    }
}

#[derive(Default)]
struct Batch {
    problems: BTreeMap<usize, String>,
    accepted: BTreeMap<usize, ParsedLine>,
    soft: BTreeMap<usize, ParsedLine>,
    error: Option<Error>,
}

fn ask_notes(
    runner: &mut Runner<'_>,
    request: &mut Request,
    batch: &[&Line],
    result: &mut Batch,
) -> Result<()> {
    let speech = batch
        .iter()
        .filter(|s| {
            result.accepted.contains_key(&s.ordinal) || result.soft.contains_key(&s.ordinal)
        })
        .flat_map(|s| &s.utterances)
        .filter(|id| !id.ends_with("(nghĩ)"))
        .collect::<Vec<_>>();
    let noted = result
        .accepted
        .values()
        .chain(result.soft.values())
        .flat_map(|line| &line.speech)
        .map(|note| note.id())
        .collect::<std::collections::BTreeSet<_>>();
    let mut missing = speech
        .iter()
        .filter(|id| !noted.contains(id.as_str()))
        .map(|id| id.to_string())
        .collect::<Vec<_>>();
    if missing.len() < 4 || missing.len() * 2 < speech.len() {
        return Ok(());
    }
    request.messages.push(Message {
        role: Role::User,
        content: yf_translate::prompt::notes_request(&missing),
    });
    let response = runner.complete(request, "translate.notes")?;
    for note in yf_translate::speech_notes(&response.text) {
        let id = note.id();
        if let Some(index) = missing.iter().position(|wanted| *wanted == id)
            && let Some(line) = result
                .accepted
                .get_mut(&note.segment)
                .or_else(|| result.soft.get_mut(&note.segment))
        {
            missing.swap_remove(index);
            line.speech.push(note);
        }
    }
    for line in result.accepted.values_mut().chain(result.soft.values_mut()) {
        line.speech.sort_by_key(|note| note.utterance)
    }
    Ok(())
}

fn request_batch(
    runner: &mut Runner<'_>,
    history: &mut Vec<Message>,
    batch: &[&Line],
    lang: Language,
    rounds: u8,
) -> Batch {
    let mut result = Batch::default();
    let start = history.len();
    // The caller's history retains the original request, not intermediate repairs.
    let mut request = runner.request(std::mem::take(history));
    for round in 0..=rounds {
        let purpose = if round == 0 {
            "translate.scene"
        } else {
            "translate.repair"
        };
        let response = match runner.complete(&request, purpose) {
            Ok(r) => r,
            Err(e) => {
                result.error = Some(e);
                break;
            }
        };
        let mut parsed = parse(&response.text);
        let mut problems = BTreeMap::new();
        for (i, s) in batch.iter().enumerate() {
            let n = s.ordinal;
            if result.accepted.contains_key(&n) {
                continue;
            }
            let Some(mut line) = parsed.lines.remove(&n) else {
                problems.insert(n, "thiếu đoạn này".to_string());
                continue;
            };
            if let Err(problem) = check_line(&s.source, &line.text) {
                if let Some(fixed) = mend_line(&s.source, &line.text) {
                    line.text = fixed
                } else {
                    problems.insert(n, problem);
                    continue;
                }
            }
            let next = batch.get(i + 1).filter(|next| {
                next.ordinal == n + 1
                    && !result.accepted.contains_key(&next.ordinal)
                    && !parsed.lines.contains_key(&next.ordinal)
            });
            if let Some(problem) =
                length_problem(&s.source, &line.text, next.map(|s| s.source.as_str()), lang)
                    .or_else(|| lost_text(&s.source, &line.text, lang))
            {
                problems.insert(n, problem.to_owned());
                if matches!(problem, SHORT | LOST_SPEECH | LOST_NARRATION) {
                    result.soft.insert(n, line);
                }
                continue;
            }
            result.soft.remove(&n);
            result.accepted.insert(n, line);
        }
        request.messages.push(Message {
            role: Role::Assistant,
            content: response.text,
        });
        if problems.is_empty() || round == rounds {
            if rounds > 0
                && let Err(e) = ask_notes(runner, &mut request, batch, &mut result)
            {
                result.error = Some(e);
            }
            problems.retain(|n, _| !result.soft.contains_key(n));
            result.problems = problems;
            break;
        }
        request.messages.push(Message {
            role: Role::User,
            content: repair_request(&problems),
        });
    }
    *history = request.messages;
    history.truncate(start);
    result
}

impl App {
    pub fn open(dir: &Path) -> Result<Self> {
        fs::create_dir_all(dir)?;
        let dir = dir.canonicalize()?;
        let store = Store::open(&dir.join("yomiflow.db"))?;
        Ok(Self { dir, store })
    }
    fn active(&self, id: i64) -> Result<Volume> {
        self.volume(id, false)
    }
    fn volume(&self, id: i64, include_archived: bool) -> Result<Volume> {
        self.store
            .volumes(include_archived)?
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

    pub fn qa(&mut self, id: i64, only: Option<&std::collections::HashSet<i64>>) -> Result<Value> {
        self.active(id)?;
        let issues = self
            .store
            .check_volume(id, only, |data, lang, lines, history| {
                let book: Notebook = serde_json::from_str(data.unwrap_or("{}"))
                    .map_err(|_| yf_store::Error::Invalid)?;
                Ok(yf_qa::Checker::new(&book, lang).run(lines, history, only))
            })?;
        Ok(json!(issues))
    }

    pub fn translate(&mut self, id: i64, dry_run: bool) -> Result<Value> {
        if !dry_run {
            return Err(Error::Offline);
        }
        self.run_translation(id, &mut Echo, 0, Route::Echo, &AtomicBool::new(false))
    }

    pub fn run_helium(
        &mut self,
        id: i64,
        budget: f64,
        cancel: Arc<AtomicBool>,
        editor: Option<Refine>,
    ) -> Result<Value> {
        if !(0.0..=1.0).contains(&budget) {
            return Err(Error::Offline);
        }
        let _lane = lock(&self.dir, Scope::Agy)?;
        let mut provider = Agy::new(Duration::from_secs(900), cancel.clone());
        if let Some(options) = editor {
            return self.run_editor(id, &mut provider, Route::Helium(budget), &cancel, &options);
        }
        self.run_translation(id, &mut provider, 2, Route::Helium(budget), &cancel)
    }

    /// Replay v0.7 echo recordings only. All writes retain dry-run provenance.
    pub fn replay(&mut self, id: i64, tape: &mut Replay, rounds: u8) -> Result<Value> {
        self.run_translation(id, tape, rounds, Route::Echo, &AtomicBool::new(false))
    }

    fn run_translation(
        &mut self,
        id: i64,
        provider: &mut impl Provider,
        rounds: u8,
        route: Route,
        cancel: &AtomicBool,
    ) -> Result<Value> {
        let _lock = lock(&self.dir, Scope::Volume(id))?;
        let volume = self.active(id)?;
        let model = route.model();
        route.volume_budget(&self.store, id)?;
        if cancel.load(Ordering::Acquire) {
            return Err(yf_provider::Error::Cancelled.into());
        }
        let lang = Language::normalize(&volume.source_lang).ok_or(Error::Invalid)?;
        let data = self.store.notebook(volume.series_id)?.unwrap_or_else(|| {
            json!({"series":volume.series_name,"characters":[],"edges":[],"glossary":[],
            "pov":[],"proposals":[],"style_notes":""})
            .to_string()
        });
        let notebook: Notebook = serde_json::from_str(&data).map_err(|_| Error::Invalid)?;
        let rules = yf_domain::rules::Rules::compile(self.store.rules(volume.series_id)?)
            .ok_or(Error::Rule)?;
        if matches!(route, Route::Helium(_)) {
            self.store.prepare_live(id, model)?;
        }
        let snapshot = self.store.snapshot(volume.series_id, &data)?;
        let ctx = notebook.context();
        let system = notebook.system(lang, false);
        let version = notebook.version(lang, false);
        let mut written = 0;
        let mut scenes = 0;
        let mut locked = 0;
        let mut reused = 0;
        let mut failed = 0;
        let mut cached = 0;
        let lines = self.store.lines(id)?;
        for chapter in lines.chunk_by(|a, b| a.chapter == b.chapter) {
            let mut room = if notebook.translator_notes {
                5usize.saturating_sub(
                    chapter
                        .iter()
                        .filter(|s| has_translator_note(&s.notes))
                        .count(),
                )
            } else {
                0
            };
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
                let message = chapter_prompt(&rows, &selected, lang, i + 1, parts.len(), &previous);
                let prefix = context_hash(&system, &message, "", 0);
                let mut history = start_history(&system, message);
                let mut occurrences = std::collections::HashMap::<&str, usize>::new();
                previous.clear();
                for scene in part {
                    if cancel.load(Ordering::Acquire) {
                        return Err(yf_provider::Error::Cancelled.into());
                    }
                    let scene_id = scene[0].scene_id;
                    let saved = self.store.turn(scene_id)?;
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
                        if s.translation.is_none()
                            || (matches!(route, Route::Helium(_))
                                && !s.locked
                                && (s.flag.as_deref() == Some("restart")
                                    || (saved.is_none() && s.flag.as_deref() == Some("stale"))))
                        {
                            need.push(s);
                            keys.insert(s.id, cache_key(&s.source, &version, model, &context));
                        }
                    }
                    if need.is_empty()
                        && let Some((request, response)) = saved
                    {
                        let sent = yf_translate::answer_lines(&response);
                        for s in *scene {
                            let value = if s.locked {
                                s.raw.as_ref().or(s.translation.as_ref())
                            } else {
                                sent.get(&s.ordinal)
                            };
                            if let Some(text) = value {
                                previous.push((s.ordinal, s.source.clone(), text.clone()));
                            }
                        }
                        exchange(&mut history, request, response);
                        reused += 1;
                        continue;
                    }
                    scenes += 1;
                    locked += scene.iter().filter(|s| s.locked).count();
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
                    // v0.7 reuses a scene only when every requested line is cached.
                    let mut hits = Vec::new();
                    for s in &need {
                        if s.flag.as_deref() == Some("restart") {
                            break;
                        }
                        let Some((text, notes)) = self.store.model_cache(&keys[&s.id], model)?
                        else {
                            break;
                        };
                        if !yf_translate::valid_line(&s.source, &text) {
                            break;
                        }
                        hits.push((text, notes));
                    }
                    if !need.is_empty() && hits.len() == need.len() {
                        for (s, (text, mut notes)) in need.drain(..).zip(hits) {
                            if has_translator_note(&notes) {
                                if room > 0 {
                                    room -= 1;
                                } else {
                                    notes = yf_translate::without_translator_note(&notes);
                                }
                            }
                            let ruled = rules.apply(&s.source, &text);
                            match self.store.machine(
                                s.id,
                                Machine {
                                    text: &ruled,
                                    raw: Some(&text),
                                    model,
                                    origin: Origin::Cache,
                                    key: Some(&keys[&s.id]),
                                    notes: &notes,
                                    flag: None,
                                },
                            ) {
                                Ok(true) => cached += 1,
                                Err(yf_store::Error::Locked) => locked += 1,
                                Ok(false) => return Err(Error::Invalid),
                                Err(e) => return Err(e.into()),
                            }
                        }
                    }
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
                        let mut runner = Runner {
                            route,
                            provider,
                            store: &self.store,
                            volume: id,
                            scene: scene_id,
                        };
                        let mut result =
                            request_batch(&mut runner, &mut history, batch, lang, rounds);
                        let mut turn = Vec::new();
                        for s in batch {
                            let soft = result.soft.contains_key(&s.ordinal);
                            let Some(mut line) = result
                                .accepted
                                .remove(&s.ordinal)
                                .or_else(|| result.soft.remove(&s.ordinal))
                            else {
                                if let Some(reason) = result.problems.get(&s.ordinal) {
                                    self.store.failed_line(
                                        s.id,
                                        &keys[&s.id],
                                        &format!("[{}] {reason}", s.ordinal),
                                        model,
                                    )?;
                                    failed += 1;
                                }
                                continue;
                            };
                            if room == 0 {
                                line.translator_note = None
                            } else if line.translator_note.is_some() {
                                room -= 1;
                            }
                            let notes = line.notes(s.ordinal);
                            turn.push(answer(s.ordinal, &line.text, &notes));
                            let text = yf_translate::export_text(&s.source, &line.text, false);
                            let ruled = rules.apply(&s.source, &text);
                            match self.store.machine(
                                s.id,
                                Machine {
                                    text: &ruled,
                                    raw: Some(&text),
                                    model,
                                    origin: Origin::Model,
                                    key: Some(if soft { "" } else { &keys[&s.id] }),
                                    notes: &notes,
                                    flag: None,
                                },
                            ) {
                                Ok(true) => written += 1,
                                Err(yf_store::Error::Locked) => locked += 1,
                                Ok(false) => return Err(Error::Invalid),
                                Err(e) => return Err(e.into()),
                            }
                        }
                        if let Some(error) = result.error {
                            return Err(error);
                        }
                        if turn.is_empty() {
                            history.pop();
                            continue;
                        }
                        history.push(Message {
                            role: Role::Assistant,
                            content: turn.join("\n"),
                        });
                    }
                    // Provider batch turns are local. Subsequent scenes see one cleaned turn.
                    history.truncate(history_len);
                    let response = self.store.save_turn(scene_id, &whole, &snapshot, model)?;
                    let sent = yf_translate::answer_lines(&response);
                    for s in *scene {
                        if let Some(text) = sent.get(&s.ordinal) {
                            previous.push((s.ordinal, s.source.clone(), text.clone()));
                        }
                    }
                    exchange(&mut history, whole, response);
                }
                previous.drain(..previous.len().saturating_sub(20));
            }
        }
        let stats = json!({"scenes":scenes,"scenes_reused":reused,"segments_written":written,
            "segments_locked":locked,"segments_cached":cached,"segments_failed":failed,
            "segments_rescued":0,"fallback_scenes":0,"model_switches":0,"skipped_locked":0,
            "skipped_untranslated":0,"skipped_missing":0,"segments_sent":0,"edits_accepted":0,"edits_rejected":0});
        self.store.finish_translation(id, &stats, model)?;
        self.run_report(id, stats, route)
    }
    fn run_report(&self, id: i64, stats: Value, route: Route) -> Result<Value> {
        let model = route.model();
        let mut result = json!({"stats":stats,"volume_cost":self.store.volume_cost(id)?});
        if matches!(route, Route::Helium(_)) {
            result["subscription"] = json!({"provider":"agy","model":model,"remaining_quota":null});
        }
        Ok(result)
    }
}
fn chapter_prompt(
    rows: &[&Line],
    selected: &yf_translate::prompt::Selected<'_>,
    lang: Language,
    part: usize,
    parts: usize,
    previous: &[(usize, String, String)],
) -> String {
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
    Chapter {
        title: &rows[0].title,
        part,
        parts,
        lang,
        edges: &selected.edges,
        narrator: selected.narrator,
        narrators: &selected.narrators,
        previous,
        lines: &input,
    }
    .message()
}

fn start_history(system: &str, message: String) -> Vec<Message> {
    vec![
        Message {
            role: Role::System,
            content: system.to_string(),
        },
        Message {
            role: Role::User,
            content: message,
        },
        Message {
            role: Role::Assistant,
            content: "Đã đọc.".into(),
        },
    ]
}
