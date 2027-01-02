//! Values shared by storage, QA and translation. No filesystem, provider or runtime.
use regex::Regex;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{borrow::Cow, sync::LazyLock};
use unicode_normalization::UnicodeNormalization;

use std::collections::BTreeMap;
mod lines;
pub mod notebook;
pub mod rules;
pub use lines::{export_text, leaked_code};
static TAG: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"<\s*(/?)\s*t(\d+)\s*(/?)\s*>").unwrap());

fn structure(text: &str) -> Option<BTreeMap<usize, (usize, bool)>> {
    let mut tags = BTreeMap::new();
    let mut stack = vec![0];
    for cap in TAG.captures_iter(text) {
        let id = cap[2].parse().ok()?;
        let atom = !cap[3].is_empty();
        if id == 0 {
            return None;
        }
        if !cap[1].is_empty() {
            if atom || stack.pop() != Some(id) {
                return None;
            }
        } else {
            if tags.insert(id, (*stack.last()?, atom)).is_some() {
                return None;
            }
            if !atom {
                stack.push(id)
            }
        }
    }
    (stack.len() == 1).then_some(tags)
}

mod validate;
pub use validate::check_edit;
pub use validate::{
    LOST_NARRATION, LOST_SPEECH, SHORT, check_format, check_line, length_problem, lost_text,
    mend_line, refine_problem, speaker_count, spoken,
};
mod parse;
pub use parse::{Parsed, ParsedLine, SpeechNote, has_translator_note, parse, speech_notes};
pub use parse::{answer_lines, translator_note, unresolved, without_translator_note};

/// Reading order: volume, chapter, segment (ordinals, not database ids).
pub type Position = (i64, i64, i64);

#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Language {
    #[default]
    En,
    Ja,
}

impl Language {
    pub fn normalize(label: &str) -> Option<Self> {
        match label
            .trim()
            .split(['_', '-'])
            .next()?
            .to_ascii_lowercase()
            .as_str()
        {
            "en" | "eng" | "english" => Some(Self::En),
            "ja" | "jp" | "jpn" | "japanese" => Some(Self::Ja),
            _ => None,
        }
    }

    pub fn detect(label: &str, sample: &str) -> Self {
        static LETTERS: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\p{L}").unwrap());
        let letters = LETTERS.find_iter(sample).count();
        let kana=sample.chars().filter(|c|matches!(c,'\u{3041}'..='\u{309f}'|'\u{30a1}'..='\u{30fa}'|'\u{30fc}'..='\u{30ff}'|'\u{ff66}'..='\u{ff9f}')).count();
        let threshold = if Self::normalize(label) == Some(Self::Ja) {
            0.02
        } else {
            0.2
        };
        if letters > 0 && kana as f64 / letters as f64 >= threshold {
            Self::Ja
        } else {
            Self::En
        }
    }

    pub fn weighted_chars(self, text: &str) -> f64 {
        match self {
            Self::En => text.chars().count() as f64,
            Self::Ja => strip_ruby(text).chars().count() as f64 * 3.2,
        }
    }
}

pub fn strip_ruby(text: &str) -> Cow<'_, str> {
    static RUBY: LazyLock<Regex> = LazyLock::new(|| Regex::new("《[^》]*》|｜").unwrap());
    RUBY.replace_all(text, "")
}

pub fn nfc(text: &str) -> String {
    text.nfc().collect()
}

pub fn sha256(text: &str) -> String {
    Sha256::digest(text.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

pub fn source_hash(text: &str) -> String {
    sha256(text)[..32].into()
}

pub fn cache_key(text: &str, version: &str, model: &str, context: &str) -> String {
    sha256(&[text, version, model, context].join("\x1f"))
}

#[derive(Deserialize)]
pub struct ReferenceChapter {
    #[serde(default)]
    pub title: String,
    pub number: Option<u32>,
    pub paragraphs: Vec<String>,
}

#[derive(Deserialize)]
pub struct Book {
    pub title: String,
    pub language: Language,
    pub pipeline: i64,
    pub chapters: Vec<Chapter>,
    pub gaps: Vec<Gap>,
}
#[derive(Serialize, Deserialize)]
pub struct Gap {
    pub doc: String,
    pub total: usize,
    pub missing: usize,
}
#[derive(Deserialize)]
pub struct Chapter {
    pub doc_path: String,
    pub title: String,
    pub tokens: i64,
    pub scenes: Vec<Scene>,
}
#[derive(Deserialize)]
pub struct Scene {
    pub tokens: i64,
    pub segments: Vec<Segment>,
}
#[derive(Deserialize)]
pub struct Segment {
    pub doc_path: String,
    pub doc_index: i64,
    pub kind: String,
    pub source: String,
    pub plain: String,
    pub utterances: Vec<Utterance>,
}
#[derive(Deserialize)]
pub struct Utterance {
    pub index: i64,
    pub kind: String,
    pub text: String,
}
#[derive(Serialize)]
pub struct ExportLine {
    pub doc_path: String,
    pub doc_index: i64,
    pub hash: String,
    pub text: Option<String>,
}
#[derive(Default, Serialize, Deserialize)]
#[serde(default)]
pub struct Usage {
    pub input_tokens: u64,
    pub cache_hit_tokens: u64,
    pub cache_miss_tokens: u64,
    pub cache_write_tokens: u64,
    pub output_tokens: u64,
    pub reasoning_tokens: u64,
    pub cost_usd: Option<f64>,
}

#[derive(Debug, Serialize, PartialEq, Eq)]
pub struct Issue {
    pub segment_id: Option<i64>,
    pub severity: &'static str,
    pub code: &'static str,
    pub message: String,
}

pub struct QaLine {
    pub id: i64,
    pub at: Position,
    pub source: String,
    pub plain: String,
    pub speech: Vec<String>,
    pub text: Option<String>,
    pub origin: String,
    pub notes: String,
    pub flag: Option<String>,
    pub locked: bool,
    pub failure: Option<String>,
}
#[derive(Default)]
pub struct QaHistory {
    pub off: std::collections::HashSet<String>,
    pub doubts: std::collections::BTreeMap<i64, (String, String)>,
    pub rejected: Vec<(i64, String)>,
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn hash_source_bytes_not_normalized_display_text() {
        assert_eq!(source_hash("abc"), "ba7816bf8f01cfea414140de5dae2223");
        assert_eq!(nfc("a\u{306}\u{301}"), "ắ");
        assert_ne!(source_hash("a\u{306}\u{301}"), source_hash("ắ"));
        assert_ne!(
            cache_key("Yes", "p", "m", "a"),
            cache_key("Yes", "p", "m", "b")
        );
    }
    #[test]
    fn language_thresholds_are_inclusive() {
        assert_eq!(
            Language::detect("ja_JP", &format!("あ{}", "a".repeat(49))),
            Language::Ja
        );
        assert_eq!(
            Language::detect("ja", &format!("あ{}", "a".repeat(50))),
            Language::En
        );
        assert_eq!(Language::detect("en", "あabcd"), Language::Ja);
        assert_eq!(Language::detect("ja", "…"), Language::En);
        assert_eq!(strip_ruby("｜月《つき》と《"), "月と《");
    }
}
