//! v0.7 response parser. A continuation must have evidence tying it to its line.
use crate::TAG;
use regex::{Captures, Regex};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::LazyLock,
};

#[derive(Default)]
pub struct ParsedLine {
    pub text: String,
    pub speech: Vec<SpeechNote>,
    pub translator_note: Option<String>,
}

impl ParsedLine {
    pub fn notes(&self, ordinal: usize) -> String {
        self.speech
            .iter()
            .map(|note| {
                let dev = note
                    .deviation
                    .as_ref()
                    .map(|s| format!("|p={s}"))
                    .unwrap_or_default();
                format!("⟦{}|{}>{}{dev}⟧", note.id(), note.speaker, note.addressee)
            })
            .chain(
                self.translator_note
                    .iter()
                    .map(|note| format!("⟦{ordinal}#tn|{note}⟧")),
            )
            .collect::<Vec<_>>()
            .join(" ")
    }

    fn open_tag(&self) -> bool {
        TAG.captures_iter(&self.text)
            .map(|cap| {
                if !cap[3].is_empty() {
                    0
                } else if cap[1].is_empty() {
                    1
                } else {
                    -1
                }
            })
            .sum::<i64>()
            > 0
    }
}

#[derive(Default)]
pub struct Parsed {
    pub lines: BTreeMap<usize, ParsedLine>,
    pub duplicate: BTreeSet<usize>,
    pub out_of_order: bool,
}

static LINE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^\s*\[([0-9０-９]+)\]\s?(?:(?:VI|EN)\s*:\s*)?(.*)$").unwrap());
static NOTE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"⟦\s*([^⟧]*?)\s*⟧").unwrap());
static SPEECH: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"^([0-9０-９]+)#([0-9０-９]+)\s*\|\s*([^>|]+?)\s*>\s*([^|]+?)\s*(?:\|\s*p\s*=\s*(.+))?$",
    )
    .unwrap()
});
static TN: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)⟦\s*(?:([0-9０-９]+)\s*#\s*)?tn\s*[|:]\s*([^⟧\n]*?)\s*⟧").unwrap()
});

fn note_text(raw: &str) -> Option<String> {
    let clean = TAG
        .replace_all(raw, "")
        .replace(['⟦', '⟧', '\u{fffe}', '\u{ffff}'], "")
        .replace(|c: char| c < ' ' && !matches!(c, '\t' | '\n' | '\r'), "");
    let text = clean.split_whitespace().collect::<Vec<_>>().join(" ");
    (!text.is_empty() && text.chars().count() <= 600).then_some(text)
}

pub fn without_translator_note(notes: &str) -> String {
    TN.replace_all(notes, "")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

pub fn has_translator_note(notes: &str) -> bool {
    translator_note(notes).is_some()
}

pub fn translator_note(notes: &str) -> Option<String> {
    TN.captures_iter(notes)
        .filter(|m| m.get(1).is_some())
        .find_map(|m| note_text(&m[2]))
}

#[derive(Clone, PartialEq, Eq, Hash)]
pub struct SpeechNote {
    pub segment: usize,
    pub utterance: usize,
    pub speaker: String,
    pub addressee: String,
    pub deviation: Option<String>,
}
impl SpeechNote {
    pub fn id(&self) -> String {
        format!("{}#{}", self.segment, self.utterance)
    }
}

fn number(s: &str) -> Option<usize> {
    s.chars().try_fold(0usize, |n, ch| {
        let digit = if ('０'..='９').contains(&ch) {
            ch as u32 - '０' as u32
        } else {
            ch.to_digit(10)?
        };
        n.checked_mul(10)?.checked_add(digit as usize)
    })
}
pub fn speech_notes(body: &str) -> Vec<SpeechNote> {
    NOTE.captures_iter(body)
        .filter_map(|raw| {
            let m = SPEECH.captures(raw.get(1)?.as_str().trim())?;
            let n = number(&m[1])?;
            let utterance = number(&m[2])?;
            Some(SpeechNote {
                segment: n,
                utterance,
                speaker: m[3].into(),
                addressee: m[4].into(),
                deviation: m.get(5).map(|s| s.as_str().to_owned()),
            })
        })
        .collect()
}

fn continues(line: &str, current: usize, previous: &ParsedLine, next: Option<usize>) -> bool {
    static REMARK: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^(\(.*\)|\[[^\]\d][^\]]*\]|[-*_=]{3,}|#.*|OK\.?|(EN|VI)\s*\d+\s*:.*|—.*—)$")
            .unwrap()
    });
    if previous.open_tag() {
        return true;
    }
    if REMARK.is_match(line) {
        return false;
    }
    let notes = speech_notes(line);
    if !notes.is_empty() {
        return notes.iter().all(|note| note.segment == current);
    }
    next.is_some()
        && next == current.checked_add(1)
        && line.starts_with(['“', '"', '‘', '「', '『'])
}

/// Previous parts use the exact stored turn, not a later machine edit.
pub fn answer_lines(response: &str) -> BTreeMap<usize, String> {
    static START: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?m)^\[([0-9]+)\] ").unwrap());
    static TRAILING: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?:\s*⟦[^⟧]*⟧)+\s*$").unwrap());
    let mut lines = BTreeMap::new();
    let mut marks = START.captures_iter(response).peekable();
    while let Some(m) = marks.next() {
        let end = marks
            .peek()
            .map_or(response.len(), |next| next.get(0).unwrap().start());
        let body = response[m.get(0).unwrap().end()..end].trim_end_matches('\n');
        if let Ok(n) = m[1].parse() {
            lines.insert(n, TRAILING.replace(body, "").into_owned());
        }
    }
    lines
}

const BREAKS: [char; 10] = [
    '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
];

static DOUBT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"^\s*(?:[-*•]\s*)?\**\s*[?？]\s*\**\s*\[(\d+)\]\**\s*:?\s*(.*?)\s*$").unwrap()
});

pub fn unresolved(reply: &str) -> BTreeMap<usize, String> {
    let mut out = BTreeMap::new();
    for line in reply.split(BREAKS) {
        if let Some(m) = DOUBT.captures(line.trim().trim_matches('`'))
            && !m[2].is_empty()
            && let Some(n) = number(&m[1])
        {
            out.entry(n).or_insert_with(|| m[2].to_owned());
        }
    }
    out
}

impl ParsedLine {
    // A correction may update speaker notes, never the translator's annotation.
    pub fn merge_notes(&self, old: &str) -> String {
        let mut speech = self.speech.clone();
        speech.extend(speech_notes(old).into_iter().filter(|n| {
            !self
                .speech
                .iter()
                .any(|m| (m.segment, m.utterance) == (n.segment, n.utterance))
        }));
        speech.sort_by_key(|n| n.utterance);
        let mut merged = Self {
            speech,
            ..Self::default()
        }
        .notes(0);
        if let Some((id, note)) = TN
            .captures_iter(old)
            .find_map(|m| Some((number(m.get(1)?.as_str())?, note_text(&m[2])?)))
        {
            if !merged.is_empty() {
                merged.push(' ');
            }
            merged.push_str(&format!("⟦{id}#tn|{note}⟧"));
        }
        merged
    }
}
pub fn parse(text: &str) -> Parsed {
    static WRAPPED: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)⟦\s*(?:\d+\s*#\s*)?tn\s*[|:][^⟦⟧]*⟧").unwrap());
    static NUMBERED: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\n[\s`]*\[\d+\]").unwrap());
    static UNCLOSED: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)\s*⟦\s*(?:\d+\s*#\s*)?tn\s*[|:][^⟧]*$").unwrap());
    let text = WRAPPED.replace_all(text, |m: &Captures| {
        if m[0].contains('\n') && !NUMBERED.is_match(&m[0]) {
            m[0].split_whitespace().collect::<Vec<_>>().join(" ")
        } else {
            m[0].to_string()
        }
    });
    let rows = text
        .split(BREAKS)
        .map(|s| s.trim().trim_matches('`'))
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>();
    let mut following = vec![None; rows.len()];
    let mut next = None;
    for (i, line) in rows.iter().enumerate().rev() {
        following[i] = next;
        if let Some(m) = LINE.captures(line) {
            next = number(&m[1])
        }
    }
    let mut out = Parsed::default();
    let mut current = None;
    let mut last = None;
    let mut in_note = false;
    for (i, line) in rows.iter().copied().enumerate() {
        if DOUBT.is_match(line) {
            current = None;
            in_note = false;
            continue;
        }
        let (n, body) = if let Some(m) = LINE.captures(line) {
            in_note = false;
            let Some(n) = number(&m[1]) else {
                current = None;
                continue;
            };
            out.out_of_order |= last.is_some_and(|l| l > n);
            last = Some(n);
            if out.lines.contains_key(&n) {
                out.duplicate.insert(n);
                current = None;
                continue;
            }
            out.lines.insert(n, ParsedLine::default());
            current = Some(n);
            (n, m.get(2).unwrap().as_str())
        } else if in_note {
            in_note = !line.contains('⟧');
            continue;
        } else if let Some(n) = current
            && continues(line, n, &out.lines[&n], following[i])
        {
            (n, line)
        } else {
            current = None;
            continue;
        };
        let parsed = out.lines.get_mut(&n).unwrap();
        if parsed.translator_note.is_none()
            && let Some(m) = TN.captures_iter(body).find(|m| m.get(1).is_none())
        {
            parsed.translator_note = note_text(&m[2]);
        }
        parsed.speech.extend(speech_notes(body));
        let bare = NOTE.replace_all(body, "");
        in_note = UNCLOSED.is_match(&bare);
        let bare = UNCLOSED.replace(&bare, "");
        let bare = crate::lines::CODE.replace_all(&bare, "").replace('⟧', "");
        if !parsed.text.is_empty() && !bare.trim().is_empty() {
            parsed.text.push(' ')
        }
        parsed.text.push_str(bare.trim());
    }
    let mut named = BTreeSet::new();
    for m in TN.captures_iter(&text) {
        if let Some(n) = m.get(1).and_then(|n| number(n.as_str()))
            && let Some(line) = out.lines.get_mut(&n)
            && let Some(value) = note_text(&m[2])
            && named.insert(n)
        {
            line.translator_note = Some(value);
        }
    }
    out
}
