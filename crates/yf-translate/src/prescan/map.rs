use super::ChapterFacts;
use regex::Regex;
use std::sync::LazyLock;
use yf_domain::Usage;

pub struct MapPart<'a> {
    pub stage: String,
    pub system: &'static str,
    pub(super) cast: String,
    pub(super) heading: String,
    pub(super) text: &'a str,
}

pub enum MapError<E> {
    Truncated(Usage),
    Other(E),
}

/// One per run. Reasoning exhaustion raises the cap for subsequent chapters too.
pub struct OutputRoom(u32);

impl OutputRoom {
    pub fn new(thinking: Option<&str>) -> Self {
        Self(match thinking {
            None | Some("off" | "low") => 8000,
            _ => 32000,
        })
    }
}

impl MapPart<'_> {
    pub fn user(&self) -> String {
        self.prompt(&self.heading, self.text)
    }

    fn prompt(&self, heading: &str, text: &str) -> String {
        format!("# Cast\n{}\n\n# {heading}\n{text}", self.cast)
    }

    /// The caller checkpoints only the complete part, never a truncated sub-request.
    pub fn read<E>(
        &self,
        room: &mut OutputRoom,
        mut ask: impl FnMut(String, u32) -> Result<ChapterFacts, MapError<E>>,
    ) -> Result<ChapterFacts, MapError<E>> {
        self.read_piece(&self.heading, self.text, 0, room, &mut ask)
    }

    fn read_piece<E>(
        &self,
        heading: &str,
        text: &str,
        depth: u8,
        room: &mut OutputRoom,
        ask: &mut impl FnMut(String, u32) -> Result<ChapterFacts, MapError<E>>,
    ) -> Result<ChapterFacts, MapError<E>> {
        let usage = loop {
            match ask(self.prompt(heading, text), room.0) {
                Err(MapError::Truncated(u))
                    if room.0 < 32000 && u.reasoning_tokens > u.output_tokens / 2 =>
                {
                    room.0 = 32000
                }
                Err(MapError::Truncated(u)) => break u,
                result => return result,
            }
        };
        static BREAK: LazyLock<Regex> =
            LazyLock::new(|| Regex::new(r"\r\n|[\n\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]").unwrap());
        let mut lines: Vec<_> = BREAK.split(text).collect();
        if lines.last() == Some(&"") {
            lines.pop();
        }
        if depth >= 2 || lines.len() < 2 {
            return Err(MapError::Truncated(usage));
        }
        let (first, second) = lines.split_at(lines.len() / 2);
        let mut halves = Vec::with_capacity(2);
        for (n, half) in [(1, first), (2, second)] {
            halves.push(self.read_piece(
                &format!("{heading} (part {n})"),
                &half.join("\n"),
                depth + 1,
                room,
                ask,
            )?);
        }
        Ok(ChapterFacts::merge(halves))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::prescan::Prescan;
    use yf_domain::Language;

    fn cut(reasoning_tokens: u64) -> Result<ChapterFacts, MapError<()>> {
        Err(MapError::Truncated(Usage {
            reasoning_tokens,
            output_tokens: 8000,
            ..Default::default()
        }))
    }

    #[test]
    fn reasoning_retry_carries_over_but_exact_half_splits() {
        let ch = Prescan::new(Language::En).chapter(
            "test",
            7,
            "Title",
            &[vec!["one\r\ntwo\u{2028}three\n".into()]],
        );
        let part = ch.requests(&[]).next().unwrap();
        let mut room = OutputRoom::new(Some("low"));
        let mut caps = vec![];
        for _ in 0..2 {
            assert!(
                part.read(&mut room, |user, cap| {
                    caps.push(cap);
                    assert_eq!(user, part.user());
                    if cap == 8000 {
                        cut(4001)
                    } else {
                        Ok(ChapterFacts::default())
                    }
                })
                .is_ok()
            );
        }
        assert_eq!(caps, [8000, 32000, 32000]);
        let mut calls = vec![];
        let result = part.read(&mut OutputRoom::new(None), |user, cap| {
            assert_eq!(cap, 8000);
            calls.push(user);
            if calls.len() == 1 {
                return cut(4000);
            }
            Ok(ChapterFacts {
                present: vec![calls.len().to_string(), "shared".into()],
                ..Default::default()
            })
        });
        assert_eq!(calls[1], "# Cast\n\n\n# Chapter 7: Title (part 1)\none");
        assert_eq!(
            calls[2],
            "# Cast\n\n\n# Chapter 7: Title (part 2)\ntwo\nthree"
        );
        assert_eq!(result.ok().unwrap().present, ["2", "shared", "3"]);
    }

    #[test]
    fn abort_leftmost_failure_without_billing_the_rest() {
        let ch = Prescan::new(Language::Ja).chapter("test", 1, "", &[vec!["line".into(); 8]]);
        let part = ch.requests(&[]).next().unwrap();
        let mut calls = 0;
        let result = part.read(&mut OutputRoom::new(Some("high")), |_, cap| {
            calls += 1;
            assert_eq!(cap, 32000);
            cut(7900)
        });
        assert!(matches!(result, Err(MapError::Truncated(_))));
        assert_eq!(calls, 3);
        assert!(matches!(
            part.read(&mut OutputRoom::new(None), |_, _| Err(MapError::Other(
                "quota"
            ))),
            Err(MapError::Other("quota"))
        ));
    }
}
