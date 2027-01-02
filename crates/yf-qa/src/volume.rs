use super::*;
use crate::segment::spelling;
use std::collections::{BTreeMap, HashMap, HashSet};
use yf_domain::{Language, QaHistory, QaLine, sha256};
use yf_domain::{notebook::Edge, speech_notes, spoken, translator_note};
const ADDRESS_WORDS: &[&str] = &[
    "anh",
    "bà",
    "bác",
    "bé",
    "bạn",
    "bệ",
    "bọn",
    "bố",
    "bối",
    "bồ",
    "bổn",
    "chàng",
    "cháu",
    "chú",
    "chúng",
    "chị",
    "chủ",
    "con",
    "các",
    "cô",
    "cưng",
    "cậu",
    "cụ",
    "dì",
    "dượng",
    "em",
    "huynh",
    "hạ",
    "hậu",
    "hắn",
    "hội",
    "khanh",
    "kouhai",
    "lão",
    "lớp",
    "mi",
    "muội",
    "mày",
    "mình",
    "mấy",
    "mẹ",
    "mợ",
    "ngài",
    "ngươi",
    "người",
    "nhân",
    "nhóc",
    "nàng",
    "này",
    "nó",
    "nương",
    "onee-chan",
    "onee-sama",
    "onii-chan",
    "onii-sama",
    "phó",
    "phụ",
    "qua",
    "quý",
    "senpai",
    "sensei",
    "sư",
    "ta",
    "tao",
    "thím",
    "thư",
    "thầy",
    "thị",
    "tiền",
    "tiểu",
    "trưởng",
    "trẫm",
    "tui",
    "tôi",
    "tịch",
    "tớ",
    "tỷ",
    "y",
    "ông",
    "điện",
    "đây",
    "đại",
    "đấy",
    "đằng",
    "đệ",
    "ả",
    "ấy",
];
const SWITCHABLE: &[&str] = &[
    "english",
    "japanese",
    "pronoun",
    "pronoun_flip",
    "role_swap",
    "quotes",
    "utterances",
    "repeat",
    "length",
    "glossary",
    "glossary_drift",
    "bible_suspect",
];
fn warning(code: &'static str, message: String) -> Issue {
    Issue {
        code,
        message,
        segment_id: None,
        severity: "warning",
    }
}
fn register(w: &str) -> Option<u8> {
    match w {
        "tớ" | "cậu" | "bạn" => Some(1),
        "tao" | "mày" => Some(2),
        "ngươi" => Some(3),
        "ông" | "bà" => Some(4),
        "anh" | "em" | "chị" | "cô" => Some(5),
        _ => None,
    }
}
fn plain(s: &str) -> String {
    re!(r"<\s*/?\s*t\d+\s*/?\s*>")
        .replace_all(s, "")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}
fn pair(mark: &str) -> Option<(String, String)> {
    let terms = mark
        .split(['/', ','])
        .map(|s| s.trim().to_lowercase())
        .collect::<Vec<_>>();
    let [a, b] = terms.as_slice() else {
        return None;
    };
    terms
        .iter()
        .all(|term| {
            let mut words = re!(r"[\s/,;|]+")
                .split(term)
                .filter(|s| !s.is_empty())
                .peekable();
            words.peek().is_some() && words.all(|w| ADDRESS_WORDS.contains(&w))
        })
        .then(|| (a.clone(), b.clone()))
}

#[derive(Default)]
struct Registers {
    before: HashSet<u8>,
    previous: Vec<String>,
    switches: usize,
}
impl Registers {
    fn check(&mut self, quote: &str, pair: &str, row: &QaLine, findings: &mut Vec<Issue>) {
        let mut terms = forbidden_pronouns(quote, "", "", None, &Turned::new());
        let mut seen = HashSet::new();
        terms.retain(|w| seen.insert(w.clone()));
        let current: HashSet<_> = terms.iter().filter_map(|w| register(w)).collect();
        if current.is_empty() {
            return;
        }
        if !self.before.is_empty() && current.is_disjoint(&self.before) && self.switches < 3 {
            self.switches += 1;
            findings.push(warning("pronoun_flip",format!("{pair}: đổi xưng hô từ “{}” sang “{}” ở chương {} đoạn {} mà sổ tay chưa ghi cặp xưng hô này — thêm cặp (có mốc nếu quan hệ đổi thật)",self.previous.join(", "),terms.join(", "),row.at.1,row.at.2)));
        }
        self.previous = terms;
        self.before = current;
    }
}
struct Said<'a> {
    id: i64,
    quote: String,
    original: Option<&'a str>,
    also: Turned,
}
struct Evidence<'a> {
    name: String,
    edge: &'a Edge,
    said: Vec<Said<'a>>,
    candidates: Vec<((String, String), HashSet<i64>)>,
}
impl Evidence<'_> {
    fn suspect(&self) -> Option<Issue> {
        let noted = format!("{}/{}", self.edge.self_term, self.edge.other_term);
        let mut best = 0;
        let mut finding = None;
        for ((mine, theirs), ids) in &self.candidates {
            if ids.len() < 4 || format!("{mine}/{theirs}") == noted.to_lowercase() {
                continue;
            }
            let mut against = HashSet::new();
            let mut every = HashSet::new();
            for s in &self.said {
                let off =
                    |a, b| !forbidden_pronouns(&s.quote, a, b, s.original, &s.also).is_empty();
                if off(mine, theirs) {
                    against.insert(s.id);
                    every.insert(s.id);
                } else if off(&self.edge.self_term, &self.edge.other_term) {
                    every.insert(s.id);
                }
            }
            let count = every.len() - against.len();
            if count >= 4 && count * 5 >= every.len() * 4 && count > best {
                best = count;
                finding = Some(warning(
                    "bible_suspect",
                    format!(
                        "Cặp xưng hô {}: bản dịch chủ ý dùng {mine}/{theirs} trong hầu hết lời thoại nhưng sổ tay ghi {noted} — sổ tay có thể sai, xem cặp này ở trang Sổ tay",
                        self.name
                    ),
                ));
            }
        }
        finding
    }
}

impl Checker<'_> {
    pub fn run(
        &self,
        lines: &[QaLine],
        history: &QaHistory,
        only: Option<&HashSet<i64>>,
    ) -> Vec<Issue> {
        let mut issues = Vec::new();
        let mut first = HashMap::new();
        let mut dupes = Vec::new();
        let mut unresolved = BTreeMap::new();
        for row in lines {
            let checked = only.is_none_or(|ids| ids.contains(&row.id));
            if self.book.translator_notes
                && let Some(note) = translator_note(&row.notes)
            {
                let key = note
                    .to_lowercase()
                    .trim_end_matches(['.', '!', '…'])
                    .to_owned();
                let earlier = first.entry(key).or_insert(row);
                if checked && earlier.id != row.id {
                    let note = note.chars().take(60).collect::<String>();
                    dupes.push(Issue{segment_id:Some(row.id),..warning("translator_note_dup",format!("Chú thích của người dịch lặp lại chú thích ở chương {} đoạn {}: “{note}”",earlier.at.1,earlier.at.2))});
                }
            }
            if !checked {
                continue;
            }
            let tr = row.text.as_deref().map(|text| Translation {
                text,
                notes: &row.notes,
                locked: row.locked,
                origin: &row.origin,
                flag: row.flag.as_deref(),
            });
            if let Some(t) = tr
                && !t.locked
                && let Some((reason, key)) = history.doubts.get(&row.id)
                && &sha256(t.text)[..16] == key
            {
                unresolved.insert(
                    row.id,
                    Issue {
                        segment_id: Some(row.id),
                        ..warning(
                            "refine_unresolved",
                            format!("Biên tập nghi ngờ nhưng chưa sửa: {reason}"),
                        )
                    },
                );
            }
            if !re!(r"\p{L}").is_match(&row.plain) {
                continue;
            }
            let speech = row.speech.iter().map(String::as_str).collect::<Vec<_>>();
            let seg = Segment {
                id: row.id,
                at: row.at,
                source: &row.source,
                plain: &row.plain,
                speech: &speech,
                failure: row.failure.as_deref(),
            };
            issues.extend(self.check_segment(&seg, tr));
        }
        issues.extend(unresolved.into_values());
        issues.extend(dupes);
        if only.is_none() {
            self.whole(lines, history, &mut issues)
        }
        let lost = issues
            .iter()
            .filter(|i| i.code == "lost_text")
            .map(|i| i.segment_id)
            .collect::<HashSet<_>>();
        issues.retain(|i| {
            !(SWITCHABLE.contains(&i.code) && history.off.contains(i.code)
                || matches!(i.code, "length" | "utterances") && lost.contains(&i.segment_id))
        });
        issues
    }

    fn whole(&self, lines: &[QaLine], history: &QaHistory, issues: &mut Vec<Issue>) {
        let mut totals = vec![(0usize, 0usize); self.terms.len()];
        let mut registers = HashMap::<String, Registers>::new();
        let mut flips = Vec::new();
        let mut spoken_pairs = BTreeMap::<String, Evidence>::new();
        let marked = lines
            .iter()
            .filter(|r| !r.locked && r.notes.contains("|p="))
            .take(4)
            .count()
            == 4;
        for row in lines {
            let Some(text) = row.text.as_ref().filter(|_| !row.locked) else {
                continue;
            };
            let vi = plain(text);
            let key = spelling(&vi);
            for i in self.hits(&row.plain) {
                totals[i].0 += 1;
                if key.contains(&spelling(self.terms[i].1)) {
                    totals[i].1 += 1;
                }
            }
            if row.notes.is_empty() {
                continue;
            }
            let quotes = spoken(&vi);
            if quotes.len() != row.speech.len() {
                continue;
            }
            for note in speech_notes(&row.notes) {
                if note.utterance == 0 || note.utterance > quotes.len() {
                    continue;
                }
                let Some(sp) = self.book.character(&note.speaker) else {
                    continue;
                };
                let dst = match self.book.character(&note.addressee) {
                    Some(c) => &c.id,
                    None if note.addressee == "*group" => &note.addressee,
                    None => continue,
                };
                let quote = quotes[note.utterance - 1];
                let name = format!("{}→{}", sp.code, note.addressee);
                let Some(edge) = self.book.effective_edge(&sp.id, dst, row.at) else {
                    if note.deviation.is_none() && dst != "*group" {
                        registers
                            .entry(name.clone())
                            .or_default()
                            .check(quote, &name, row, &mut flips);
                    }
                    continue;
                };
                if !marked || edge.status == "pinned" || edge.terms_from == "user" {
                    continue;
                }
                let original =
                    (self.lang != Language::Ja).then_some(row.speech[note.utterance - 1].as_str());
                let also = self.called_words(&sp.id, dst, row.at, original.unwrap_or_default());
                let evidence = spoken_pairs.entry(edge.key()).or_insert_with(|| Evidence {
                    name: String::new(),
                    edge,
                    said: vec![],
                    candidates: vec![],
                });
                evidence.name = name;
                evidence.said.push(Said {
                    id: row.id,
                    quote: quote.into(),
                    original,
                    also,
                });
                if let Some(terms) = note.deviation.as_deref().and_then(pair) {
                    if let Some((_, ids)) = evidence
                        .candidates
                        .iter_mut()
                        .find(|(candidate, _)| *candidate == terms)
                    {
                        ids.insert(row.id);
                    } else {
                        evidence.candidates.push((terms, HashSet::from([row.id])));
                    }
                }
            }
        }
        for ((source, target), (total, matched)) in self.terms.iter().zip(totals) {
            if total >= 3 && matched * 2 < total {
                issues.push(warning(
                    "glossary_drift",
                    format!(
                        "Thuật ngữ trôi: {source} → {target} chỉ khớp {matched}/{total} đoạn ({}%)",
                        matched * 100 / total
                    ),
                ));
            }
        }
        let mut named = HashSet::new();
        let mut suspects = BTreeMap::new();
        for (key, evidence) in spoken_pairs {
            if let Some(issue) = evidence.suspect() {
                named.insert(evidence.name);
                suspects.insert(key, issue);
            }
        }
        let mut pairs = BTreeMap::<String, HashSet<i64>>::new();
        for i in issues.iter().filter(|i| i.code == "pronoun") {
            if let Some(id) = i.segment_id
                && let Some((name, _)) = i.message.split_once(':')
            {
                pairs.entry(name.trim().into()).or_default().insert(id);
            }
        }
        for (name, ids) in pairs {
            if ids.len() >= 4 && !named.contains(&name) {
                issues.push(warning("bible_suspect",format!("Cặp xưng hô {name} bị dịch khác sổ tay ở {} đoạn — sổ tay có thể sai, xem cặp này ở trang Sổ tay",ids.len())));
            }
        }
        issues.extend(flips);
        let rejected = self.pushback(lines, history);
        let extra = rejected
            .into_iter()
            .filter(|(key, _)| !suspects.contains_key(key))
            .map(|(_, i)| i)
            .collect::<Vec<_>>();
        issues.extend(suspects.into_values());
        issues.extend(extra);
    }
    fn pushback(&self, lines: &[QaLine], history: &QaHistory) -> BTreeMap<String, Issue> {
        if history.rejected.is_empty() {
            return BTreeMap::new();
        }
        let positions = lines
            .iter()
            .map(|s| (s.id, s.at))
            .collect::<HashMap<_, _>>();
        let mut evidence = BTreeMap::new();
        for (id, error) in &history.rejected {
            let Some(&at) = positions.get(id) else {
                continue;
            };
            for caps in re!(
                r"([^\s:;]+)→([^\s:;]+): dùng “([^”]+)” nhưng bảng xưng hô là ([^\s/;]+)/([^\s;]+)"
            )
            .captures_iter(error)
            {
                let Some(sp) = self.book.character(&caps[1]) else {
                    continue;
                };
                let dst = match self.book.character(&caps[2]) {
                    Some(c) => &c.id,
                    None if &caps[2] == "*group" => "*group",
                    None => continue,
                };
                let Some(edge) = self.book.effective_edge(&sp.id, dst, at) else {
                    continue;
                };
                if edge.self_term != caps[4]
                    || edge.other_term != caps[5]
                    || edge.status == "pinned"
                    || edge.terms_from == "user"
                {
                    continue;
                }
                let item = evidence
                    .entry(edge.key())
                    .or_insert_with(|| (HashSet::new(), Vec::new(), String::new(), edge));
                item.0.insert(id);
                for w in caps[3].split(", ") {
                    if !item.1.iter().any(|term| term == w) {
                        item.1.push(w.to_owned());
                    }
                }
                item.2 = format!("{}→{}", &caps[1], &caps[2]);
            }
        }
        evidence.into_iter().filter_map(|(key,(ids,words,name,edge))|{
            if ids.len()<4 {return None}
            let reason=format!("Biên tập muốn dùng “{}” ở {} đoạn nhưng sổ tay ghi {}/{}",words.join(", "),ids.len(),edge.self_term,edge.other_term);
            Some((key,warning("bible_suspect",format!("Cặp xưng hô {name}: {reason} — sổ tay có thể sai, xem cặp này ở trang Sổ tay"))))
        }).collect()
    }
}
