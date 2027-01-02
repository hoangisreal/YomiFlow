use super::ChapterFacts;
use regex::Regex;
use std::{
    collections::{BTreeMap, HashSet},
    sync::LazyLock,
};
use yf_domain::strip_ruby;

fn called_name(address: &str) -> Option<String> {
    static QUOTED: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"['‘’"“”]([^'‘’"“”]+)['‘’"“”]"#).unwrap());
    let text = address.split_whitespace().collect::<Vec<_>>().join(" ");
    if let Some(hit) = QUOTED.captures(&text) {
        return Some(hit[1].trim().to_owned()).filter(|s| !s.is_empty());
    }
    (!text.is_empty() && !text.contains(',') && text.split_whitespace().count() <= 3)
        .then_some(text)
}

struct Call {
    chapter: i64,
    segment: i64,
    key: String,
    shown: String,
    count: usize,
}

type Pair<'a> = (&'a str, &'a str);

pub fn address_shifts(maps: &BTreeMap<i64, ChapterFacts>) -> Vec<String> {
    let mut history: BTreeMap<Pair, Vec<Call>> = BTreeMap::new();
    for (&chapter, facts) in maps {
        let mut pairs: BTreeMap<Pair, Vec<Call>> = BTreeMap::new();
        for it in &facts.interactions {
            if it.speaker.is_empty() || it.addressee.is_empty() {
                continue;
            }
            let Some(shown) = called_name(&it.address) else {
                continue;
            };
            let key = shown.to_lowercase();
            let calls = pairs.entry((&it.speaker, &it.addressee)).or_default();
            if let Some(call) = calls.iter_mut().find(|call| call.key == key) {
                call.count += 1;
            } else {
                calls.push(Call {
                    chapter,
                    segment: it.segment,
                    key,
                    shown,
                    count: 1,
                });
            }
        }
        for (pair, calls) in pairs {
            // Counter.most_common breaks ties in favour of the first occurrence.
            if let Some(top) = calls.into_iter().rev().max_by_key(|c| c.count) {
                history.entry(pair).or_default().push(top);
            }
        }
    }
    let mut hints = vec![];
    for ((src, dst), seq) in history {
        let mut current = &seq[0];
        for (i, call) in seq.iter().enumerate().skip(1) {
            if call.key != current.key && seq.get(i + 1).is_none_or(|next| next.key == call.key) {
                hints.push(format!(
                    "ch{}#{}: {src} → {dst} gọi \"{}\" (trước: \"{}\")",
                    call.chapter, call.segment, call.shown, current.shown
                ));
                if hints.len() == 40 {
                    return hints;
                }
                current = call;
            }
        }
    }
    hints
}

#[derive(Default)]
struct Counts(Vec<(String, usize)>);
impl Counts {
    fn record(&mut self, word: &str) {
        if let Some((_, n)) = self.0.iter_mut().find(|(w, _)| w == word) {
            *n += 1;
        } else {
            self.0.push((word.into(), 1));
        }
    }
    fn summary(mut self, label: &str) -> Option<String> {
        if self.0.is_empty() {
            return None;
        }
        self.0.sort_by_key(|(_, n)| std::cmp::Reverse(*n));
        let words = self
            .0
            .into_iter()
            .take(4)
            .map(|(word, n)| format!("{word}×{n}"))
            .collect::<Vec<_>>();
        Some(format!("{label} {}", words.join(", ")))
    }
}

const NAME: &str = "ァ-ヺー一-鿿々";

fn matches<'a>(pattern: &Regex, speech: &'a str) -> impl Iterator<Item = regex::Match<'a>> {
    static PREVIOUS: LazyLock<Regex> = LazyLock::new(|| Regex::new(&format!("[{NAME}]$")).unwrap());
    // Rust regex has no lookbehind. A rejected suffix must not consume a later bare title.
    let mut start = 0;
    std::iter::from_fn(move || {
        loop {
            let m = pattern.find_at(speech, start)?;
            if !PREVIOUS.is_match(&speech[..m.start()]) {
                start = m.end();
                return Some(m);
            }
            start = m.start() + m.as_str().chars().next()?.len_utf8();
        }
    })
}

// Equal counts follow first occurrence in map completion order, not chapter order.
pub fn japanese_address_cues<'a>(
    maps: impl IntoIterator<Item = (i64, &'a ChapterFacts)>,
    lines: &BTreeMap<(i64, i64), String>,
) -> Vec<String> {
    static SELF: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new("俺|オレ|おれ|僕|ボク|ぼく|わたくし|私|わたし|あたし|アタシ|あたい|拙者|わし|儂|わらわ|妾|吾輩|わがはい|オイラ|おいら").unwrap()
    });
    static BARE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new("先輩|せんぱい|センパイ|お兄ちゃん|お兄さん|お兄様|兄さん|兄貴|お姉ちゃん|お姉さん|お姉様|姉さん|姉貴|お嬢様|ご主人様|旦那様|先生").unwrap()
    });
    static SUFFIX: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(&format!(
            "[{NAME}]{{1,6}}(?:さん|くん|君|ちゃん|先輩|せんぱい|様|さま|先生|殿|たん)"
        ))
        .unwrap()
    });
    static DIALOGUE: LazyLock<Regex> = LazyLock::new(|| Regex::new("「([^」]*)」?").unwrap());
    let mut counts: BTreeMap<Pair, (Counts, Counts)> = BTreeMap::new();
    for (chapter, facts) in maps {
        let mut seen = HashSet::new();
        for it in &facts.interactions {
            let Some(line) = lines.get(&(chapter, it.segment)) else {
                continue;
            };
            if it.speaker.is_empty()
                || it.addressee.is_empty()
                || !seen.insert((&it.speaker, &it.addressee, it.segment))
            {
                continue;
            }
            let text = strip_ruby(line);
            let speech = DIALOGUE
                .captures_iter(&text)
                .map(|cap| cap.get(1).unwrap().as_str())
                .collect::<Vec<_>>()
                .join(" ");
            let speech = if speech.is_empty() {
                text.as_ref()
            } else {
                &speech
            };
            let (pronouns, calls) = counts.entry((&it.speaker, &it.addressee)).or_default();
            for m in SELF.find_iter(speech) {
                pronouns.record(m.as_str());
            }
            let mut taken = vec![];
            for m in matches(&BARE, speech) {
                calls.record(m.as_str());
                taken.push(m.range());
            }
            for m in matches(&SUFFIX, speech) {
                if !taken.iter().any(|r| r.start < m.end() && m.start() < r.end) {
                    calls.record(m.as_str());
                }
            }
        }
    }
    counts
        .into_iter()
        .filter_map(|((src, dst), (p, c))| {
            let parts = [p.summary("tự xưng"), c.summary("gọi")]
                .into_iter()
                .flatten()
                .collect::<Vec<_>>();
            (!parts.is_empty()).then(|| format!("- {src} → {dst}: {}", parts.join("; ")))
        })
        .collect()
}
