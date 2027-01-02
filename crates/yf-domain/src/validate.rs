use crate::Language;
use crate::{TAG, structure};
use regex::{Captures, Regex};
use std::{collections::BTreeSet, sync::LazyLock};

pub const SHORT: &str = "quá ngắn so với nguồn, có thể thiếu ý";
pub const MERGED: &str = "dài bất thường và đoạn kế bị thiếu, có thể đã gộp đoạn kế vào đây";

fn plain(text: &str) -> String {
    TAG.replace_all(text, "")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&amp;", "&")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

fn source_len(text: &str, lang: Language) -> f64 {
    if lang == Language::Ja {
        plain(&crate::strip_ruby(text)).chars().count() as f64 * 3.2
    } else {
        plain(text).chars().count() as f64
    }
}

pub fn refine_problem(
    old: &str,
    new: &str,
    source: Option<&str>,
    lang: Language,
) -> Option<&'static str> {
    let draft = plain(old).chars().count();
    let text = plain(new);
    let size = text.chars().count() as f64;
    if draft >= 12
        && matches!(
            text.to_lowercase().trim_end_matches(['.', '!']),
            "ok" | "no change"
                | "no changes"
                | "unchanged"
                | "looks good"
                | "n/a"
                | "null"
                | "none"
                | "không cần sửa"
                | "giữ nguyên"
                | "ổn"
        )
    {
        return Some("trả về câu meta thay vì bản dịch");
    }
    if draft >= 40
        && size < 0.55 * draft as f64
        && source.is_none_or(|src| size < 0.75 * source_len(src, lang))
    {
        return Some("bản sửa bị cắt cụt so với bản nháp");
    }
    None
}

pub fn check_edit(source: &str, old: &str, new: &str, lang: Language) -> Result<(), String> {
    check_line(source, new)?;
    if let Some(problem) = refine_problem(old, new, Some(source), lang) {
        return Err(problem.into());
    }
    if let Some(problem) = length_problem(source, new, None, lang)
        && (problem != SHORT
            || (plain(new).chars().count() as f64) < 0.85 * plain(old).chars().count() as f64)
    {
        return Err(problem.into());
    }
    Ok(())
}

pub fn length_problem(
    source: &str,
    translated: &str,
    missing_next: Option<&str>,
    lang: Language,
) -> Option<&'static str> {
    let measure = |text: &str| source_len(text, lang);
    let src = measure(source);
    if src == 0. {
        return None;
    }
    let out = plain(translated).chars().count() as f64;
    if missing_next.is_some_and(|next| out - src >= 40.0f64.max(measure(next) / 2.)) {
        Some(MERGED)
    } else if src >= 80. && out < 0.45 * src {
        Some(SHORT)
    } else {
        None
    }
}

pub fn check_line(source: &str, text: &str) -> Result<(), String> {
    if plain(text).is_empty() && !plain(source).is_empty() {
        return Err("trống".into());
    }
    check_format(source, text)
}

/// Historical QA diagnostics are part of the reader's dismissal fingerprint.
/// Machine writes must use check_line, which also rejects an empty wrapper.
pub fn check_format(source: &str, text: &str) -> Result<(), String> {
    if text.trim().is_empty() {
        return Err("trống".into());
    }
    let tags = structure(source).ok_or("invalid source")?;
    let mut stack = vec![0];
    let mut seen = BTreeSet::new();
    let mut problems = Vec::new();
    for m in TAG.captures_iter(text) {
        let n: usize = m[2].parse().map_err(|_| "invalid placeholder")?;
        let Some(&(parent, atom)) = tags.get(&n) else {
            problems.push(format!("unknown placeholder t{n}"));
            continue;
        };
        if !m[1].is_empty() {
            if !m[3].is_empty() || stack.last() != Some(&n) {
                problems.push(format!("</t{n}> closes the wrong placeholder"));
                if let Some(index) = stack.iter().position(|id| *id == n) {
                    stack.truncate(index)
                }
            } else {
                stack.pop();
            }
        } else if !seen.insert(n) {
            problems.push(format!("duplicate placeholder t{n}"))
        } else if atom == m[3].is_empty() {
            let tag = if atom {
                format!("<t{n}/>")
            } else {
                format!("<t{n}>…</t{n}>")
            };
            problems.push(format!("t{n} must be written as {tag}"));
        } else {
            if stack.last() != Some(&parent) {
                problems.push(format!("t{n} moved out of its enclosing placeholder"));
            }
            if !atom {
                stack.push(n)
            }
        }
    }
    if stack.len() > 1 {
        problems.push(format!(
            "unclosed {}",
            stack[1..]
                .iter()
                .map(|id| format!("<t{id}>"))
                .collect::<Vec<_>>()
                .join(", ")
        ));
    }
    let missing = tags
        .keys()
        .filter(|n| !seen.contains(n))
        .map(|n| format!("t{n}"))
        .collect::<Vec<_>>();
    if !missing.is_empty() {
        problems.push(format!("missing {}", missing.join(", ")))
    }
    if problems.is_empty() {
        Ok(())
    } else {
        Err(problems.join("; "))
    }
}

fn without(text: &str, remove: Option<&BTreeSet<usize>>) -> String {
    static RUN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?:<\s*/?\s*t[0-9]+\s*/?\s*>)+").unwrap());
    static SPACES: LazyLock<Regex> = LazyLock::new(|| Regex::new(" {2,}").unwrap());
    let stripped = RUN.replace_all(text, |run: &Captures| {
        let span = run.get(0).unwrap();
        let before = text[..span.start()].chars().next_back();
        let after = text[span.end()..].chars().next();
        let mut gap = before.is_some_and(|ch| !ch.is_whitespace() && !"([{“‘«".contains(ch))
            && after.is_some_and(|ch| !ch.is_whitespace() && !",.;:!?…)]}”’»".contains(ch));
        TAG.replace_all(span.as_str(), |m: &Captures| {
            if remove.is_some_and(|ids| !m[2].parse().is_ok_and(|n| ids.contains(&n))) {
                m[0].to_owned()
            } else if !m[3].is_empty() && gap {
                gap = false;
                " ".into()
            } else {
                String::new()
            }
        })
        .into_owned()
    });
    SPACES.replace_all(&stripped, " ").into_owned()
}

/// Restore only unambiguous markup: a complete outer wrap, an invented tag, or
/// the sole placeholder under another number. Never guess an internal span.
pub fn mend_line(source: &str, text: &str) -> Option<String> {
    static OUTER: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?s)^((?:\s*<\s*/?\s*t[0-9]+\s*/?\s*>)*\s*)(.*?)(\s*(?:<\s*/?\s*t[0-9]+\s*/?\s*>\s*)*)$").unwrap()
    });
    let tags = structure(source)?;
    let outer = OUTER.captures(source)?;
    let fixed = if !TAG.is_match(&outer[2]) {
        format!("{}{}{}", &outer[1], without(text, None).trim(), &outer[3])
    } else {
        let unknown = TAG
            .captures_iter(text)
            .filter_map(|m| m[2].parse::<usize>().ok())
            .filter(|n| !tags.contains_key(n))
            .collect::<BTreeSet<_>>();
        if unknown.is_empty() {
            return None;
        }
        if tags.len() == 1
            && unknown.len() == 1
            && !TAG
                .captures_iter(text)
                .any(|m| m[2].parse().is_ok_and(|n| tags.contains_key(&n)))
        {
            let id = tags.keys().next()?;
            TAG.replace_all(text, |m: &Captures| format!("<{}t{id}{}>", &m[1], &m[3]))
                .into_owned()
        } else {
            without(text, Some(&unknown))
        }
    };
    check_line(source, &fixed).ok().map(|_| fixed)
}

pub const LOST_SPEECH: &str = "thiếu một lời thoại của đoạn gốc";
pub const LOST_NARRATION: &str = "thiếu câu kể nằm ngoài lời thoại của đoạn gốc";
const REMARK: &str = "có lời nhận xét của AI thay vì bản dịch";

fn letters(text: &str) -> usize {
    static LETTER: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\p{L}").unwrap());
    LETTER.find_iter(text).count()
}

// The English dialogue thresholds are not calibrated for Japanese.
static QUOTE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"“[^”]*”?|"[^"]*"?|「[^」]*」?|『[^』]*』?|‘(?:[^’]|’\w)*’?"#).unwrap()
});
static SPEECH_TAG: LazyLock<Regex> = LazyLock::new(|| {
    let verb = concat!(
        "(?:said|says|asked|asks|told|replied|answered|added|muttered|mumbled|whispered|shouted|",
        "yelled|called|continued|went on|murmured|exclaimed|responded|repeated|corrected|explained|",
        "agreed|insisted|admitted|began|finished)"
    );
    Regex::new(&format!(r"(?i)\b[\w’'-]{{1,40}}\s+{verb}\b(?:\s+(?:me|him|her|them|us)\b)?|\b{verb}\s+[\w’'-]{{1,40}}")).unwrap()
});

fn quotes(text: &str) -> impl Iterator<Item = regex::Match<'_>> {
    static ELISION: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
        r"^‘(?i:cause|em|til|till|tis|twas|twere|bout|round|fore|kay|nuff|cept|nother|course|sup|fraid|neath|gainst)\b"
    ).unwrap()
    });
    let mut at = 0;
    std::iter::from_fn(move || {
        loop {
            let hit = QUOTE.find_at(text, at)?;
            let s = hit.as_str();
            if s.starts_with("‘n’")
                || (ELISION.is_match(s) && (!s.ends_with('’') || s['‘'.len_utf8()..].contains('‘')))
            {
                // A clipped word can precede a real quotation in the same line.
                at = hit.start() + '‘'.len_utf8();
                continue;
            }
            at = hit.end();
            return Some(hit);
        }
    })
}
fn narration(text: &str) -> String {
    let mut result = String::new();
    let mut at = 0;
    for m in quotes(text) {
        result.push_str(&text[at..m.start()]);
        result.push(' ');
        at = m.end();
    }
    result.push_str(&text[at..]);
    result
}
pub fn spoken(text: &str) -> Vec<&str> {
    quotes(text)
        .map(|m| m.as_str())
        .filter(|q| letters(q) > 0)
        .collect()
}
pub fn speaker_count(source: &str) -> usize {
    SPEECH_TAG.find_iter(&narration(source)).count()
}
pub fn lost_text(source: &str, translated: &str, lang: Language) -> Option<&'static str> {
    static COMMENT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(concat!(
            r"(?i)(?:không|chưa)\s+(?:có|thấy|xuất hiện)\s+(?:ở\s+|trong\s+)*",
            r"(?:nguyên văn|(?:bản|đoạn|câu) gốc)|\b(?:đoạn|câu|dòng) này ",
            r"(?:không cần dịch|không dịch được|không có nội dung|bị thiếu)",
            r"|ghi chú của (?:người dịch|AI)\b|\bas an AI\b"
        ))
        .unwrap()
    });
    static ABOUT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(concat!(
        r"(?i)\b(?:originals?|translat\w+|sources?|manuscripts?|scripts?|novels?|books?|stor(?:y|ies)|",
        r"texts?|records?|recordings?|lines?|sentences?|passages?|AI)\b|原文|原作|原本|翻訳|訳|台本|脚本")).unwrap()
    });
    let source = plain(source);
    let out = plain(translated);
    let dashed = out.starts_with(['—', '–', '-']);
    let told_text = if dashed { "".into() } else { narration(&out) };
    if COMMENT.is_match(&told_text) && !ABOUT.is_match(&source) {
        return Some(REMARK);
    }
    if lang == Language::Ja {
        return None;
    }
    let said = quotes(&source)
        .filter_map(|q| {
            let inside = q
                .as_str()
                .trim_matches(['“', '”', '"'])
                .trim_end_matches(['’', '\'', ' ']);
            (inside.ends_with(['.', ',', '!', '?', '…', '—', '–', '-']) && letters(inside) > 0)
                .then(|| letters(q.as_str()))
        })
        .collect::<Vec<_>>();
    if said.is_empty() {
        return None;
    }
    let kept = if dashed {
        vec![letters(&out)]
    } else {
        quotes(&out)
            .map(|q| letters(q.as_str()))
            .filter(|n| *n > 0)
            .collect()
    };
    if letters(&out) as f64 >= (if kept.is_empty() { 0.7 } else { 0.86 }) * letters(&source) as f64
    {
        return None;
    }
    let original = said.iter().sum::<usize>();
    let left = kept.iter().sum::<usize>();
    if kept.len() < said.len()
        && (left as f64) < 0.62 * original as f64
        && original.saturating_sub(left) >= 15
    {
        return Some(LOST_SPEECH);
    }
    if dashed || kept.is_empty() {
        return None;
    }
    let narration = letters(&SPEECH_TAG.replace_all(&narration(&source), " "));
    let told = letters(&told_text);
    ((told == 0 && narration >= 10) || (narration >= 25 && (told as f64) < 0.3 * narration as f64))
        .then_some(LOST_NARRATION)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn editor_rejects_meta_and_only_collapses_below_both_limits() {
        let problem = |draft: usize, edited: &str, source: usize| {
            refine_problem(
                &"á".repeat(draft),
                edited,
                Some(&"x".repeat(source)),
                Language::En,
            )
        };
        assert_eq!(problem(11, "OK", 40), None);
        assert!(problem(12, "<t1>Giữ nguyên!</t1>", 40).is_some());
        assert_eq!(problem(39, "a", 40), None);
        assert!(problem(40, &"b".repeat(21), 29).is_some());
        assert_eq!(problem(40, &"b".repeat(21), 28), None);
        assert_eq!(problem(40, &"b".repeat(22), 40), None);
    }

    #[test]
    fn only_repair_when_location_is_known() {
        assert_eq!(
            mend_line("<t1>red</t1>", "đỏ").as_deref(),
            Some("<t1>đỏ</t1>")
        );
        assert_eq!(mend_line("A <t1>red</t1> sky", "Trời đỏ"), None);
        assert_eq!(
            mend_line("A <t1>red</t1> sky", "Trời <t8>đỏ</t8>").as_deref(),
            Some("Trời <t1>đỏ</t1>")
        );
        assert_eq!(
            mend_line("One two", "Một<t9/>hai").as_deref(),
            Some("Một hai")
        );
        assert_eq!(
            check_line("<t1>word<t2/></t1>", "<t1>chữ</t1><t2/>").unwrap_err(),
            "t2 moved out of its enclosing placeholder"
        );
    }
    #[test]
    fn lost_dialogue_is_not_a_comment() {
        assert_eq!(
            lost_text("Rain.", "Đoạn này không cần dịch", Language::En),
            Some(REMARK)
        );
        assert_eq!(
            lost_text("A translation.", "Đoạn này không cần dịch", Language::En),
            None
        );
        assert_eq!(
            lost_text("“The mountain is far away!”", "Xa.", Language::En),
            Some(LOST_SPEECH)
        );
        assert_eq!(
            lost_text("“Go!” The sky went black.", "“Đi!”", Language::En),
            Some(LOST_NARRATION)
        );
        assert_eq!(
            lost_text("“Go!” The sky went black.", "“Đi!”", Language::Ja),
            None
        );
    }
    #[test]
    fn length_boundaries_and_ruby() {
        let en = "a".repeat(80);
        let ja = "｜灯《あかり》".repeat(25);
        for (source, lang) in [(&en, Language::En), (&ja, Language::Ja)] {
            assert_eq!(
                length_problem(source, &"a".repeat(35), None, lang),
                Some(SHORT)
            );
            assert_eq!(length_problem(source, &"a".repeat(36), None, lang), None);
            assert_eq!(
                length_problem(source, &"a".repeat(120), Some(source), lang),
                Some(MERGED)
            );
            assert_eq!(length_problem(source, &"a".repeat(120), None, lang), None);
        }
    }
}
