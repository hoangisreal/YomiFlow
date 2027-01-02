//! Deterministic quality checks shared by translation, review and benchmarks.
use regex::Regex;
use std::sync::LazyLock;

macro_rules! re {
    ($pattern:literal) => {{
        static PATTERN: LazyLock<Regex> = LazyLock::new(|| Regex::new($pattern).unwrap());
        &*PATTERN
    }};
}
fn words() -> &'static Regex {
    re!(r"[\p{L}\p{Nl}\p{No}]+(?:'[\p{L}\p{Nl}\p{No}]+)?")
}

mod language;
pub use language::{english_leftovers, is_echo, japanese, japanese_leftovers, without_kept};
mod segment;
mod volume;
pub use segment::{Checker, Issue, Segment, Translation};
mod pronouns;
pub use pronouns::{AddressCheck, Turned, address_check, forbidden_pronouns, sentences};

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;
    use std::{path::Path, process::Command};
    #[test]
    fn compare_address_terms_to_the_reference_corpus() {
        let out=Command::new("uv").current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
            .env("PYTHONPATH","tests")
            .args(["run","--locked","python","-c",r#"
import json,runpy
from pathlib import Path
def cases(file,name):
    tests=runpy.run_path(str(Path("tests/engines/qa")/file))
    return next(m.args[1] for m in tests[name].pytestmark if m.name=="parametrize")
pronoun="test_qa_pronoun.py"
rows=[]
for name,mine in [("test_fewer_false_pronoun_warnings","tôi"),("test_a_classifier_marks_a_third_person","tớ")]:
    for vi,expected in cases(pronoun,name):
        rows.append((vi,mine,"cậu",None,expected))
for vi,pair,source,expected in cases(pronoun,"test_someone_the_line_talks_about_is_not_the_listener"):
    rows.append((vi,*pair,source,expected))
for source,vi,expected in cases("test_text_against_source.py","test_the_source_settles_what_an_address_term_means"):
    rows.append((vi,"tớ","cậu",source,expected))
from yomiflow.engines.qa import pronouns as p
for attr,term in [("KINSHIP_PREV","cô"),("KINSHIP_NEXT","anh"),("FRIEND_PREV","bạn"),
                  ("FRIEND_NEXT","bạn"),("MINH_PREV","mình"),("ANH_COMPOUND_PREV","anh")]:
    for neighbour in sorted(getattr(p,attr)):
        pair = (neighbour,term) if attr.endswith("_PREV") else (term,neighbour)
        for separator in (" ",", "):
            vi=separator.join(pair)
            rows.append((vi,"tớ","cậu",None,p.forbidden_pronouns(vi,"tớ","cậu")))
print(json.dumps(rows))
"#]).output().unwrap();
        assert!(
            out.status.success(),
            "{}",
            String::from_utf8_lossy(&out.stderr)
        );
        let rows: Vec<Value> = serde_json::from_slice(&out.stdout).unwrap();
        assert!(rows.len() >= 60);
        for (n, v) in rows.iter().enumerate() {
            let bad = forbidden_pronouns(
                v[0].as_str().unwrap(),
                v[1].as_str().unwrap(),
                v[2].as_str().unwrap(),
                v[3].as_str(),
                &Turned::new(),
            );
            assert_eq!(serde_json::json!(bad), v[4], "address corpus row {n}");
        }
    }
}
