//! Monotone reference alignment from v0.7 (Gale & Church, 1993).
//! All indices are zero-based; the caller supplies heading numbers from book I/O.
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::LazyLock,
};
use yf_domain::{Language, strip_ruby};

pub use yf_domain::ReferenceChapter as Chapter;

#[derive(Debug, PartialEq, Serialize)]
pub struct Bead {
    pub en: Vec<usize>,
    pub vi: Vec<usize>,
    pub score: f64,
}

type Move = (usize, usize);
type Anchors<'a> = BTreeSet<&'a str>;

fn anchors(text: &str, lang: Language) -> Anchors<'_> {
    static NUMBER: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\b\d{2,}\b").unwrap());
    static NAME: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\b[A-Z][a-z]+\b").unwrap());
    let mut found: Anchors = NUMBER.find_iter(text).map(|m| m.as_str()).collect();
    if lang == Language::En {
        for name in NAME.find_iter(text) {
            if let Some(ch) = text[..name.start()].trim_end().chars().next_back()
                && !".!?…“\"‘'-:(–—".contains(ch)
            {
                found.insert(name.as_str());
            }
        }
    }
    found
}

fn length(text: &str, lang: Language) -> usize {
    match lang {
        Language::En => text.chars().count(),
        Language::Ja => strip_ruby(text).chars().count(),
    }
}

fn bounded(en: usize, vi: usize, lang: Language) -> f64 {
    if en == 0 || vi == 0 {
        return 1.;
    }
    let ratio = vi as f64 / en as f64;
    match lang {
        Language::En => ratio.clamp(0.5, 3.),
        Language::Ja => ratio.clamp(1., 8.),
    }
}

struct Summary<'a> {
    number: Option<u32>,
    len: usize,
    counts: BTreeMap<&'a str, usize>,
    norm2: f64,
}

fn summaries(chapters: &[Chapter], lang: Language, source: bool) -> Vec<Summary<'_>> {
    chapters
        .iter()
        .map(|chapter| {
            let mut counts = BTreeMap::new();
            let mut len = 0;
            for para in &chapter.paragraphs {
                len += length(para, if source { lang } else { Language::En });
                for word in anchors(para, lang) {
                    *counts.entry(word).or_insert(0usize) += 1
                }
            }
            let norm2 = counts.values().map(|&x| (x * x) as f64).sum();
            Summary {
                number: chapter.number,
                len,
                counts,
                norm2,
            }
        })
        .collect()
}

fn chapter_cost(a: &Summary, b: &Summary, ratio: f64) -> f64 {
    if a.len == 0 || b.len == 0 {
        return f64::INFINITY;
    }
    let log = (b.len as f64 / (a.len as f64 * ratio)).ln().abs();
    if log > 1. {
        return f64::INFINITY;
    }
    let mut cost = 2. * log;
    if !a.counts.is_empty() || !b.counts.is_empty() {
        let dot = a
            .counts
            .iter()
            .map(|(word, n)| n * b.counts.get(word).unwrap_or(&0))
            .sum::<usize>();
        let norm = (a.norm2 * b.norm2).sqrt();
        cost += 2. * (1. - if norm > 0. { dot as f64 / norm } else { 0. });
    }
    if let (Some(x), Some(y)) = (a.number, b.number) {
        cost += if x == y { -1. } else { 1. }
    }
    cost.max(0.)
}

pub fn align_chapters(
    en: &[Chapter],
    vi: &[Chapter],
    lang: Language,
) -> Vec<(Option<usize>, Option<usize>)> {
    let a = summaries(en, lang, true);
    let b = summaries(vi, lang, false);
    let ratio = bounded(
        a.iter().map(|c| c.len).sum(),
        b.iter().map(|c| c.len).sum(),
        lang,
    );
    let (n, m) = (a.len(), b.len());
    let mut back = vec![vec![(0u8, 0u8); m + 1]; n + 1];
    let mut prev = vec![0.; m + 1];
    for i in 0..=n {
        let mut row = vec![f64::INFINITY; m + 1];
        for j in 0..=m {
            if i == 0 && j == 0 {
                row[0] = 0.;
                continue;
            }
            if i > 0 && j > 0 {
                row[j] = prev[j - 1] + chapter_cost(&a[i - 1], &b[j - 1], ratio);
                back[i][j] = (1, 1);
            }
            if i > 0 && prev[j] + 1.5 < row[j] {
                row[j] = prev[j] + 1.5;
                back[i][j] = (1, 0);
            }
            if j > 0 && row[j - 1] + 1.5 < row[j] {
                row[j] = row[j - 1] + 1.5;
                back[i][j] = (0, 1);
            }
        }
        prev = row;
    }
    let mut pairs = Vec::new();
    let (mut i, mut j) = (n, m);
    while i + j > 0 {
        let (x, y) = back[i][j];
        i -= x as usize;
        j -= y as usize;
        pairs.push(((x != 0).then_some(i), (y != 0).then_some(j)));
    }
    pairs.reverse();
    pairs
}

// Match CPython's platform math library. Even a one-ulp difference in a
// near-tied path can move a merge to another paragraph (and change learning).
#[cfg_attr(unix, link(name = "m"))]
#[cfg_attr(target_env = "msvc", link(name = "ucrt"))]
unsafe extern "C" {
    fn erfc(x: f64) -> f64;
}

fn probability(z: f64) -> f64 {
    // SAFETY: C99 erfc accepts any double by value. No pointers or shared state.
    unsafe { erfc(z / std::f64::consts::SQRT_2) }
}

struct Paragraph<'a> {
    len: usize,
    anchors: Anchors<'a>,
}

fn paragraphs(lines: &[String], lang: Language, source: bool) -> Vec<Paragraph<'_>> {
    lines
        .iter()
        .map(|s| Paragraph {
            len: length(s, if source { lang } else { Language::En }),
            anchors: anchors(s, lang),
        })
        .collect()
}

fn pair(a: &[Paragraph], b: &[Paragraph], ratio: f64) -> (f64, Option<f64>) {
    let en = a.iter().map(|p| p.len).sum::<usize>() as f64;
    let vi = b.iter().map(|p| p.len).sum::<usize>() as f64;
    let mean = (en + vi / ratio) / 2.;
    let p = if mean == 0. {
        1.
    } else {
        probability((vi - en * ratio).abs() / (mean * 8. * ratio).sqrt())
    };
    let left = a
        .iter()
        .flat_map(|p| p.anchors.iter().copied())
        .collect::<Anchors>();
    let right = b
        .iter()
        .flat_map(|p| p.anchors.iter().copied())
        .collect::<Anchors>();
    let common = left.intersection(&right).count();
    let total = left.len() + right.len() - common;
    (
        p,
        if total == 0 {
            None
        } else {
            Some(common as f64 / total as f64)
        },
    )
}

fn corridor(n: usize, m: usize) -> Vec<Move> {
    let mut rows = (0..=n)
        .map(|i| {
            (
                i.saturating_sub(n.saturating_sub(m) + 40),
                m.min(i + m.saturating_sub(n) + 40),
            )
        })
        .collect::<Vec<_>>();
    if rows.iter().map(|(l, r)| r - l + 1).sum::<usize>() > 1_500_000 {
        let band = (n.abs_diff(m) + 20).clamp(40, 100);
        for (i, row) in rows.iter_mut().enumerate() {
            let mid = i * m / n;
            *row = (mid.saturating_sub(band), m.min(mid + band));
        }
    }
    rows
}

fn path(a: &[Paragraph], b: &[Paragraph], ratio: f64, rows: &[Move]) -> (f64, Vec<Move>) {
    let (n, m) = (a.len(), b.len());
    let runs = n.abs_diff(m) > 20;
    let skip = -(0.0099_f64 / 2.).ln();
    let merge = -(0.089_f64 / 2.).ln();
    // Strict comparison preserves the first move on a tie.
    let moves = [
        (1, 1, -0.89_f64.ln()),
        (1, 0, skip),
        (0, 1, skip),
        (2, 1, merge),
        (1, 2, merge),
    ];
    let mut down = vec![(f64::INFINITY, 0); m + 1];
    let mut costs: Vec<Vec<f64>> = Vec::new();
    let mut back = Vec::new();
    for (i, &(lo, hi)) in rows.iter().enumerate() {
        let mut cost = vec![f64::INFINITY; hi - lo + 1];
        let mut trace = vec![(0, 0); hi - lo + 1];
        let mut across = (f64::INFINITY, 0);
        for j in lo..=hi {
            let cell = j - lo;
            if i + j == 0 {
                cost[cell] = 0.;
                continue;
            }
            let mut best = f64::INFINITY;
            let mut step = (0, 0);
            for (di, dj, prior) in moves {
                if i < di || j < dj {
                    continue;
                }
                let (x, y) = (i - di, j - dj);
                if y < rows[x].0 || y > rows[x].1 {
                    continue;
                }
                let prev = if di == 0 {
                    cost[y - lo]
                } else {
                    costs[x][y - rows[x].0]
                };
                if prev >= best {
                    continue;
                }
                let mut delta = prior;
                if di > 0 && dj > 0 {
                    let (p, similarity) = pair(&a[x..i], &b[y..j], ratio);
                    delta += -p.max(1e-12).ln();
                    if let Some(sim) = similarity {
                        delta += 2. * (1. - sim);
                    }
                }
                if prev + delta < best {
                    best = prev + delta;
                    step = (di, dj)
                }
            }
            if runs {
                if i > 0 && (rows[i - 1].0..=rows[i - 1].1).contains(&j) {
                    let open = costs[i - 1][j - rows[i - 1].0] + 15.;
                    let (going, start) = down[j];
                    down[j] = if open < going + 1.5 {
                        (open, i - 1)
                    } else {
                        (going + 1.5, start)
                    };
                    if down[j].0 < best {
                        best = down[j].0;
                        step = (i - down[j].1, 0)
                    }
                }
                if j > lo {
                    let open = cost[cell - 1] + 15.;
                    across = if open < across.0 + 1.5 {
                        (open, j - 1)
                    } else {
                        (across.0 + 1.5, across.1)
                    };
                    if across.0 < best {
                        best = across.0;
                        step = (0, j - across.1)
                    }
                }
            }
            cost[cell] = best;
            trace[cell] = step;
        }
        costs.push(cost);
        back.push(trace);
    }
    let best = costs[n][m - rows[n].0];
    if best.is_infinite() {
        return (best, vec![(n, 0), (0, m)]);
    }
    let mut steps = Vec::new();
    let (mut i, mut j) = (n, m);
    while i + j > 0 {
        let (x, y) = back[i][j - rows[i].0];
        steps.push((x, y));
        i -= x;
        j -= y;
    }
    steps.reverse();
    (best, steps)
}

/// Python rounds the original float to three decimal places. Multiplying
/// first can turn near-ties (e.g. 37/80) into exact ties.
pub fn rounded(value: f64) -> f64 {
    format!("{value:.3}").parse().expect("formatted float")
}

pub fn align_paragraphs(
    en: &[String],
    vi: &[String],
    lang: Language,
    ratio: Option<f64>,
) -> Vec<Bead> {
    let (n, m) = (en.len(), vi.len());
    let a = paragraphs(en, lang, true);
    let b = paragraphs(vi, lang, false);
    let x = a.iter().map(|p| p.len).sum::<usize>();
    let y = b.iter().map(|p| p.len).sum::<usize>();
    let mut c = ratio.unwrap_or_else(|| bounded(x, y, lang));
    let moves = if n == 0 || m == 0 {
        vec![(n, 0), (0, m)]
    } else {
        let rows = corridor(n, m);
        let (cost, mut moves) = path(&a, &b, c, &rows);
        if ratio.is_none() && moves.iter().any(|(x, y)| *x > 2 || *y > 2) {
            let mean = bounded(x * m, y * n, lang);
            let (other, trial) = path(&a, &b, mean, &rows);
            if other < cost {
                c = mean;
                moves = trial
            }
        }
        moves
    };
    let (mut i, mut j) = (0, 0);
    let mut out = Vec::new();
    for (di, dj) in moves {
        if di > 0 && dj > 0 {
            let (mut score, sim) = pair(&a[i..i + di], &b[j..j + dj], c);
            if let Some(value) = sim {
                score *= 0.5 + 0.5 * value
            }
            if di + dj > 2 {
                score *= 0.9
            }
            out.push(Bead {
                en: (i..i + di).collect(),
                vi: (j..j + dj).collect(),
                score: rounded(score),
            });
        } else {
            out.extend((i..i + di).map(|k| Bead {
                en: vec![k],
                vi: vec![],
                score: 0.,
            }));
            out.extend((j..j + dj).map(|k| Bead {
                en: vec![],
                vi: vec![k],
                score: 0.,
            }));
        }
        i += di;
        j += dj;
    }
    out
}

// Reference file v1. Only matched Vietnamese chapters survive book I/O.
#[derive(Serialize, Deserialize)]
pub struct Alignment {
    pub format: u32,
    pub volume_id: i64,
    pub volume_sha256: String,
    pub file_name: String,
    pub added_at: String,
    pub stats: Stats,
    pub chapters: Vec<AlignedChapter>,
}

#[derive(Serialize, Deserialize)]
pub struct Stats {
    pub chapters_en: usize,
    pub chapters_vi: usize,
    pub chapters_matched: usize,
    pub paragraphs_en: usize,
    pub paragraphs_aligned: usize,
    pub share: f64,
}
#[derive(Serialize, Deserialize)]
pub struct AlignedChapter {
    pub en_ordinal: Option<i64>,
    pub en_title: String,
    pub vi_title: String,
    pub en_paragraphs: usize,
    pub aligned: usize,
    pub vi_paragraphs: Vec<String>,
    pub pairs: Vec<AlignedPair>,
}
#[derive(Serialize, Deserialize)]
pub struct AlignedPair {
    pub en: Vec<i64>,
    pub vi: Vec<usize>,
    pub score: f64,
}

impl Alignment {
    pub fn estimate(&self, source: &BTreeMap<i64, &str>) -> (usize, usize) {
        // v0.7 lrn-v1 estimates with the English system length for both languages.
        const SYSTEM_CHARS: usize = 1754;
        const MAX: usize = 240000;
        static NAME: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\b[A-Z][a-z]+").unwrap());
        let mut sizes = Vec::new();
        for chapter in &self.chapters {
            if chapter.en_ordinal.is_none() {
                continue;
            }
            for pair in &chapter.pairs {
                if pair.score < 0.5 {
                    continue;
                }
                let en = pair
                    .en
                    .iter()
                    .map(|n| source.get(n).copied().unwrap_or_default())
                    .collect::<Vec<_>>()
                    .join(" ");
                let vi = pair
                    .vi
                    .iter()
                    .filter_map(|n| chapter.vi_paragraphs.get(*n).map(String::as_str))
                    .collect::<Vec<_>>()
                    .join(" ");
                let (en, vi) = (en.trim(), vi.trim());
                if en.is_empty() || vi.is_empty() {
                    continue;
                }
                let rich = vi.contains(['“', '”', '"', '«', '»', '「', '」'])
                    || NAME.is_match(en.chars().skip(1).collect::<String>().as_str());
                sizes.push((en.chars().count() + vi.chars().count(), rich));
            }
        }
        let mut step = 1;
        if sizes.iter().map(|s| s.0).sum::<usize>() > MAX {
            sizes.retain(|s| s.1);
            step = sizes
                .iter()
                .map(|s| s.0)
                .sum::<usize>()
                .div_ceil(MAX)
                .max(1)
        }
        let (mut calls, mut used, mut total) = (0, 0, 0);
        for (size, _) in sizes.into_iter().step_by(step) {
            if calls == 0 || used + size > 30000 {
                calls += 1;
                used = 0
            }
            total += size;
            used += size;
        }
        (calls, (total + calls * SYSTEM_CHARS) * 2 / 7)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn gaps_merge_split_and_ruby() {
        assert_eq!(rounded(37. / 80.), 0.463);
        let a = vec!["aaaa".to_string(), "bbbb".to_string()];
        let b = vec!["aaaabbbb".to_string()];
        let merged = align_paragraphs(&a, &b, Language::En, None);
        assert_eq!(
            merged,
            [Bead {
                en: vec![0, 1],
                vi: vec![0],
                score: 0.9
            }]
        );
        assert_eq!(align_paragraphs(&b, &a, Language::En, None)[0].vi, [0, 1]);
        assert_eq!(align_paragraphs(&a, &[], Language::En, None).len(), 2);
        assert_eq!(
            align_paragraphs(
                &["｜灯《あかり》".into()],
                &["đèn".into()],
                Language::Ja,
                Some(3.)
            )[0]
            .score,
            1.
        );
    }
    #[test]
    fn missing_run_does_not_swallow_adjacent_paragraphs() {
        let all = (100..220)
            .map(|i| format!("Rain {i}. {}", "word ".repeat(20)))
            .collect::<Vec<_>>();
        let rest = [&all[..35], &all[70..]].concat();
        let beads = align_paragraphs(&all, &rest, Language::En, None);
        assert_eq!(beads.len(), 120);
        for (n, bead) in beads.iter().enumerate() {
            assert_eq!(bead.en, [n]);
            assert_eq!(bead.vi.is_empty(), (35..70).contains(&n));
        }
        assert!(corridor(3000, 1500).iter().all(|(l, r)| r - l <= 200));
    }
}
