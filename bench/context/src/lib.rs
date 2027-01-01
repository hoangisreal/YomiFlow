//! Per-notebook index. Keep original entry numbers: rendering and validation stay in Python.
use pyo3::prelude::*;
use std::collections::{BTreeMap, HashMap, HashSet};

type Position = (i64, i64, i64);
type Names = Vec<(String, bool)>;
type Pair = (String, String);
type Matches = (HashSet<String>, Vec<usize>, Vec<usize>);

fn word(c: char) -> bool {
    c == '_' || c.is_alphanumeric()
}

fn occurs(text: &str, bare: &str, names: &Names) -> bool {
    names.iter().any(|(name, japanese)| {
        if *japanese {
            return bare.contains(name);
        }
        let mut rest = text;
        while let Some(offset) = rest.find(name) {
            let start = text.len() - rest.len() + offset;
            let hit = &text[start..];
            if !text[..start].chars().next_back().is_some_and(word)
                && !hit[name.len()..].chars().next().is_some_and(word)
            {
                return true;
            }
            // A failed boundary must not hide an overlapping occurrence.
            let Some(first) = hit.chars().next() else {
                break;
            };
            rest = &hit[first.len_utf8()..];
        }
        false
    })
}

#[pyclass(frozen)]
struct Index {
    characters: Vec<(String, Names)>,
    terms: Vec<Names>,
    pairs: BTreeMap<Pair, Vec<(Position, usize)>>,
}

#[pymethods]
impl Index {
    #[new]
    fn new(
        characters: Vec<(String, Names)>,
        terms: Vec<Names>,
        edges: Vec<(Pair, Position)>,
    ) -> Self {
        let mut pairs = BTreeMap::<_, Vec<_>>::new();
        for (i, (pair, anchor)) in edges.into_iter().enumerate() {
            pairs.entry(pair).or_default().push((anchor, i));
        }
        Self {
            characters,
            terms,
            pairs,
        }
    }

    fn lookup(
        &self,
        text: &str,
        bare: &str,
        narrator: Option<String>,
        start: Position,
        end: Position,
    ) -> Matches {
        let mut ids = HashSet::new();
        for (id, names) in &self.characters {
            if occurs(text, bare, names) {
                ids.insert(id.clone());
            }
        }
        let terms = self
            .terms
            .iter()
            .enumerate()
            .filter_map(|(i, names)| occurs(text, bare, names).then_some(i))
            .collect();
        // The narrator is present for pronouns but not necessarily named for dynamic context.
        let mut edges = Vec::new();
        let present = |id: &String| ids.contains(id) || narrator.as_ref() == Some(id);
        for ((src, dst), entries) in &self.pairs {
            if present(src) && (dst == "*group" || present(dst)) {
                // Last equal anchor wins. Changes inside the scene retain notebook order.
                if let Some((_, i)) = entries.iter().filter(|(a, _)| *a <= start).max() {
                    edges.push(*i);
                }
                edges.extend(
                    entries
                        .iter()
                        .filter(|(a, _)| start < *a && *a <= end)
                        .map(|(_, i)| *i),
                );
            }
        }
        (ids, edges, terms)
    }
}

fn keywords(text: &str) -> HashSet<String> {
    text.split(|c: char| !c.is_alphanumeric())
        .filter(|s| s.chars().count() >= 5)
        .map(str::to_lowercase)
        .collect()
}

// One instance per series, populated in reading order. Postings refer to *source* lines,
// never to an earlier model's answer or to a later revision of the notebook.
#[pyclass]
#[derive(Default)]
struct Memory {
    postings: HashMap<String, Vec<usize>>,
    lines: Vec<(Position, String)>,
    last: Option<Position>,
}

#[pymethods]
impl Memory {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn recall(&self, at: Position, text: &str) -> PyResult<Vec<(Position, String)>> {
        self.select(at, text, |_| true)
    }

    fn scoped(
        &self,
        at: Position,
        text: &str,
        index: &Index,
        cast: HashSet<String>,
    ) -> PyResult<Vec<(Position, String)>> {
        self.select(at, text, |line| index.in_cast(line, &cast))
    }

    fn remember(&mut self, lines: Vec<(Position, String)>) -> PyResult<()> {
        let mut last = self.last;
        for (p, _) in &lines {
            if last.is_some_and(|prev| prev >= *p) {
                return Err(pyo3::exceptions::PyValueError::new_err("out of order"));
            }
            last = Some(*p);
        }
        self.last = last;
        for (p, text) in lines {
            if !(30..=320).contains(&text.chars().count()) {
                continue;
            }
            for term in keywords(&text) {
                self.postings
                    .entry(term)
                    .or_default()
                    .push(self.lines.len());
            }
            self.lines.push((p, text));
        }
        Ok(())
    }
}

impl Index {
    // Match against the target volume's frozen aliases, including names learned since
    // the source line. Unattributed dialogue alone cannot establish a speaker.
    fn in_cast(&self, line: &str, cast: &HashSet<String>) -> bool {
        let low = line.to_lowercase().replace('’', "'");
        let mut shared = false;
        for (id, names) in &self.characters {
            if occurs(&low, &low, names) {
                if !cast.contains(id) {
                    return false;
                }
                shared = true;
            }
        }
        shared
    }
}

impl Memory {
    fn select(
        &self,
        at: Position,
        text: &str,
        accept: impl Fn(&str) -> bool,
    ) -> PyResult<Vec<(Position, String)>> {
        if self.last.is_some_and(|p| p >= at) {
            return Err(pyo3::exceptions::PyValueError::new_err(
                "history overlaps target",
            ));
        }
        let mut scores = HashMap::<usize, (usize, usize)>::new();
        for term in keywords(text) {
            if let Some(hits) = self.postings.get(&term) {
                for &i in hits {
                    let (score, count) = scores.entry(i).or_default();
                    *score += 1000 / (10 + hits.len());
                    *count += 1;
                }
            }
        }
        // A single recurrent name is not evidence that an old event is relevant.
        let mut best = [None; 4];
        for (i, (score, count)) in scores {
            if count < 2 {
                continue;
            }
            let (v, c, _) = self.lines[i].0;
            let scope = if v == at.0 && c == at.1 {
                0
            } else if v == at.0 {
                1
            } else if v == at.0 - 1 {
                2
            } else {
                3
            };
            let candidate = Some((score, i));
            if candidate > best[scope] && accept(&self.lines[i].1) {
                best[scope] = candidate;
            }
        }
        let mut out: Vec<_> = best
            .into_iter()
            .flatten()
            .map(|(_, i)| self.lines[i].clone())
            .collect();
        out.sort_by_key(|x| x.0);
        Ok(out)
    }
}

#[pymodule]
fn yf_context(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Index>()?;
    m.add_class::<Memory>()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn alias_boundaries_order_and_anchor_ties() {
        let pair = ("a".into(), "b".into());
        let index = Index::new(
            vec![
                (
                    "a".into(),
                    vec![("an".into(), false), ("a's".into(), false)],
                ),
                ("z".into(), vec![("cat".into(), false)]),
            ],
            vec![vec![("秋".into(), true)], vec![("cat".into(), false)]],
            vec![
                (pair.clone(), (1, 0, 0)),
                (pair.clone(), (2, 1, 5)),
                (pair.clone(), (2, 1, 3)),
                (pair.clone(), (2, 1, 3)),
                (pair.clone(), (2, 1, 6)),
                (pair, (2, 1, 4)),
            ],
        );
        let (ids, edges, terms) = index.lookup(
            "and a's cats _cat cat2",
            "秋だ",
            Some("b".into()),
            (2, 1, 3),
            (2, 1, 5),
        );
        assert_eq!(ids, HashSet::from(["a".to_string()]));
        assert_eq!(edges, [3, 1, 5]);
        assert_eq!(terms, [0]);
    }

    #[test]
    fn scene_cast_filters_before_ranking() {
        let mut memory = Memory::new();
        let old = "Kite found the missing lighthouse beacon.";
        let mixed = "Kite told Reed about the missing lighthouse beacon.";
        memory
            .remember(vec![((1, 1, 1), old.into()), ((1, 1, 2), mixed.into())])
            .unwrap();
        let query = "missing lighthouse beacon";
        let at = (2, 1, 1);
        let index = Index::new(
            vec![
                ("a".into(), vec![("kite".into(), false)]),
                ("b".into(), vec![("reed".into(), false)]),
            ],
            vec![],
            vec![],
        );
        let cast = HashSet::from(["a".to_string()]);
        assert!(!index.in_cast("The missing lighthouse beacon was found.", &cast));
        assert!(index.in_cast(
            "KITE found the missing lighthouse beacon among the reeds.",
            &cast
        ));
        assert_eq!(memory.recall(at, query).unwrap()[0].1, mixed);
        assert_eq!(memory.scoped(at, query, &index, cast).unwrap()[0].1, old);
        assert!(
            memory
                .scoped(at, query, &index, HashSet::new())
                .unwrap()
                .is_empty()
        );
    }

    #[test]
    fn only_prior_evidence_one_per_scope() {
        let mut memory = Memory::new();
        let line = "The lighthouse beacon was still shining.";
        let positions = [(1, 1, 1), (2, 1, 1), (3, 1, 1), (3, 2, 1), (3, 2, 2)];
        memory
            .remember(positions.iter().map(|&p| (p, line.into())).collect())
            .unwrap();
        let hits = memory.recall((3, 2, 3), "lighthouse beacon").unwrap();
        assert_eq!(
            hits.iter().map(|x| x.0).collect::<Vec<_>>(),
            [positions[0], positions[1], positions[2], positions[4]]
        );
        assert!(memory.recall((3, 2, 3), "lighthouse").unwrap().is_empty());
        assert!(memory.recall((3, 2, 2), line).is_err());
        assert!(
            memory
                .remember(vec![((3, 2, 5), line.into()), ((3, 2, 4), line.into())])
                .is_err()
        );
        assert!(memory.recall((3, 2, 3), line).is_ok());
    }
}
