use super::{Error, Result, Store};
use rusqlite::{OptionalExtension, TransactionBehavior, params};
use yf_domain::{Book, Language, nfc, source_hash};

pub struct Call<'a> {
    pub scene: i64,
    pub purpose: &'a str,
    pub provider: &'a str,
    pub model: &'a str,
    pub usage: &'a yf_domain::Usage,
    pub latency_ms: u64,
    pub error: Option<&'a str>,
}

#[derive(Clone)]
pub struct Line {
    pub model: Option<String>,
    pub speech: Vec<String>,
    pub origin: String,
    pub id: i64,
    pub chapter: i64,
    pub title: String,
    pub scene: i64,
    pub scene_id: i64,
    pub ordinal: usize,
    pub source: String,
    pub plain: String,
    pub tokens: usize,
    pub utterances: Vec<String>,
    pub doc_path: String,
    pub doc_index: i64,
    pub hash: String,
    pub translation: Option<String>,
    pub locked: bool,
    pub echo: bool,
    pub flag: Option<String>,
    pub notes: String,
    pub raw: Option<String>,
}

pub struct SourceChapter {
    pub ordinal: i64,
    pub title: String,
    pub ids: Vec<i64>,
    pub paragraphs: Vec<String>,
}

impl Store {
    pub fn rules(&self, series: i64) -> Result<Vec<yf_domain::rules::Rule>> {
        let mut q = self.0.prepare(
            "SELECT pattern,replacement,is_regex,case_sensitive FROM replace_rule
            WHERE enabled=1 AND (series_id IS NULL OR series_id=?)
            ORDER BY series_id IS NOT NULL,ordinal,id",
        )?;
        Ok(q.query_map([series], |r| {
            Ok(yf_domain::rules::Rule {
                pattern: r.get(0)?,
                replacement: r.get(1)?,
                regex: r.get(2)?,
                sensitive: r.get(3)?,
            })
        })?
        .collect::<rusqlite::Result<_>>()?)
    }
    pub fn source_chapters(&self, vid: i64) -> Result<Vec<SourceChapter>> {
        let mut stmt = self.0.prepare(
            "SELECT c.ordinal,c.title,g.id,g.plain_text FROM chapter c
             LEFT JOIN segment g ON g.chapter_id=c.id WHERE c.volume_id=?
             ORDER BY c.ordinal,g.ordinal",
        )?;
        let mut rows = stmt.query([vid])?;
        let mut chapters = Vec::<SourceChapter>::new();
        while let Some(row) = rows.next()? {
            let ordinal = row.get(0)?;
            if chapters.last().is_none_or(|c| c.ordinal != ordinal) {
                chapters.push(SourceChapter {
                    ordinal,
                    title: row.get(1)?,
                    ids: vec![],
                    paragraphs: vec![],
                })
            }
            if let Some(id) = row.get(2)? {
                let chapter = chapters.last_mut().ok_or(Error::Invalid)?;
                chapter.ids.push(id);
                chapter.paragraphs.push(row.get(3)?);
            }
        }
        Ok(chapters)
    }

    pub fn learned_at(&self, vid: i64) -> Result<Option<String>> {
        Ok(self
            .0
            .query_row(
                "SELECT json_extract(payload,'$.at') FROM event
            WHERE volume_id=?1 AND kind='reference.learned' AND id>
            coalesce((SELECT max(id) FROM event WHERE volume_id=?1 AND kind='reset.notebook'),0)
            ORDER BY id DESC LIMIT 1",
                [vid],
                |r| r.get(0),
            )
            .optional()?
            .flatten())
    }

    pub fn forget_reference_replies(
        &mut self,
        vid: i64,
        remove: impl FnOnce() -> std::io::Result<bool>,
    ) -> Result<bool> {
        let tx = self
            .0
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        // A job waiting for an event after this ID must still see the next stop.
        tx.execute(
            "UPDATE event SET kind='deleted',payload='{}' WHERE
            id=(SELECT max(id) FROM event) AND volume_id=? AND kind='reference.reply'",
            [vid],
        )?;
        tx.execute(
            "DELETE FROM event WHERE volume_id=? AND kind='reference.reply'",
            [vid],
        )?;
        let removed = remove()?;
        tx.commit()?;
        Ok(removed)
    }

    pub fn utc_now(&self) -> Result<String> {
        Ok(self.0.query_row(
            "SELECT strftime('%Y-%m-%dT%H:%M:%S+00:00','now')",
            [],
            |r| r.get(0),
        )?)
    }
    pub fn import(
        &mut self,
        book: &Book,
        series: &str,
        number: Option<i64>,
        path: &str,
        digest: &str,
        publish: impl FnOnce() -> Result<bool>,
    ) -> Result<i64> {
        let tx = self
            .0
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let name = nfc(series.trim());
        if name.trim().is_empty() {
            return Err(Error::Invalid);
        }
        let existing = tx
            .prepare("SELECT id,name FROM series ORDER BY name=? DESC,id")?
            .query_map([&name], |r| {
                Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?))
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        let sid = if let Some((id, _)) = existing
            .iter()
            .find(|(_, s)| nfc(s).to_lowercase() == name.to_lowercase())
        {
            *id
        } else {
            tx.execute("INSERT INTO series(name) VALUES(?)", [name])?;
            tx.last_insert_rowid()
        };
        let ordinal=match number{
            Some(n)=>n,
            None=>tx.query_row("SELECT coalesce(max(ordinal),0)+1 FROM volume WHERE series_id=? AND archived_at IS NULL",[sid],|r|r.get(0))?
        };
        if !(1..=9999).contains(&ordinal)
            || tx
                .prepare(
                    "SELECT 1 FROM volume WHERE series_id=?
            AND archived_at IS NULL AND (source_sha256=? OR ordinal=?)",
                )?
                .exists(params![sid, digest, ordinal])?
        {
            return Err(Error::Invalid);
        }
        // Reusing a vacated number requires the notebook remap, not a simple insert.
        if tx
            .prepare(
                "SELECT 1 FROM event e LEFT JOIN volume v ON v.id=e.volume_id WHERE
            e.kind IN ('series.place','removed') AND json_extract(e.payload,'$.ordinal')=?
            AND coalesce(json_extract(e.payload,'$.series_id'),v.series_id)=?",
            )?
            .exists([ordinal, sid])?
        {
            return Err(Error::Invalid);
        }
        tx.execute(
            "INSERT INTO volume(series_id,ordinal,title,source_path,source_sha256,pipeline_version)
            VALUES(?,?,?,?,?,?)",
            params![sid, ordinal, book.title, path, digest, book.pipeline],
        )?;
        let vid = tx.last_insert_rowid();
        let event = |kind: &str, payload: serde_json::Value| {
            tx.execute(
                "INSERT INTO event(volume_id,kind,payload) VALUES(?,?,?)",
                params![vid, kind, payload.to_string()],
            )
        };
        if book.language == Language::Ja {
            event("source.lang", serde_json::json!({"lang":"ja"}))?;
        }
        let mut count = 0;
        for (ci, ch) in book.chapters.iter().enumerate() {
            tx.execute(
                "INSERT INTO chapter(volume_id,ordinal,doc_path,title,token_estimate)
                VALUES(?,?,?,?,?)",
                params![vid, ci as i64 + 1, ch.doc_path, ch.title, ch.tokens],
            )?;
            let cid = tx.last_insert_rowid();
            let mut line = 0;
            for (si, scene) in ch.scenes.iter().enumerate() {
                tx.execute(
                    "INSERT INTO scene(chapter_id,ordinal,token_estimate) VALUES(?,?,?)",
                    params![cid, si as i64 + 1, scene.tokens],
                )?;
                let scene_id = tx.last_insert_rowid();
                for seg in &scene.segments {
                    line += 1;
                    count += 1;
                    tx.prepare_cached("INSERT INTO segment(volume_id,chapter_id,scene_id,ordinal,
                        doc_path,doc_index,kind,source_text,plain_text,source_hash) VALUES(?,?,?,?,?,?,?,?,?,?)")?
                        .execute(params![vid,cid,scene_id,line,seg.doc_path,seg.doc_index,seg.kind,
                            seg.source,seg.plain,source_hash(&seg.source)])?;
                    let id = tx.last_insert_rowid();
                    for u in &seg.utterances {
                        tx.prepare_cached(
                            "INSERT INTO utterance(segment_id,idx,kind,text) VALUES(?,?,?,?)",
                        )?
                        .execute(params![id, u.index, u.kind, u.text])?;
                    }
                }
            }
        }
        if count == 0 {
            return Err(Error::Invalid);
        }
        event(
            "import",
            serde_json::json!({"chapters":book.chapters.len(),"segments":count}),
        )?;
        if !book.gaps.is_empty() {
            event("coverage", serde_json::json!({"documents":book.gaps}))?;
        }
        tx.execute("INSERT INTO translation(segment_id,text,origin,human_locked,locked_at)
            SELECT g.id,o.text,'override',1,strftime('%Y-%m-%dT%H:%M:%fZ','now') FROM segment g
            JOIN human_override o ON o.series_id=? AND o.source_hash=g.source_hash WHERE g.volume_id=?",
            [sid,vid])?;
        let placed = publish()?;
        if let Err(error) = tx.commit() {
            if placed {
                let cleanup = self
                    .0
                    .transaction_with_behavior(TransactionBehavior::Immediate)?;
                let name = path.rsplit(['/', '\\']).next().ok_or(Error::Invalid)?;
                let used = cleanup
                    .prepare("SELECT 1 FROM volume WHERE substr(source_path,-length(?1))=?1")?
                    .exists([name])?;
                if !used {
                    std::fs::remove_file(path)?;
                }
                cleanup.commit()?;
            }
            return Err(error.into());
        }
        Ok(vid)
    }

    pub fn notebook(&self, series: i64) -> Result<Option<String>> {
        Ok(self
            .0
            .query_row("SELECT data FROM bible WHERE series_id=?", [series], |r| {
                r.get(0)
            })
            .optional()?)
    }

    pub fn snapshot(&self, series: i64, data: &str) -> Result<String> {
        let key = yf_domain::sha256(data)[..24].to_string();
        self.0.execute(
            "INSERT INTO bible_snapshot(hash,series_id,data) VALUES(?,?,?)
            ON CONFLICT(hash) DO NOTHING",
            params![key, series, data],
        )?;
        if !self
            .0
            .prepare("SELECT 1 FROM bible_snapshot WHERE hash=? AND data=?")?
            .exists(params![key, data])?
        {
            return Err(Error::Invalid);
        }
        Ok(key)
    }

    pub fn turn(&self, scene: i64) -> Result<Option<(String, String)>> {
        Ok(self
            .0
            .query_row(
                "SELECT request,response FROM scene_turn WHERE scene_id=?",
                [scene],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?)
    }

    fn pending(db: &rusqlite::Connection, vid: i64) -> Result<bool> {
        Ok(db
            .prepare(
                "SELECT 1 FROM segment g LEFT JOIN translation t ON t.segment_id=g.id
            LEFT JOIN scene_turn st ON st.scene_id=g.scene_id
            WHERE g.volume_id=?1 AND (t.segment_id IS NULL OR (t.human_locked=0 AND
                (t.flag='restart' OR (t.flag='stale' AND st.scene_id IS NULL))))",
            )?
            .exists([vid])?)
    }

    pub fn prepare_live(&mut self, vid: i64, model: &str) -> Result<()> {
        let tx = self
            .0
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        // A controlled run must never continue on another model's output.
        if tx.prepare("SELECT 1 FROM translation t JOIN segment g ON g.id=t.segment_id
            WHERE g.volume_id=?1 AND t.human_locked=0 AND t.model IS NOT 'echo' AND t.model IS NOT ?2
            UNION ALL SELECT 1 FROM scene_turn t JOIN scene s ON s.id=t.scene_id
            JOIN chapter c ON c.id=s.chapter_id WHERE c.volume_id=?1 AND t.model IS NOT 'echo'
            AND t.model IS NOT ?2")?.exists(params![vid,model])? {
            return Err(Error::Invalid);
        }
        tx.execute(
            "DELETE FROM scene_turn WHERE model='echo' AND scene_id IN
            (SELECT s.id FROM scene s JOIN chapter c ON c.id=s.chapter_id WHERE c.volume_id=?)",
            [vid],
        )?;
        tx.execute(
            "DELETE FROM translation WHERE model='echo' AND human_locked=0
            AND segment_id IN (SELECT id FROM segment WHERE volume_id=?)",
            [vid],
        )?;
        if Self::pending(&tx, vid)? {
            tx.execute(
                "UPDATE volume SET status='translating' WHERE id=? AND archived_at IS NULL",
                [vid],
            )?;
        }
        tx.commit()?;
        Ok(())
    }

    pub fn save_turn(
        &mut self,
        scene: i64,
        request: &str,
        key: &str,
        model: &str,
    ) -> Result<String> {
        // The editor does not take the volume lock. Read its latest committed text
        // under the same write transaction that publishes the checkpoint.
        let tx = self
            .0
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        // Never checkpoint an old line as a successful refresh, or let it
        // re-enter the provider history after failed repairs.
        if tx
            .prepare(
                "SELECT 1 FROM segment g JOIN translation t ON t.segment_id=g.id
            LEFT JOIN scene_turn st ON st.scene_id=g.scene_id
            WHERE g.scene_id=? AND t.human_locked=0 AND (t.flag='restart'
                OR (t.flag='stale' AND st.scene_id IS NULL))",
            )?
            .exists([scene])?
        {
            return Ok(String::new());
        }
        let response:String=tx.query_row(
            "SELECT coalesce(group_concat('[' || g.ordinal || '] ' || coalesce(t.raw_text,t.text)
             || CASE WHEN t.notes='' THEN '' ELSE ' ' || t.notes END, char(10) ORDER BY g.ordinal),'')
             FROM segment g JOIN translation t ON t.segment_id=g.id WHERE g.scene_id=?",
            [scene],|r|r.get(0))?;
        // A dry run cannot supersede a real turn, even if the scene is incomplete.
        tx.execute("INSERT INTO scene_turn(scene_id,request,response,snapshot_hash,model)
            VALUES(?,?,?,?,?) ON CONFLICT(scene_id) DO UPDATE SET
            request=excluded.request,response=excluded.response,snapshot_hash=excluded.snapshot_hash,
            created_at=excluded.created_at,model=excluded.model WHERE scene_turn.model='echo' OR scene_turn.model=excluded.model",
            params![scene,request,response,key,model])?;
        tx.commit()?;
        Ok(response)
    }

    pub fn model_cache(&self, key: &str, model: &str) -> Result<Option<(String, String)>> {
        Ok(self
            .0
            .prepare_cached(
                "SELECT text,notes FROM translation_cache
            WHERE cache_key=? AND model=?",
            )?
            .query_row([key, model], |r| Ok((r.get(0)?, r.get(1)?)))
            .optional()?)
    }

    pub fn failed_line(&self, segment: i64, key: &str, why: &str, model: &str) -> Result<()> {
        self.0.execute(
            "INSERT INTO translation_attempt(segment_id,text,origin,model,cache_key,valid,error)
            SELECT ?1,'','llm',?4,?2,0,substr(?3,1,500) WHERE NOT EXISTS
            (SELECT 1 FROM translation WHERE segment_id=?1)",
            params![segment, key, why, model],
        )?;
        Ok(())
    }

    pub fn record_call(&self, call: Call<'_>) -> Result<()> {
        let u = call.usage;
        let sql = |v: u64| i64::try_from(v).map_err(|_| Error::Invalid);
        if self.0.execute(
            "INSERT INTO llm_call(volume_id,chapter_id,scene_id,purpose,provider,model,
            input_tokens,cache_hit_tokens,cache_miss_tokens,output_tokens,reasoning_tokens,
            latency_ms,cost_usd,error,error_code)
            SELECT c.volume_id,c.id,s.id,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?12
            FROM scene s JOIN chapter c ON c.id=s.chapter_id WHERE s.id=?1",
            params![
                call.scene,
                call.purpose,
                call.provider,
                call.model,
                sql(u.input_tokens)?,
                sql(u.cache_hit_tokens)?,
                sql(u.cache_miss_tokens)?,
                sql(u.output_tokens)?,
                sql(u.reasoning_tokens)?,
                sql(call.latency_ms)?,
                u.cost_usd.unwrap_or_default(),
                call.error
            ],
        )? != 1
        {
            return Err(Error::Invalid);
        }
        Ok(())
    }

    pub fn spent(&self, vid: i64) -> Result<f64> {
        Ok(self.0.query_row(
            "SELECT coalesce(sum(cost_usd),0.0) FROM llm_call WHERE volume_id=?",
            [vid],
            |r| r.get(0),
        )?)
    }

    pub fn volume_cost(&self, vid: i64) -> Result<serde_json::Value> {
        Ok(self.0.query_row("SELECT count(*),coalesce(sum(input_tokens),0),
            coalesce(sum(output_tokens),0),coalesce(sum(cache_hit_tokens),0),
            coalesce(sum(cache_miss_tokens),0),coalesce(sum(cost_usd),0)
            FROM llm_call WHERE volume_id=?",[vid],|row|{
                Ok(serde_json::json!({"calls":row.get::<_,i64>(0)?,"input_tokens":row.get::<_,i64>(1)?,
                "output_tokens":row.get::<_,i64>(2)?,"cache_hit_tokens":row.get::<_,i64>(3)?,
                "cache_miss_tokens":row.get::<_,i64>(4)?,"cost_usd":row.get::<_,f64>(5)?}))
            })?)
    }

    pub fn finish_translation(
        &mut self,
        vid: i64,
        stats: &serde_json::Value,
        model: &str,
    ) -> Result<()> {
        let tx = self
            .0
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let status = if Self::pending(&tx, vid)? {
            "translating"
        } else {
            "translated"
        };
        tx.execute(
            "UPDATE volume SET status=?3 WHERE id=?1 AND archived_at IS NULL
            AND NOT EXISTS (SELECT 1 FROM segment g JOIN translation t ON g.id=t.segment_id
            WHERE g.volume_id=?1 AND t.human_locked=0 AND t.model IS NOT ?2)",
            params![vid, model, status],
        )?;
        tx.execute(
            "INSERT INTO event(volume_id,kind,payload) VALUES(?,'translate.done',?)",
            params![vid, stats.to_string()],
        )?;
        tx.commit()?;
        Ok(())
    }

    pub fn lines(&self, vid: i64) -> Result<Vec<Line>> {
        let mut query = self.0.prepare(
            "SELECT g.id,c.ordinal,c.title,s.ordinal,g.ordinal,g.source_text,
            g.doc_path,g.doc_index,g.source_hash,t.text,coalesce(t.human_locked,0),
            coalesce(t.model='echo' AND t.human_locked=0,0),g.plain_text,s.token_estimate,
            (SELECT group_concat(g.ordinal || '#' || u.idx ||
              CASE WHEN u.kind='thought' THEN '(nghĩ)' ELSE '' END,' ' ORDER BY u.idx)
              FROM utterance u WHERE u.segment_id=g.id),coalesce(t.notes,''),t.raw_text,s.id,t.flag,t.model,coalesce(t.origin,''),
            (SELECT json_group_array(u.text ORDER BY u.idx) FROM utterance u
             WHERE u.segment_id=g.id AND u.kind='speech') FROM segment g
            JOIN chapter c ON c.id=g.chapter_id JOIN scene s ON s.id=g.scene_id
            LEFT JOIN translation t ON t.segment_id=g.id
            WHERE g.volume_id=? ORDER BY c.ordinal,g.ordinal",
        )?;
        Ok(query
            .query_map([vid], |r| {
                Ok(Line {
                    id: r.get(0)?,
                    chapter: r.get(1)?,
                    title: r.get(2)?,
                    scene: r.get(3)?,
                    scene_id: r.get(17)?,
                    flag: r.get(18)?,
                    model: r.get(19)?,
                    origin: r.get(20)?,
                    speech: serde_json::from_str(&r.get::<_, String>(21)?).map_err(|e| {
                        rusqlite::Error::FromSqlConversionFailure(
                            21,
                            rusqlite::types::Type::Text,
                            Box::new(e),
                        )
                    })?,
                    ordinal: r.get::<_, u32>(4)? as usize,
                    source: r.get(5)?,
                    plain: r.get(12)?,
                    tokens: r.get::<_, u32>(13)? as usize,
                    utterances: r
                        .get::<_, Option<String>>(14)?
                        .unwrap_or_default()
                        .split_whitespace()
                        .map(str::to_owned)
                        .collect(),
                    doc_path: r.get(6)?,
                    doc_index: r.get(7)?,
                    hash: r.get(8)?,
                    translation: r.get(9)?,
                    notes: r.get(15)?,
                    raw: r.get(16)?,
                    locked: r.get(10)?,
                    echo: r.get(11)?,
                })
            })?
            .collect::<rusqlite::Result<_>>()?)
    }
}

impl Line {
    pub fn editable(&self) -> bool {
        self.translation.is_some()
            && !self.locked
            && !matches!(self.flag.as_deref(), Some("stale" | "restart"))
    }
}

// The checkpoint describes the draft last seen, not the glossary. Keep empty slots
// for untranslated lines. A translator's footnote alone never warrants another call.
pub fn draft_hash(scene: &[Line]) -> String {
    let parts = scene
        .iter()
        .map(|s| {
            let Some(text) = s.translation.as_ref() else {
                return String::new();
            };
            let notes = if yf_domain::has_translator_note(&s.notes) {
                yf_domain::without_translator_note(&s.notes)
            } else {
                s.notes.clone()
            };
            let old = if !s.locked && !s.editable() {
                "\x1fold"
            } else {
                ""
            };
            format!(
                "{}\x1f{text}\x1f{notes}\x1f{}{old}",
                s.id,
                u8::from(s.locked)
            )
        })
        .collect::<Vec<_>>();
    yf_domain::sha256(&parts.join("\x1e"))[..24].to_owned()
}

impl Store {
    pub fn editor_hints(&self, id: i64) -> Result<std::collections::HashMap<i64, Vec<String>>> {
        let mut q=self.0.prepare("SELECT segment_id,code,message FROM qa_issue WHERE volume_id=? AND resolved=0 AND segment_id IS NOT NULL AND code NOT IN ('untranslated','override') ORDER BY CASE severity WHEN 'error' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END,segment_id")?;
        let mut hints = std::collections::HashMap::<i64, Vec<String>>::new();
        let mut rows = q.query([id])?;
        while let Some(r) = rows.next()? {
            hints.entry(r.get(0)?).or_default().push(format!(
                "[{}] {}",
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?
            ));
        }
        Ok(hints)
    }
    pub fn reviewed_drafts(
        &self,
        id: i64,
        tag: &str,
    ) -> Result<std::collections::HashSet<(i64, String)>> {
        let mut q = self
            .0
            .prepare("SELECT payload FROM event WHERE volume_id=? AND kind='refine.scene'")?;
        let mut done = std::collections::HashSet::new();
        let mut rows = q.query([id])?;
        while let Some(r) = rows.next()? {
            let e: serde_json::Value =
                serde_json::from_str(&r.get::<_, String>(0)?).map_err(|_| Error::Invalid)?;
            if e["tag"] == tag
                && let (Some(scene), Some(draft)) = (e["scene_id"].as_i64(), e["draft"].as_str())
            {
                done.insert((scene, draft.to_owned()));
            }
        }
        Ok(done)
    }
}

pub enum Correction {
    Accept {
        raw: String,
        text: String,
        notes: String,
    },
    Reject {
        text: String,
        error: String,
    },
}

#[derive(Default)]
pub struct EditorBatch {
    pub previous_tag: Option<String>,
    pub range: std::ops::Range<usize>,
    pub doubts: std::collections::HashMap<i64, String>,
    pub edits: std::collections::HashMap<i64, Correction>,
}

// The cursor advances only after commit. Persist completed batches even if
// the next call fails, but never checkpoint a partially reviewed scene.
pub struct EditorProgress {
    scene: Vec<Line>,
    next: usize,
}
impl EditorProgress {
    pub fn lines(&self) -> &[Line] {
        &self.scene
    }

    pub fn new(scene: &[Line]) -> Self {
        Self {
            scene: scene.to_vec(),
            next: 0,
        }
    }
}
impl Store {
    pub fn checkpoint_editor(
        &mut self,
        vid: i64,
        progress: &mut EditorProgress,
        tag: &str,
        model: &str,
        batch: &EditorBatch,
    ) -> Result<()> {
        if batch.range.start != progress.next || batch.range.is_empty() {
            return Err(Error::Invalid);
        }
        let scene = &progress.scene;
        let sid = scene.first().ok_or(Error::Invalid)?.scene_id;
        let tx = self
            .0
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        {
            let mut q=tx.prepare("SELECT s.id,t.text,coalesce(t.notes,''),coalesce(t.human_locked,0),t.flag,t.raw_text,s.source_hash,t.model FROM segment s LEFT JOIN translation t ON t.segment_id=s.id WHERE s.volume_id=? AND s.scene_id=? ORDER BY s.ordinal")?;
            let mut rows = q.query([vid, sid])?;
            for line in scene {
                let r = rows.next()?.ok_or(Error::Busy)?;
                if line.id != r.get::<_, i64>(0)?
                    || line.translation != r.get::<_, Option<String>>(1)?
                    || line.notes != r.get::<_, String>(2)?
                    || line.locked != r.get::<_, bool>(3)?
                    || line.flag != r.get::<_, Option<String>>(4)?
                    || line.raw != r.get::<_, Option<String>>(5)?
                    || line.hash != r.get::<_, String>(6)?
                    || line.model != r.get::<_, Option<String>>(7)?
                {
                    return Err(Error::Busy);
                }
            }
            if rows.next()?.is_some() {
                return Err(Error::Busy);
            }
        }
        let mut result = scene.clone();
        let mut targets = result
            .iter_mut()
            .filter(|l| l.editable())
            .collect::<Vec<_>>();
        let mut reviewed = serde_json::Map::new();
        let mut doubts = serde_json::Map::new();
        for s in targets.get_mut(batch.range.clone()).ok_or(Error::Invalid)? {
            if s.model.as_deref() != Some(model) {
                return Err(Error::Invalid);
            }
            if let Some(reason) = batch.doubts.get(&s.id) {
                doubts.insert(
                    s.id.to_string(),
                    serde_json::json!(reason.chars().take(300).collect::<String>()),
                );
            }
            let key = yf_domain::sha256(s.translation.as_deref().ok_or(Error::Invalid)?);
            reviewed.insert(s.id.to_string(), serde_json::json!(&key[..16]));
            match batch.edits.get(&s.id) {
                Some(Correction::Accept { raw, text, notes }) => {
                    yf_domain::check_line(&s.source, text).map_err(|_| Error::Invalid)?;
                    if !Self::write_machine(
                        &tx,
                        s.id,
                        super::Machine {
                            text,
                            raw: Some(raw),
                            model,
                            origin: super::Origin::Model,
                            key: Some(""),
                            notes,
                            flag: None,
                        },
                    )? {
                        return Err(Error::Invalid);
                    }
                    let (stored, base) = super::machine_text(text, Some(raw));
                    s.translation = Some(stored);
                    s.notes = notes.clone();
                    s.raw = base;
                    s.origin = "llm".into();
                    s.flag = None;
                }
                Some(Correction::Reject { text, error }) => {
                    tx.execute(
                        "INSERT INTO translation_attempt(segment_id,text,origin,model,valid,error)
                            VALUES(?,substr(?,1,2000),'llm',?,0,substr(?,1,500))",
                        params![s.id, text, model, format!("refine: {error}")],
                    )?;
                }
                None => (),
            }
        }
        tx.execute(
            "INSERT INTO event(volume_id,kind,payload) VALUES(?,'refine.unresolved',?)",
            params![
                vid,
                serde_json::json!({"reviewed":reviewed,"doubts":doubts}).to_string()
            ],
        )?;
        let complete = batch.range.end == targets.len();
        let draft = draft_hash(&result);
        // In both mode, a later edit must not invalidate the just-completed
        // session pass, even if the next editor batch is interrupted.
        let carry = batch
            .previous_tag
            .as_deref()
            .filter(|_| draft != draft_hash(scene));
        for tag in carry.into_iter().chain(complete.then_some(tag)) {
            tx.execute(
                "INSERT INTO event(volume_id,kind,payload) VALUES(?,'refine.scene',?)",
                params![
                    vid,
                    serde_json::json!({"scene_id":sid,"tag":tag,"draft":draft}).to_string()
                ],
            )?;
        }
        tx.commit()?;
        progress.next = batch.range.end;
        progress.scene = result;

        Ok(())
    }
}

pub struct ScanChapter {
    pub id: i64,
    pub ordinal: i64,
    pub title: String,
    pub scenes: Vec<Vec<String>>,
    pub lines: Vec<(i64, String)>,
}

impl Store {
    /// Preserve empty chapters and the original segment numbering, even across scene breaks.
    pub fn scan_chapters(&self, volume: i64) -> Result<Vec<ScanChapter>> {
        let mut stmt = self.0.prepare(
            "SELECT c.id,c.ordinal,c.title,g.scene_id,g.ordinal,g.plain_text
            FROM chapter c LEFT JOIN segment g ON g.chapter_id=c.id
            WHERE c.volume_id=? ORDER BY c.ordinal,g.ordinal",
        )?;
        let mut rows = stmt.query([volume])?;
        let mut chapters = Vec::<ScanChapter>::new();
        let mut previous = None;
        while let Some(row) = rows.next()? {
            let id = row.get(0)?;
            if chapters.last().is_none_or(|c| c.id != id) {
                chapters.push(ScanChapter {
                    id,
                    ordinal: row.get(1)?,
                    title: row.get(2)?,
                    scenes: vec![],
                    lines: vec![],
                });
                previous = None;
            }
            let Some(n) = row.get::<_, Option<i64>>(4)? else {
                continue;
            };
            let chapter = chapters.last_mut().ok_or(Error::Invalid)?;
            let scene = row.get::<_, Option<i64>>(3)?;
            if chapter.scenes.is_empty() || scene != previous {
                chapter.scenes.push(vec![]);
            }
            previous = scene;
            let text: String = row.get(5)?;
            chapter
                .scenes
                .last_mut()
                .ok_or(Error::Invalid)?
                .push(format!("[{n}] {text}"));
            chapter.lines.push((n, text));
        }
        Ok(chapters)
    }

    pub fn prescan<T: serde::de::DeserializeOwned>(
        &self,
        volume: i64,
        chapter: i64,
        stage: &str,
    ) -> Result<Option<T>> {
        let raw = self
            .0
            .query_row(
                "SELECT data FROM prescan_result WHERE volume_id=? AND chapter_id=? AND stage=?",
                params![volume, chapter, stage],
                |r| r.get::<_, String>(0),
            )
            .optional()?;
        raw.map(|s| serde_json::from_str(&s).map_err(|_| Error::Invalid))
            .transpose()
    }

    pub fn save_prescan(
        &mut self,
        volume: i64,
        chapter: i64,
        stage: &str,
        data: &impl serde::Serialize,
    ) -> Result<()> {
        let json = serde_json::to_string(data).map_err(|_| Error::Invalid)?;
        let tx = self
            .0
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let written=tx.execute("INSERT INTO prescan_result(volume_id,chapter_id,stage,data)
            SELECT ?1,?2,?3,?4 WHERE ?2=0 OR EXISTS(SELECT 1 FROM chapter WHERE volume_id=?1 AND id=?2)
            ON CONFLICT(volume_id,stage,chapter_id) DO UPDATE SET data=excluded.data",
            params![volume,chapter,stage,json])?;
        if written != 1 {
            return Err(Error::Invalid);
        }
        tx.commit()?;
        Ok(())
    }
}
