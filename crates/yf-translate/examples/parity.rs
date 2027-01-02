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
    prompt::{
        Chapter, Notebook, Prompt, context_hash, editor_request, editor_version, repair_request,
        scene_request,
    },
};

#[derive(Deserialize)]
#[serde(untagged)]
enum Input {
    Facts {
        cast: yf_translate::prescan::CastList,
        chapters: Vec<(i64, Vec<yf_translate::prescan::ChapterFacts>)>,
        lines: Vec<(i64, i64, String)>,
    },
    Scan {
        lang: Language,
        prescan: Vec<(i64, String, Vec<Vec<String>>)>,
        people: Vec<yf_translate::prompt::Character>,
        quotes: Vec<String>,
        model: String,
    },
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
            Input::Facts {
                chapters,
                lines,
                cast,
            } => {
                use yf_translate::prescan::{ChapterFacts, address_shifts, japanese_address_cues};
                let chapters: Vec<_> = chapters
                    .into_iter()
                    .map(|(n, parts)| (n, ChapterFacts::merge(parts)))
                    .collect();
                let lines = lines.into_iter().map(|(c, i, s)| ((c, i), s)).collect();
                let cues = japanese_address_cues(chapters.iter().map(|(n, f)| (*n, f)), &lines);
                let maps: BTreeMap<_, _> = chapters.into_iter().collect();
                let mut reductions = vec![];
                for lang in [Language::En, Language::Ja] {
                    for compact in [false, true] {
                        let digest = yf_translate::prescan::Digest {
                            cast: &cast,
                            maps: &maps,
                            established: &[],
                            known_terms: &[],
                            cues: if lang == Language::Ja { &cues } else { &[] },
                        };
                        let r = yf_translate::prescan::Prescan::new(lang)
                            .reduce("echo", compact, digest);
                        reductions.push((r.stage, sha256(r.system), sha256(&r.user)));
                    }
                }
                println!(
                    "{}",
                    json!({"maps":maps,"shifts":address_shifts(&maps),"cues":cues,"reduce":reductions})
                );
                continue;
            }
            Input::Scan {
                lang,
                prescan,
                people,
                quotes,
                model,
            } => {
                let scan = yf_translate::prescan::Prescan::new(lang);
                let members: Vec<_> = people
                    .iter()
                    .map(|c| yf_translate::prescan::CastMember {
                        name: c.name.clone(),
                        aliases: c.aliases.clone(),
                        gender: c.gender.clone(),
                        descriptor: c.descriptor.clone(),
                    })
                    .collect();
                let mut texts = Vec::new();
                let mut maps = Vec::new();
                for (ordinal, title, scenes) in prescan {
                    let ch = scan.chapter(&model, ordinal, &title, &scenes);
                    let text = ch.text();
                    let evidence = scan.evidence(&text);
                    let verified: Vec<_> = quotes.iter().filter(|q| evidence.supports(q)).collect();
                    let parts: Vec<_> = ch
                        .requests(&members)
                        .map(|r| (r.stage.clone(), sha256(&r.user())))
                        .collect();
                    maps.push(json!([ch.stage, parts, verified]));
                    texts.push(text);
                }
                let cast = scan.cast(&model, &texts, &people);
                println!(
                    "{}",
                    json!({"cast":[cast.stage,sha256(&cast.user)],"maps":maps,
                    "systems":[sha256(scan.cast_system),sha256(scan.map_system)]})
                );
                continue;
            }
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
        let hints = if c.notes == 0 {
            BTreeMap::new()
        } else {
            BTreeMap::from([
                (10, vec!["tag".into(), "name".into()]),
                (8, vec![]),
                (9, vec!["quote".into()]),
            ])
        };
        let merged = parsed
            .lines
            .iter()
            .map(|(n, v)| {
                (
                    *n,
                    v.merge_notes(&format!("⟦{n}#1|A>B⟧ ⟦{n}#2|C>D⟧ ⟦{n}#tn|cũ⟧")),
                )
            })
            .collect::<BTreeMap<_, _>>();
        let problems = ["ỔN!!".into(), "x".repeat(21), "x".repeat(22), "x".repeat(6)]
            .map(|new| yf_domain::refine_problem(&"x".repeat(40), &new, Some(&c.text), c.lang));
        let result = json!({
            "editor":sha256(&c.notebook.editor(c.lang)),
            "editor_version":editor_version(c.lang),
            "editing":editor_request("## Test",c.scene,c.lang,"",c.notebook.characters.first().filter(|_|c.compact),&[(9,&c.text,"Trời","⟦9#1|A>B⟧"),(10,"…","…","")],&hints),
            "merged":merged,
            "problems":problems,
            "doubts":yf_domain::unresolved(&c.reply),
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
