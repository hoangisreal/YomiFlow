//! Text persisted by old versions can still contain inline note codes.
use crate::TAG;
use crate::nfc;
use regex::{Captures, Regex};
use std::sync::LazyLock;

fn plain(text: &str) -> String {
    text.replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&amp;", "&")
}

pub(crate) static CODE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r#"(?i)\s*⟦\s*(?:(?:\d+\s*#\s*)?tn\s*[|:][^⟧]*(?:⟧|$)|\d+\s*#\s*\d+\s*\|(?:[^⟦⟧]*⟧|[^\s⟦⟧“”"<.,!?…]*))"#).unwrap()
});
static OWN: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)⟦\s*tn\s*[|:][^⟧\n]*⟧").unwrap());
pub fn leaked_code<'a>(source: &str, line: &'a str) -> Option<&'a str> {
    if !line.contains('⟦') {
        return None;
    }
    let original = plain(source);
    let own = OWN.is_match(&original);
    CODE.find_iter(line)
        .map(|m| m.as_str().trim())
        .find(|c| !(original.contains(&plain(c)) || own && OWN.is_match(c)))
}
fn strip_codes(source: &str, line: &str) -> String {
    if !line.contains('⟦') {
        return line.into();
    }
    let original = plain(source);
    let own = OWN.is_match(&original);
    let cleaned = CODE.replace_all(line, |m: &Captures| {
        if original.contains(&plain(m[0].trim())) || own && OWN.is_match(&m[0]) {
            m[0].to_owned()
        } else {
            TAG.find_iter(&m[0]).map(|m| m.as_str()).collect()
        }
    });
    if cleaned == line {
        line.into()
    } else {
        cleaned.trim().into()
    }
}

pub fn export_text(source: &str, line: &str, locked: bool) -> String {
    let mut text = nfc(&strip_codes(source, line));
    if locked {
        return text;
    }
    if text.contains('"')
        && source.contains(['“', '”', '「', '」', '『', '』'])
        && text.matches('"').count().is_multiple_of(2)
    {
        let mut opening = false;
        text = text
            .chars()
            .map(|ch| {
                if ch == '"' {
                    opening = !opening;
                    if opening { '“' } else { '”' }
                } else {
                    ch
                }
            })
            .collect();
    }
    static TAGS: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"((?:</t\d+>)+)((?:<t\d+>)*)|()((?:<t\d+>)+)").unwrap());
    let mut fixed = String::new();
    let mut end = 0;
    for cap in TAGS.captures_iter(&text) {
        let tags = cap.get(0).unwrap();
        let left = &text[..tags.start()];
        let right = &text[tags.end()..];
        if left
            .chars()
            .rev()
            .take(2)
            .filter(|c| c.is_alphabetic())
            .count()
            == 2
            && right.starts_with(char::is_alphabetic)
        {
            let split = cap.get(1).map_or(tags.start(), |m| m.end());
            fixed.push_str(&text[end..split]);
            fixed.push(' ');
            end = split;
        }
    }
    fixed.push_str(&text[end..]);
    static COLON: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(\w+):((?:</t\d+>)*)((?:<t\d+>)*)(\p{L}\w*)").unwrap());
    static QUOTE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"([.!?])((?:</t\d+>)*)((?:<t\d+>)*)“").unwrap());
    let original = plain(&TAG.replace_all(source, "")).to_lowercase();
    let spaced = COLON.replace_all(&fixed, |m: &Captures| {
        let word = m[1].to_lowercase();
        if matches!(
            word.as_str(),
            "mailto" | "about" | "urn" | "tel" | "data" | "http" | "https" | "re"
        ) || original.contains(&format!("{word}:{}", m[4].to_lowercase()))
        {
            m[0].into()
        } else {
            format!("{}:{} {}{}", &m[1], &m[2], &m[3], &m[4])
        }
    });
    QUOTE.replace_all(&spaced, "$1$2 $3“").into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn hand_edits_keep_spacing_and_own_notes() {
        let s = "<t1>Kh</t1>ông";
        assert_eq!(export_text("", s, true), s);
        assert_eq!(export_text("", "Xong. ⟦TN: note⟧", true), "Xong.");
        assert_eq!(export_text("⟦tn|text⟧", "⟦tn|chữ⟧", true), "⟦tn|chữ⟧");
        assert_eq!(
            export_text("“Hi”", "Anh</t1><t2>nói:\"À\".", false),
            "Anh</t1> <t2>nói:“À”."
        );
        assert_eq!(export_text("", "Chương 1:Mưa", false), "Chương 1: Mưa");
    }
}
