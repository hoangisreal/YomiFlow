pub mod align;
mod lines;
pub use lines::export_text;
pub mod prompt;
mod templates;
use regex::Regex;
use std::{collections::BTreeMap, sync::LazyLock};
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
    LazyLock::new(|| Regex::new(r"<\s*(/?)\s*t(\d+)\s*(/?)\s*>").unwrap());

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
    check_line(source, translated).is_ok()
}

mod validate;
pub use validate::{
    LOST_NARRATION, LOST_SPEECH, SHORT, check_line, length_problem, lost_text, mend_line,
};
mod parse;
pub use parse::{Parsed, ParsedLine, SpeechNote, has_translator_note, parse, speech_notes};
pub use parse::{answer_lines, without_translator_note};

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
    fn unicode_breaks_and_full_width_line_numbers() {
        let result = parse("[１] Một\r[2] Hai\u{2028}[3] Ba ⟦3#tn|<t１>ba</t１>⟧");
        assert_eq!(result.lines[&1].text, "Một");
        assert_eq!(result.lines[&2].text, "Hai");
        assert_eq!(result.lines[&3].notes(3), "⟦3#tn|ba⟧");
    }

    #[test]
    fn reject_empty_wrapped_translations() {
        assert!(mend_line("<t1>Red.</t1>", "").is_none());
        assert!(!valid_line("<t1>Red.</t1>", "<t1></t1>"));
        assert!(valid_line("<t1/>", "<t1/>"));
    }
    #[test]
    fn keep_first_and_flag_duplicate() {
        let result = parse("hello\n[2] VI: Hai ⟦2#1|a>b⟧\n[1] Một\n[2] Another");
        assert!(result.out_of_order);
        assert!(result.duplicate.contains(&2));
        assert_eq!(result.lines[&2].text, "Hai");
    }
}
