use super::{LazyLock, Regex, words};
use std::collections::{BTreeMap, BTreeSet};

/// Additional terms a speaker may use when turning to someone else, by sentence.
pub type Turned = BTreeMap<usize, BTreeSet<String>>;

// Lexical exceptions from v0.7, not blanket exemptions for an entire utterance.
const CHECKED_PRONOUNS: &[&str] = &[
    "bạn", "cậu", "mày", "mình", "ngươi", "ta", "tao", "tui", "tôi", "tớ",
];
const CHECKED_KINSHIP: &[&str] = &["anh", "bà", "chị", "cô", "em", "ông"];
const THIRD_PERSON_NEXT: &[&str] = &["bé", "chủ", "kia", "nhóc", "nọ", "ta", "đó", "ấy"];
const PLURAL_PREV: &[&str] = &[
    "anh", "bà", "bọn", "chúng", "chị", "các", "cô", "cậu", "hai", "hắn", "người", "những", "ông",
];
const KINSHIP_PREV: &[&str] = &[
    "anh", "ba", "bà", "bọn", "chú", "chúng", "chị", "con", "các", "cái", "cô", "cậu", "hai",
    "hắn", "làm", "lão", "lũ", "mấy", "một", "người", "nhị", "những", "sô", "tam", "thầy", "thằng",
    "tiểu", "trẻ", "tụi", "ông", "đàn", "đại",
];
const KINSHIP_NEXT: &[&str] = &[
    "anh", "ba", "bà", "bé", "bạn", "chàng", "chú", "chị", "chồng", "chủ", "con", "cô", "cả",
    "cậu", "cụ", "của", "dâu", "em", "già", "giáo", "gái", "hai", "hoàng", "hắn", "họ", "kia",
    "lão", "lập", "mình", "ngoại", "nhà", "nhóc", "nhỏ", "nàng", "này", "nó", "nọ", "nội", "ruột",
    "rể", "ta", "tiên", "trai", "trời", "tôi", "tư", "tớ", "vợ", "y", "ông", "út", "đó", "đơn",
    "đặc", "đọng", "độc", "ấy",
];
const MINH_PREV: &[&str] = &[
    "bản",
    "bọn",
    "bộ",
    "cho",
    "chính",
    "chúng",
    "clb",
    "của",
    "giữ",
    "hai",
    "khối",
    "liều",
    "lòng",
    "lấy",
    "lớp",
    "một",
    "nghĩ",
    "nhà",
    "nhóm",
    "quê",
    "quên",
    "riêng",
    "thân",
    "trường",
    "tụi",
    "tự",
    "về",
    "xóm",
    "đình",
    "đặt",
    "đội",
    "đứa",
];
const ANH_COMPOUND_PREV: &[&str] = &[
    "bản", "chữ", "môn", "người", "nước", "tinh", "tiếng", "tuấn", "vương", "xứ",
];
const ANH_COMPOUND_NEXT: &[&str] = &[
    "dũng", "hào", "hùng", "kiệt", "linh", "minh", "ngữ", "quốc", "tuấn", "tài", "văn",
];
const FRIEND_PREV: &[&str] = &[
    "anh", "bạn", "bọn", "chẳng", "các", "có", "cô", "cậu", "không", "khối", "kiếm", "kết", "là",
    "làm", "lũ", "mấy", "một", "người", "nhiều", "nhóm", "những", "tìm", "tình", "tụi", "vài",
    "ít", "ông", "đám", "đứa",
];
const FRIEND_NEXT: &[&str] = &[
    "anh", "bè", "chung", "cùng", "cũ", "cậu", "của", "em", "gái", "học", "khác", "mình", "nam",
    "nữ", "thuở", "thân", "trai", "tôi", "tớ", "đồng",
];
const CALL_NEXT: &[&str] = &["này", "à", "ơi", "ạ"];
const CALL_PREV: &[&str] = &[
    "chưa", "chứ", "hả", "không", "mà", "nha", "nhé", "nhỉ", "thưa", "đi",
];
const OPENS_CLAUSE: &[&str] = &["khi", "nhưng", "nếu", "thế"];
const JOB_NEXT: &[(&str, &str)] = &[
    ("bác", "sĩ"),
    ("bảo", "vệ"),
    ("chủ", "tịch"),
    ("cảnh", "sát"),
    ("giám", "đốc"),
    ("hiệu", "trưởng"),
    ("hàng", "xóm"),
    ("hội", "trưởng"),
    ("luật", "sư"),
    ("nhân", "viên"),
    ("phó", "chủ"),
    ("quản", "gia"),
    ("quản", "lý"),
    ("thư", "ký"),
    ("thần", "tượng"),
    ("tài", "xế"),
    ("đàn", "chị"),
];

pub fn sentences(text: &str) -> Vec<(usize, String)> {
    // Titles are not sentence boundaries. All offsets in Rust are byte offsets.
    let expanded = re!(r"\b(Mr|Mrs|Ms|Dr|St)\.").replace_all(text, "$1 ");
    re!(r"[^.!?…]*\w[^.!?…]*[.!?…]*")
        .find_iter(&expanded)
        .map(|m| (m.start(), m.as_str().to_owned()))
        .collect()
}
fn speaker(source: &str) -> bool {
    re!(r"\b(?:I|I[’'](?:m|d|ll|ve)|[Mm]e|[Mm]y|[Mm]ine)\b").is_match(source)
}
fn collective(source: &str) -> bool {
    re!(r"(?i)\b(?:we|us|ours?|we[’']\w+|let[’']s|one[’']s|people)\b").is_match(source)
        || re!(r"(?i)\b\w+sel(?:f|ves)\b")
            .find_iter(source)
            .any(|m| !m.as_str().to_lowercase().starts_with("my"))
}

#[derive(Default)]
struct Mentions {
    count: usize,
    subject: bool,
}
impl Mentions {
    fn take(&mut self, opens: bool) -> bool {
        if self.count == 0 || (opens && !self.subject) {
            return false;
        }
        self.count -= 1;
        true
    }
}
#[derive(Default)]
struct Others {
    female: Mentions,
    male: Mentions,
}
impl Others {
    fn new(said: &str, source: &str, mine: &[&str], theirs: &[&str], sure: bool) -> Self {
        let spoken = words()
            .find_iter(said)
            .map(|m| m.as_str().to_lowercase())
            .collect::<BTreeSet<_>>();
        if (speaker(source) && !mine.iter().any(|w| spoken.contains(*w)))
            || (re!(r"(?i)\b(?:you|yours?|yoursel(?:f|ves)|you[’']\w+|ya)\b").is_match(source)
                && !(sure && theirs.iter().any(|w| spoken.contains(*w))))
        {
            return Self::default();
        }
        let mut original = source.to_owned();
        for m in re!(r"(?i)\b(?:teacher|sensei)\b").find_iter(source) {
            let before = source[..m.start()].rsplit([',', '—']).next().unwrap();
            let rest = &source[m.end()..];
            let first = rest
                .chars()
                .find(|c| c.is_alphanumeric() || matches!(c, '_' | ',' | '!' | '?' | '…' | '—'));
            if !re!(r"\w").is_match(before)
                && first.is_none_or(|c| matches!(c, ',' | '!' | '?' | '…' | '—'))
            {
                original.replace_range(m.range(), &" ".repeat(m.len()));
            }
        }
        let count = |mention: &Regex, subject: &Regex, taken: &Regex| Mentions {
            count: mention
                .find_iter(&original)
                .count()
                .saturating_sub(taken.find_iter(said).count()),
            subject: subject.is_match(&original),
        };
        Self {
            female: count(
                re!(r"(?i)\b(?:she|hers?|teacher|sensei)\b"),
                re!(r"(?i)\b(?:she|teacher|sensei)\b"),
                re!(r"(?i)\b(?:(?:cô|chị|bà|cậu) (?:ấy|ta)|nó|ả|nàng|con bé|cô bé)\b"),
            ),
            male: count(
                re!(r"(?i)\b(?:he|him|his)\b"),
                re!(r"(?i)\bhe\b"),
                re!(r"(?i)\b(?:(?:anh|ông|cậu) (?:ấy|ta)|nó|hắn|gã|lão|chàng|thằng bé|cậu bé)\b"),
            ),
        }
    }
    fn take(&mut self, word: &str, opens: bool) -> bool {
        match word {
            "cô" | "chị" | "bà" => self.female.take(opens),
            "anh" | "ông" => self.male.take(opens),
            _ => false,
        }
    }
}

fn mask(text: &str, pattern: &Regex, when: impl Fn(regex::Match<'_>) -> bool) -> String {
    // Commas preserve byte offsets and keep neighbours apart.
    let mut out = text.to_string();
    for m in pattern.find_iter(text).filter(|m| when(*m)) {
        out.replace_range(m.range(), &",".repeat(m.len()));
    }
    out
}

pub fn forbidden_pronouns(
    utterance: &str,
    self_term: &str,
    other_term: &str,
    source: Option<&str>,
    also: &Turned,
) -> Vec<String> {
    let self_term = self_term.to_lowercase();
    let other_term = other_term.to_lowercase();
    let mine = self_term.split_whitespace().collect::<Vec<_>>();
    let theirs = other_term.split_whitespace().collect::<Vec<_>>();
    let mut utterance = utterance.to_owned();
    let mut starts = Vec::new();
    let mut others = Vec::new();
    let mut sure = false;
    let mut shared = false;
    let mut vague = false;
    let mut friend = false;
    if let Some(en) = source {
        if let Some(inner) = utterance
            .trim()
            .strip_prefix('‘')
            .and_then(|s| s.strip_suffix('’'))
        {
            utterance = inner.to_owned();
        }
        utterance = mask(&utterance, re!(r"‘[^’]{3,400}’"), |m| {
            !re!(r"^\w").is_match(&utterance[m.end()..])
        });
        shared = !speaker(en);
        vague = !shared && collective(en);
        friend = re!(r"(?i)\b(?:girl|boy)?friend\w*").is_match(en);
        let ours = sentences(&utterance);
        let original = sentences(en);
        sure = ours.len() == original.len();
        if sure {
            for ((start, vi), (_, s)) in ours.iter().zip(original.iter()) {
                starts.push(*start);
                others.push(Others::new(vi, s, &mine, &theirs, true));
            }
        } else {
            others.push(Others::new(&utterance, en, &mine, &theirs, false));
        }
    }
    utterance = mask(&utterance, re!(r"(?i)\b(?:sô|sóc)-cô-la\b"), |_| true);
    if let Some(en) = source
        && utterance.contains('-')
    {
        let chant = re!(r"(?i)\bta(?:-\w+){2,}\b");
        let copied = chant
            .find_iter(en)
            .map(|m| m.as_str().to_lowercase())
            .collect::<BTreeSet<_>>();
        utterance = mask(&utterance, chant, |m| {
            copied.contains(&m.as_str().to_lowercase())
        });
    }
    let tokens = words().find_iter(&utterance).collect::<Vec<_>>();
    let mut found = Vec::new();
    let mut named_self = false;
    for (i, m) in tokens.iter().enumerate() {
        let lower = m.as_str().to_lowercase();
        let w = lower.as_str();
        named_self |= mine.contains(&w);
        if mine.contains(&w)
            || theirs.contains(&w)
            || (shared && matches!(w, "mình" | "ta"))
            || (!CHECKED_PRONOUNS.contains(&w) && !CHECKED_KINSHIP.contains(&w))
        {
            continue;
        }
        let k = starts
            .partition_point(|&at| at <= m.start())
            .saturating_sub(1);
        if sure && also.get(&k).is_some_and(|set| set.contains(w)) {
            continue;
        }
        let prev = if i > 0 && utterance[tokens[i - 1].end()..m.start()].trim().is_empty() {
            tokens[i - 1].as_str().to_lowercase()
        } else {
            String::new()
        };
        let next_raw = tokens
            .get(i + 1)
            .filter(|next| utterance[m.end()..next.start()].trim().is_empty())
            .map_or("", |m| m.as_str());
        let next = next_raw.to_lowercase();
        let (prev, next) = (prev.as_str(), next.as_str());
        if ((vague && matches!(w, "mình" | "ta")) || (friend && w == "bạn"))
            && !prev.is_empty()
            && !OPENS_CLAUSE.contains(&prev)
        {
            continue;
        }
        if CHECKED_KINSHIP.contains(&w) {
            if KINSHIP_PREV.contains(&prev)
                || KINSHIP_NEXT.contains(&next)
                || (w == "anh"
                    && ((prev == "hoa" && next == "đào")
                        || ANH_COMPOUND_PREV.contains(&prev)
                        || ANH_COMPOUND_NEXT.contains(&next)))
                || tokens
                    .get(i + 2)
                    .is_some_and(|m| JOB_NEXT.contains(&(next, m.as_str().to_lowercase().as_str())))
                || next_raw.starts_with(char::is_uppercase)
            {
                continue;
            }
            let opens = i == 0 || tokens[i - 1].start() < starts.get(k).copied().unwrap_or(0);
            let call = CALL_NEXT.contains(&next)
                || (next.is_empty() && (prev.is_empty() || CALL_PREV.contains(&prev)));
            if !call
                && others
                    .get_mut(k)
                    .is_some_and(|people| people.take(w, opens))
            {
                continue;
            }
        } else if (THIRD_PERSON_NEXT.contains(&next) && w != "ta")
            || (w == "cậu" && (prev == "một" || next == "em"))
            || (matches!(w, "ta" | "tôi") && PLURAL_PREV.contains(&prev))
            || (w == "bạn" && (FRIEND_NEXT.contains(&next) || FRIEND_PREV.contains(&prev)))
            || (w == "mình" && (MINH_PREV.contains(&prev) || next == "mẩy" || named_self))
        {
            continue;
        }
        found.push(lower);
    }
    found
}

#[derive(Debug, PartialEq, Eq, Default)]
pub struct AddressCheck {
    pub bad: Vec<String>,
    pub exception: bool,
    pub swapped: bool,
}
pub fn address_check(
    said: &str,
    mine: &str,
    theirs: &str,
    source: Option<&str>,
    also: &Turned,
    deviation: Option<&str>,
) -> AddressCheck {
    let bad = forbidden_pronouns(said, mine, theirs, source, also);
    if !bad.is_empty()
        && let Some(reason) = deviation.filter(|s| !s.is_empty())
    {
        let meant = format!("{mine} {}", reason.replace(['/', ','], " "));
        if forbidden_pronouns(said, &meant, theirs, source, also).is_empty() {
            return AddressCheck {
                exception: true,
                ..Default::default()
            };
        }
    }
    let mine = mine.to_lowercase();
    let theirs = theirs.to_lowercase();
    let mut swapped = false;
    if let Some(en) = source
        && also.is_empty()
        && mine != theirs
        && bad.is_empty()
    {
        let trim = |s: &str| s.trim_matches(|c| " “”.!?,‘’\"".contains(c)).to_lowercase();
        let original = trim(en);
        let vi = trim(said);
        if re!(r"^(?:i(?: will|['’]ll)? (?:call|help|meet|see|love|miss|thank) you|you(?: will|['’]ll)? (?:call|help|meet|see|love|miss|thank) me)$").is_match(&original)
            && let Some(c)=re!(r"^(\w+) (?:sẽ |đã )?(?:gọi(?: cho)?|giúp|gặp|thấy|yêu|nhớ|cảm ơn) (\w+)$").captures(&vi) {
            swapped=if original.starts_with('i') {c[1]==theirs && c[2]==mine} else {c[1]==mine && c[2]==theirs};
        }
    }
    AddressCheck {
        bad,
        exception: false,
        swapped,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn third_person_turns_and_deliberate_exceptions() {
        let edge = |vi: &str, en: &str, mark: Option<&str>| {
            address_check(vi, "tôi", "cậu", Some(en), &Turned::new(), mark)
        };
        assert_eq!(
            edge("Tôi học tiếng Anh.", "I study English.", None),
            AddressCheck::default()
        );
        assert_eq!(
            edge("Anh học tiếng Anh.", "You study English.", None).bad,
            ["anh"]
        );
        assert!(edge("Cậu sẽ giúp tôi.", "I will help you.", None).swapped);
        assert!(!edge("Cậu sẽ giúp tôi.", "You will help me.", None).swapped);
        assert!(edge("Tao sẽ giúp mày.", "I will help you.", Some("tao/mày")).exception);
        assert_eq!(
            edge("Tao sẽ giúp mày.", "I will help you.", Some("tao")).bad,
            ["tao", "mày"]
        );
        let also = Turned::from([(0, BTreeSet::from(["anh".to_owned()]))]);
        assert_eq!(
            forbidden_pronouns(
                "Anh đi đi! Anh ở lại.",
                "tôi",
                "cậu",
                Some("You go! You stay."),
                &also
            ),
            ["anh"]
        );
    }
}
