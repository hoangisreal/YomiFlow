"""The alignment of one English volume with the user's Vietnamese translation, as a JSON file.

A file in the data folder (``references/volume-<id>.json``), not a table: it holds the user's
own copy of someone's translation, so it stays next to their books, is easy to delete on its
own (``reference remove``), and never travels with a database backup or a bible export.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field, computed_field

from yomiflow.align.aligner import align_chapters, align_paragraphs, ratio_of
from yomiflow.align.reader import RefChapter
from yomiflow.store import repo

FORMAT_VERSION = 1
# A pair the extraction and the example picker trust; below it the pair is only counted.
HIGH_CONFIDENCE = 0.5
# Under this share of aligned English paragraphs the file is not a translation of this volume
# (another volume of the series, another book): nothing is kept.
MIN_ALIGNED_SHARE = 0.45


class AlignedPair(BaseModel):
    en: list[int]  # segment ids of the English volume
    vi: list[int]  # indexes into the chapter's ``vi_paragraphs``
    score: float


class AlignedChapter(BaseModel):
    en_ordinal: int | None  # chapter ordinal in the English volume; None = only in the file
    en_title: str = ""
    vi_title: str = ""
    en_paragraphs: int = 0
    aligned: int = 0  # English paragraphs in a pair with score >= HIGH_CONFIDENCE
    vi_paragraphs: list[str] = Field(default_factory=list)
    pairs: list[AlignedPair] = Field(default_factory=list)


class ReferenceStats(BaseModel):
    chapters_en: int
    chapters_vi: int
    chapters_matched: int
    paragraphs_en: int
    paragraphs_aligned: int

    @computed_field  # type: ignore[prop-decorator]
    @property
    def share(self) -> float:
        return round(self.paragraphs_aligned / self.paragraphs_en, 3) if self.paragraphs_en else 0.0


class ReferenceAlignment(BaseModel):
    format: int = FORMAT_VERSION
    volume_id: int
    volume_sha256: str  # the English book it was aligned with: a reimport makes it stale
    file_name: str
    added_at: str
    stats: ReferenceStats
    chapters: list[AlignedChapter]


def reference_path(data_dir: Path, volume_id: int) -> Path:
    return data_dir / "references" / f"volume-{volume_id}.json"


def build_alignment(
    conn: sqlite3.Connection, volume_id: int, chapters: list[RefChapter], *, file_name: str
) -> ReferenceAlignment:
    """Pair the volume's chapters and paragraphs with the translation's (no model call)."""
    volume = repo.get_volume(conn, volume_id)
    en_chapters = repo.list_chapters(conn, volume_id)
    segments = repo.list_segments(conn, volume_id=volume_id)
    by_chapter: dict[int, list[repo.SegmentRow]] = {}
    for s in segments:
        by_chapter.setdefault(s.chapter_id, []).append(s)
    en_items = [(ch.title, [s.plain_text for s in by_chapter.get(ch.id, [])]) for ch in en_chapters]
    vi_items = [(c.title, c.paragraphs) for c in chapters]
    lang = volume.source_lang
    out: list[AlignedChapter] = []
    for pair in align_chapters(en_items, vi_items, lang=lang):
        if pair.en is None:
            continue  # front matter or a translator's page: nothing to learn against
        ch = en_chapters[pair.en]
        segs = by_chapter.get(ch.id, [])
        if pair.vi is None:
            out.append(
                AlignedChapter(en_ordinal=ch.ordinal, en_title=ch.title, en_paragraphs=len(segs))
            )
            continue
        vi = chapters[pair.vi]
        en_text = [s.plain_text for s in segs]
        beads = align_paragraphs(
            en_text, vi.paragraphs, ratio_of(en_text, vi.paragraphs, lang=lang), lang=lang
        )
        pairs = [
            AlignedPair(en=[segs[i].id for i in b.en], vi=list(b.vi), score=b.score)
            for b in beads
            if b.en and b.vi
        ]
        out.append(
            AlignedChapter(
                en_ordinal=ch.ordinal,
                en_title=ch.title,
                vi_title=vi.title,
                en_paragraphs=len(segs),
                aligned=sum(len(p.en) for p in pairs if p.score >= HIGH_CONFIDENCE),
                vi_paragraphs=vi.paragraphs,
                pairs=pairs,
            )
        )
    stats = ReferenceStats(
        chapters_en=len(en_chapters),
        chapters_vi=len(chapters),
        chapters_matched=sum(1 for c in out if c.vi_paragraphs),
        paragraphs_en=len(segments),
        paragraphs_aligned=sum(c.aligned for c in out),
    )
    return ReferenceAlignment(
        volume_id=volume_id,
        volume_sha256=volume.source_sha256,
        file_name=file_name,
        added_at=datetime.now(UTC).isoformat(timespec="seconds"),
        stats=stats,
        chapters=out,
    )


def save_alignment(data_dir: Path, alignment: ReferenceAlignment) -> Path:
    path = reference_path(data_dir, alignment.volume_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(alignment.model_dump_json())
        os.replace(tmp, path)  # a crash mid-write keeps the previous file whole
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return path


def load_alignment(data_dir: Path, volume_id: int) -> ReferenceAlignment | None:
    path = reference_path(data_dir, volume_id)
    if not path.is_file():
        return None
    return ReferenceAlignment.model_validate_json(path.read_text(encoding="utf-8"))


def delete_alignment(data_dir: Path, volume_id: int) -> bool:
    path = reference_path(data_dir, volume_id)
    if not path.exists():
        return False
    path.unlink()
    return True
