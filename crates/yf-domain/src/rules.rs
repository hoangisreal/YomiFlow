//! ADR-0014: always start from the model output, never yesterday's replacements.
use crate::{TAG, check_line};
use regex::{Regex, RegexBuilder};

pub struct Rule {
    pub pattern: String,
    pub replacement: String,
    pub regex: bool,
    pub sensitive: bool,
}
pub struct Rules(Vec<(Regex, String)>);

// Text angle brackets and actual placeholder tags must stay distinguishable
// while a rule sees reader-visible ampersands.
fn convert(input: &str, show: bool) -> String {
    let mut out = String::with_capacity(input.len());
    let mut pos = 0;
    let change = |s: &str| {
        if show {
            s.replace("&lt;", "<")
                .replace("&gt;", ">")
                .replace("&amp;", "&")
                .replace('<', "\u{e000}")
                .replace('>', "\u{e001}")
        } else {
            s.replace('&', "&amp;")
                .replace(['<', '\u{e000}'], "&lt;")
                .replace(['>', '\u{e001}'], "&gt;")
        }
    };
    for tag in TAG.find_iter(input) {
        out.push_str(&change(&input[pos..tag.start()]));
        out.push_str(tag.as_str());
        pos = tag.end();
    }
    out.push_str(&change(&input[pos..]));
    out
}

// Rust expands dollar references; Python expands backslash references.
// Reject unknown groups instead of substituting the empty string.
enum TemplateError {
    Invalid,
    Unsupported,
}
fn template(re: &Regex, text: &str) -> Result<String, TemplateError> {
    use TemplateError::{Invalid, Unsupported};
    let mut out = String::new();
    let mut chars = text.chars().peekable();
    while let Some(ch) = chars.next() {
        match ch {
            '$' => out.push_str("$$"),
            '\\' => match chars.next().ok_or(Invalid)? {
                '\\' => out.push('\\'),
                'n' => out.push('\n'),
                't' => out.push('\t'),
                'r' => out.push('\r'),
                c @ ('1'..='9' | 'g') => {
                    let key = if c == 'g' {
                        if chars.next().ok_or(Invalid)? != '<' {
                            return Err(Invalid);
                        }
                        let mut name = String::new();
                        loop {
                            let c = chars.next().ok_or(Invalid)?;
                            if c == '>' {
                                break;
                            }
                            name.push(c);
                        }
                        name
                    } else {
                        let mut id = c.to_string();
                        if chars.peek().is_some_and(char::is_ascii_digit) {
                            id.push(chars.next().ok_or(Invalid)?);
                            if chars.peek().is_some_and(char::is_ascii_digit) {
                                return Err(Unsupported);
                            }
                        }
                        id
                    };
                    let idx = key
                        .parse::<usize>()
                        .ok()
                        .or_else(|| re.capture_names().position(|n| n == Some(key.as_str())))
                        .ok_or(Invalid)?;
                    if idx >= re.captures_len() {
                        return Err(Invalid);
                    }
                    out.push_str(&format!("${{{idx}}}"));
                }
                _ => return Err(Unsupported),
            },
            _ => out.push(ch),
        }
    }
    Ok(out)
}

impl Rules {
    pub fn compile(rows: Vec<Rule>) -> Option<Self> {
        let mut out = Vec::new();
        for row in rows {
            if row.pattern.is_empty()
                || row.pattern.chars().count() > 500
                || row.replacement.chars().count() > 1000
            {
                continue;
            }
            let pattern = if row.regex {
                row.pattern.replace("&amp;", "&")
            } else {
                regex::escape(&convert(&row.pattern, true))
            };
            if row.regex {
                // Never reinterpret Python possessive repeats, set operators,
                // lookarounds or backreferences under a different grammar.
                if !compatible(&pattern) {
                    return None;
                }
                if nested_repeat(&pattern) {
                    continue;
                }
            }
            let re = match RegexBuilder::new(&pattern)
                .case_insensitive(!row.sensitive)
                .build()
            {
                Ok(re) => re,
                Err(regex::Error::Syntax(_))
                    if !pattern.contains("(?") && !pattern.contains('\\') =>
                {
                    continue;
                }
                Err(_) => return None,
            };
            let new = row.replacement.replace("&amp;", "&");
            let new = if row.regex {
                match template(&re, &new) {
                    Ok(value) => value,
                    Err(TemplateError::Invalid) => continue,
                    Err(TemplateError::Unsupported) => return None,
                }
            } else {
                new.replace('$', "$$")
            };
            out.push((re, new));
        }
        Some(Self(out))
    }

    pub fn apply(&self, source: &str, raw: &str) -> String {
        let mut text = raw.to_owned();
        for (pattern, replacement) in &self.0 {
            let shown = convert(&text, true);
            let after = pattern.replace_all(&shown, replacement.as_str());
            if after != shown {
                let candidate = convert(&after, false);
                if check_line(source, &candidate).is_ok() {
                    text = candidate;
                }
            }
        }
        text
    }
}

fn compatible(p: &str) -> bool {
    let mut chars = p.chars().peekable();
    let mut class = false;
    let mut repeat = false;
    while let Some(c) = chars.next() {
        if c == '\\' {
            if let Some(escaped) = chars.next()
                && (escaped.is_ascii_digit() || matches!(escaped, 'p' | 'P' | 'z' | 'Z' | 'N'))
            {
                return false;
            }
            repeat = false;
            continue;
        }
        if class {
            if c == ']' {
                class = false;
            } else if c == '[' || (matches!(c, '&' | '~' | '-' | '|') && chars.peek() == Some(&c)) {
                return false;
            }
            continue;
        }
        if repeat && c == '+' {
            return false;
        }
        if c == '(' && chars.peek() == Some(&'?') {
            chars.next();
            if !matches!(
                chars.peek(),
                Some(':' | 'P' | 'i' | 'm' | 's' | 'x' | 'u' | '-')
            ) {
                return false;
            }
        }
        class = c == '[';
        repeat = matches!(c, '*' | '+' | '?' | '}');
    }
    true
}

// A legacy pattern with a variable repetition inside a repeated group
// must stay inactive even though Rust itself would not backtrack.
fn nested_repeat(p: &str) -> bool {
    let mut stack = vec![false];
    let mut class = false;
    let mut chars = p.chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            '\\' => {
                chars.next();
            }
            '[' => class = true,
            ']' => class = false,
            _ if class => (),
            '(' => {
                stack.push(false);
                chars.next_if_eq(&'?');
            }
            ')' => {
                if stack.len() > 1 && stack.pop() == Some(true) {
                    if matches!(chars.peek(), Some('*' | '+')) {
                        return true;
                    }
                    *stack.last_mut().unwrap() = true;
                }
            }
            '*' | '+' | '?' => *stack.last_mut().unwrap() = true,
            _ => (),
        }
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;
    fn regex(pattern: &str, replacement: &str) -> Rule {
        Rule {
            pattern: pattern.into(),
            replacement: replacement.into(),
            regex: true,
            sensitive: false,
        }
    }
    #[test]
    fn refuses_incompatible_semantics() {
        for p in ["a++a", "a*+a", "a?+a", "a{1,2}+a", r"(?<=a)b", "[a&&b]"] {
            assert!(Rules::compile(vec![regex(p, "X")]).is_none(), "{p}");
        }
    }
    #[test]
    fn legacy_bad_rules_do_not_change_text_or_disable_good_rules() {
        let rules = Rules::compile(vec![
            regex("(", "bad"),
            regex("(a+)+$", "X"),
            regex("(a)", r"\9"),
            regex("b", "B"),
        ])
        .unwrap();
        assert_eq!(rules.apply("x", "baaa"), "Baaa");
    }
    #[test]
    fn literal_dollars_groups_and_entities() {
        let rules = Rules::compile(vec![
            regex(r"(?P<word>đỏ)", r"$1\g<word>"),
            Rule {
                regex: false,
                ..regex("<3", r"♥\1")
            },
        ])
        .unwrap();
        assert_eq!(rules.apply("x", "đỏ &lt;3 &amp;"), r"$1đỏ ♥\1 &amp;");
    }
}
