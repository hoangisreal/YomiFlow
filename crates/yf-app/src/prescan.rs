//! Offline Phase 1 replay. Never publish a notebook or advance volume status here.
use super::{App, Error, Result};
use std::collections::BTreeMap;
use yf_domain::Language;
use yf_provider::{Message, Provider, Replay, Request, Role};
use yf_store::{Scope, lock};
use yf_translate::prescan::{
    CastList, ChapterFacts, Digest, MapError, OutputRoom, Prescan, Reduced, japanese_address_cues,
};

const MODEL: &str = "echo";

fn ask(tape: &mut Replay, system: &str, user: String, limit: Option<u32>) -> Result<String> {
    let mut request = Request::text(
        MODEL,
        vec![
            Message {
                role: Role::System,
                content: system.into(),
            },
            Message {
                role: Role::User,
                content: user,
            },
        ],
    );
    request.temperature = Some(0.2);
    request.json_mode = true;
    request.max_output_tokens = limit;
    Ok(tape.complete(&request)?.text)
}

impl App {
    /// Single-volume replay with no earlier notebook, on a disposable database.
    pub fn replay_prescan(&mut self, id: i64, tape: &mut Replay) -> Result<Reduced> {
        let _lock = lock(&self.dir, Scope::Volume(id))?;
        let volume = self.volume(id, false)?;
        let language = Language::normalize(&volume.source_lang).ok_or(Error::Invalid)?;
        let scan = Prescan::new(language);
        let mut chapters = vec![];
        let mut lines = BTreeMap::new();
        for ch in self.store.scan_chapters(id)? {
            let chapter = scan.chapter(MODEL, ch.ordinal, &ch.title, &ch.scenes);
            if language == Language::Ja {
                lines.extend(ch.lines.into_iter().map(|(i, s)| ((ch.ordinal, i), s)));
            }
            chapters.push((ch.id, ch.ordinal, chapter));
        }
        let texts: Vec<_> = chapters.iter().map(|(_, _, ch)| ch.text()).collect();
        let request = scan.cast(MODEL, &texts, &[]);
        let cast: CastList = if let Some(cached) = self.store.prescan(id, 0, &request.stage)? {
            cached
        } else {
            let reply = ask(tape, request.system, request.user, None)?;
            let cast: CastList = serde_json::from_str(&reply).map_err(|_| Error::Invalid)?;
            self.store.save_prescan(id, 0, &request.stage, &cast)?;
            cast
        };
        let mut room = OutputRoom::new(None);
        let mut maps = BTreeMap::new();
        let mut order = vec![];
        let mut todo = vec![];
        for ((cid, n, ch), text) in chapters.into_iter().zip(texts) {
            let evidence = scan.evidence(&text);
            if let Some(mut cached) = self.store.prescan::<ChapterFacts>(id, cid, &ch.stage)? {
                cached.interactions.retain(|i| evidence.supports(&i.quote));
                maps.insert(n, cached);
                order.push(n);
            } else {
                todo.push((cid, n, ch, evidence));
            }
        }
        for (cid, n, ch, evidence) in todo {
            let mut parts = vec![];
            for part in ch.requests(&cast.characters) {
                let split = part.stage != ch.stage;
                if split && let Some(cached) = self.store.prescan(id, cid, &part.stage)? {
                    parts.push(cached);
                    continue;
                }
                let facts = part
                    .read(&mut room, |user, cap| {
                        let reply =
                            ask(tape, part.system, user, Some(cap)).map_err(MapError::Other)?;
                        serde_json::from_str(&reply).map_err(|_| MapError::Other(Error::Invalid))
                    })
                    .map_err(|failure| match failure {
                        MapError::Other(e) => e,
                        MapError::Truncated(_) => Error::Provider(yf_provider::Error::Truncated),
                    })?;
                if split {
                    self.store.save_prescan(id, cid, &part.stage, &facts)?;
                }
                parts.push(facts);
            }
            let mut facts = if parts.len() == 1 {
                parts.pop().ok_or(Error::Invalid)?
            } else {
                ChapterFacts::merge(parts)
            };
            facts.interactions.retain(|it| evidence.supports(&it.quote));
            self.store.save_prescan(id, cid, &ch.stage, &facts)?;
            maps.insert(n, facts);
            order.push(n);
        }
        let cues = japanese_address_cues(order.into_iter().map(|n| (n, &maps[&n])), &lines);
        let request = scan.reduce(
            MODEL,
            false,
            Digest {
                cast: &cast,
                maps: &maps,
                established: &[],
                cues: &cues,
                known_terms: &[],
            },
        );
        if let Some(cached) = self.store.prescan::<Reduced>(id, 0, &request.stage)?
            && cached.valid_for(&cast, true)
        {
            return Ok(cached);
        }
        let reply = ask(tape, request.system, request.user, Some(32000))?;
        let reduced: Reduced = serde_json::from_str(&reply).map_err(|_| Error::Invalid)?;
        if !reduced.valid_for(&cast, false) {
            return Err(Error::Invalid);
        }
        self.store.save_prescan(id, 0, &request.stage, &reduced)?;
        Ok(reduced)
    }
}
