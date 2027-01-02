//! Standalone editor protocol (ADR-0006). Replay only until the correction
//! transaction and the two-pass regression check are both wired.
use super::{App, Error, Result, Route, Runner};
use yf_domain::Language;
use yf_provider::{Message, Replay, Role};
use yf_store::{Scope, draft_hash, lock};
use yf_translate::{
    estimate_source, group_parts,
    prompt::{Notebook, Prompt, PromptContext, editor_request, editor_version},
};

impl App {
    pub fn replay_editor(&mut self, id: i64, tape: &mut Replay) -> Result<()> {
        let _lock = lock(&self.dir, Scope::Volume(id))?;
        let volume = self.active(id)?;
        let lang = Language::normalize(&volume.source_lang).ok_or(Error::Invalid)?;
        let data = self.store.notebook(volume.series_id)?;
        let book: Notebook =
            serde_json::from_str(data.as_deref().unwrap_or("{}")).map_err(|_| Error::Invalid)?;
        let ctx = book.context();
        let system = book.editor(lang);
        let tag = format!("{}@echo@off", editor_version(lang));
        let done = self.store.reviewed_drafts(id, &tag)?;
        let hints = self.store.editor_hints(id)?;
        let lines = self.store.lines(id)?;
        if lines.iter().any(|line| line.editable() && !line.echo) {
            return Err(Error::Offline);
        }
        for scene in lines.chunk_by(|a, b| a.scene_id == b.scene_id) {
            let first = &scene[0];
            let targets = scene.iter().filter(|s| s.editable()).collect::<Vec<_>>();
            if targets.is_empty() || done.contains(&(first.scene_id, draft_hash(scene))) {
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
            for range in &batches {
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
                    route: Route::Echo,
                    provider: tape,
                    store: &self.store,
                    volume: id,
                    scene: first.scene_id,
                };
                let reply = runner.complete(&runner.request(messages), "translate.refine")?;
                if reply.text.trim() != "OK" {
                    return Err(Error::Invalid);
                }
            }
            self.store.checkpoint_unchanged(id, scene, &tag, &batches)?;
        }
        Ok(())
    }
}
