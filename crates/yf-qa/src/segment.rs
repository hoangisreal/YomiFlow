use super::*;
use std::collections::HashSet;
use yf_context::Index;
use yf_domain::{Language, Position, nfc, strip_ruby};
use yf_domain::{
    check_format, leaked_code, lost_text, notebook::Notebook, speaker_count, speech_notes, spoken,
    translator_note,
};

pub use yf_domain::Issue;

pub struct Segment<'a> {
    pub id: i64,
    pub at: Position,
    pub source: &'a str,
    pub plain: &'a str,
    pub speech: &'a [&'a str],
    pub failure: Option<&'a str>,
}
#[derive(Clone, Copy, Default)]
pub struct Translation<'a> {
    pub text: &'a str,
    pub notes: &'a str,
    pub locked: bool,
    pub origin: &'a str,
    pub flag: Option<&'a str>,
}
pub struct Checker<'a> {
    pub book: &'a Notebook,
    pub lang: Language,
    allowed: HashSet<String>,
    kept: Vec<String>,
    glossary: Index,
    pub terms: Vec<(&'a str, &'a str)>,
}

pub(crate) fn spelling(text: &str) -> String {
    let low = nfc(text).to_lowercase();
    let mut s = String::new();
    let mut chars = low.chars().peekable();
    let mut previous = ' ';
    while let Some(c) = chars.next() {
        if c != 'q'
            && previous != 'q'
            && let Some(next) = chars.peek()
        {
            let pairs = match c {
                'o' => "àáảãạèéẻẽẹ",
                'u' => "ỳýỷỹỵ",
                _ => "",
            };
            if let Some(i) = pairs.chars().position(|ch| ch == *next) {
                s.push(
                    if c == 'u' {
                        "ùúủũụ"
                    } else {
                        "òóỏõọ"
                    }
                    .chars()
                    .nth(i % 5)
                    .unwrap(),
                );
                s.push(if c == 'u' {
                    'y'
                } else if i < 5 {
                    'a'
                } else {
                    'e'
                });
                previous = chars.next().unwrap();
                continue;
            }
        }
        previous = c;
        s.push(c);
    }
    s
}
fn normalize(text: &str) -> String {
    nfc(text).to_lowercase().replace('’', "'")
}

fn repeated(text: &str, original: bool) -> Option<&str> {
    let mut iter = re!(r"\w+").find_iter(text).peekable();
    while let Some(start) = iter.next() {
        let mut count = 1;
        let mut end = start.end();
        let word = start.as_str().to_lowercase();
        while let Some(next) = iter.peek() {
            let space = &text[end..next.start()];
            if (!original && !space.trim().is_empty()) || next.as_str().to_lowercase() != word {
                break;
            }
            end = next.end();
            count += 1;
            iter.next();
        }
        if original && count >= 3
            || (!original
                && count >= 4
                && !re!(r"^(?:h[aáàeéèêiíìoôốơớu]|kh[àì]|khúc)$").is_match(&word))
        {
            return Some(&text[start.start()..end]);
        }
    }
    None
}
fn first(text: &str, n: usize) -> String {
    text.chars().take(n).collect()
}

impl<'a> Checker<'a> {
    pub fn new(book: &'a Notebook, lang: Language) -> Self {
        let mut allowed = HashSet::new();
        let mut kept = Vec::new();
        let mut terms = Vec::new();
        let mut search = Vec::new();
        for c in &book.characters {
            for name in std::iter::once(&c.name).chain(&c.aliases) {
                allowed.extend(name.split_whitespace().map(str::to_lowercase));
            }
        }
        for term in &book.glossary {
            let names = std::iter::once(&term.source)
                .chain(&term.aliases)
                .filter(|s| !s.trim().is_empty())
                .collect::<Vec<_>>();
            if term.category == "keep" {
                kept.extend(names.iter().map(|s| s.trim().to_string()));
            } else {
                allowed.extend(term.target.split_whitespace().map(str::to_lowercase));
            }
            if !term.status.is_empty()
                && term.status != "proposed"
                && !term.target.is_empty()
                && let Some(name) = names.first()
            {
                terms.push((name.as_str(), term.target.as_str()));
                search.push(
                    names
                        .into_iter()
                        .map(|s| (normalize(s), japanese(s)))
                        .collect(),
                );
            }
        }
        kept.sort_by_cached_key(|s| std::cmp::Reverse(s.chars().count()));
        kept.dedup();
        Self {
            book,
            lang,
            allowed,
            kept,
            glossary: Index::new(vec![], search, vec![]),
            terms,
        }
    }

    pub fn hits(&self, source: &str) -> Vec<usize> {
        let text = normalize(source);
        self.glossary
            .lookup(&text, &strip_ruby(&text), None, (0, 0, 0), (0, 0, 0))
            .2
    }

    pub fn check_segment(&self, seg: &Segment<'_>, tr: Option<Translation<'_>>) -> Vec<Issue> {
        let mut issues = Vec::new();
        let mut add = |severity, code, message| {
            issues.push(Issue {
                segment_id: Some(seg.id),
                severity,
                code,
                message,
            })
        };
        let ja = self.lang == Language::Ja;
        let Some(tr) = tr else {
            let language = if ja { "tiếng Nhật" } else { "tiếng Anh" };
            let mut message = format!("Chưa có bản dịch (sẽ giữ {language} khi xuất).");
            if let Some(reason) = seg.failure.filter(|s| !s.is_empty()) {
                let why = re!(r"^\[\d+\] ")
                    .replace(reason, "")
                    .split_whitespace()
                    .collect::<Vec<_>>()
                    .join(" ");
                message.push_str(&format!(" Lần thử cuối: {}", first(&why, 200)));
            }
            add("error", "untranslated", message);
            return issues;
        };
        if let Err(problem) = check_format(seg.source, tr.text) {
            add(
                "error",
                "placeholder",
                format!("Thẻ định dạng sai: {problem}"),
            )
        }
        if let Some(code) = leaked_code(seg.source, tr.text) {
            add(
                "warning",
                "leaked_note",
                format!(
                    "Mã ghi chú lọt vào bản dịch (bị bỏ khi xuất): {}",
                    first(code, 40)
                ),
            )
        }
        if tr.origin == "override" {
            add(
                "dev",
                "override",
                "Tự khóa theo bản sửa tay cùng câu ở tập/đoạn khác.".into(),
            )
        }
        match tr.flag {
            Some("restart" | "stale") => add(
                "warning",
                "stale",
                "Chưa dịch lại xong; đang giữ bản dịch cũ (trước khi sửa sổ tay).".into(),
            ),
            Some("fallback") => add(
                "warning",
                "fallback",
                "Dịch bằng model dự phòng (model chính từ chối hoặc hết hạn mức).".into(),
            ),
            _ => {}
        }
        if tr.locked {
            return issues;
        }
        if self.book.translator_notes
            && let Some(note) = translator_note(tr.notes)
        {
            let n = note.split_whitespace().count();
            if n > 40 {
                add(
                    "warning",
                    "translator_note_long",
                    format!("Chú thích của người dịch dài {n} từ (nên tối đa 40 từ)"),
                )
            }
        }
        let vi = re!(r"<\s*/?\s*t\d+\s*/?\s*>")
            .replace_all(tr.text, "")
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ");
        let en = seg.plain;
        let rest = without_kept(&vi, &self.kept);
        let (echo, left) = if ja {
            japanese_leftovers(&rest)
        } else {
            (
                is_echo(&without_kept(en, &self.kept), &rest, &self.allowed),
                english_leftovers(&rest, &self.allowed),
            )
        };
        if echo {
            add(
                "error",
                "echo",
                "AI chưa dịch thật: bản dịch gần như là bản gốc.".into(),
            );
        } else if ja && !left.is_empty() {
            add(
                "warning",
                "japanese",
                format!("Còn sót chữ Nhật: {}", left[..5.min(left.len())].join(", ")),
            );
        } else if left.len() >= 2 {
            add(
                "warning",
                "english",
                format!(
                    "Còn sót tiếng Anh: {}",
                    left[..5.min(left.len())].join(", ")
                ),
            );
        }
        let n = if ja {
            strip_ruby(en).chars().count()
        } else {
            en.chars().count()
        };
        if !vi.is_empty() && n >= if ja { 15 } else { 40 } {
            let ratio = vi.chars().count() as f64 / n as f64;
            if ja && !(1.3..=7.5).contains(&ratio) {
                add(
                    "warning",
                    "length",
                    format!("Tỷ lệ độ dài VI/JA = {ratio:.2} ký tự bất thường"),
                );
            } else if !ja && !(0.55..=2.6).contains(&ratio) {
                add(
                    "warning",
                    "length",
                    format!("Tỷ lệ độ dài VI/EN = {ratio:.2} bất thường"),
                );
            }
        }
        if let Some(span) = repeated(&vi, false)
            && repeated(en, true).is_none()
        {
            add(
                "warning",
                "repeat",
                format!("Lặp chữ: “{}”", first(span, 40)),
            )
        }
        let (open, close) = (vi.matches('“').count(), vi.matches('”').count());
        if open != close && en.matches('“').count() == en.matches('”').count() {
            add(
                "warning",
                "quotes",
                format!("Dấu ngoặc kép lệch cặp: {open} mở, {close} đóng"),
            )
        }
        let quotes = spoken(&vi);
        if !seg.speech.is_empty() && quotes.len() != seg.speech.len() {
            add(
                "warning",
                "utterances",
                format!(
                    "Số lời thoại lệch: nguồn {}, bản dịch {}",
                    seg.speech.len(),
                    quotes.len()
                ),
            )
        }
        if let Some(lost) = lost_text(seg.source, tr.text, self.lang) {
            add(
                "error",
                "lost_text",
                format!("Bản dịch thiếu nội dung: {lost}"),
            )
        }
        if quotes.len() == seg.speech.len() {
            self.addresses(seg, &quotes, tr.notes, &mut add);
        }
        let key = spelling(&vi);
        for i in self.hits(en) {
            let (source, target) = self.terms[i];
            if !key.contains(&spelling(target)) {
                add(
                    "warning",
                    "glossary",
                    format!("Thiếu thuật ngữ đã chốt: {source} → {target}"),
                )
            }
        }
        issues
    }

    fn addresses(
        &self,
        seg: &Segment<'_>,
        quotes: &[&str],
        raw: &str,
        add: &mut impl FnMut(&'static str, &'static str, String),
    ) {
        let mut notes = speech_notes(raw);
        if !notes.is_empty() && speaker_count(seg.plain) <= 1 {
            let original = notes.len();
            for k in 1..=quotes.len() {
                if let Some(near) = notes[..original]
                    .iter()
                    .min_by_key(|n| n.utterance.abs_diff(k))
                    && near.utterance != k
                {
                    let mut implied = near.clone();
                    implied.utterance = k;
                    implied.deviation = None;
                    notes.push(implied);
                }
            }
        }
        for note in &notes {
            let Some(sp) = self.book.character(&note.speaker) else {
                continue;
            };
            let dst = match self.book.character(&note.addressee) {
                Some(c) => &c.id,
                None if note.addressee == "*group" => &note.addressee,
                None => continue,
            };
            let Some(edge) = self.book.effective_edge(&sp.id, dst, seg.at) else {
                continue;
            };
            if note.utterance == 0 || note.utterance > quotes.len() {
                continue;
            }
            let index = note.utterance - 1;
            let original = (self.lang == Language::En).then_some(seg.speech[index]);
            let also = self.called_words(&sp.id, dst, seg.at, original.unwrap_or_default());
            let check = address_check(
                quotes[index],
                &edge.self_term,
                &edge.other_term,
                original,
                &also,
                note.deviation.as_deref(),
            );
            let pair = format!("{}→{}", sp.code, note.addressee);
            let terms = format!("{}/{}", edge.self_term, edge.other_term);
            if check.swapped {
                add(
                    "warning",
                    "role_swap",
                    format!("{pair}: có thể đảo vai người nói và người nghe ({terms})"),
                );
            }
            if check.exception {
                add(
                    "dev",
                    "deviation",
                    format!(
                        "{} {}>{} cố ý dùng {}",
                        note.id(),
                        note.speaker,
                        note.addressee,
                        note.deviation.as_deref().unwrap_or_default()
                    ),
                );
            } else if !check.bad.is_empty() {
                let mut seen = HashSet::new();
                let list = check
                    .bad
                    .iter()
                    .filter(|w| seen.insert(w.as_str()))
                    .map(String::as_str)
                    .collect::<Vec<_>>()
                    .join(", ");
                add(
                    "warning",
                    "pronoun",
                    format!("{pair}: dùng “{list}” nhưng bảng xưng hô là {terms}"),
                );
            }
        }
    }

    pub(crate) fn called_words(
        &self,
        speaker: &str,
        dst: &str,
        at: Position,
        source: &str,
    ) -> Turned {
        let mut also = Turned::new();
        if source.is_empty() {
            return also;
        }
        let pieces = sentences(source);
        for c in &self.book.characters {
            if c.id == speaker || c.id == dst {
                continue;
            }
            let names = std::iter::once(&c.name)
                .chain(&c.aliases)
                .filter(|s| s.starts_with(char::is_uppercase) && source.contains(s.as_str()))
                .map(|s| regex::escape(s))
                .collect::<Vec<_>>();
            if names.is_empty() {
                continue;
            }
            let Some(edge) = self.book.effective_edge(speaker, &c.id, at) else {
                continue;
            };
            let name = format!(r"(?:{})(?:-\w+)?", names.join("|"));
            let calls = r"(?:[Hh]ey|[Oo]h|[Hh]i|[Hh]ello|[Tt]hanks|[Tt]hank you|[Ss]orry|[Ww]ait)";
            let Ok(call) = Regex::new(&format!(
                r"^\s*(?:(?:{calls},?\s+)+{name}\s*(?:[,.!?…—]|$)|{name}\s*(?:!|,\s+(?:you|are|do|can)\b))"
            )) else {
                continue;
            };
            for (k, (_, text)) in pieces.iter().enumerate() {
                if call.is_match(text) {
                    also.entry(k).or_default().extend(
                        edge.self_term
                            .split_whitespace()
                            .chain(edge.other_term.split_whitespace())
                            .map(str::to_lowercase),
                    );
                }
            }
        }
        also
    }

    pub fn regressions(
        &self,
        seg: &Segment<'_>,
        draft: Translation<'_>,
        text: &str,
        notes: &str,
    ) -> Vec<String> {
        let before = self.check_segment(seg, Some(draft));
        let after = self.check_segment(
            seg,
            Some(Translation {
                text,
                notes,
                ..draft
            }),
        );
        let mut worse = Vec::new();
        let mut checked = HashSet::new();
        let count = |rows: &[Issue], code: &str| rows.iter().filter(|i| i.code == code).count();
        for item in &after {
            let code = item.code;
            if matches!(
                code,
                "placeholder"
                    | "quotes"
                    | "utterances"
                    | "lost_text"
                    | "pronoun"
                    | "english"
                    | "japanese"
                    | "echo"
                    | "repeat"
                    | "glossary"
            ) && checked.insert(code)
                && count(&after, code) > count(&before, code)
            {
                worse.extend(
                    after
                        .iter()
                        .filter(|i| i.code == code)
                        .map(|i| i.message.clone()),
                );
            }
        }
        // Merely trading one bad term for another is still a regression.
        for code in ["pronoun", "glossary"] {
            for item in after.iter().filter(|i| i.code == code) {
                if !worse.contains(&item.message)
                    && after.iter().filter(|i| *i == item).count()
                        > before.iter().filter(|i| *i == item).count()
                {
                    worse.push(item.message.clone());
                }
            }
        }
        worse
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{Value, json};
    use std::{path::Path, process::Command};
    #[test]
    fn qa_keeps_the_format_diagnostic_for_a_locked_tag_only_line() {
        let book = Notebook::default();
        let checker = Checker::new(&book, Language::En);
        let seg = Segment {
            id: 1,
            at: (1, 1, 1),
            source: "<t1>red</t1>",
            plain: "red",
            speech: &[],
            failure: None,
        };
        let line = Translation {
            text: "<t1>",
            locked: true,
            ..Default::default()
        };
        assert_eq!(
            checker.check_segment(&seg, Some(line))[0].message,
            "Thẻ định dạng sai: unclosed <t1>"
        );
    }
    #[test]
    fn an_elision_does_not_disable_pronoun_checks() {
        assert_eq!(
            spoken("Nhạc rock ‘n’ roll. “Xin chào.”"),
            vec!["“Xin chào.”"]
        );
        assert_eq!(
            spoken("Go get ‘em. ‘Cause of death?’"),
            vec!["‘Cause of death?’"]
        );
    }
    #[test]
    fn locked_status_and_term_regression() {
        let book: Notebook = serde_json::from_value(json!({"glossary":[
            {"source":"Forest","target":"rừng","status":"confirmed"},
            {"source":"Lake","target":"hồ","status":"confirmed"},
            {"source":"Water","target":"thuỷ","status":"confirmed"},
            {"source":"Snow","target":"tuyết","status":"proposed"},
            {"source":"Forest","target":"gỗ"}
        ]}))
        .unwrap();
        let check = Checker::new(&book, Language::En);
        let seg = Segment {
            id: 9,
            at: (1, 1, 1),
            source: "Forest Lake Water Snow",
            plain: "Forest Lake Water Snow",
            speech: &[],
            failure: None,
        };
        let draft = Translation {
            text: "Rừng thủy",
            ..Default::default()
        };
        let issues = check.check_segment(&seg, Some(draft));
        assert_eq!(issues.len(), 1);
        assert_eq!(issues[0].message, "Thiếu thuật ngữ đã chốt: Lake → hồ");
        assert_eq!(
            check.regressions(&seg, draft, "Hồ thủy", ""),
            ["Thiếu thuật ngữ đã chốt: Forest → rừng"]
        );
        let locked = Translation {
            text: "<t1>the the the the ⟦1#1|A>B⟧",
            flag: Some("restart"),
            locked: true,
            ..Default::default()
        };
        let issues = check.check_segment(&seg, Some(locked));
        assert_eq!(
            issues.iter().map(|i| i.code).collect::<Vec<_>>(),
            ["placeholder", "leaked_note", "stale"]
        );
        assert_ne!(spelling("quỷ"), spelling("qủy"));
    }
    #[test]
    fn compare_line_checks_to_v07() {
        let out=Command::new("uv").current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
            .env("PYTHONPATH","tests").args(["run","--locked","python","-c",r#"
import json,runpy,dataclasses,random
from yomiflow.engines.qa.line_checks import check_segment
from yomiflow.engines.qa.leftovers import allowed_words
from pathlib import Path
def cases(file,name):
    tests=runpy.run_path(str(Path("tests/engines/qa")/file))
    return next(m.args[1] for m in tests[name].pytestmark if m.name=="parametrize")
source="test_text_against_source.py"
t=runpy.run_path("tests/engines/qa/"+source)
b=t["_bible"]()
a,d=[c.code for c in b.characters]
rows=[]
def add(en,vi,notes="",lang="en"):
    seg,line,said=t["_rows"](en,vi,notes)
    issues=check_segment(seg,line,said,b,1,{1:1},allowed_words(b),lang=lang)
    rows.append([en,vi,notes,lang,[u.text for u in said if u.kind=="speech"],[dataclasses.asdict(i) for i in issues]])
for en,vi,_ in cases(source,"test_address_in_context"):
    add("“"+en+"”","“"+vi+"”",f"⟦7#1|{a}>{d}⟧")
for en,vi,_ in cases("test_qa_checks.py","test_repeated_words_are_flagged_only_when_the_source_does_not_repeat"):
    add(en,vi)
for en,vi,_ in cases(source,"test_text_that_went_missing"):
    add(en,vi)
for vi in ["「今日は、晴天です。」","Trời nắng.","Tôi thấy một 水 giữa đường.","水. "]:
    add("朝起きて、窓を開けたら空が晴れていた。",vi,lang="ja")
rng=random.Random(1)
for i in range(100):
    en=" ".join(rng.choices(["the","sun","is","not","red","light","again"],k=12))
    vi=en.split()
    for j in range(i%6):
        vi[rng.randrange(len(vi))]="gold"
    add(en," ".join(vi))
print(json.dumps([b.model_dump(),rows]))
"#]).output().unwrap();
        assert!(
            out.status.success(),
            "{}",
            String::from_utf8_lossy(&out.stderr)
        );
        let (book, rows): (Notebook, Vec<Value>) = serde_json::from_slice(&out.stdout).unwrap();
        for (i, row) in rows.iter().enumerate() {
            let speech = row[4]
                .as_array()
                .unwrap()
                .iter()
                .map(|s| s.as_str().unwrap())
                .collect::<Vec<_>>();
            let source = row[0].as_str().unwrap();
            let seg = Segment {
                id: 1,
                at: (1, 1, 7),
                source,
                plain: source,
                speech: &speech,
                failure: None,
            };
            let tr = Translation {
                text: row[1].as_str().unwrap(),
                notes: row[2].as_str().unwrap(),
                ..Default::default()
            };
            let checker = Checker::new(
                &book,
                Language::normalize(row[3].as_str().unwrap()).unwrap(),
            );
            assert_eq!(
                json!(checker.check_segment(&seg, Some(tr))),
                row[5],
                "case {i}"
            );
        }
    }
}
