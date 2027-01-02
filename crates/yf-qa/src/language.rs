use super::{LazyLock, Regex, words};
use std::collections::{HashMap, HashSet};

const STOP: &[&str] = &[
    "the", "and", "you", "your", "is", "are", "was", "were", "what", "this", "that", "with",
    "have", "has", "for", "not", "but", "my", "me", "i'm", "it's", "don't", "can't", "of", "to",
    "in", "on", "he", "she", "they", "them", "their", "there", "here", "would", "could", "should",
];

pub fn english_leftovers(text: &str, allowed: &HashSet<String>) -> Vec<String> {
    let low = text.to_lowercase();
    let hits: Vec<_> = words()
        .find_iter(&low)
        .map(|m| m.as_str())
        .filter(|w| STOP.contains(w) && !allowed.contains(*w))
        .map(str::to_owned)
        .collect();
    if hits
        .iter()
        .all(|w| matches!(w.as_str(), "to" | "in" | "me" | "on"))
    {
        vec![]
    } else {
        hits
    }
}

pub fn japanese(text: &str) -> bool {
    ja_runs().is_match(text)
}
fn ja_runs() -> &'static Regex {
    re!(r"[々〆〻ぁ-ゟァ-ヺー-ヿㇰ-ㇿ㐀-䶿一-鿿豈-﫿ｦ-ﾟ]+")
}

pub fn japanese_leftovers(text: &str) -> (bool, Vec<String>) {
    let mut runs = Vec::new();
    let mut seen = HashSet::new();
    let mut count = 0;
    for s in ja_runs().find_iter(text).map(|m| m.as_str()) {
        count += s.chars().count();
        if seen.insert(s) {
            runs.push(s.to_owned());
        }
    }
    let mut marks = String::new();
    for mark in text.chars().filter(|&c| "｜《》「」『』".contains(c)) {
        if !marks.contains(mark) {
            marks.push(mark);
        }
    }
    if !marks.is_empty() {
        runs.push(marks);
    }
    let n = re!(r"\p{L}").find_iter(text).count();
    (n > 0 && count * 2 >= n, runs)
}

pub fn without_kept(text: &str, phrases: &[String]) -> String {
    let low = text.to_lowercase();
    let mut out = text.to_owned();
    for p in phrases {
        if p.is_empty() || !low.contains(&p.to_lowercase()) {
            continue;
        }
        let pattern = Regex::new(&format!("(?i){}", regex::escape(p))).unwrap();
        let word = |c: char| c.is_alphanumeric() || c == '_';
        let mut cleaned = String::new();
        let mut from = 0;
        for m in pattern.find_iter(&out) {
            if out[..m.start()].chars().next_back().is_some_and(word)
                || out[m.end()..].chars().next().is_some_and(word)
            {
                continue;
            }
            cleaned.push_str(&out[from..m.start()]);
            cleaned.push(' ');
            from = m.end();
        }
        cleaned.push_str(&out[from..]);
        out = cleaned;
    }
    out.split_whitespace().collect::<Vec<_>>().join(" ")
}

// v0.7 uses SequenceMatcher without autojunk: split around the longest
// common *contiguous* block and break ties by earliest source, then target.
fn similar(a: &str, b: &str) -> bool {
    if a == b {
        return true;
    }
    let a: Vec<char> = a.chars().collect();
    let b: Vec<char> = b.chars().collect();
    let needed = ((a.len() + b.len()) * 2).div_ceil(5);
    if a.len().min(b.len()) < needed {
        return false;
    }
    let mut at: HashMap<char, Vec<usize>> = HashMap::new();
    for (j, &c) in b.iter().enumerate() {
        at.entry(c).or_default().push(j);
    }
    let mut available: HashMap<_, _> = at.iter().map(|(&c, js)| (c, js.len())).collect();
    let mut shared = 0;
    for c in &a {
        if let Some(n) = available.get_mut(c)
            && *n > 0
        {
            *n -= 1;
            shared += 1;
        }
    }
    if shared < needed {
        return false;
    }
    let mut stack = vec![(0, a.len(), 0, b.len())];
    let mut matched = 0;
    let mut dp = vec![(usize::MAX, 0); b.len() + 1];
    while let Some((start, end, lo, hi)) = stack.pop() {
        dp[lo..=hi].fill((usize::MAX, 0));
        let (mut x, mut y, mut len) = (0, 0, 0);
        for (i, c) in a.iter().enumerate().take(end).skip(start) {
            let Some(js) = at.get(c) else { continue };
            for &j in js[js.partition_point(|&j| j < lo)..js.partition_point(|&j| j < hi)]
                .iter()
                .rev()
            {
                let size = if dp[j].0 == i { dp[j].1 + 1 } else { 1 };
                dp[j + 1] = (i + 1, size);
                if size > len || (size == len && i + 1 - size == x && j + 1 - size < y) {
                    (x, y, len) = (i + 1 - size, j + 1 - size, size);
                }
            }
        }
        if len == 0 {
            continue;
        }
        matched += len;
        if matched >= needed {
            return true;
        }
        if x > start && y > lo {
            stack.push((start, x, lo, y));
        }
        if x + len < end && y + len < hi {
            stack.push((x + len, end, y + len, hi));
        }
    }
    false
}

pub fn is_echo(en: &str, vi: &str, allowed: &HashSet<String>) -> bool {
    if en.chars().count() < 20
        || vi.is_empty()
        || re!(r"(?i)[ảạăằắẳẵặầấẩẫậẻẽẹềếểễệỉĩịỏọồốổỗộơờớởỡợủũụưừứửữựỳỷỹỵđ]").is_match(vi)
    {
        return false;
    }
    re!(r"[A-Za-z][A-Za-z'-]*").find_iter(vi).any(|m| {
        let w = m.as_str();
        let low = w.to_ascii_lowercase();
        w.len() >= 3
            && (!w.starts_with(char::is_uppercase) || STOP.contains(&low.as_str()))
            && !re!(r"(?i)-(?:san|chan|kun|sama|senpai|sensei|dono|nee|nii|tan)$").is_match(w)
            && !allowed.contains(&low)
    }) && similar(&en.to_lowercase(), &vi.to_lowercase())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn distinguish_kept_words_and_mixed_languages() {
        let allowed = HashSet::new();
        assert!(english_leftovers("Nói to, bản in, quả me.", &allowed).is_empty());
        assert_eq!(
            english_leftovers("The book is in.", &allowed),
            ["the", "is", "in"]
        );
        assert_eq!(
            without_kept("Icehouse, ICE House.", &["Ice House".into()]),
            "Icehouse, ."
        );
        assert!(is_echo(
            "the light comes home",
            "the light comes home",
            &allowed
        ));
        assert!(!is_echo(
            "the light comes hom",
            "the light comes hom",
            &allowed
        ));
        assert_eq!(
            japanese_leftovers("「空・空」"),
            (true, vec!["空".into(), "「」".into()])
        );
        assert_eq!(japanese_leftovers("Minh・An"), (false, vec![]));
        assert!(japanese_leftovers("ab水水").0);
        assert!(!japanese_leftovers("abc水水").0);
    }
    #[test]
    fn ratio_boundary_and_character_order() {
        assert!(similar("abbcd", "abbce"));
        assert!(!similar("abcde", "abcfg"));
        assert!(!similar("abcde", "edcba"));
    }
}
