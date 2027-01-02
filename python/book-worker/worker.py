"""Single-request book protocol. No database handle, provider, settings or job state."""

from __future__ import annotations

import hashlib
import json
import sys
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.css import clean_book, make_horizontal
from yomiflow.content.epub.fonts import fix_fonts
from yomiflow.content.epub.markup import XHTML
from yomiflow.content.epub.validate import check_epub
from yomiflow.content.segment.placeholder import apply_translation
from yomiflow.content.segment.structure import (
    LINE_CUTS_VERSION,
    LOOSE_BLOCKS_VERSION,
    PIPELINE_VERSION,
    Chapter,
    coverage_gaps,
    segment_book,
    vietnamese_marks,
)
from yomiflow.shared.source_lang import SourceLang, detect
from yomiflow.usecases.library.toc import TocTitles, translate_toc


def language(book: EpubBook) -> SourceLang:
    sample = ""
    for item in book.spine_documents():
        body = book.document(item.path).getroot().find(f"{XHTML}body")
        if body is not None:
            sample += "".join(map(str, body.itertext()))
        if len(sample) >= 50000:
            break
    return detect(next(iter(book.metadata("language")), None), sample[:50000])


def chapter(ch: Chapter) -> dict[str, Any]:
    return dict(
        doc_path=ch.doc_path,
        title=ch.title,
        tokens=ch.tokens,
        scenes=[
            dict(
                tokens=sc.tokens,
                segments=[
                    dict(
                        doc_path=s.doc_path,
                        doc_index=s.index,
                        kind=s.kind,
                        source=s.text,
                        plain=s.skeleton.plain,
                        utterances=[asdict(u) for u in s.utterances],
                    )
                    for s in sc.segments
                ],
            )
            for sc in ch.scenes
        ],
    )


def run(req: dict[str, Any]) -> dict[str, Any]:
    if req["version"] != 1 or req["operation"] not in ("import", "export", "reference"):
        raise ValueError("protocol")
    source = Path(req["source"])
    if req["operation"] == "reference":
        from yomiflow.content.formats.txt import heading_number
        from yomiflow.engines.align.reader import read_reference

        return dict(
            numbers=[heading_number(title, is_title=True) for title in req["headings"]],
            chapters=[
                dict(
                    title=ch.title,
                    number=heading_number(ch.title, is_title=True),
                    paragraphs=ch.paragraphs,
                )
                for ch in read_reference(source)
            ],
        )
    book = EpubBook.open(source)
    clean_book(book)
    lang: SourceLang = req.get("lang") or language(book)
    chapters = segment_book(book, lang=lang)
    if req["operation"] == "import":
        if not any(ch.segments for ch in chapters):
            raise ValueError("empty")
        return dict(
            title=book.title,
            language=lang,
            pipeline=PIPELINE_VERSION,
            chapters=[chapter(ch) for ch in chapters],
            gaps=[
                dict(doc=g.doc_path, missing=g.missing, total=g.total)
                for g in coverage_gaps(book, chapters)
            ],
        )

    rows = {(r["doc_path"], r["doc_index"], r["hash"]): r["text"] for r in req["lines"]}

    def matches(parts: list[Chapter]) -> bool:
        keys = [(s.doc_path, s.index, s.hash) for ch in parts for s in ch.segments]
        return len(keys) == len(rows) == len(req["lines"]) and set(keys) == rows.keys()

    for version, cuts in ((LOOSE_BLOCKS_VERSION, True), (LINE_CUTS_VERSION, False)):
        if matches(chapters) or req["pipeline"] >= version:
            break
        book = EpubBook.open(source)
        clean_book(book)
        chapters = segment_book(book, lang=lang, line_cuts=cuts, loose_blocks=False)
    if not matches(chapters):
        raise ValueError("unmatched segments")
    titles = TocTitles()
    applied = 0
    for ch in chapters:
        for s in ch.segments:
            met = titles.meet(s)
            text = rows[(s.doc_path, s.index, s.hash)]
            if text is not None:
                apply_translation(s.element, s.skeleton, text)
                titles.translated(met, text)
                applied += 1
    translate_toc(book, titles)
    fix_fonts(book)
    if applied:
        book.set_language("vi", source=lang)
        if lang == "ja":
            make_horizontal(book)
            vietnamese_marks(book)

    def validate(path: Path) -> None:
        issues = check_epub(path)
        old = {f.place for f in check_epub(source).structure} if issues.structure else set()
        if issues.leaks or any(f.place not in old for f in issues.structure):
            raise ValueError("damaged export")

    with source.open("rb") as original:
        seed = book.unique_identifier() or hashlib.file_digest(original, "sha256").hexdigest()
    book.set_identifier(f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, 'yomiflow-vi:' + seed)}")
    destination = Path(req["output"])
    if destination.resolve() == source.resolve() or destination.suffix.lower() != ".epub":
        raise ValueError("unsafe destination")
    book.save(destination, check=validate)
    return dict(applied=applied, output=str(destination.resolve()))


if __name__ == "__main__":
    try:
        result = run(json.load(sys.stdin.buffer))
    except Exception:
        # No worker traceback or book text across the process boundary.
        sys.stdout.buffer.write(b'{"version":1,"error":"book_failed"}')
        sys.exit(1)
    sys.stdout.buffer.write(json.dumps({"version": 1, "result": result}).encode())
