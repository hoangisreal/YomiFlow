mod lines;
pub use lines::export_text;
pub mod prompt;
mod templates;
use regex::Regex;
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::LazyLock,
};
use yf_domain::Language;

pub fn estimate_source(text: &str, lang: Language) -> usize {
    ((lang.weighted_chars(text) / 4.) as usize).max(1)
}

pub fn estimate_output(text: &str, notes: usize, lang: Language) -> f64 {
    2.4 * lang.weighted_chars(text) / 4. + 4. + 8. * notes as f64
}

pub fn batch_ends(
    rows: &[(&str, usize)],
    lang: Language,
    max_tokens: usize,
    thinking: &str,
) -> Vec<usize> {
    let reserve = match thinking {
        "low" => 8000.,
        "medium" => 10000.,
        "high" => 12000.,
        _ => 0.,
    };
    let limit = max_tokens as f64 * 0.8;
    let budget = if reserve > 0. {
        (limit - reserve).max(2000.)
    } else {
        limit
    };
    yf_context::batches(
        rows.iter()
            .map(|(text, n)| (estimate_output(text, *n, lang), false))
            .collect(),
        budget,
    )
}

pub fn group_parts(costs: &[usize], cap: usize) -> Vec<std::ops::Range<usize>> {
    let mut start = 0;
    let mut used = 0;
    let mut parts = Vec::new();
    for (i, &cost) in costs.iter().enumerate() {
        if i > start && cost > cap.saturating_sub(used) {
            parts.push(start..i);
            start = i;
            used = 0;
        }
        used += cost;
    }
    if start < costs.len() {
        parts.push(start..costs.len())
    }
    parts
}

static TAG: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"<\s*(/?)\s*t([0-9]+)\s*(/?)\s*>").unwrap());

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

pub fn valid_line(source: &str, translated: &str) -> bool {
    !translated.trim().is_empty()
        && structure(source).is_some_and(|s| structure(translated) == Some(s))
}

#[derive(Default)]
pub struct Parsed {
    pub lines: BTreeMap<usize, String>,
    pub duplicate: BTreeSet<usize>,
    pub out_of_order: bool,
}

pub fn parse(text: &str) -> Parsed {
    static LINE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^\s*\[([0-9]+)\]\s?(?:(?:VI|EN)\s*:\s*)?(.*)$").unwrap());
    static NOTE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"⟦[^⟧]*(?:⟧|$)").unwrap());
    let mut out = Parsed::default();
    let mut last = None;
    for raw in text.lines() {
        let Some(c) = LINE.captures(raw.trim().trim_matches('`')) else {
            continue;
        };
        let Ok(n) = c[1].parse::<usize>() else {
            continue;
        };
        out.out_of_order |= last.is_some_and(|l| l > n);
        last = Some(n);
        if out.lines.contains_key(&n) {
            out.duplicate.insert(n);
            continue;
        }
        let body = NOTE.replace_all(&c[2], "").replace('⟧', "");
        out.lines.insert(n, body.trim().into());
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn preserve_parent_and_kind_not_sibling_order() {
        let src = "<t1>word<t2/></t1><t3/>";
        assert!(valid_line(src, "<t3/><t1>từ<t2/></t1>"));
        for bad in [
            "",
            "<t1>từ</t1><t2/><t3/>",
            "<t1><t2></t2></t1><t3/>",
            "<t1><t2/></t1><t3/><t3/>",
            "<t1><t2/><t3/>",
            "<t1><t2/></t1><t4/>",
        ] {
            assert!(!valid_line(src, bad), "{bad}");
        }
    }
    #[test]
    fn splits_only_after_limit() {
        assert_eq!(group_parts(&[5, 5, 11, 1], 10), [0..2, 2..3, 3..4]);
        assert!(group_parts(&[], 10).is_empty());
        assert_eq!(
            batch_ends(&[("1234567890", 0); 3], Language::En, 25, "off"),
            [2]
        );
    }
    #[test]
    fn keep_first_and_flag_duplicate() {
        let result = parse("hello\n[2] VI: Hai ⟦2#1|a>b⟧\n[1] Một\n[2] Another");
        assert!(result.out_of_order);
        assert!(result.duplicate.contains(&2));
        assert_eq!(result.lines[&2], "Hai");
    }
}
