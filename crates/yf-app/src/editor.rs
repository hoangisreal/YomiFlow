//! Diff-only scene review (ADR-0006).
use super::{App, Error, Result, Route, Runner};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    sync::atomic::{AtomicBool, Ordering},
};
use yf_domain::Language;
use yf_domain::{ParsedLine, rules::Rules};
use yf_provider::{Echo, Message, Provider, Replay, Role};
use yf_qa::{Checker, Segment, Translation};
use yf_store::{Correction, EditorBatch, Line};
use yf_store::{Scope, draft_hash, lock};
use yf_translate::{
    estimate_source, group_parts,
    prompt::{
        Notebook, Prompt, PromptContext, editor_request, editor_version, review_request,
        review_version,
    },
};

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Mode {
    #[default]
    Session,
    Editor,
    Both,
}
impl std::str::FromStr for Mode {
    type Err = &'static str;
    fn from_str(s: &str) -> std::result::Result<Self, Self::Err> {
        match s {
            "session" => Ok(Self::Session),
            "editor" => Ok(Self::Editor),
            "both" => Ok(Self::Both),
            _ => Err("expected session, editor or both"),
        }
    }
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Policy {
    #[default]
    All,
    Dialogue,
    Flagged,
}
impl std::str::FromStr for Policy {
    type Err = &'static str;
    fn from_str(s: &str) -> std::result::Result<Self, Self::Err> {
        match s {
            "all" => Ok(Self::All),
            "flagged" => Ok(Self::Flagged),
            "dialogue" => Ok(Self::Dialogue),
            _ => Err("expected all, dialogue or flagged"),
        }
    }
}
#[derive(Default)]
pub struct Refine {
    pub mode: Mode,
    pub policy: Policy,
    pub chapters: Vec<i64>,
    pub force: bool,
}

fn current(lines: &[Line]) -> String {
    lines
        .iter()
        .filter_map(|s| {
            s.raw
                .as_ref()
                .or(s.translation.as_ref())
                .map(|text| super::answer(s.ordinal, text, &s.notes))
        })
        .collect::<Vec<_>>()
        .join("\n")
}

#[derive(Default)]
struct Stats {
    accepted: usize,
    rejected: usize,
    scenes: usize,
    reused: usize,
    locked: usize,
}

impl App {
    pub fn replay_editor(&mut self, id: i64, tape: &mut Replay, mode: Mode) -> Result<Value> {
        self.run_editor(
            id,
            tape,
            Route::Echo,
            &AtomicBool::new(false),
            &Refine {
                mode,
                ..Default::default()
            },
        )
    }
    pub fn refine_echo(&mut self, id: i64, options: &Refine) -> Result<Value> {
        self.run_editor(id, &mut Echo, Route::Echo, &AtomicBool::new(false), options)
    }
    pub(super) fn run_editor(
        &mut self,
        id: i64,
        provider: &mut dyn Provider,
        route: Route,
        cancel: &AtomicBool,
        options: &Refine,
    ) -> Result<Value> {
        let _lock = lock(&self.dir, Scope::Volume(id))?;
        let volume = self.active(id)?;
        route.volume_budget(&self.store, id)?;
        if !options.chapters.is_empty() {
            let chapters = self.store.source_chapters(id)?;
            if options
                .chapters
                .iter()
                .any(|n| !chapters.iter().any(|ch| ch.ordinal == *n))
            {
                return Err(Error::UnknownChapter);
            }
        }
        let mut stats = Stats::default();
        let model = route.model();
        let lang = Language::normalize(&volume.source_lang).ok_or(Error::Invalid)?;
        let data = self.store.notebook(volume.series_id)?;
        let book: Notebook =
            serde_json::from_str(data.as_deref().unwrap_or("{}")).map_err(|_| Error::Invalid)?;
        let ctx = book.context();
        let rules = Rules::compile(self.store.rules(volume.series_id)?).ok_or(Error::Rule)?;
        let checker = Checker::new(&book, lang);
        let session_tag = format!("{}@{model}@off", review_version(lang));
        let passes: &[Mode] = match options.mode {
            Mode::Session => &[Mode::Session],
            Mode::Editor => &[Mode::Editor],
            Mode::Both => &[Mode::Session, Mode::Editor],
        };
        for &pass in passes {
            let session = pass == Mode::Session;
            let after = options.mode == Mode::Both && !session;
            let system = if session {
                book.system(lang, false)
            } else {
                book.editor(lang)
            };
            let tag = if session {
                session_tag.clone()
            } else {
                format!(
                    "{}@{model}@off{}",
                    editor_version(lang),
                    if after { "+findings" } else { "" }
                )
            };
            let done = if options.force {
                Default::default()
            } else {
                self.store.reviewed_drafts(id, &tag)?
            };
            let previous_pass = if after {
                self.store.reviewed_drafts(id, &session_tag)?
            } else {
                Default::default()
            };
            let hints = self.store.editor_hints(id)?;
            let mut lines = self.store.lines(id)?;
            if !options.chapters.is_empty() {
                lines.retain(|line| options.chapters.contains(&line.chapter));
            }
            if lines
                .iter()
                .any(|line| line.editable() && line.model.as_deref() != Some(model))
            {
                return Err(Error::DraftModel);
            }
            let mut work = Pass {
                session,
                after,
                provider,
                route,
                cancel,
                store: &mut self.store,
                ctx: &ctx,
                checker: &checker,
                rules: &rules,
                id,
                ordinal: volume.ordinal,
                system,
                tag,
                session_tag: &session_tag,
                done,
                previous_pass,
                hints,
                policy: options.policy,
                stats: &mut stats,
            };
            for chapter in lines.chunk_by(|a, b| a.chapter == b.chapter) {
                work.chapter(chapter)?;
            }
            self.qa(id, None)?;
        }
        let Stats {
            scenes,
            reused,
            locked,
            accepted,
            rejected,
        } = stats;
        let stats = json!({"scenes":scenes,"scenes_reused":reused,"segments_locked":locked,"segments_sent":0,
            "segments_cached":0,"segments_rescued":0,"fallback_scenes":0,"model_switches":0,
            "skipped_locked":0,"skipped_untranslated":0,"skipped_missing":0,
            "segments_written":accepted,"segments_failed":rejected,"edits_accepted":accepted,"edits_rejected":rejected});
        self.run_report(id, stats, route)
    }
}

struct Pass<'a> {
    id: i64,
    ordinal: i64,
    session: bool,
    after: bool,
    policy: Policy,
    system: String,
    tag: String,
    session_tag: &'a str,
    done: HashSet<(i64, String)>,
    previous_pass: HashSet<(i64, String)>,
    hints: HashMap<i64, Vec<String>>,
    provider: &'a mut dyn Provider,
    route: Route,
    cancel: &'a AtomicBool,
    store: &'a mut yf_store::Store,
    ctx: &'a yf_translate::prompt::Context<'a>,
    checker: &'a Checker<'a>,
    rules: &'a Rules,
    stats: &'a mut Stats,
}

impl Pass<'_> {
    fn chapter(&mut self, chapter: &[Line]) -> Result<()> {
        let scenes = chapter
            .chunk_by(|a, b| a.scene_id == b.scene_id)
            .collect::<Vec<_>>();
        let costs = scenes.iter().map(|sc| sc[0].tokens).collect::<Vec<_>>();
        let parts = group_parts(&costs, 11000);
        let mut previous = Vec::new();
        for (i, r) in parts.iter().enumerate() {
            let part = &scenes[r.clone()];
            let mut passed = Vec::new();
            let mut talk = Vec::new();
            if self.session {
                let rows = part.iter().flat_map(|sc| sc.iter()).collect::<Vec<_>>();
                let text = rows
                    .iter()
                    .map(|s| s.plain.as_str())
                    .collect::<Vec<_>>()
                    .join(" ");
                let selection = self.ctx.select(
                    &text,
                    (self.ordinal, chapter[0].chapter, rows[0].ordinal as i64),
                    rows.last().unwrap().ordinal as i64,
                );
                let msg = super::chapter_prompt(
                    &rows,
                    &selection,
                    self.checker.lang,
                    i + 1,
                    parts.len(),
                    &previous,
                );
                talk = super::start_history(&self.system, msg);
                previous.clear();
            }
            for &scene in part {
                self.scene(scene, &mut talk, &mut passed, &mut previous)?;
            }
        }
        Ok(())
    }
    fn scene(
        &mut self,
        scene: &[Line],
        talk: &mut Vec<Message>,
        passed: &mut Vec<String>,
        previous: &mut Vec<(usize, String, String)>,
    ) -> Result<()> {
        let lang = self.checker.lang;
        let session = self.session;
        if self.cancel.load(Ordering::Acquire) {
            return Err(yf_provider::Error::Cancelled.into());
        }
        let first = &scene[0];
        let key = (first.scene_id, draft_hash(scene));
        let already = self.done.contains(&key);
        let targets = scene.iter().filter(|s| s.editable()).collect::<Vec<_>>();
        if session {
            if already {
                self.stats.reused += 1;
            }
            let turn = self.store.turn(first.scene_id)?;
            let sent = turn
                .as_ref()
                .map(|(_, response)| yf_translate::answer_lines(response));
            for s in scene {
                let value = if s.locked || sent.is_none() {
                    s.raw.as_ref().or(s.translation.as_ref())
                } else {
                    sent.as_ref().and_then(|lines| lines.get(&s.ordinal))
                };
                if let Some(value) = value {
                    previous.push((s.ordinal, s.source.clone(), value.clone()));
                }
            }
            previous.drain(..previous.len().saturating_sub(20));
            if turn.is_none() || (targets.is_empty() && !scene.iter().all(|s| s.locked)) {
                return Ok(());
            }
        }
        let text = scene
            .iter()
            .map(|s| s.plain.as_str())
            .collect::<Vec<_>>()
            .join(" ");
        let selected = self.ctx.select_with_notes(
            &text,
            (self.ordinal, first.chapter, first.ordinal as i64),
            scene.last().unwrap().ordinal as i64,
            scene.iter().map(|s| s.notes.as_str()),
        );
        let found = scene.iter().any(|s| self.hints.contains_key(&s.id));
        let include = if self.after {
            targets.iter().any(|s| self.hints.contains_key(&s.id))
        } else {
            found
                || match self.policy {
                    Policy::All => true,
                    Policy::Dialogue => scene.iter().any(|s| !s.utterances.is_empty()),
                    Policy::Flagged => selected.ids.len() >= 3,
                }
        };
        if session && (already || !include || targets.is_empty()) {
            passed.push(current(scene));
            return Ok(());
        }
        if !include {
            return Ok(());
        }
        if !session {
            if already {
                self.stats.reused += 1;
                return Ok(());
            }
            self.stats.locked += scene.iter().filter(|s| s.locked).count();
            if targets.is_empty() {
                self.stats.reused += 1;
                return Ok(());
            }
        }
        let batches = if session {
            std::iter::once(0..targets.len()).collect::<Vec<_>>()
        } else {
            group_parts(
                &targets
                    .iter()
                    .map(|s| estimate_source(&s.source, lang))
                    .collect::<Vec<_>>(),
                5000,
            )
        };
        let mut progress = yf_store::EditorProgress::new(scene);
        for range in batches {
            let batch = &targets[range.clone()];
            let qa = batch
                .iter()
                .filter_map(|s| self.hints.get(&s.id).map(|v| (s.ordinal, v.clone())))
                .collect();
            let messages = if session {
                let named = self.ctx.select(
                    &text,
                    (self.ordinal, first.chapter, first.ordinal as i64),
                    scene.last().unwrap().ordinal as i64,
                );
                let pairs = if named.ids.len() >= 2 {
                    named.edges.as_str()
                } else {
                    ""
                };
                let ids = batch.iter().map(|s| s.ordinal).collect::<Vec<_>>();
                let user = review_request(&ids, lang, current(scene), pairs, passed, &qa);
                talk.push(Message {
                    role: Role::User,
                    content: user,
                });
                std::mem::take(talk)
            } else {
                let items = batch
                    .iter()
                    .map(|s| {
                        (
                            s.ordinal,
                            s.source.as_str(),
                            s.raw
                                .as_deref()
                                .or(s.translation.as_deref())
                                .unwrap_or_default(),
                            s.notes.as_str(),
                        )
                    })
                    .collect::<Vec<_>>();
                let user = editor_request(
                    &first.title,
                    first.scene as usize,
                    lang,
                    &selected.edges,
                    selected.narrator,
                    &items,
                    &qa,
                );
                vec![
                    Message {
                        role: Role::System,
                        content: self.system.clone(),
                    },
                    Message {
                        role: Role::User,
                        content: user,
                    },
                ]
            };
            let mut runner = Runner {
                route: self.route,
                provider: self.provider,
                store: self.store,
                volume: self.id,
                scene: first.scene_id,
            };
            let request = runner.request(messages);
            let reply = runner.complete(
                &request,
                if session {
                    "translate.review"
                } else {
                    "translate.refine"
                },
            )?;
            if session {
                *talk = request.messages;
                talk.push(Message {
                    role: Role::Assistant,
                    content: reply.text.clone(),
                });
                passed.clear();
            }
            let refused = self.stats.rejected;
            let mut decision = EditorBatch {
                range,
                previous_tag: self
                    .previous_pass
                    .contains(&key)
                    .then(|| self.session_tag.to_owned()),
                ..Default::default()
            };
            self.parse_reply(batch, &reply.text, &mut decision)?;
            if self.cancel.load(Ordering::Acquire) {
                return Err(yf_provider::Error::Cancelled.into());
            }
            self.store.checkpoint_editor(
                self.id,
                &mut progress,
                &self.tag,
                self.route.model(),
                &decision,
            )?;
            if session && refused != self.stats.rejected {
                passed.push(current(progress.lines()));
            }
        }

        self.stats.scenes += 1;
        Ok(())
    }
    fn parse_reply(
        &mut self,
        batch: &[&Line],
        reply: &str,
        decision: &mut EditorBatch,
    ) -> Result<()> {
        let parsed = yf_domain::parse(reply);
        let doubts = yf_domain::unresolved(reply);
        let mut recognized = reply.trim() == "OK";
        for line in batch {
            if let Some(reason) = doubts.get(&line.ordinal) {
                decision.doubts.insert(line.id, reason.clone());
                recognized = true;
            }
            if let Some(proposal) = parsed.lines.get(&line.ordinal) {
                recognized = true;
                if let Some(edit) = judge(self.checker, self.rules, self.ordinal, line, proposal) {
                    match &edit {
                        Correction::Accept { .. } => self.stats.accepted += 1,
                        Correction::Reject { .. } => self.stats.rejected += 1,
                    }
                    decision.edits.insert(line.id, edit);
                }
            }
        }
        if !recognized {
            return Err(Error::Invalid);
        }
        Ok(())
    }
}

fn judge(
    checker: &Checker<'_>,
    rules: &Rules,
    volume: i64,
    line: &Line,
    proposal: &ParsedLine,
) -> Option<Correction> {
    let text = line.translation.as_deref()?;
    let old = line.raw.as_deref().unwrap_or(text);
    let reject = |error| {
        Some(Correction::Reject {
            text: proposal.text.clone(),
            error,
        })
    };
    if let Err(error) = yf_domain::check_edit(&line.source, old, &proposal.text, checker.lang) {
        return reject(error);
    }
    let raw = yf_domain::export_text(&line.source, &proposal.text, false);
    let notes = proposal.merge_notes(&line.notes);
    let ruled = rules.apply(&line.source, &raw);
    let speech = line.speech.iter().map(String::as_str).collect::<Vec<_>>();
    let seg = Segment {
        id: line.id,
        at: (volume, line.chapter, line.ordinal as i64),
        source: &line.source,
        plain: &line.plain,
        speech: &speech,
        failure: None,
    };
    let draft = Translation {
        text,
        notes: &line.notes,
        locked: line.locked,
        origin: &line.origin,
        flag: line.flag.as_deref(),
    };
    // Changing a speaker annotation cannot excuse a new pronoun error.
    let mut worse = checker.regressions(&seg, draft, &ruled, &notes);
    if notes != line.notes {
        worse.extend(checker.regressions(&seg, draft, &ruled, &line.notes));
    }
    if !worse.is_empty() {
        let mut seen = std::collections::HashSet::new();
        worse.retain(|msg| seen.insert(msg.clone()));
        return reject(format!("QA kém hơn bản nháp: {}", worse.join("; ")));
    }
    (raw != old || notes != line.notes).then_some(Correction::Accept {
        raw,
        text: ruled,
        notes,
    })
}
