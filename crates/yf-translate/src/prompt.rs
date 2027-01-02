use crate::templates::*;
use std::collections::BTreeMap;
use yf_domain::Language;

pub use yf_domain::notebook::{Anchor, Character, Edge, Example, Notebook, Pov, Term};

fn single(text: &str) -> String {
    text.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn render(person: &Character) -> String {
    let mut name = person.name.clone();
    if !person.name_vi.is_empty() && person.name_vi != name {
        name.push_str(&format!(" → {}", person.name_vi))
    }
    if !person.aliases.is_empty() {
        name.push_str(&format!(" (còn gọi: {})", person.aliases.join(", ")))
    }
    let gender = if person.gender.is_empty() {
        "unknown"
    } else {
        &person.gender
    };
    let mut line = format!("- {} | {name} | {gender}", person.code);
    if !person.descriptor.is_empty() {
        line.push_str(&format!(" | {}", person.descriptor))
    }
    for (label, term) in [
        ("khi kể chuyện xưng", &person.narrator_self),
        ("lời kể gọi là", &person.ref_in_narration),
    ] {
        if let Some(value) = term.as_ref().filter(|s| !s.is_empty()) {
            line.push_str(&format!(" | {label}: {value}"));
        }
    }
    line
}
fn block(lines: Vec<String>) -> String {
    if lines.is_empty() {
        "- (chưa có)".into()
    } else {
        lines.join("\n")
    }
}

pub trait PromptContext {
    fn context(&self) -> Context<'_>;
}
pub trait Prompt {
    fn editor(&self, lang: Language) -> String;
    fn terms(&self) -> String;
    fn version(&self, lang: Language, compact: bool) -> String;
    fn system(&self, lang: Language, compact: bool) -> String;
}
impl Prompt for Notebook {
    fn editor(&self, lang: Language) -> String {
        let mut parts = vec![
            "TASK: refine".into(),
            if lang == Language::Ja {
                REFINE_GUIDE_JA
            } else {
                REFINE_GUIDE
            }
            .into(),
        ];
        append_notebook(self, &mut parts);
        parts.join("\n\n")
    }

    fn terms(&self) -> String {
        let mut fixed = Vec::new();
        let mut hints = Vec::new();
        for item in &self.glossary {
            let names = std::iter::once(&item.source)
                .chain(&item.aliases)
                .map(String::as_str)
                .filter(|n| !n.trim().is_empty())
                .collect::<Vec<_>>();
            if item.target.is_empty()
                || names
                    .iter()
                    .all(|n| n.to_lowercase() == item.target.to_lowercase())
            {
                continue;
            }
            let mut line = format!("- {} → {}", names.join(" / "), item.target);
            if !item.note.trim().is_empty() {
                line.push_str(&format!(" ({})", item.note.trim()))
            }
            if item.status.is_empty() || item.status == "proposed" {
                hints.push(line)
            } else {
                fixed.push(line)
            }
        }
        if !hints.is_empty() {
            fixed.push("Gợi ý (dùng nếu tự nhiên trong câu, được diễn đạt khác):".into());
            fixed.extend(hints);
        }
        block(fixed)
    }

    fn version(&self, lang: Language, compact: bool) -> String {
        let base = match (self.translator_notes, self.style_examples.is_empty()) {
            (false, true) => "p2-v5",
            (true, true) => "p2-v6",
            (false, false) => "p2-v7-ex",
            (true, false) => "p2-v7",
        };
        format!(
            "{base}{}{}",
            if compact { "-compact" } else { "" },
            if lang == Language::Ja { "-ja-v1" } else { "" }
        )
    }
    fn system(&self, lang: Language, compact: bool) -> String {
        let mut parts = vec![
            "TASK: translate".to_string(),
            if lang == Language::Ja {
                STYLE_GUIDE_JA
            } else {
                STYLE_GUIDE
            }
            .into(),
            if compact {
                COMPACT_FORMAT_RULES
            } else {
                FORMAT_RULES
            }
            .into(),
        ];
        if self.translator_notes {
            parts.push(TRANSLATOR_NOTES_RULES.into())
        }
        append_notebook(self, &mut parts);
        if !self.style_examples.is_empty() {
            parts.push("## Văn mẫu của bộ truyện".into());
            parts.push("Trích bản dịch tiếng Việt các tập trước mà người đọc đã quen. Bắt chước giọng văn, nhịp câu, cách xưng hô và cách gọi tên; KHÔNG chép lại câu nào.".into());
            let label = if lang == Language::Ja { "JA" } else { "EN" };
            for (i, e) in self.style_examples.iter().enumerate() {
                parts.push(format!(
                    "Mẫu {}\n{label}: {}\nVI: {}",
                    i + 1,
                    single(&e.source),
                    single(&e.target)
                ));
            }
        }
        parts.join("\n\n")
    }
}

pub fn scene_request(
    scene: usize,
    ids: &[usize],
    utterances: &[String],
    pairs: &str,
    dynamic: &str,
) -> String {
    let mut lines = vec![format!(
        "Cảnh {scene}. Dịch các đoạn: {}",
        numbers(ids.iter())
    )];
    if !utterances.is_empty() {
        lines.push(format!("Ghi chú lời nói cho: {}", utterances.join(" ")))
    }
    if !pairs.is_empty() {
        lines.push(format!(
            "Xưng hô trong cảnh này (A→B: A tự xưng / A gọi B):\n{pairs}"
        ))
    }
    if !dynamic.is_empty() {
        lines.push(dynamic.to_string())
    }
    lines.join("\n")
}
fn numbers<'a>(ids: impl Iterator<Item = &'a usize>) -> String {
    ids.map(|n| format!("[{n}]")).collect::<Vec<_>>().join(" ")
}
pub fn notes_request(missing: &[String]) -> String {
    format!(
        "Bản dịch trên thiếu ghi chú người nói. Chỉ trả ghi chú, không viết lại bản dịch, cho: {}\nMỗi ghi chú một dòng, đúng dạng `⟦n#k|người nói>người nghe⟧`, dùng mã nhân vật, `*group`, `self` hoặc `?` như đã nêu.",
        missing.join(" ")
    )
}

pub fn repair_request(errors: &BTreeMap<usize, String>) -> String {
    let mut lines = vec![format!("Viết lại các đoạn: {}", numbers(errors.keys()))];
    lines.extend(errors.iter().map(|(n, msg)| format!("- [{n}]: {msg}")));
    lines.push("Chỉ trả các dòng đó, đúng định dạng `[n] bản dịch`. Giữ đủ thẻ <tN> của đoạn gốc; đoạn gốc không có thẻ thì không thêm thẻ nào.".into());
    lines.join("\n")
}

pub struct Chapter<'a> {
    pub title: &'a str,
    pub part: usize,
    pub parts: usize,
    pub lang: Language,
    pub edges: &'a str,
    pub narrator: Option<&'a Character>,
    pub narrators: &'a [String],
    pub previous: &'a [(usize, String, String)],
    pub lines: &'a [(usize, &'a str, bool)],
}
impl Chapter<'_> {
    pub fn message(&self) -> String {
        let title = single(self.title);
        let mut head = format!("# {}", title.trim_start_matches('#').trim());
        if self.parts > 1 {
            head.push_str(&format!(" (phần {}/{})", self.part, self.parts))
        }
        let mut out = vec![
            head,
            "## Xưng hô đang hiệu lực (A→B: A tự xưng / A gọi B)".into(),
            if self.edges.is_empty() {
                "- (chưa có)"
            } else {
                self.edges
            }
            .into(),
        ];
        if let Some(c) = self.narrator {
            let speaker = narration(c);
            let first = if self.lang == Language::Ja {
                "俺/僕/私"
            } else {
                "I"
            };
            out.push("## Người kể".into());
            out.push(format!("{speaker} Lời kể ngôi thứ nhất (“{first}”) là của nhân vật này, trừ khi một cảnh cho thấy rõ người kể khác (đổi góc nhìn)."));
        } else if !self.narrators.is_empty() {
            out.push("## Người kể ngôi thứ nhất".into());
            out.push(
                self.narrators
                    .iter()
                    .map(|s| format!("- {s}"))
                    .collect::<Vec<_>>()
                    .join("\n"),
            );
        }
        if !self.previous.is_empty() {
            let label = if self.lang == Language::Ja {
                "JA"
            } else {
                "EN"
            };
            out.push(
                "## Cuối phần trước (đã dịch; giữ giọng, xưng hô và cách gọi tên như vậy)".into(),
            );
            out.push(
                self.previous
                    .iter()
                    .map(|(n, src, vi)| format!("{label} {n}: {src}\nVI {n}: {vi}"))
                    .collect::<Vec<_>>()
                    .join("\n"),
            );
        }
        let mut body = Vec::new();
        for &(n, text, start) in self.lines {
            if start {
                body.push("— Cảnh mới —".into())
            }
            body.push(format!("[{n}] {text}"));
        }
        out.push("## Nguyên văn (đánh số đoạn)".into());
        out.push(body.join("\n"));
        out.push("Tôi sẽ yêu cầu dịch lần lượt từng cảnh. Chỉ dịch các đoạn được yêu cầu.".into());
        out.join("\n\n")
    }
}

pub fn context_hash(system: &str, chapter: &str, dynamic: &str, repeat: usize) -> String {
    use yf_domain::sha256;
    let mut key = sha256(&format!("{system}\x1e{chapter}"))[..24].to_string();
    if !dynamic.is_empty() {
        key = sha256(&format!("{key}\x1e{dynamic}"))[..24].to_string()
    }
    if repeat > 0 {
        key.push_str(&format!("#{repeat}"))
    }
    key
}

pub struct Context<'a> {
    book: &'a Notebook,
    index: yf_context::Index,
}
pub struct Selected<'a> {
    pub ids: std::collections::HashSet<String>,
    pub edges: String,
    pub narrator: Option<&'a Character>,
    pub narrators: Vec<String>,
}
impl PromptContext for Notebook {
    fn context(&self) -> Context<'_> {
        use std::sync::LazyLock;
        static JA: LazyLock<regex::Regex> = LazyLock::new(|| {
            regex::Regex::new("[々〆〻ぁ-ゟァ-ヺー-ヿㇰ-ㇿ㐀-䶿一-鿿豈-﫿ｦ-ﾟ]").unwrap()
        });
        let chars = self
            .characters
            .iter()
            .map(|c| {
                let names = std::iter::once(&c.name)
                    .chain(&c.aliases)
                    .filter(|s| !s.is_empty())
                    .map(|s| (s.to_lowercase().replace('’', "'"), JA.is_match(s)))
                    .collect();
                (c.id.clone(), names)
            })
            .collect();
        let edges = self
            .edges
            .iter()
            .map(|e| {
                (
                    (e.src.clone(), e.dst.clone()),
                    e.anchor
                        .as_ref()
                        .map(|a| (a.volume, a.chapter, a.segment))
                        .unwrap_or_default(),
                )
            })
            .collect();
        Context {
            book: self,
            index: yf_context::Index::new(chars, vec![], edges),
        }
    }
}
impl<'a> Context<'a> {
    pub fn select(&self, text: &str, start: yf_domain::Position, last: i64) -> Selected<'a> {
        self.select_with_notes(text, start, last, std::iter::empty())
    }
    pub fn select_with_notes<'b>(
        &self,
        text: &str,
        start: yf_domain::Position,
        last: i64,
        notes: impl Iterator<Item = &'b str>,
    ) -> Selected<'a> {
        let narrator = self
            .book
            .pov
            .iter()
            .filter(|p| (p.volume, p.chapter, p.scene) == (start.0, start.1, 0))
            .min_by_key(|p| p.status != "confirmed")
            .and_then(|p| self.book.characters.iter().find(|c| c.id == p.character));
        let low = text.to_lowercase().replace('’', "'");
        let (mut ids, mut edges, _) = self.index.lookup(
            &low,
            &yf_domain::strip_ruby(&low),
            narrator.map(|c| c.id.clone()),
            start,
            (start.0, start.1, last),
        );
        if let Some(c) = narrator {
            ids.insert(c.id.clone());
        }
        let named = ids.len();
        for note in notes.flat_map(yf_domain::speech_notes) {
            for code in [note.speaker, note.addressee] {
                if let Some(c) = self.book.character(&code) {
                    ids.insert(c.id.clone());
                }
            }
        }
        if ids.len() != named {
            edges = self
                .index
                .edges_for(|id| ids.contains(id), start, (start.0, start.1, last));
        }
        let narrators = self
            .book
            .characters
            .iter()
            .filter(|c| ids.contains(&c.id))
            .filter_map(|c| {
                c.narrator_self
                    .as_ref()
                    .filter(|s| !s.is_empty())
                    .map(|s| format!("{} xưng “{s}”", c.code))
            })
            .collect();
        let code = |id: &String| {
            self.book
                .characters
                .iter()
                .find(|c| c.id == *id)
                .map_or_else(|| id.clone(), |c| c.code.clone())
        };
        let edges = edges
            .iter()
            .map(|&i| {
                let e = &self.book.edges[i];
                let mut line = format!(
                    "- {}→{}: {} / {}",
                    code(&e.src),
                    code(&e.dst),
                    e.self_term,
                    e.other_term
                );
                if !e.call_name.is_empty() {
                    line.push_str(&format!("; gọi tên: {}", e.call_name))
                }
                if let Some(a) = &e.anchor {
                    line.push_str(&format!(" (từ chương {} đoạn {}", a.chapter, a.segment));
                    if !e.trigger.is_empty() {
                        line.push_str(&format!(": {}", e.trigger))
                    }
                    line.push(')');
                }
                line
            })
            .collect::<Vec<_>>()
            .join("\n");
        Selected {
            ids,
            edges,
            narrator,
            narrators,
        }
    }
}

fn append_notebook(book: &Notebook, parts: &mut Vec<String>) {
    parts.extend([
        "## Nhân vật (mã | tên | giới tính | đặc điểm | cách xưng trong lời kể)".into(),
        block(book.characters.iter().map(render).collect()),
        "## Thuật ngữ".into(),
        book.terms(),
    ]);
    if !book.style_notes.trim().is_empty() {
        parts.extend([
            "## Ghi chú của biên tập".into(),
            book.style_notes.trim().into(),
        ])
    }
}

fn narration(c: &Character) -> String {
    let term = c
        .narrator_self
        .as_ref()
        .filter(|s| !s.is_empty())
        .map(|s| format!(", xưng “{s}” trong lời kể"))
        .unwrap_or_default();
    format!("Người kể chương này: {} ({}){term}.", c.code, c.name)
}
pub fn review_version(lang: Language) -> &'static str {
    if lang == Language::Ja {
        "rev-v5-ja-v1"
    } else {
        "rev-v5"
    }
}

fn hint_lines(hints: &BTreeMap<usize, Vec<String>>) -> String {
    hints
        .iter()
        .filter(|(_, msgs)| !msgs.is_empty())
        .map(|(n, msgs)| format!("- [{n}]: {}", msgs.join("; ")))
        .collect::<Vec<_>>()
        .join("\n")
}

pub fn review_request(
    ids: &[usize],
    lang: Language,
    draft: String,
    pairs: &str,
    passed: &[String],
    hints: &BTreeMap<usize, Vec<String>>,
) -> String {
    let mut lines = vec![format!("Soát lại cảnh: {}", numbers(ids.iter()))];
    if !passed.is_empty() {
        lines.push("## Bản dịch các cảnh trước (đã duyệt, KHÔNG sửa)".into());
        lines.extend_from_slice(passed);
    }
    if !pairs.is_empty() {
        lines.extend([
            "## Xưng hô trong cảnh (A→B: A tự xưng / A gọi B)".into(),
            pairs.to_owned(),
        ]);
    }
    lines.extend([
        "## Bản dịch của cảnh cần soát".into(),
        draft,
        "## Việc cần làm".into(),
        if lang == Language::Ja {
            REVIEW_JA
        } else {
            REVIEW_EN
        }
        .into(),
    ]);
    let hints = hint_lines(hints);
    if !hints.is_empty() {
        lines.extend([
            "Gợi ý từ Auto QA (kiểm tra, bỏ qua nếu báo nhầm):".into(),
            hints,
        ]);
    }
    lines.join("\n")
}

pub fn editor_version(lang: Language) -> &'static str {
    if lang == Language::Ja {
        "ref-v5-ja-v1"
    } else {
        "ref-v5"
    }
}

pub fn editor_request(
    title: &str,
    scene: usize,
    lang: Language,
    edges: &str,
    narrator: Option<&Character>,
    items: &[(usize, &str, &str, &str)],
    hints: &BTreeMap<usize, Vec<String>>,
) -> String {
    let label = if lang == Language::Ja { "JA" } else { "EN" };
    let mut out = vec![
        format!("# {title} — Cảnh {scene}"),
        "## Xưng hô đang hiệu lực (A→B: A tự xưng / A gọi B)".into(),
        if edges.is_empty() {
            "- (chưa có)"
        } else {
            edges
        }
        .into(),
    ];
    if let Some(c) = narrator {
        out.extend(["## Người kể".into(), narration(c)]);
    }
    let body = items
        .iter()
        .map(|(n, src, draft, notes)| {
            let sep = if notes.is_empty() { "" } else { " " };
            format!("{label} {n}: {src}\n[{n}] {draft}{sep}{notes}")
        })
        .collect::<Vec<_>>()
        .join("\n\n");
    out.extend(["## Các đoạn cần rà soát".into(), body]);
    let hints = hint_lines(hints);
    if !hints.is_empty() {
        out.extend([
            "## Gợi ý từ Auto QA (kiểm tra thêm, bỏ qua nếu là báo nhầm)".into(),
            hints,
        ]);
    }
    out.push("Chỉ trả các dòng `[n] bản đã sửa` cho những đoạn cần chỉnh (và `? [n] lý do` cho lỗi không chắc sửa đúng), hoặc `OK` nếu cả cảnh đã ổn.".into());
    out.join("\n\n")
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn confirmed_narrator_and_temporal_edge() {
        let book:Notebook=serde_json::from_str(r#"{
          "characters":[{"id":"a","code":"A","name":"Sun"},{"id":"b","code":"B","name":"青空"}],
          "pov":[{"volume":2,"chapter":1,"scene":0,"character":"b"},
                 {"volume":2,"chapter":1,"scene":0,"character":"a","status":"confirmed"}],
          "edges":[{"src":"a","dst":"b","self_term":"tôi","other_term":"bạn"},
              {"src":"a","dst":"b","self_term":"tớ","other_term":"cậu","anchor":{"volume":2,"segment":9}}]
        }"#).unwrap();
        let context = book.context();
        let early = context.select("｜青《あお》｜空《ぞら》", (2, 1, 3), 8);
        assert_eq!(early.ids.len(), 2);
        assert_eq!(early.edges, "- A→B: tôi / bạn");
        assert_eq!(
            context.select("青空", (2, 1, 9), 10).edges,
            "- A→B: tớ / cậu (từ chương 1 đoạn 9)"
        );
    }
}
