//! JSONL adapter, no Python interpreter in the Rust process.
use serde::Deserialize;
use serde_json::json;
use std::{
    collections::BTreeMap,
    io::{self, BufRead},
};
use yf_domain::{Language, cache_key, sha256, strip_ruby};
use yf_translate::{
    align, estimate_output, estimate_source,
    prompt::{Chapter, Notebook, Prompt, context_hash, repair_request, scene_request},
};

#[derive(Deserialize)]
#[serde(untagged)]
enum Input {
    Alignment {
        lang: Language,
        source: Vec<align::Chapter>,
        target: Vec<align::Chapter>,
        ratio: Option<f64>,
    },
    Prompt(serde_json::Value),
}

#[derive(Deserialize)]
struct Case {
    lang: Language,
    text: String,
    reply: String,
    notes: usize,
    version: String,
    model: String,
    context: String,
    scene: usize,
    ids: Vec<usize>,
    utterances: Vec<String>,
    pairs: String,
    dynamic: String,
    errors: BTreeMap<usize, String>,
    notebook: Notebook,
    compact: bool,
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    for line in io::stdin().lock().lines() {
        let c = match serde_json::from_str::<Input>(&line?)? {
            Input::Alignment {
                lang,
                source,
                target,
                ratio,
            } => {
                let pairs = align::align_chapters(&source, &target, lang);
                let beads = align::align_paragraphs(
                    &source[0].paragraphs,
                    &target[0].paragraphs,
                    lang,
                    ratio,
                );
                println!("{}", json!({"pairs":pairs,"beads":beads}));
                continue;
            }
            Input::Prompt(c) => serde_json::from_value::<Case>(c)?,
        };
        let lang = if c.lang == Language::Ja { "ja" } else { "en" };
        let system = c.notebook.system(c.lang, c.compact);
        let chapter = Chapter {
            title: "## Test\n Scene",
            part: 2,
            parts: 2,
            lang: c.lang,
            lines: &[(9, &c.text, false), (10, "…", true)],
            edges: "",
            narrators: &[],
            narrator: c.notebook.characters.first(),
            previous: &[(8, "Sky".into(), "Trời".into())],
        }
        .message();
        let parsed = yf_translate::parse(&c.reply);
        let rows = parsed
            .lines
            .iter()
            .map(|(n, line)| (*n, [line.text.clone(), line.notes(*n)]))
            .collect::<BTreeMap<_, _>>();
        let result = json!({
            "parsed":rows,
            "chapter":chapter,
            "repeated":context_hash(&system,&chapter,&c.dynamic,1),
            "source":estimate_source(&c.text,c.lang),
            "output":estimate_output(&c.text,c.notes,c.lang),
            "detected":Language::detect(lang,&c.text),
            "bare":strip_ruby(&c.text),
            "cache":cache_key(&c.text,&c.version,&c.model,&c.context),
            "request":scene_request(c.scene,&c.ids,&c.utterances,&c.pairs,&c.dynamic),
            "repair":repair_request(&c.errors),
            "system":sha256(&system),
            "prompt_version":c.notebook.version(c.lang,c.compact)
        });
        println!("{result}");
    }
    Ok(())
}
