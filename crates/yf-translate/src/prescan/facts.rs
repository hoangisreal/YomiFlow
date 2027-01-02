//! Phase 1 map replies: retain source order across split chapters.
use serde::{Deserialize, Deserializer, Serialize};
use std::collections::HashSet;

fn nullable<'de, D: Deserializer<'de>, T: Default + Deserialize<'de>>(
    de: D,
) -> Result<T, D::Error> {
    Ok(Option::<T>::deserialize(de)?.unwrap_or_default())
}

fn names<'de, D: Deserializer<'de>>(de: D) -> Result<Vec<String>, D::Error> {
    #[derive(Deserialize)]
    #[serde(untagged)]
    enum Names {
        One(String),
        Many(Vec<String>),
    }
    Ok(match Option::<Names>::deserialize(de)? {
        None => vec![],
        Some(Names::One(s)) => vec![s],
        Some(Names::Many(v)) => v,
    })
}

fn number<'de, D: Deserializer<'de>>(de: D) -> Result<i64, D::Error> {
    #[derive(Deserialize)]
    #[serde(untagged)]
    enum Number {
        Int(i64),
        Float(f64),
        Bool(bool),
        Text(String),
    }
    match Option::<Number>::deserialize(de)? {
        None => Ok(0),
        Some(Number::Int(n)) => Ok(n),
        Some(Number::Bool(v)) => Ok(i64::from(v)),
        Some(Number::Float(v))
            if v.fract() == 0. && v >= i64::MIN as f64 && v < -(i64::MIN as f64) =>
        {
            Ok(v as i64)
        }
        Some(Number::Float(_)) => Err(serde::de::Error::custom("expected integer segment")),
        Some(Number::Text(s)) => {
            let s = s.trim();
            let digits = s
                .split_once('.')
                .filter(|(_, fraction)| !fraction.is_empty() && fraction.bytes().all(|b| b == b'0'))
                .map_or(s, |(whole, _)| whole);
            digits.parse().map_err(serde::de::Error::custom)
        }
    }
}

// Unlike serde aliases, AliasChoices takes the first *declared* key, even
// when the reply also contains an older spelling with a different value.
fn rows<'de, D: Deserializer<'de>, T: serde::de::DeserializeOwned>(
    de: D,
    fields: &[&[&str]],
) -> Result<Vec<T>, D::Error> {
    let rows = Vec::<serde_json::Map<String, serde_json::Value>>::deserialize(de)?;
    rows.into_iter()
        .map(|mut row| {
            for choices in fields {
                if let Some(value) = choices.iter().find_map(|key| row.remove(*key)) {
                    row.insert(choices[0].into(), value);
                }
            }
            serde_json::from_value(serde_json::Value::Object(row)).map_err(serde::de::Error::custom)
        })
        .collect()
}

fn interactions<'de, D: Deserializer<'de>>(de: D) -> Result<Vec<Interaction>, D::Error> {
    rows(
        de,
        &[
            &["speaker", "from", "source", "src"],
            &["addressee", "to", "target", "dst", "listener"],
        ],
    )
}
fn changes<'de, D: Deserializer<'de>>(de: D) -> Result<Vec<Change>, D::Error> {
    rows(
        de,
        &[
            &["a", "from", "character_a", "src", "speaker"],
            &["b", "to", "character_b", "dst", "addressee"],
        ],
    )
}
fn facts<'de, D: Deserializer<'de>>(de: D) -> Result<Vec<Fact>, D::Error> {
    rows(
        de,
        &[&["character", "name", "who"], &["fact", "text", "detail"]],
    )
}

#[derive(Serialize, Deserialize)]
pub struct Interaction {
    #[serde(deserialize_with = "nullable")]
    pub speaker: String,
    #[serde(deserialize_with = "nullable")]
    pub addressee: String,
    #[serde(default, deserialize_with = "number")]
    pub segment: i64,
    #[serde(default, deserialize_with = "nullable")]
    pub quote: String,
    #[serde(default, deserialize_with = "nullable")]
    pub address: String,
    #[serde(default, deserialize_with = "nullable")]
    pub tone: String,
}

#[derive(Serialize, Deserialize)]
pub struct Change {
    #[serde(deserialize_with = "nullable")]
    pub a: String,
    #[serde(deserialize_with = "nullable")]
    pub b: String,
    #[serde(default, deserialize_with = "number")]
    pub segment: i64,
    #[serde(default, deserialize_with = "nullable")]
    pub event: String,
}

fn category() -> String {
    "term".into()
}

#[derive(Serialize, Deserialize)]
pub struct Term {
    #[serde(deserialize_with = "nullable")]
    pub term: String,
    #[serde(default = "category", deserialize_with = "nullable")]
    pub category: String,
    #[serde(default, deserialize_with = "nullable")]
    pub context: String,
}

#[derive(Serialize, Deserialize)]
pub struct Fact {
    #[serde(deserialize_with = "nullable")]
    pub character: String,
    #[serde(deserialize_with = "nullable")]
    pub fact: String,
}

#[derive(Default, Serialize, Deserialize)]
#[serde(default)]
pub struct ChapterFacts {
    #[serde(deserialize_with = "names")]
    pub present: Vec<String>,
    pub narrator: Option<String>,
    #[serde(deserialize_with = "interactions")]
    pub interactions: Vec<Interaction>,
    #[serde(deserialize_with = "changes")]
    pub changes: Vec<Change>,
    pub terms: Vec<Term>,
    #[serde(deserialize_with = "facts")]
    pub facts: Vec<Fact>,
    // Require a JSON object rather than serde's positional struct representation.
    #[serde(flatten, skip_serializing)]
    pub(super) _extra: serde::de::IgnoredAny,
}

impl ChapterFacts {
    pub fn merge(parts: impl IntoIterator<Item = Self>) -> Self {
        let mut merged = Self::default();
        let mut seen = HashSet::new();
        for part in parts {
            merged
                .present
                .extend(part.present.into_iter().filter(|s| seen.insert(s.clone())));
            if merged.narrator.is_none() {
                merged.narrator = part.narrator.filter(|n| !n.is_empty());
            }
            merged.interactions.extend(part.interactions);
            merged.changes.extend(part.changes);
            merged.terms.extend(part.terms);
            merged.facts.extend(part.facts);
        }
        merged
    }
}

#[derive(Default, Serialize, Deserialize)]
#[serde(default)]
pub struct CastList {
    pub characters: Vec<CastMember>,
    pub narrator: Option<String>,
    // Require a JSON object rather than serde's positional struct representation.
    #[serde(flatten, skip_serializing)]
    pub(super) _extra: serde::de::IgnoredAny,
}

fn unknown() -> String {
    "unknown".into()
}

#[derive(Serialize, Deserialize)]
pub struct CastMember {
    #[serde(deserialize_with = "nullable")]
    pub name: String,
    #[serde(default, deserialize_with = "names")]
    pub aliases: Vec<String>,
    #[serde(default = "unknown", deserialize_with = "nullable")]
    pub gender: String,
    #[serde(default, deserialize_with = "nullable")]
    pub descriptor: String,
}

#[derive(Serialize, Deserialize)]
pub struct ReducedCharacter {
    #[serde(deserialize_with = "nullable")]
    pub name: String,
    #[serde(default, deserialize_with = "nullable")]
    pub name_vi: String,
    #[serde(default, deserialize_with = "names")]
    pub aliases: Vec<String>,
    #[serde(default = "unknown", deserialize_with = "nullable")]
    pub gender: String,
    #[serde(default, deserialize_with = "nullable")]
    pub descriptor: String,
    pub narrator_self: Option<String>,
    pub ref_in_narration: Option<String>,
}

#[derive(Default, Serialize, Deserialize)]
#[serde(default)]
pub struct ReducedRelation {
    #[serde(deserialize_with = "loose")]
    pub bond: String,
    #[serde(deserialize_with = "loose")]
    pub age: String,
    #[serde(deserialize_with = "loose")]
    pub tone: String,
}

fn loose<'de, D: Deserializer<'de>>(de: D) -> Result<String, D::Error> {
    use serde_json::Value;
    let mut value = Value::deserialize(de)?;
    if let Value::Array(items) = value {
        value = items.into_iter().next().unwrap_or_default();
    }
    Ok(match value {
        Value::Null => String::new(),
        Value::String(s) => s,
        Value::Bool(b) => if b { "True" } else { "False" }.into(),
        other => other.to_string(),
    })
}

fn relation<'de, D: Deserializer<'de>>(de: D) -> Result<Option<ReducedRelation>, D::Error> {
    use serde_json::Value;
    match Value::deserialize(de)? {
        Value::String(bond) => Ok(Some(ReducedRelation {
            bond,
            ..Default::default()
        })),
        value @ Value::Object(_) => serde_json::from_value(value)
            .map(Some)
            .map_err(serde::de::Error::custom),
        _ => Ok(None),
    }
}

fn anchor<'de, D: Deserializer<'de>>(de: D) -> Result<Option<i64>, D::Error> {
    let value = serde_json::Value::deserialize(de)?;
    if value.is_null() {
        return Ok(None);
    }
    number(value).map(Some).map_err(serde::de::Error::custom)
}

#[derive(Serialize, Deserialize)]
pub struct ReducedEdge {
    #[serde(deserialize_with = "nullable")]
    pub src: String,
    #[serde(deserialize_with = "nullable")]
    pub dst: String,
    #[serde(default, deserialize_with = "nullable")]
    pub self_term: String,
    #[serde(default, deserialize_with = "nullable")]
    pub other_term: String,
    #[serde(default, deserialize_with = "relation")]
    pub relation: Option<ReducedRelation>,
    #[serde(default, deserialize_with = "nullable")]
    pub call_name: String,
    #[serde(default, deserialize_with = "anchor")]
    pub chapter: Option<i64>,
    #[serde(default, deserialize_with = "anchor")]
    pub segment: Option<i64>,
    #[serde(default, deserialize_with = "nullable")]
    pub trigger: String,
    #[serde(default, deserialize_with = "names")]
    pub evidence: Vec<String>,
    #[serde(default, deserialize_with = "nullable")]
    pub doubt: String,
}

#[derive(Serialize, Deserialize)]
pub struct Glossary {
    #[serde(deserialize_with = "nullable")]
    pub source: String,
    #[serde(deserialize_with = "nullable")]
    pub target: String,
    #[serde(default = "category", deserialize_with = "nullable")]
    pub category: String,
    #[serde(
        default,
        deserialize_with = "nullable",
        skip_serializing_if = "String::is_empty"
    )]
    pub known: String,
}

#[derive(Default, Serialize, Deserialize)]
#[serde(try_from = "serde_json::Map<String,serde_json::Value>")]
pub struct Reduced {
    pub characters: Vec<ReducedCharacter>,
    pub edges: Vec<ReducedEdge>,
    pub glossary: Vec<Glossary>,
    #[serde(skip)]
    explicit_characters: bool,
}

impl TryFrom<serde_json::Map<String, serde_json::Value>> for Reduced {
    type Error = serde_json::Error;
    fn try_from(
        mut fields: serde_json::Map<String, serde_json::Value>,
    ) -> Result<Self, Self::Error> {
        let explicit_characters = fields.contains_key("characters");
        let mut list = |field: &str| {
            fields
                .remove(field)
                .unwrap_or_else(|| serde_json::Value::Array(vec![]))
        };
        Ok(Self {
            characters: serde_json::from_value(list("characters"))?,
            edges: rows(
                list("edges"),
                &[&["call_name", "name_call", "address_name"]],
            )?,
            glossary: serde_json::from_value(list("glossary"))?,
            explicit_characters,
        })
    }
}

impl Reduced {
    pub fn valid_for(&self, cast: &CastList, stored: bool) -> bool {
        let named = cast
            .characters
            .iter()
            .filter(|c| !c.name.trim().is_empty())
            .count();
        named == 0
            || self.characters.iter().any(|c| !c.name.trim().is_empty())
            || (stored
                && self.explicit_characters
                && named <= 2
                && self.characters.is_empty()
                && self.edges.is_empty()
                && !self.glossary.is_empty())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn positional_arrays_are_not_phase_one_objects() {
        assert!(serde_json::from_str::<ChapterFacts>("[]").is_err());
        assert!(serde_json::from_str::<CastList>("[]").is_err());
        assert!(serde_json::from_str::<Reduced>("[]").is_err());
    }
    #[test]
    fn only_an_explicit_empty_list_can_validate_a_glossary_only_checkpoint() {
        let cast: CastList = serde_json::from_str(r#"{"characters":[{"name":"A"}]}"#).unwrap();
        let missing: Reduced =
            serde_json::from_str(r#"{"glossary":[{"source":"a","target":"b"}]}"#).unwrap();
        let explicit: Reduced =
            serde_json::from_str(r#"{"characters":[],"glossary":[{"source":"a","target":"b"}]}"#)
                .unwrap();
        assert!(!missing.valid_for(&cast, true));
        assert!(explicit.valid_for(&cast, true));
        assert!(!explicit.valid_for(&cast, false));
    }
}
