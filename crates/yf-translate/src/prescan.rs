//! Phase 1 uses Unicode scalar counts, not UTF-8 offsets or token estimates.
mod cues;
pub use cues::*;
mod facts;
mod map;
pub use map::{MapError, MapPart, OutputRoom};
mod reduce;
use crate::{group_parts, prompt::Character, templates::*};
pub use facts::*;
pub use reduce::Digest;
use yf_domain::{Language, sha256, strip_ruby};

pub struct Prescan {
    pub cast_system: &'static str,
    pub map_system: &'static str,
    pub cast_limit: usize,
    pub map_limit: usize,
    pub version: &'static str,
    language: Language,
}

pub struct Request {
    pub system: &'static str,
    pub stage: String,
    pub user: String,
}

impl Prescan {
    pub fn new(language: Language) -> Self {
        match language {
            Language::Ja => Self {
                cast_system: CAST_SYSTEM_JA,
                map_system: MAP_SYSTEM_JA,
                cast_limit: 90_000,
                map_limit: 30_000,
                version: "p1-ja-v1",
                language,
            },
            Language::En => Self {
                cast_system: CAST_SYSTEM,
                map_system: MAP_SYSTEM,
                cast_limit: 360_000,
                map_limit: 120_000,
                version: "p1-v7",
                language,
            },
        }
    }

    pub fn cast(&self, model: &str, chapters: &[String], known: &[Character]) -> Request {
        let mut user = sample(chapters, self.cast_limit);
        if self.language == Language::Ja && !known.is_empty() {
            user = format!(
                "# Known characters\n{}\n\n# Text\n{user}",
                known
                    .iter()
                    .map(|c| person(&c.name, &c.aliases))
                    .collect::<Vec<_>>()
                    .join("\n")
            );
        }
        Request {
            system: self.cast_system,
            stage: format!("cast@{}@{model}", self.version),
            user,
        }
    }

    pub fn chapter(
        &self,
        model: &str,
        ordinal: i64,
        title: &str,
        scenes: &[Vec<String>],
    ) -> Chapter {
        let chunks: Vec<_> = scenes
            .iter()
            .flat_map(|scene| pack(scene, self.map_limit))
            .collect();
        let mut parts = pack(&chunks, self.map_limit);
        if parts.is_empty() {
            parts.push(String::new());
        }
        let mut stage = format!("map@{}@{model}", self.version);
        if parts.len() > 1 {
            stage.push_str(&format!("@{}parts", parts.len()));
        }
        Chapter {
            system: self.map_system,
            stage,
            heading: format!("Chapter {ordinal}: {title}"),
            parts,
        }
    }

    pub fn evidence(&self, text: &str) -> Evidence {
        Evidence {
            empty: text.is_empty(),
            text: normalize(text, self.language),
            language: self.language,
        }
    }
}

pub struct Chapter {
    system: &'static str,
    pub stage: String,
    heading: String,
    parts: Vec<String>,
}

impl Chapter {
    pub fn text(&self) -> String {
        self.parts.join("\n")
    }

    pub fn requests<'a>(&'a self, cast: &[CastMember]) -> impl Iterator<Item = MapPart<'a>> + 'a {
        let cast = cast
            .iter()
            .map(|c| format!("{}: {}", person(&c.name, &c.aliases), c.descriptor))
            .collect::<Vec<_>>()
            .join("\n");
        let count = self.parts.len();
        self.parts.iter().enumerate().map(move |(i, part)| {
            let mut stage = self.stage.clone();
            let mut heading = self.heading.clone();
            if count > 1 {
                stage.push_str(&format!("#{}", &sha256(part)[..16]));
                heading.push_str(&format!(" (part {}/{count})", i + 1));
            }
            MapPart {
                system: self.system,
                stage,
                cast: cast.clone(),
                heading,
                text: part,
            }
        })
    }
}

fn person(name: &str, aliases: &[String]) -> String {
    let aliases = aliases.join(", ");
    format!(
        "- {name} (aka {})",
        if aliases.is_empty() { "-" } else { &aliases }
    )
}

fn pack(items: &[String], limit: usize) -> Vec<String> {
    let costs: Vec<_> = items.iter().map(|s| s.chars().count() + 1).collect();
    group_parts(&costs, limit)
        .into_iter()
        .map(|range| items[range].join("\n"))
        .collect()
}

fn sample(chapters: &[String], limit: usize) -> String {
    let total: usize = chapters.iter().map(|s| s.chars().count()).sum();
    if total <= limit {
        return chapters.join("\n\n");
    }
    let ratio = limit as f64 / total as f64;
    chapters
        .iter()
        .map(|chapter| {
            let chars: Vec<_> = chapter.chars().collect();
            let len = chars.len();
            let budget = 200.max((len as f64 * ratio) as usize);
            let slice =
                |start: usize, size: usize| chars[start..start + size].iter().collect::<String>();
            if len <= budget {
                chapter.clone()
            } else if budget < 600 {
                format!("{} […]", slice(0, budget))
            } else {
                let head = budget / 2;
                let tail = budget / 4;
                let mid = budget - head - tail;
                format!(
                    "{} […] {} […] {}",
                    slice(0, head),
                    slice(head.max((len - mid) / 2), mid),
                    slice(len - tail, tail)
                )
            }
        })
        .collect::<Vec<_>>()
        .join("\n\n")
}

pub struct Evidence {
    empty: bool,
    text: String,
    language: Language,
}

fn normalize(text: &str, lang: Language) -> String {
    let text = if lang == Language::Ja {
        strip_ruby(text)
    } else {
        text.into()
    };
    let mut result = String::new();
    for c in text.chars() {
        match c {
            '‘' | '’' => result.push('\''),
            '“' | '”' => result.push('"'),
            '—' | '–' => result.push('-'),
            '…' => result.push_str("..."),
            // Full case folding expands ligatures. Dotless i stays distinct;
            // Cherokee folds to uppercase, capital sharp S to two letters.
            'ı' => result.push(c),
            'ẞ' => result.push_str("ss"),
            'Ꭰ'..='᏿' | 'ꭰ'..='ꮿ' => result.extend(c.to_uppercase()),
            '\u{1c}'..='\u{1f}' => result.push(' '),
            _ => result.extend(c.to_uppercase().flat_map(char::to_lowercase)),
        }
    }
    result.split_whitespace().collect::<Vec<_>>().join(" ")
}

impl Evidence {
    pub fn supports(&self, quote: &str) -> bool {
        if self.empty {
            return true;
        }
        let trim = if self.language == Language::Ja {
            "\"' .「」『』。"
        } else {
            "\"' ."
        };
        let normalized = normalize(quote, self.language);
        let q = normalized.trim_matches(|c: char| trim.contains(c));
        if q.chars().count() < 16 {
            return true;
        }
        if !q.contains("...") {
            return self.text.contains(q);
        }
        let mut pieces = q
            .split("...")
            .map(|p| p.trim_matches(|c: char| trim.contains(c)))
            .filter(|p| p.chars().count() >= 8)
            .peekable();
        pieces.peek().is_some() && pieces.all(|p| self.text.contains(p))
    }
}
