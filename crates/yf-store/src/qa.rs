//! Check and publish one consistent snapshot; a concurrent manual edit may
//! not be followed by findings for the pre-edit text.
use super::{Error, Result, Store};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use serde_json::Value;
use std::{
    collections::{HashMap, HashSet},
    sync::LazyLock,
};
use yf_domain::{Issue, Language, QaHistory, QaLine, sha256};

fn load(db: &Connection, vid: i64, series: i64) -> Result<(Vec<QaLine>, QaHistory)> {
    let mut history = QaHistory::default();
    let mut rules = db.prepare("SELECT code FROM qa_rule_off WHERE series_id=?")?;
    for rule in rules.query_map([series], |r| r.get(0))? {
        history.off.insert(rule?);
    }
    let mut resets = HashMap::<i64, String>::new();
    let mut whole = String::new();
    let mut events = db.prepare(
        "SELECT kind,payload,created_at FROM event WHERE volume_id=?
        AND kind IN ('refine.unresolved','reset.volume','reset.chapters') ORDER BY id",
    )?;
    let mut ev = events.query([vid])?;
    while let Some(row) = ev.next()? {
        let payload: Value =
            serde_json::from_str(&row.get::<_, String>(1)?).map_err(|_| Error::Invalid)?;
        match row.get::<_, String>(0)?.as_str() {
            "reset.volume" => whole = row.get(2)?,
            "reset.chapters" => {
                for chapter in payload["chapters"].as_array().ok_or(Error::Invalid)? {
                    resets.insert(chapter.as_i64().ok_or(Error::Invalid)?, row.get(2)?);
                }
            }
            _ => {
                let (Some(reviewed), Some(doubts)) = (
                    payload["reviewed"].as_object(),
                    payload["doubts"].as_object(),
                ) else {
                    continue;
                };
                for (raw, key) in reviewed {
                    let (Ok(id), Some(key)) = (raw.parse::<i64>(), key.as_str()) else {
                        continue;
                    };
                    let same = history.doubts.get(&id).is_some_and(|(_, k)| k == key);
                    match doubts.get(raw).and_then(Value::as_str) {
                        Some(reason) if !same => {
                            history.doubts.insert(id, (reason.into(), key.into()));
                        }
                        None if same => {
                            history.doubts.remove(&id);
                        }
                        _ => {}
                    }
                }
            }
        }
    }
    let mut rejections = db.prepare(
        "SELECT a.segment_id,a.error FROM translation_attempt a
        JOIN segment g ON g.id=a.segment_id WHERE g.volume_id=? AND a.valid=0
        AND a.error LIKE 'refine: QA kém hơn%' ORDER BY a.id",
    )?;
    history.rejected = rejections
        .query_map([vid], |r| Ok((r.get(0)?, r.get(1)?)))?
        .collect::<rusqlite::Result<_>>()?;
    let mut query = db.prepare(
        "SELECT g.id,v.ordinal,c.ordinal,g.ordinal,g.source_text,g.plain_text,
        t.text,coalesce(t.origin,''),coalesce(t.notes,''),t.flag,coalesce(t.human_locked,0),c.id,
        a.error,a.created_at,(SELECT json_group_array(u.text ORDER BY u.idx) FROM utterance u
        WHERE u.segment_id=g.id AND u.kind='speech')
        FROM segment g JOIN volume v ON v.id=g.volume_id JOIN chapter c ON c.id=g.chapter_id
        LEFT JOIN translation t ON t.segment_id=g.id
        LEFT JOIN translation_attempt a ON t.segment_id IS NULL AND a.id=(
            SELECT max(id) FROM translation_attempt WHERE segment_id=g.id AND valid=0)
        WHERE g.volume_id=? ORDER BY c.ordinal,g.ordinal",
    )?;
    let mut lines = Vec::new();
    let mut rows = query.query([vid])?;
    while let Some(r) = rows.next()? {
        let chapter: i64 = r.get(11)?;
        let since = resets.get(&chapter).unwrap_or(&whole).max(&whole);
        let failure = if r
            .get::<_, Option<String>>(13)?
            .as_ref()
            .is_some_and(|t| t > since)
        {
            r.get(12)?
        } else {
            None
        };
        lines.push(QaLine {
            id: r.get(0)?,
            at: (r.get(1)?, r.get(2)?, r.get(3)?),
            source: r.get(4)?,
            plain: r.get(5)?,
            text: r.get(6)?,
            origin: r.get(7)?,
            notes: r.get(8)?,
            flag: r.get(9)?,
            locked: r.get(10)?,
            failure,
            speech: serde_json::from_str(&r.get::<_, String>(14)?).map_err(|_| Error::Invalid)?,
        });
    }
    Ok((lines, history))
}

fn uncounted(message: &str) -> String {
    static COUNTS: LazyLock<regex::Regex> =
        LazyLock::new(|| regex::Regex::new(r"\d+(?:/\d+)? đoạn(?: \(\d+%\))?").unwrap());
    COUNTS
        .replace_all(message, |m: &regex::Captures| {
            if message[..m.get(0).unwrap().start()].ends_with("chương ") {
                m[0].to_owned()
            } else {
                String::new()
            }
        })
        .into_owned()
}

impl Store {
    pub fn check_volume(
        &mut self,
        vid: i64,
        only: Option<&HashSet<i64>>,
        check: impl FnOnce(Option<&str>, Language, &[QaLine], &QaHistory) -> Result<Vec<Issue>>,
    ) -> Result<Vec<Issue>> {
        let tx = self
            .0
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let (series,lang):(i64,String)=tx.query_row("SELECT series_id,
            coalesce((SELECT json_extract(payload,'$.lang') FROM event WHERE volume_id=?1
            AND kind='source.lang' ORDER BY id DESC LIMIT 1),'en') FROM volume WHERE id=?1 AND archived_at IS NULL",
            [vid],|r|Ok((r.get(0)?,r.get(1)?)))?;
        let notebook: Option<String> = tx
            .query_row("SELECT data FROM bible WHERE series_id=?", [series], |r| {
                r.get(0)
            })
            .optional()?;
        let (lines, history) = load(&tx, vid, series)?;
        let findings = check(
            notebook.as_deref(),
            Language::normalize(&lang).ok_or(Error::Invalid)?,
            &lines,
            &history,
        )?;
        let texts: HashMap<_, _> = lines
            .iter()
            .map(|row| (row.id, row.text.as_deref()))
            .collect();
        let mut dismissed = HashSet::new();
        let mut suppressed = HashSet::new();
        {
            let mut old=tx.prepare("SELECT segment_id,code,message,fingerprint FROM qa_issue WHERE volume_id=? AND resolved=1")?;
            let mut rows = old.query([vid])?;
            while let Some(r) = rows.next()? {
                if r.get::<_, Option<i64>>(0)?.is_none() {
                    suppressed.insert((r.get::<_, String>(1)?, uncounted(&r.get::<_, String>(2)?)));
                }
                if let Some(fp) = r.get::<_, Option<String>>(3)? {
                    dismissed.insert(fp);
                }
            }
        }
        if let Some(ids) = only {
            tx.execute("DELETE FROM qa_issue WHERE volume_id=? AND resolved=0 AND segment_id IN (SELECT value FROM json_each(?))",
                params![vid,serde_json::json!(ids).to_string()])?;
        } else {
            tx.execute(
                "DELETE FROM qa_issue WHERE volume_id=? AND resolved=0",
                [vid],
            )?;
        }
        {
            let mut insert=tx.prepare("INSERT INTO qa_issue(volume_id,segment_id,severity,code,message,fingerprint) VALUES(?,?,?,?,?,?)")?;
            for i in &findings {
                let code = i.code;
                let message = &i.message;
                let fingerprint = match i.segment_id {
                    Some(id) => {
                        if only.is_some_and(|ids| !ids.contains(&id)) {
                            return Err(Error::Invalid);
                        }
                        texts
                            .get(&id)
                            .ok_or(Error::Invalid)?
                            .map(|s| sha256(&format!("{id}\x1f{code}\x1f{message}\x1f{s}")))
                    }
                    None => {
                        if only.is_some() {
                            return Err(Error::Invalid);
                        }
                        if suppressed.contains(&(code.to_owned(), uncounted(message))) {
                            continue;
                        }
                        Some(sha256(&format!("vol\x1f{code}\x1f{message}")))
                    }
                };
                let fp = fingerprint.as_ref().map(|s| &s[..32]);
                if fp.is_some_and(|f| dismissed.contains(f)) {
                    continue;
                }
                insert.execute(params![vid, i.segment_id, i.severity, code, message, fp])?;
            }
        }
        if only.is_none() {
            tx.execute(
                "INSERT INTO event(volume_id,kind,payload) VALUES(?,'qa.checked','{}')",
                [vid],
            )?;
            tx.execute(
                "DELETE FROM event WHERE volume_id=? AND kind='qa.checked' AND id<>?",
                params![vid, tx.last_insert_rowid()],
            )?;
        }
        tx.commit()?;
        Ok(findings)
    }
}
