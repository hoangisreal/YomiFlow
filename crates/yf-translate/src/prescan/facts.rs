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
