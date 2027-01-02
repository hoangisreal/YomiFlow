//! Align a local file offline. Keep the user's text out of SQLite and CLI output.
use super::{App, Error, Result};
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    fs, io,
    path::{Path, PathBuf},
};
use yf_domain::Language;
use yf_store::{Scope, SourceChapter, Volume, lock};
use yf_translate::{
    align::{self, AlignedChapter, AlignedPair, Alignment, Chapter, Stats},
    prompt::Notebook,
};

fn align_book(
    volume: &Volume,
    source: &mut [SourceChapter],
    file: &Path,
    now: String,
) -> Result<Alignment> {
    let lang = Language::normalize(&volume.source_lang).ok_or(Error::Invalid)?;
    let titles = source.iter().map(|c| c.title.as_str()).collect::<Vec<_>>();
    let book = yf_book::reference(file, &titles).map_err(|e| match e {
        yf_book::Error::Book => Error::BadInput,
        _ => e.into(),
    })?;
    if book.numbers.len() != source.len() {
        return Err(Error::Invalid);
    }
    let en = source
        .iter_mut()
        .zip(book.numbers)
        .map(|(c, number)| Chapter {
            number,
            title: c.title.clone(),
            paragraphs: std::mem::take(&mut c.paragraphs),
        })
        .collect::<Vec<_>>();
    let mut vi = book.chapters;
    let mut chapters = Vec::new();
    for (i, j) in align::align_chapters(&en, &vi, lang) {
        let Some(i) = i else { continue };
        let mut chapter = AlignedChapter {
            en_ordinal: Some(source[i].ordinal),
            en_title: en[i].title.clone(),
            vi_title: String::new(),
            en_paragraphs: en[i].paragraphs.len(),
            aligned: 0,
            vi_paragraphs: vec![],
            pairs: vec![],
        };
        if let Some(j) = j {
            chapter.vi_title = std::mem::take(&mut vi[j].title);
            chapter.vi_paragraphs = std::mem::take(&mut vi[j].paragraphs);
            for bead in
                align::align_paragraphs(&en[i].paragraphs, &chapter.vi_paragraphs, lang, None)
            {
                if bead.en.is_empty() || bead.vi.is_empty() {
                    continue;
                }
                if bead.score >= 0.5 {
                    chapter.aligned += bead.en.len()
                }
                chapter.pairs.push(AlignedPair {
                    en: bead.en.iter().map(|n| source[i].ids[*n]).collect(),
                    vi: bead.vi,
                    score: bead.score,
                });
            }
        }
        chapters.push(chapter);
    }
    for (ch, parsed) in source.iter_mut().zip(en) {
        ch.paragraphs = parsed.paragraphs
    }
    let total = chapters.iter().map(|c| c.en_paragraphs).sum::<usize>();
    let aligned = chapters.iter().map(|c| c.aligned).sum::<usize>();
    let share = align::rounded(aligned as f64 / total.max(1) as f64);
    if share < 0.45 {
        return Err(Error::BadInput);
    }
    Ok(Alignment {
        format: 1,
        volume_id: volume.id,
        volume_sha256: volume.source_sha256.clone(),
        file_name: file
            .file_name()
            .and_then(|n| n.to_str())
            .ok_or(Error::BadInput)?
            .into(),
        added_at: now,
        stats: Stats {
            chapters_en: source.len(),
            chapters_vi: vi.len(),
            chapters_matched: chapters
                .iter()
                .filter(|c| !c.vi_paragraphs.is_empty())
                .count(),
            paragraphs_en: total,
            paragraphs_aligned: aligned,
            share,
        },
        chapters,
    })
}

impl App {
    fn reference_path(&self, id: i64) -> Result<PathBuf> {
        let folder = self.dir.join("references");
        let path = folder.join(format!("volume-{id}.json"));
        for item in [&folder, &path] {
            match fs::symlink_metadata(item) {
                Ok(meta)
                    if meta.is_symlink()
                        || (item == &folder && !meta.is_dir())
                        || (item == &path && !meta.is_file()) =>
                {
                    return Err(Error::BadInput);
                }
                Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e.into()),
                _ => {}
            }
        }
        Ok(path)
    }

    fn reference_view(&self, v: &Volume, source: &[SourceChapter], a: &Alignment) -> Result<Value> {
        if a.format != 1 {
            return Err(Error::Invalid);
        }
        let texts = source
            .iter()
            .flat_map(|c| {
                c.ids
                    .iter()
                    .copied()
                    .zip(c.paragraphs.iter().map(String::as_str))
            })
            .collect::<BTreeMap<_, _>>();
        let (calls, tokens) = a.estimate(&texts);
        let notebook: Notebook =
            serde_json::from_str(self.store.notebook(v.series_id)?.as_deref().unwrap_or("{}"))
                .map_err(|_| Error::Invalid)?;
        Ok(
            json!({"file_name":a.file_name,"added_at":a.added_at,"stats":a.stats,
            "stale":a.volume_id!=v.id || a.volume_sha256!=v.source_sha256,
            "learn_calls":calls,"learn_input_tokens":tokens,"learn_usd":null,
            "learn_quota":null,"learned_at":self.store.learned_at(v.id)?,"examples":notebook.style_examples.len()}),
        )
    }

    pub fn add_reference(&self, id: i64, file: &Path) -> Result<Value> {
        let _lock = lock(&self.dir, Scope::Volume(id))?;
        let v = self.active(id)?;
        if !file.is_file() {
            return Err(Error::BadInput);
        }
        let path = self.reference_path(id)?;
        if path.try_exists()? && path.canonicalize()? == file.canonicalize()? {
            return Err(Error::BadInput);
        }
        let mut source = self.store.source_chapters(id)?;
        let alignment = align_book(&v, &mut source, file, self.store.utc_now()?)?;
        let view = self.reference_view(&v, &source, &alignment)?;
        let folder = path.parent().ok_or(Error::Invalid)?;
        fs::create_dir_all(folder)?;
        let mut tmp = tempfile::NamedTempFile::new_in(folder)?;
        serde_json::to_writer(tmp.as_file_mut(), &alignment).map_err(|_| Error::Invalid)?;
        tmp.as_file().sync_all()?;
        tmp.persist(path).map_err(|e| e.error)?;
        Ok(view)
    }

    pub fn reference(&self, id: i64) -> Result<Value> {
        let v = self.volume(id, true)?;
        let path = self.reference_path(id)?;
        if !path.try_exists()? {
            return Ok(Value::Null);
        }
        let data = fs::read(path)?;
        let alignment: Alignment = serde_json::from_slice(&data).map_err(|_| Error::Invalid)?;
        self.reference_view(
            &v,
            &self.store.source_chapters(alignment.volume_id)?,
            &alignment,
        )
    }

    pub fn remove_reference(&mut self, id: i64) -> Result<Value> {
        let _lock = lock(&self.dir, Scope::Volume(id))?;
        self.volume(id, true)?;
        let path = self.reference_path(id)?;
        let removed = self
            .store
            .forget_reference_replies(id, || match fs::remove_file(path) {
                Ok(()) => Ok(true),
                Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(false),
                Err(e) => Err(e),
            })?;
        Ok(json!({"removed":removed}))
    }
}
