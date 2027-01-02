//! Standalone editor protocol (ADR-0006).
use super::{App, Error, Result, Route, Runner};
use serde_json::{Value, json};
use std::sync::atomic::{AtomicBool, Ordering};
use yf_domain::Language;
use yf_domain::{ParsedLine, rules::Rules};
use yf_provider::{Echo, Message, Provider, Replay, Role};
use yf_qa::{Checker, Segment, Translation};
use yf_store::{Correction, EditorBatch, Line};
use yf_store::{Scope, draft_hash, lock};
use yf_translate::{
    estimate_source, group_parts,
    prompt::{Notebook, Prompt, PromptContext, editor_request, editor_version},
};

impl App {
    pub fn replay_editor(&mut self, id: i64, tape: &mut Replay) -> Result<Value> {
        self.run_editor(id, tape, Route::Echo, &AtomicBool::new(false))
    }

    pub fn refine_echo(&mut self, id: i64) -> Result<Value> {
        self.run_editor(id, &mut Echo, Route::Echo, &AtomicBool::new(false))
    }

    pub(super) fn run_editor(
        &mut self,
        id: i64,
        provider: &mut dyn Provider,
        route: Route,
        cancel: &AtomicBool,
    ) -> Result<Value> {
        let _lock = lock(&self.dir, Scope::Volume(id))?;
        let volume = self.active(id)?;
        route.volume_budget(&self.store, id)?;
        let model = route.model();
        let lang = Language::normalize(&volume.source_lang).ok_or(Error::Invalid)?;
        let data = self.store.notebook(volume.series_id)?;
        let book: Notebook =
            serde_json::from_str(data.as_deref().unwrap_or("{}")).map_err(|_| Error::Invalid)?;
        let ctx = book.context();
        let rules = Rules::compile(self.store.rules(volume.series_id)?).ok_or(Error::Rule)?;
        let checker = Checker::new(&book, lang);
        let system = book.editor(lang);
        let tag = format!("{}@{model}@off", editor_version(lang));
        let done = self.store.reviewed_drafts(id, &tag)?;
        let hints = self.store.editor_hints(id)?;
        let lines = self.store.lines(id)?;
        if lines
            .iter()
            .any(|line| line.editable() && line.model.as_deref() != Some(model))
        {
            return Err(Error::Offline);
        }
        let (mut accepted, mut rejected, mut reused, mut scenes, mut locked) =
            (0usize, 0usize, 0usize, 0usize, 0usize);
        for scene in lines.chunk_by(|a, b| a.scene_id == b.scene_id) {
            if cancel.load(Ordering::Acquire) {
                return Err(yf_provider::Error::Cancelled.into());
            }
            let first = &scene[0];
            if done.contains(&(first.scene_id, draft_hash(scene))) {
                reused += 1;
                continue;
            }
            locked += scene.iter().filter(|s| s.locked).count();
            let targets = scene.iter().filter(|s| s.editable()).collect::<Vec<_>>();
            if targets.is_empty() {
                reused += 1;
                continue;
            }
            let costs = targets
                .iter()
                .map(|s| estimate_source(&s.source, lang))
                .collect::<Vec<_>>();
            let batches = group_parts(&costs, 5000);
            let text = scene
                .iter()
                .map(|s| s.plain.as_str())
                .collect::<Vec<_>>()
                .join(" ");
            let selected = ctx.select_with_notes(
                &text,
                (volume.ordinal, first.chapter, first.ordinal as i64),
                scene.last().unwrap().ordinal as i64,
                scene.iter().map(|s| s.notes.as_str()),
            );
            let mut progress = yf_store::EditorProgress::new(scene);
            for range in batches {
                let batch = &targets[range.clone()];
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
                let qa = batch
                    .iter()
                    .filter_map(|s| hints.get(&s.id).map(|v| (s.ordinal, v.clone())))
                    .collect();
                let user = editor_request(
                    &first.title,
                    first.scene as usize,
                    lang,
                    &selected.edges,
                    selected.narrator,
                    &items,
                    &qa,
                );
                let messages = vec![
                    Message {
                        role: Role::System,
                        content: system.clone(),
                    },
                    Message {
                        role: Role::User,
                        content: user,
                    },
                ];
                let mut runner = Runner {
                    route,
                    provider,
                    store: &self.store,
                    volume: id,
                    scene: first.scene_id,
                };
                let reply = runner.complete(&runner.request(messages), "translate.refine")?;
                let parsed = yf_domain::parse(&reply.text);
                let doubts = yf_domain::unresolved(&reply.text);
                let mut decision = EditorBatch {
                    range,
                    ..Default::default()
                };
                let mut recognized = reply.text.trim() == "OK";
                for line in batch {
                    if let Some(reason) = doubts.get(&line.ordinal) {
                        decision.doubts.insert(line.id, reason.clone());
                        recognized = true;
                    }
                    if let Some(proposal) = parsed.lines.get(&line.ordinal) {
                        recognized = true;
                        if let Some(edit) = judge(&checker, &rules, volume.ordinal, line, proposal)
                        {
                            match &edit {
                                Correction::Accept { .. } => accepted += 1,
                                Correction::Reject { .. } => rejected += 1,
                            }
                            decision.edits.insert(line.id, edit);
                        }
                    }
                }
                if !recognized {
                    return Err(Error::Invalid);
                }
                if cancel.load(Ordering::Acquire) {
                    return Err(yf_provider::Error::Cancelled.into());
                }
                self.store
                    .checkpoint_editor(id, &mut progress, &tag, model, &decision)?;
            }
            scenes += 1;
        }
        let stats = json!({"scenes":scenes,"scenes_reused":reused,"segments_locked":locked,"segments_sent":0,
            "segments_cached":0,"segments_rescued":0,"fallback_scenes":0,"model_switches":0,
            "skipped_locked":0,"skipped_untranslated":0,"skipped_missing":0,
            "segments_written":accepted,"segments_failed":rejected,"edits_accepted":accepted,"edits_rejected":rejected});
        self.qa(id, None)?;
        self.run_report(id, stats, route)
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
