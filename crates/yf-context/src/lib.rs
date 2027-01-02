//! Per-notebook index. Keep original entry numbers: callers render the selected entries.
use thiserror::Error;
use yf_domain::Position;

#[derive(Debug, Error, PartialEq)]
pub enum HistoryError {
    #[error("out of order")]
    Order,
    #[error("history overlaps target")]
    Overlap,
}
type HistoryResult<T> = Result<T, HistoryError>;
use std::collections::{BTreeMap, HashMap, HashSet};

pub type Names = Vec<(String, bool)>;
pub type Pair = (String, String);
pub type Matches = (HashSet<String>, Vec<usize>, Vec<usize>);

fn word(c: char) -> bool {
    c == '_' || c.is_alphanumeric()
}

fn occurs(text: &str, bare: &str, names: &Names) -> bool {
    names.iter().any(|(name, japanese)| {
        if name.is_empty() {
            return false;
        }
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

pub struct Index {
    characters: Vec<(String, Names)>,
    terms: Vec<Names>,
    pairs: BTreeMap<Pair, Vec<(Position, usize)>>,
}

impl Index {
    pub fn new(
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

    pub fn lookup(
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
        let edges = self.edges_for(
            |id| ids.contains(id) || narrator.as_ref() == Some(id),
            start,
            end,
        );
        (ids, edges, terms)
    }

    pub fn edges_for(
        &self,
        present: impl Fn(&String) -> bool,
        start: Position,
        end: Position,
    ) -> Vec<usize> {
        let mut edges = Vec::new();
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
        edges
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
#[derive(Default)]
pub struct Memory {
    postings: HashMap<String, Vec<usize>>,
    lines: Vec<(Position, String)>,
    last: Option<Position>,
}

impl Memory {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn recall(&self, at: Position, text: &str) -> HistoryResult<Vec<(Position, String)>> {
        self.select(at, text, false, |_| true)
    }

    pub fn scoped(
        &self,
        at: Position,
        text: &str,
        index: &Index,
        cast: HashSet<String>,
    ) -> HistoryResult<Vec<(Position, String)>> {
        self.select(at, text, false, |line| index.in_cast(line, &cast))
    }

    // For parallel readers: filter postings before computing document frequencies.
    pub fn before(
        &self,
        at: Position,
        text: &str,
        index: &Index,
        cast: HashSet<String>,
    ) -> HistoryResult<Vec<(Position, String)>> {
        self.select(at, text, true, |line| index.in_cast(line, &cast))
    }

    pub fn remember(&mut self, lines: Vec<(Position, String)>) -> HistoryResult<()> {
        let mut last = self.last;
        for (p, _) in &lines {
            if last.is_some_and(|prev| prev >= *p) {
                return Err(HistoryError::Order);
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
        let bare = yf_domain::strip_ruby(&low);
        let mut shared = false;
        for (id, names) in &self.characters {
            if occurs(&low, &bare, names) {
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
        frozen: bool,
        accept: impl Fn(&str) -> bool,
    ) -> HistoryResult<Vec<(Position, String)>> {
        if !frozen && self.last.is_some_and(|p| p >= at) {
            return Err(HistoryError::Overlap);
        }
        let mut scores = HashMap::<usize, (usize, usize)>::new();
        for term in keywords(text) {
            if let Some(hits) = self.postings.get(&term) {
                let hits = &hits[..hits.partition_point(|&i| self.lines[i].0 < at)];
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

pub fn batches(rows: Vec<(f64, bool)>, limit: f64) -> Vec<usize> {
    let mut ends = Vec::new();
    let mut used = 0.0;
    for (i, (cost, boundary)) in rows.into_iter().enumerate() {
        if i > 0 && (boundary || used + cost > limit) {
            ends.push(i);
            used = 0.0;
        }
        used += cost;
    }
    ends
}

// Keep one complete answer per ID. Ambiguous repetitions must go through repair.
pub fn conflicts(rows: Vec<(usize, String)>) -> HashSet<usize> {
    let mut seen = HashMap::new();
    let mut bad = HashSet::new();
    for (id, body) in rows {
        if seen
            .insert(id, body.clone())
            .is_some_and(|prev| prev != body)
        {
            bad.insert(id);
        }
    }
    bad
}

// Mandatory blocks are rendered by the caller. Optional evidence is indivisible.
pub fn compile_context(blocks: Vec<(String, usize)>, mut budget: usize) -> String {
    let mut selected = Vec::new();
    for (text, cost) in blocks {
        if cost <= budget {
            budget -= cost;
            selected.push(text);
        }
    }
    selected.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn split_validate_and_pack() {
        assert_eq!(
            batches(vec![(2., false), (3., false), (1., true), (6., false)], 5.),
            vec![2, 3]
        );
        assert_eq!(
            conflicts(vec![(1, "a".into()), (1, "b".into()), (2, "c".into())]),
            HashSet::from([1])
        );
        assert_eq!(
            compile_context(vec![("big".into(), 6), ("fit".into(), 5)], 5),
            "fit"
        );
    }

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
    fn ruby_cannot_hide_a_second_speaker() {
        let idx = Index::new(
            vec![
                ("a".into(), vec![("kite".into(), false)]),
                ("b".into(), vec![("青空".into(), true)]),
            ],
            vec![],
            vec![],
        );
        assert!(!idx.in_cast(
            "Kite told ｜青《あお》｜空《ぞら》 about the missing lighthouse beacon.",
            &HashSet::from(["a".into()])
        ));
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
        assert_eq!(
            memory.scoped(at, query, &index, cast.clone()).unwrap()[0].1,
            old
        );
        assert!(
            memory
                .scoped(at, query, &index, HashSet::new())
                .unwrap()
                .is_empty()
        );
        // Parallel workers read one frozen index. Even an exact match at the
        // target or in a later chapter cannot displace the earlier evidence.
        memory
            .remember(vec![
                (at, "Kite located the missing lighthouse beacon.".into()),
                (
                    (2, 2, 1),
                    "Kite fixed the missing lighthouse beacon.".into(),
                ),
            ])
            .unwrap();
        assert_eq!(
            memory.before(at, query, &index, cast).unwrap(),
            vec![((1, 1, 1), old.into())]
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
