use super::{CastList, ChapterFacts, Prescan, Request, address_shifts, person};
use crate::templates::*;
use std::collections::{BTreeMap, HashSet};
use yf_domain::{Language, sha256};

pub struct Digest<'a> {
    pub cast: &'a CastList,
    pub maps: &'a BTreeMap<i64, ChapterFacts>,
    pub established: &'a [String],
    pub cues: &'a [String],
    pub known_terms: &'a [(String, String)],
}

impl Prescan {
    pub fn reduce(&self, model: &str, compact: bool, digest: Digest<'_>) -> Request {
        let (version, system) = match (self.language, compact) {
            (Language::Ja, true) => ("red-v5-compact-ja", REDUCE_SYSTEM_COMPACT_JA),
            (Language::Ja, false) => ("red-v4-ja-v1", REDUCE_SYSTEM_JA),
            (Language::En, true) => ("red-v5-compact", REDUCE_SYSTEM_COMPACT),
            (Language::En, false) => ("red-v4", REDUCE_SYSTEM),
        };
        let user = digest.aggregate();
        let hash = sha256(&format!("{version}\x1f{model}\x1f{user}"));
        Request {
            system,
            stage: format!("reduce@{version}@{model}@{}", &hash[..16]),
            user,
        }
    }
}

// v0.7 rendered the dictionary of narrators with Python's string repr.
fn quoted(name: &str) -> String {
    static HIDDEN: std::sync::LazyLock<regex::Regex> =
        std::sync::LazyLock::new(|| regex::Regex::new(r"[\p{C}\p{Z}]").unwrap());
    let quote = if name.contains('\'') && !name.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = quote.to_string();
    for c in name.chars() {
        match c {
            '\n' => out.push_str("\\n"),
            '\t' => out.push_str("\\t"),
            '\r' => out.push_str("\\r"),
            c if c == quote || c == '\\' => {
                out.push('\\');
                out.push(c);
            }
            c if c != ' ' && HIDDEN.is_match(c.encode_utf8(&mut [0; 4])) => {
                let n = c as u32;
                out.push_str(&match n {
                    0..=255 => format!("\\x{n:02x}"),
                    256..=65535 => format!("\\u{n:04x}"),
                    _ => format!("\\U{n:08x}"),
                });
            }
            _ => out.push(c),
        }
    }
    out.push(quote);
    out
}

impl Digest<'_> {
    fn aggregate(self) -> String {
        let mut narrators = vec![];
        let mut pairs: BTreeMap<_, Vec<String>> = BTreeMap::new();
        let mut changes = vec![];
        let mut seen = HashSet::new();
        let mut terms = vec![];
        let mut facts: Vec<(&str, Vec<&str>)> = vec![];
        for (ch, map) in self.maps {
            if let Some(n) = map.narrator.as_ref().filter(|s| !s.is_empty()) {
                narrators.push(format!("{ch}: {}", quoted(n)));
            }
            for it in &map.interactions {
                let bucket = pairs.entry((&it.speaker, &it.addressee)).or_default();
                if bucket.len() < 5 {
                    bucket.push(format!(
                        "  - ch{ch}#{} [{}] {} — \"{}\"",
                        it.segment,
                        it.tone,
                        it.address,
                        it.quote.chars().take(120).collect::<String>()
                    ));
                }
            }
            for c in &map.changes {
                changes.push(format!(
                    "- ch{ch}#{}: {}/{}: {}",
                    c.segment, c.a, c.b, c.event
                ));
            }
            for t in &map.terms {
                if seen.insert(&t.term) {
                    terms.push(format!(
                        "- {} ({}: {})",
                        t.term,
                        t.category,
                        t.context.chars().take(80).collect::<String>()
                    ));
                }
            }
            for f in &map.facts {
                if let Some((_, list)) = facts.iter_mut().find(|(name, _)| *name == f.character) {
                    if list.len() < 6 && !list.contains(&f.fact.as_str()) {
                        list.push(&f.fact);
                    }
                } else {
                    facts.push((&f.character, vec![&f.fact]));
                }
            }
        }
        let mut out = vec!["# Cast".to_owned()];
        for c in &self.cast.characters {
            out.push(format!(
                "{} {}: {}",
                person(&c.name, &c.aliases),
                c.gender,
                c.descriptor
            ));
        }
        let narrator = if narrators.is_empty() {
            self.cast.narrator.as_deref().unwrap_or("None").into()
        } else {
            format!("{{{}}}", narrators.join(", "))
        };
        out.push(format!("# Narrator per chapter: {narrator}"));
        out.push("# Character facts".into());
        for (name, list) in facts {
            out.push(format!("- {name}: {}", list.join("; ")));
        }
        out.push("# Interactions (speaker → addressee)".into());
        for ((speaker, to), bucket) in pairs {
            out.push(format!("## {speaker} → {to}"));
            out.extend(bucket);
        }
        out.push("# Relationship changes".into());
        if changes.is_empty() {
            out.push("- none".into());
        }
        out.extend(changes);
        out.push("# Detected address changes".into());
        let shifts = address_shifts(self.maps);
        if shifts.is_empty() {
            out.push("- none".into());
        }
        out.extend(shifts.into_iter().map(|s| format!("- {s}")));
        out.push("# Terms".into());
        out.extend(terms);
        if !self.cues.is_empty() {
            out.push("# Japanese address cues (counted by code from the original text)".into());
            out.extend_from_slice(self.cues);
        }
        if !self.established.is_empty() {
            out.push("# Established edges (earlier volumes)".into());
            out.extend_from_slice(self.established);
        }
        if !self.known_terms.is_empty() {
            out.push(KNOWN_TERMS_RULE.into());
            out.extend(
                self.known_terms
                    .iter()
                    .map(|(source, target)| format!("- {source} → {target}")),
            );
        }
        out.join("\n")
    }
}
