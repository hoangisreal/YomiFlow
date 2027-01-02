use serde::Deserialize;
/// Projection only. Never persist this in place of a complete notebook.
#[derive(Default, Deserialize)]
#[serde(default)]
pub struct Notebook {
    pub retired_codes: Vec<String>,
    pub edges: Vec<Edge>,
    pub pov: Vec<Pov>,
    pub characters: Vec<Character>,
    pub glossary: Vec<Term>,
    pub style_notes: String,
    pub style_examples: Vec<Example>,
    pub translator_notes: bool,
}
#[derive(Default, Deserialize)]
#[serde(default)]
pub struct Character {
    pub old_codes: Vec<String>,
    pub id: String,
    pub code: String,
    pub name: String,
    pub name_vi: String,
    pub aliases: Vec<String>,
    pub gender: String,
    pub descriptor: String,
    pub narrator_self: Option<String>,
    pub ref_in_narration: Option<String>,
}
#[derive(Default, Deserialize)]
#[serde(default)]
pub struct Term {
    pub category: String,
    pub source: String,
    pub target: String,
    pub aliases: Vec<String>,
    pub status: String,
    pub note: String,
}
#[derive(Deserialize)]
pub struct Example {
    pub source: String,
    pub target: String,
}

#[derive(Deserialize)]
pub struct Pov {
    pub volume: i64,
    pub chapter: i64,
    pub scene: i64,
    pub character: String,
    #[serde(default)]
    pub status: String,
}
#[derive(Deserialize)]
#[serde(default)]
pub struct Anchor {
    pub volume: i64,
    pub chapter: i64,
    pub segment: i64,
}
impl Default for Anchor {
    fn default() -> Self {
        Self {
            volume: 1,
            chapter: 1,
            segment: 1,
        }
    }
}
#[derive(Deserialize)]
pub struct Edge {
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub terms_from: String,
    pub src: String,
    pub dst: String,
    pub self_term: String,
    pub other_term: String,
    #[serde(default)]
    pub call_name: String,
    pub anchor: Option<Anchor>,
    #[serde(default)]
    pub trigger: String,
}

impl Edge {
    pub fn key(&self) -> String {
        let (v, c, s) = self
            .anchor
            .as_ref()
            .map(|a| (a.volume, a.chapter, a.segment))
            .unwrap_or_default();
        format!("{}>{}@{v}.{c}.{s}", self.src, self.dst)
    }
}
impl Notebook {
    pub fn character(&self, reference: &str) -> Option<&Character> {
        let key = reference.trim();
        if key.is_empty() {
            return None;
        }
        let find = |matches: fn(&Character, &str) -> bool| {
            self.characters.iter().find(|c| matches(c, key))
        };
        let exact =
            find(|c, k| c.code == k).or_else(|| find(|c, k| c.old_codes.iter().any(|v| v == k)));
        if exact.is_some() || self.retired_codes.iter().any(|s| s == key) {
            return exact;
        }
        let low = key.to_lowercase();
        find(|c, k| c.id == k)
            .or_else(|| find(|c, k| c.name == k || c.aliases.iter().any(|v| v == k)))
            .or_else(|| {
                self.characters
                    .iter()
                    .find(|c| c.code.to_lowercase() == low)
            })
            .or_else(|| self.characters.iter().find(|c| c.id.to_lowercase() == low))
            .or_else(|| {
                self.characters.iter().find(|c| {
                    std::iter::once(&c.name)
                        .chain(&c.aliases)
                        .any(|s| s.to_lowercase() == low)
                })
            })
            .or_else(|| {
                self.characters
                    .iter()
                    .find(|c| c.old_codes.iter().any(|s| s.to_lowercase() == low))
            })
    }
    pub fn effective_edge(&self, src: &str, dst: &str, at: crate::Position) -> Option<&Edge> {
        self.edges
            .iter()
            .filter(|e| e.src == src && e.dst == dst)
            .filter_map(|e| {
                let start = e
                    .anchor
                    .as_ref()
                    .map(|a| (a.volume, a.chapter, a.segment))
                    .unwrap_or_default();
                (start <= at).then_some((start, e))
            })
            .max_by_key(|(start, _)| *start)
            .map(|(_, e)| e)
    }
}
