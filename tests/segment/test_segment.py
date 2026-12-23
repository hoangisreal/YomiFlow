import functools
import hashlib
import random
import re
import sqlite3
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest
from lxml import etree
from support.epub_builder import (
    CALIBRE_CSS,
    CALIBRE_SOUP_BODY,
    FOOTNOTE_BODY,
    RUBY_BODY,
    SCENE_BREAK_BODY,
    Chapter,
    build_epub,
)

from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.css import clean_book
from yomiflow.content.epub.errors import EpubError
from yomiflow.content.epub.markup import XHTML, XML_LANG, parse_xml, text_of
from yomiflow.content.segment.placeholder import (
    PlaceholderError,
    apply_translation,
    build_skeleton,
    local_name,
)
from yomiflow.content.segment.structure import (
    MERGE_TOKEN_CAP,
    PIPELINE_VERSION,
    SEGMENT_MAX_CHARS,
    SEGMENT_MAX_CHARS_JA,
    Scene,
    Segment,
    coverage_gaps,
    cut_scene,
    segment_book,
    split_parts,
    split_utterances,
)
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.interfaces.cli.exports import _warn_export
from yomiflow.usecases.library.export import export_volume
from yomiflow.usecases.library.importing import import_epub
from yomiflow.usecases.library.reimport import reimport_volume

NSDECL = 'xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"'


def _block(markup: str) -> etree._Element:
    root = parse_xml(f"<div {NSDECL}>{markup}</div>".encode()).getroot()
    return root[0]


def _shape(el: etree._Element) -> list[tuple[str, tuple[tuple[str, str], ...]]]:
    return [
        (local_name(e), tuple(sorted((str(k), str(v)) for k, v in e.attrib.items())))
        for e in el.iter()
    ]


def test_skeleton_pairs_keep_original_tags_and_atomics() -> None:
    block = _block(
        '<p class="x">He <i class="c1">really</i> said<a epub:type="noteref" href="#n1">1</a>'
        "<br/>no.</p>"
    )
    sk = build_skeleton(block)
    assert sk.text == "He <t1>really</t1> said<t2/><t3/>no."
    assert sk.plain == "He really saidno."
    apply_translation(block, sk, "Anh <t1>thật sự</t1> nói<t2/><t3/>không.")
    out = etree.tostring(block, encoding="unicode")
    assert '<i class="c1">thật sự</i>' in out
    assert 'epub:type="noteref"' in out and ">1</a>" in out
    assert block.get("class") == "x"


def _corrupt_deflate(path: Path) -> None:
    """Overwrite the middle of the first deflated entry (a download cut and patched with junk)."""
    with zipfile.ZipFile(path) as zf:
        info = next(i for i in zf.infolist() if i.compress_type == zipfile.ZIP_DEFLATED)
    raw = bytearray(path.read_bytes())
    start = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    raw[start : start + 16] = b"\xff" * 16
    path.write_bytes(bytes(raw))


@pytest.mark.parametrize("damage", ["deflate", "empty-container"])
def test_a_damaged_epub_is_an_epub_error(tmp_path: Path, damage: str) -> None:
    # Anything else reaches the API as a 500 and the CLI as a traceback with exit 1, not 7.
    path = tmp_path / "b.epub"
    if damage == "deflate":
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
            zf.writestr("META-INF/container.xml", "<c/>" * 200, zipfile.ZIP_DEFLATED)
        _corrupt_deflate(path)
    else:
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
            zf.writestr("META-INF/container.xml", "")
    with pytest.raises(EpubError):
        EpubBook.open(path)


def test_characters_xml_forbids_never_reach_the_dom() -> None:
    # A hand edit pasted from a word processor can carry \v (soft line break) or a stray NUL;
    # lxml refuses them after the block was emptied, which used to crash the whole export.
    block = _block("<p>He <i>really</i> said.</p>")
    sk = build_skeleton(block)
    apply_translation(block, sk, "Anh\x0bấy <t1>thật\x00 sự</t1> nói \x01 nhỏ\x1a.")
    text = etree.tostring(block, encoding="unicode", method="text")
    assert text == "Anh ấy thật sự nói nhỏ."  # a dropped character leaves no double space


def test_ruby_base_is_translated_annotation_kept() -> None:
    block = _block(RUBY_BODY)
    sk = build_skeleton(block)
    assert sk.text == "The <t1>Holy Sword<t2/><t3/><t4/></t1> shone."
    apply_translation(block, sk, "<t1>Thánh Kiếm<t2/><t3/><t4/></t1> tỏa sáng.")
    assert "<rt>Excalibar</rt>" in etree.tostring(block, encoding="unicode")


@pytest.mark.parametrize(
    ("translated", "problem"),
    [
        ("Anh nói<t2/>.", "missing t1"),
        ("Anh <t1>nói</t1><t1>x</t1><t2/>.", "duplicate placeholder t1"),
        ("Anh <t1>nói<t2/>.", "unclosed <t1>"),
        ("Anh <t1/>nói<t2/>.", "t1 must be written as <t1>…</t1>"),
        ("Anh <t1>nói</t1><t2/><t9/>.", "unknown placeholder t9"),
        ("Anh <t1>nói<t2/></t1>.", "t2 moved out of its enclosing placeholder"),
    ],
)
def test_validator_rejects_broken_placeholders(translated: str, problem: str) -> None:
    block = _block("<p>He <i>said</i><br/>.</p>")
    before = etree.tostring(block)
    with pytest.raises(PlaceholderError) as exc:
        apply_translation(block, build_skeleton(block), translated)
    assert problem in exc.value.problems
    assert etree.tostring(block) == before  # DOM untouched on failure


def test_lenient_on_spaces_inside_tags() -> None:
    block = _block("<p>a <b>b</b> c<br/></p>")
    apply_translation(block, build_skeleton(block), "x < t1 >y</ t1 > z<t2 />")
    assert etree.tostring(block, encoding="unicode").endswith("x <b>y</b> z<br/></p>")


_INLINE = ["i", "b", "em", "span", "strong", "sup", "a"]
_WORDS = ["moon", "sword", "Aqua", "&amp;", "&lt;tag&gt;", "guild", "“hey”", "\n  ", "x"]


def _random_markup(rng: random.Random, depth: int = 0) -> str:
    out = []
    for _ in range(rng.randint(1, 4)):
        roll = rng.random()
        if roll < 0.5 or depth > 2:
            out.append(rng.choice(_WORDS) + " ")
        elif roll < 0.65:
            out.append(
                rng.choice(
                    ["<br/>", '<img src="a.png" alt=""/>', '<a epub:type="noteref" href="#n">2</a>']
                )
            )
        else:
            tag = rng.choice(_INLINE)
            cls = f' class="c{rng.randint(1, 3)}"' if rng.random() < 0.5 else ""
            out.append(f"<{tag}{cls}>{_random_markup(rng, depth + 1)}word</{tag}>")
    return "".join(out)


@pytest.mark.parametrize("seed", range(200))
def test_property_segment_then_apply_source_is_identity(seed: int) -> None:
    rng = random.Random(seed)
    block = _block(f"<p>{_random_markup(rng)}end</p>")
    original_shape = _shape(block)
    sk = build_skeleton(block)
    apply_translation(block, sk, sk.text)
    assert _shape(block) == original_shape
    assert build_skeleton(block).text == sk.text


def test_scenes_utterances_and_monologue(tmp_path: Path) -> None:
    book = EpubBook.open(
        build_epub(tmp_path / "b.epub", [Chapter("ch01.xhtml", "Chapter One", SCENE_BREAK_BODY)])
    )
    chapters = segment_book(book)
    assert len(chapters) == 1
    ch = chapters[0]
    assert ch.title == "Chapter One"
    assert [len(sc.segments) for sc in ch.scenes] == [4, 2, 1, 1]
    rin = ch.scenes[0].segments[2]
    assert [u.text for u in rin.utterances] == ["“Good morning,”", "“Did you sleep well?”"]
    thought = ch.scenes[1].segments[1]
    assert [u.kind for u in thought.utterances] == []  # the tag "Tomo thought" is upright
    assert ch.scenes[0].segments[0].kind == "heading"


def test_monologue_requires_whole_block_italic() -> None:
    assert split_utterances("I must run.", monologue=True)[0].kind == "thought"
    assert split_utterances("He said nothing.") == []


def test_footnotes_and_class_italics_after_cleanup(tmp_path: Path) -> None:
    book = EpubBook.open(
        build_epub(
            tmp_path / "b.epub",
            [Chapter("ch01.xhtml", "One", CALIBRE_SOUP_BODY + FOOTNOTE_BODY)],
            css=CALIBRE_CSS,
        )
    )
    clean_book(book)
    texts = [s.text for s in segment_book(book)[0].segments]
    assert texts[0] == "She said, “<t1>Wait</t1>.”"
    assert texts[2] == "A spell<t1/> was cast."
    assert texts[3] == "<t1/> An invented note."
    nested = segment_book(book)[0].segments[1]
    assert nested.utterances == []  # the upright word breaks the all-italic monologue


def test_whole_italic_block_is_a_thought(tmp_path: Path) -> None:
    body = '<p><i>Run, now.</i></p><p class="c">Also <span class="it">inner</span></p>'
    css = ".it { font-style: italic }"
    book = EpubBook.open(build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", body)], css=css))
    segs = segment_book(book)[0].segments
    assert [u.kind for u in segs[0].utterances] == ["thought"]
    assert segs[1].utterances == []


def test_cut_and_split_parts(tmp_path: Path) -> None:
    body = "\n".join(f"<p>{'word ' * 40}{i}</p>" for i in range(30))
    book = EpubBook.open(build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", body)]))
    ch = segment_book(book, cap=200)[0]
    assert all(sc.tokens <= 200 for sc in ch.scenes)
    assert sum(len(sc.segments) for sc in ch.scenes) == 30
    parts = split_parts(ch.scenes, cap=400)
    assert all(sum(sc.tokens for sc in p) <= 400 for p in parts)
    assert cut_scene(Scene(), 10) == [Scene()]


def test_body_text_inside_nested_containers(tmp_path: Path) -> None:
    body = (
        '<div class="wrap"><blockquote><p>Inner one.</p></blockquote>'
        "<div>Loose div text.</div></div>"
    )
    book = EpubBook.open(build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", body)]))
    segs = segment_book(book)[0].segments
    assert [s.text for s in segs] == ["Inner one.", "Loose div text."]
    assert all(s.element.tag.startswith(XHTML) for s in segs)


def test_untitled_continuation_files_join_the_previous_chapter(tmp_path: Path) -> None:
    # Publishers (e.g. Kobo editions) split one chapter into files that the TOC skips.
    chapters_in = [
        Chapter("front.xhtml", "Front", "<p>Before any TOC entry.</p>", in_toc=False),
        Chapter("c1.xhtml", "One", "<h1>One</h1><p>Start of one.</p>"),
        Chapter("c1b.xhtml", "One b", "<p>Rest of one.</p>", in_toc=False),
        Chapter("c1c.xhtml", "One c", "<p>End of one.</p>", in_toc=False),
        Chapter(
            "extra.xhtml", "Extra", "<h2>Untitled in TOC</h2><p>Own heading.</p>", in_toc=False
        ),
        Chapter("c2.xhtml", "Two", "<p>Two body.</p>"),
    ]
    book = EpubBook.open(build_epub(tmp_path / "b.epub", chapters_in))
    chapters = segment_book(book)
    assert [c.title for c in chapters] == ["front.xhtml", "One", "Untitled in TOC", "Two"]
    one = chapters[1]
    assert [s.text for s in one.segments] == ["One", "Start of one.", "Rest of one.", "End of one."]
    # Each file keeps its own scene and its own document path for export.
    assert len(one.scenes) == 3
    assert [s.doc_path.rsplit("/", 1)[-1] for s in one.segments][-1] == "c1c.xhtml"


def test_merge_stops_at_the_cap_so_a_sparse_toc_cannot_fold_the_volume(tmp_path: Path) -> None:
    long = "\n".join(f"<p>{'word ' * 300}{i}</p>" for i in range(40))  # ~12k tokens per file
    files = [Chapter("start.xhtml", "Start", "<h1>Start</h1>" + long)]
    files += [Chapter(f"x{i}.xhtml", f"x{i}", long, in_toc=False) for i in range(4)]
    book = EpubBook.open(build_epub(tmp_path / "b.epub", files))
    chapters = segment_book(book)
    assert len(chapters) > 1
    assert all(c.tokens <= MERGE_TOKEN_CAP for c in chapters)
    assert sum(len(c.segments) for c in chapters) == 1 + 5 * 40


def test_merged_chapter_round_trips_through_import_and_export(tmp_path: Path) -> None:
    files = [
        Chapter("c1.xhtml", "One", "<h1>One</h1><p>Start of one.</p>"),
        Chapter("c1b.xhtml", "One b", "<p>Rest of one.</p>", in_toc=False),
        Chapter("c2.xhtml", "Two", "<p>Two body.</p>"),
    ]
    src = build_epub(tmp_path / "b.epub", files)
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, src, books_dir=tmp_path / "books", series="S")
    assert [c.title for c in repo.list_chapters(conn, vol)] == ["One", "Two"]
    for row in repo.list_segments(conn, volume_id=vol):
        repo.write_machine_translation(
            conn,
            segment_id=row.id,
            text="VI " + row.source_text,
            origin="llm",
            model="m",
            cache_key=None,
        )
    report = export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    assert (report.applied, report.mismatched, report.untranslated) == (4, 0, 0)
    out = EpubBook.open(tmp_path / "vi.epub")
    assert "VI Rest of one." in text_of(out.document("OEBPS/Text/c1b.xhtml").getroot())


_LOOSE_BODY = (
    "<div>Loose words the segmenter never picks up, long enough to matter."
    "<p>Inside a paragraph.</p></div><p>Another paragraph here.</p>"
)


_UL_BODY = (
    "<ul>Loose words the segmenter never picks up, long enough to matter."
    "<li>Inside a paragraph.</li></ul><p>Another paragraph here.</p>"
)


def test_coverage_flags_documents_with_unsegmented_text(tmp_path: Path) -> None:
    # Text loose inside a block container was only logged; it must surface per document.
    src = build_epub(
        tmp_path / "b.epub",
        [
            Chapter("ok.xhtml", "Ok", SCENE_BREAK_BODY + FOOTNOTE_BODY + RUBY_BODY),
            Chapter("loose.xhtml", "Loose", _UL_BODY),
        ],
    )
    book = EpubBook.open(src)
    clean_book(book)
    gaps = coverage_gaps(book, segment_book(book))
    assert [g.doc_path for g in gaps] == ["OEBPS/Text/loose.xhtml"]
    loose = "Loose words the segmenter never picks up, long enough to matter."
    kept = "Inside a paragraph.Another paragraph here."
    assert gaps[0].missing == sum(c.isalpha() for c in loose)
    assert gaps[0].total == sum(c.isalpha() for c in loose + kept)


def test_footnote_text_list_item_text_and_single_quoted_speech_are_segmented(
    tmp_path: Path,
) -> None:
    body = (
        '<aside epub:type="footnote" id="n1"><a href="#r1">1</a> A translator note that '
        "must not ship in English.</aside>"
        "<ul><li>Loose item text beside a block<p>inner paragraph</p></li></ul>"
        "<p>‘I don’t know,’ she said. ‘Ask him.’</p>"
    )
    book = EpubBook.open(build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", body)]))
    clean_book(book)
    chapters = segment_book(book)
    assert coverage_gaps(book, chapters) == []
    segs = [s for ch in chapters for s in ch.segments]
    quoted = next(s for s in segs if s.text.startswith("‘I"))
    assert [u.text for u in quoted.utterances] == ["‘I don’t know,’", "‘Ask him.’"]


def test_import_records_coverage_event(tmp_path: Path) -> None:
    src = build_epub(tmp_path / "b.epub", [Chapter("loose.xhtml", "Loose", _UL_BODY)])
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, src, books_dir=tmp_path / "books", series="S")
    event = repo.latest_event(conn, volume_id=vol, kind="coverage")
    assert event is not None
    assert event["documents"][0]["doc"] == "OEBPS/Text/loose.xhtml"
    clean = build_epub(tmp_path / "c.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    vol2 = import_epub(conn, clean, books_dir=tmp_path / "books", series="S")
    assert repo.latest_event(conn, volume_id=vol2, kind="coverage") is None


# Segmentation output of the fixture corpus, per PIPELINE_VERSION. Changing span cleanup,
# balance_tags or segmentation changes this digest: bump PIPELINE_VERSION and record the new one,
# so volumes imported earlier are flagged as needing a reimport.
PIPELINE_FINGERPRINTS = {
    1: "2d9fb11c4f0fe341",
    2: "ad585e1c78ac6216",
    3: "f0f0b4b2a4937e6c",
    4: "2fd50ff5cf409fb6",
    5: "7ed2ffa604a426e3",
    6: "689eed6e213f8d5a",
    7: "ba7e0567ff9eac92",
    # script/style/noscript/template inside prose are copied whole; the corpus has none.
    8: "ba7e0567ff9eac92",
    # Japanese sources (ADR-0018); English output is the same.
    9: "ba7e0567ff9eac92",
    # Giant blocks are cut (V13); without the "v10" body added for it the digest is still 9's.
    10: "d7c9083882fdd368",
    # Text outside paragraphs; without the "v11" body added for it the digest is still 10's.
    11: "648d74b210daf6ba",
}


def _fingerprint(tmp_path: Path) -> str:
    bodies = {
        "scene": SCENE_BREAK_BODY,
        "soup": CALIBRE_SOUP_BODY,
        "note": FOOTNOTE_BODY,
        "ruby": RUBY_BODY,
        "void": "<p>A</p><hr><p>B</p><p>C<br>D<img src='x.png' alt=''>E</p>",
        "loose": _LOOSE_BODY,
        "media": '<p>An <span class="m">emphasised</span> word.</p>',
        "v4": '<aside epub:type="footnote"><a>1</a> Note.</aside><ul><li>Lo<p>P</p></li></ul>'
        "<p>‘It’s fine,’ he said.</p>",
        "v5": "<p>Tom & Jerry ran.<p>Next <span>one</span> line.<div><p>Inner</div>",
        "v6": _COMMENT_BODY,
        "v7": _LONG_BODY,
        "v10": f"<h1>T</h1>{_LINES}<center>{_PARAS}</center>",
        "v11": "<address>Mill Lane</address><pre>One,\n  two.</pre><figure>Loose<p>P</p></figure>",
    }
    src = build_epub(
        tmp_path / "fp.epub",
        [Chapter(f"{k}.xhtml", k, v) for k, v in bodies.items()],
        css=CALIBRE_CSS + "\n@media screen { .m { font-style: italic } }",
    )
    book = EpubBook.open(src)
    clean_book(book)
    h = hashlib.sha256()
    for ch in segment_book(book):
        for sc in ch.scenes:
            for seg in sc.segments:  # exactly the key export matches on
                h.update(f"{seg.doc_path}:{seg.index}:{seg.hash}\n".encode())
    return h.hexdigest()[:16]


_COMMENT_BODY = (
    "<p>First line.</p><!-- page 12 --><p>Second <!-- inline --> line.</p>"
    "<p><!-- only a note --></p><?page-break here?><p>Third line.</p>"
)


def test_comments_and_processing_instructions_make_no_segment(tmp_path: Path) -> None:
    # Release audit: `<!-- page 12 -->` between paragraphs became an empty segment that
    # failed on every re-translation.
    src = build_epub(tmp_path / "c.epub", [Chapter("c.xhtml", "C", _COMMENT_BODY)])
    book = EpubBook.open(src)
    clean_book(book)
    segs = [s for ch in segment_book(book) for sc in ch.scenes for s in sc.segments]
    plains = [s.skeleton.plain for s in segs]
    assert [" ".join(p.split()) for p in plains] == ["First line.", "Second line.", "Third line."]


_LONG_BODY = (
    "<p>"
    + " ".join(
        f"Sentence {i} keeps the long wall of text going{' <i>quietly</i>' if i == 7 else ''}."
        for i in range(90)
    )
    + "</p><p>After.</p>"
)


def test_a_very_long_paragraph_is_split_by_sentences(tmp_path: Path) -> None:
    # Release audit: a paragraph past the output limit went out alone, was cut off, and could
    # not be halved (one line), so it failed on every run.
    src = build_epub(tmp_path / "l.epub", [Chapter("l.xhtml", "L", _LONG_BODY)])
    book = EpubBook.open(src)
    clean_book(book)
    segs = [s for ch in segment_book(book) for sc in ch.scenes for s in sc.segments]
    long = [s for s in segs if s.skeleton.plain != "After."]
    assert len(long) > 1 and all(len(s.skeleton.plain) <= SEGMENT_MAX_CHARS for s in long)
    assert all(s.skeleton.plain.rstrip().endswith(".") for s in long)
    whole = " ".join(s.skeleton.plain.strip() for s in long)
    assert whole == " ".join(text_of(_block(_LONG_BODY.split("<p>After")[0])).split())
    # Still one paragraph in the book: the pieces are spans inside it, and export fills them.
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, src, books_dir=tmp_path / "books", series="S")
    for row in repo.list_segments(conn, volume_id=vol):
        repo.write_machine_translation(
            conn,
            segment_id=row.id,
            text="VI " + row.source_text,
            origin="llm",
            model="m",
            cache_key=None,
        )
    report = export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    assert report.mismatched == 0 and report.untranslated == 0
    out = EpubBook.open(tmp_path / "vi.epub")
    doc = out.document("OEBPS/Text/l.xhtml").getroot()
    paras = [p for p in doc.iter(f"{XHTML}p")]
    assert len(paras) == 2
    text = text_of(paras[0])
    assert text.count("VI ") == len(long) and "Sentence 89" in text and ".VI" not in text


@pytest.mark.parametrize(
    "body",
    [
        "<p>Intro text. <i>" + "word " * 600 + "</i> end</p>",  # the long part is a child
        "<p>" + "and on " * 400 + "it went</p>",  # one sentence
    ],
)
def test_a_long_paragraph_that_cannot_be_split_is_left_as_it_was(tmp_path: Path, body: str) -> None:
    # Review: the text before the first child was put back twice.
    src = build_epub(tmp_path / "u.epub", [Chapter("u.xhtml", "U", body)])
    book = EpubBook.open(src)
    clean_book(book)
    segs = [s for ch in segment_book(book) for sc in ch.scenes for s in sc.segments]
    assert len(segs) == 1
    assert " ".join(segs[0].skeleton.plain.split()) == " ".join(text_of(_block(body)).split())


def test_pipeline_version_matches_segmentation_fingerprint(tmp_path: Path) -> None:
    got = _fingerprint(tmp_path)
    assert PIPELINE_FINGERPRINTS.get(PIPELINE_VERSION) == got, (
        f"segmentation output changed ({got}): bump PIPELINE_VERSION and record the fingerprint"
    )


def test_export_restamps_old_volume_only_when_every_segment_matches(tmp_path: Path) -> None:
    src = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, src, books_dir=tmp_path / "books", series="S")
    assert repo.get_volume(conn, vol).pipeline_version == PIPELINE_VERSION
    report = export_volume(conn, vol, tmp_path / "a.epub", run_epubcheck=False)
    assert not report.pipeline_stale
    assert report.output == str((tmp_path / "a.epub").resolve())
    # imported before stamping, still aligned: export proves it and re-stamps the volume
    conn.execute("UPDATE volume SET pipeline_version = 0 WHERE id = ?", (vol,))
    report = export_volume(conn, vol, tmp_path / "b2.epub", run_epubcheck=False)
    assert report.pipeline_stale and report.mismatched == 0
    assert (report.imported_pipeline, report.pipeline) == (0, PIPELINE_VERSION)
    assert repo.get_volume(conn, vol).pipeline_version == PIPELINE_VERSION
    # a stored segment the current pipeline no longer produces counts as mismatched too
    conn.execute("UPDATE volume SET pipeline_version = 0 WHERE id = ?", (vol,))
    row = repo.list_segments(conn, volume_id=vol)[-1]
    conn.execute("UPDATE segment SET doc_index = 999 WHERE id = ?", (row.id,))
    report = export_volume(conn, vol, tmp_path / "c.epub", run_epubcheck=False)
    assert report.mismatched == 2
    assert repo.get_volume(conn, vol).pipeline_version == 0


def _translated(tmp_path: Path, chapters: list[Chapter]) -> tuple[sqlite3.Connection, int]:
    src = build_epub(tmp_path / "b.epub", chapters)
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, src, books_dir=tmp_path / "books", series="S")
    for row in repo.list_segments(conn, volume_id=vol):
        repo.write_machine_translation(
            conn,
            segment_id=row.id,
            text="VI " + row.source_text,
            origin="llm",
            model="m",
            cache_key=None,
        )
    return conn, vol


def test_export_marks_inner_english_vietnamese_and_gets_its_own_identity(tmp_path: Path) -> None:
    # Before: lang="en" on body/p survived, and the export kept the English book's identifier.
    body = (
        '<p lang="en">One.</p><p xml:lang="en-US">Two.</p>'
        '<p>Three <i lang="ja" xml:lang="ja">東京</i>.</p>'  # spans are unwrapped by cleanup
    )
    conn, vol = _translated(tmp_path, [Chapter("c.xhtml", "C", body)])
    export_volume(conn, vol, tmp_path / "a.epub", run_epubcheck=False, title="Tựa Việt")
    out = EpubBook.open(tmp_path / "a.epub")
    root = out.document("OEBPS/Text/c.xhtml").getroot()
    langs = {
        (el.get("lang"), el.get(XML_LANG))
        for el in root.iter()
        if el.get("lang") or el.get(XML_LANG)
    }
    assert langs == {("vi", "vi"), ("vi", None), (None, "vi"), ("ja", "ja")}
    ident = out.metadata("identifier")
    assert ident[0].startswith("urn:uuid:") and "fixture" not in ident[0]
    assert out.title == "Tựa Việt"
    export_volume(conn, vol, tmp_path / "b.epub", run_epubcheck=False)
    again = EpubBook.open(tmp_path / "b.epub")
    assert again.metadata("identifier") == ident  # stable across exports
    assert again.title == "Fixture Book"  # no Vietnamese title asked for: original kept


def test_toc_labels_follow_document_and_fragment_not_text(tmp_path: Path) -> None:
    # Before: a nav label that differs from the heading text was left in English.
    one = Chapter("c1.xhtml", "Chapter 1: The Start", "<h1>The Start</h1><p>Body one.</p>")
    two = Chapter(
        "c2.xhtml",
        "Part Two",
        '<section id="s1"><h2>First half</h2><p>A.</p></section>'
        '<h2><a id="s2"/>Second half</h2><p>B.</p>',
    )
    conn, vol = _translated(tmp_path, [one, two])
    src = EpubBook.open(repo.get_volume(conn, vol).source_path)
    nav_path = next(i.path for i in src.manifest.values() if "nav" in i.properties)
    nav = (
        src.read_bytes(nav_path)
        .decode()
        .replace(
            '<li><a href="Text/c2.xhtml">Part Two</a></li>',
            '<li><a href="Text/c2.xhtml#s1">Half 1</a></li>'
            '<li><a href="Text/c2.xhtml#s2">Half 2</a></li>',
        )
    )
    src.write_bytes(nav_path, nav.encode())
    src.save(repo.get_volume(conn, vol).source_path)
    export_volume(conn, vol, tmp_path / "a.epub", run_epubcheck=False)
    labels = [e.label for e in EpubBook.open(tmp_path / "a.epub").toc()]
    assert labels == ["VI The Start", "VI First half", "VI Second half"]


def test_toc_labels_match_a_styled_paragraph_title(tmp_path: Path) -> None:
    # Many LNs style chapter titles as <p class="...">, not h1-h6: their TOC stayed English.
    one = Chapter("c1.xhtml", "Part 1", '<p class="ct">Part 1</p><p>Body one is longer.</p>')
    conn, vol = _translated(tmp_path, [one])
    export_volume(conn, vol, tmp_path / "a.epub", run_epubcheck=False)
    assert [e.label for e in EpubBook.open(tmp_path / "a.epub").toc()] == ["VI Part 1"]


def _rewrite_source(
    conn: sqlite3.Connection,
    vol: int,
    edit: Callable[[str, bytes], bytes],
    add: dict[str, bytes] | None = None,
) -> None:
    """Rewrite the library copy of a volume's EPUB (entries passed through ``edit``)."""
    path = Path(repo.get_volume(conn, vol).source_path)
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, edit(info.filename, zin.read(info)))
        for name, data in (add or {}).items():
            zout.writestr(name, data, zipfile.ZIP_DEFLATED)
    tmp.replace(path)


def test_export_survives_a_dangling_unique_identifier(tmp_path: Path) -> None:
    conn, vol = _translated(tmp_path, [Chapter("c.xhtml", "C", "<p>One.</p>")])

    def dangle(name: str, data: bytes) -> bytes:
        return (
            data.replace(b'unique-identifier="uid"', b'unique-identifier="BookId"')
            if name.endswith(".opf")
            else data
        )

    _rewrite_source(conn, vol, dangle)
    export_volume(conn, vol, tmp_path / "a.epub", run_epubcheck=False)
    assert EpubBook.open(tmp_path / "a.epub").metadata("identifier")[0].startswith("urn:uuid:")


def test_untranslated_heading_keeps_its_toc_entry(tmp_path: Path) -> None:
    conn, vol = _translated(
        tmp_path,
        [
            Chapter(
                "c.xhtml", "Chapter 1", "<h1>Chapter 1</h1><p>A.</p><h2>Side Story</h2><p>B.</p>"
            )
        ],
    )
    first = repo.list_segments(conn, volume_id=vol)[0]
    repo.clear_machine_translations(conn, segment_ids=[first.id])
    export_volume(conn, vol, tmp_path / "a.epub", run_epubcheck=False)
    out = EpubBook.open(tmp_path / "a.epub")
    assert [e.label for e in out.toc()] == ["Chapter 1"]
    nav = next(i.path for i in out.manifest.values() if "nav" in i.properties)
    assert out.document(nav).getroot().get("lang") == "vi"


_NCX = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1" xml:lang="en">
<head><meta name="dtb:uid" content="urn:yomiflow:fixture"/></head>
<docTitle><text>T</text></docTitle>
<navMap><navPoint id="n1" playOrder="1"><navLabel><text>Prologue: Rain</text></navLabel>
<content src="Text/c.xhtml"/></navPoint></navMap></ncx>"""


def test_ncx_labels_uid_and_language_follow_the_export(tmp_path: Path) -> None:
    conn, vol = _translated(tmp_path, [Chapter("c.xhtml", "C", "<h1>Rain</h1><p>One.</p>")])

    def with_ncx(name: str, data: bytes) -> bytes:
        if not name.endswith(".opf"):
            return data
        data = data.replace(
            b"</manifest>",
            b'<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/></manifest>',
        )
        return data.replace(b"<spine>", b'<spine toc="ncx">')

    _rewrite_source(conn, vol, with_ncx, {"OEBPS/toc.ncx": _NCX.encode()})
    export_volume(conn, vol, tmp_path / "a.epub", run_epubcheck=False)
    out = EpubBook.open(tmp_path / "a.epub")
    root = out.document("OEBPS/toc.ncx").getroot()
    ns = "{http://www.daisy.org/z3986/2005/ncx/}"
    label = root.find(f".//{ns}navLabel/{ns}text")
    uid = next(m for m in root.iter(f"{ns}meta") if m.get("name") == "dtb:uid")
    assert label is not None and label.text == "VI Rain"
    assert uid.get("content") == out.metadata("identifier")[0]
    assert root.get(XML_LANG) == "vi"


def _toc_epub(conn: sqlite3.Connection, vol: int, label: str) -> None:
    """Give the library copy landmarks and an NCX that carry the same label as the nav."""

    def edit(name: str, data: bytes) -> bytes:
        if name.endswith("nav.xhtml"):
            return data.replace(
                b"</body>",
                b'<nav epub:type="landmarks"><ol><li><a epub:type="bodymatter" '
                b'href="Text/c.xhtml">' + label.encode() + b"</a></li></ol></nav></body>",
            )
        if name.endswith(".opf"):
            data = data.replace(
                b"</manifest>",
                b'<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/></manifest>',
            )
            return data.replace(b"<spine>", b'<spine toc="ncx">')
        return data

    ncx = _NCX.replace("Prologue: Rain", label)
    _rewrite_source(conn, vol, edit, {"OEBPS/toc.ncx": ncx.encode()})


def _exported_labels(conn: sqlite3.Connection, vol: int, out: Path) -> set[str]:
    """Every label of nav (toc + landmarks) and NCX in a fresh export."""
    export_volume(conn, vol, out, run_epubcheck=False)
    book = EpubBook.open(out)
    nav = book.document("OEBPS/nav.xhtml").getroot()
    ncx = book.document("OEBPS/toc.ncx").getroot()
    points = ncx.iter("{http://www.daisy.org/z3986/2005/ncx/}navPoint")
    links = [text_of(a) for a in nav.iter(f"{XHTML}a")]
    assert len(links) == 2
    return {*links, *("".join(text_of(p).split("\n")).strip() for p in points)}


@pytest.mark.parametrize(
    ("body", "vi", "label", "want"),
    [
        # A line break in the heading is a space in the label, never glued words …
        (
            "<h1>Chapter 1<br/>Dawn</h1>",
            ["Chương 1<t1/>Bình minh"],
            "Chapter 1 Dawn",
            "Chương 1 Bình minh",
        ),
        (
            '<p class="t">Chapter 1<br/>Dawn</p>',
            ["Chương 1<t1/>Bình minh"],
            "Chapter 1 Dawn",
            "Chương 1 Bình minh",
        ),
        # … while other inline tags and note references add none.
        (
            '<h1><em>D</em>awn<a epub:type="noteref" href="#n">1</a>!</h1>',
            ["<t1>B</t1>ình minh<t2/>!"],
            "Dawn!",
            "Bình minh!",
        ),
        # A label made of two headings keeps both halves and the label's own separator.
        (
            "<h1>Chapter 1</h1><h2>The Start</h2>",
            ["Chương 1", "Khởi đầu"],
            "Chapter 1: The Start",
            "Chương 1: Khởi đầu",
        ),
        (
            "<h1>CHAPTER 1</h1><h2>“The Start”</h2>",
            ["CHƯƠNG 1", "“Khởi đầu”"],
            "Chapter 1 — “The Start”",
            "CHƯƠNG 1 — “Khởi đầu”",
        ),
        (
            '<p class="n">Chapter 3</p><p class="t">Day</p>',
            ["Chương 3", "Ngày"],
            "Chapter 3: Day",
            "Chương 3: Ngày",
        ),
        # The label names only the first heading: the second one stays out.
        ("<h1>Chapter 1</h1><h2>The Start</h2>", ["Chương 1", "Khởi đầu"], "Ch. 1", "Chương 1"),
    ],
)
def test_toc_label_follows_line_breaks_and_joined_headings(
    tmp_path: Path, body: str, vi: list[str], label: str, want: str
) -> None:
    conn, vol = _translated(tmp_path, [Chapter("c.xhtml", label, body + "<p>Some prose.</p>")])
    rows = repo.list_segments(conn, volume_id=vol)
    for row, text in zip(rows, vi, strict=False):
        repo.set_human_translation(conn, segment_id=row.id, text=text)
    _toc_epub(conn, vol, label)
    assert _exported_labels(conn, vol, tmp_path / "a.epub") == {want}


def test_joined_toc_label_stays_whole_while_one_heading_is_untranslated(tmp_path: Path) -> None:
    body = "<h1>Chapter 1</h1><h2>The Start</h2><p>Some prose.</p>"
    conn, vol = _translated(tmp_path, [Chapter("c.xhtml", "Chapter 1: The Start", body)])
    second = repo.list_segments(conn, volume_id=vol)[1]
    repo.clear_machine_translations(conn, segment_ids=[second.id])
    _toc_epub(conn, vol, "Chapter 1: The Start")
    assert _exported_labels(conn, vol, tmp_path / "a.epub") == {"Chapter 1: The Start"}


def test_joined_toc_label_uses_the_headings_its_link_points_to(tmp_path: Path) -> None:
    # Two parts of one file with the same English titles, translated differently.
    part = '<section id="s{0}"><h1>Interlude</h1><h2>Rin</h2><p>Prose {0}.</p></section>'
    conn, vol = _translated(
        tmp_path, [Chapter("c.xhtml", "Interlude: Rin", part.format(1) + part.format(2))]
    )
    rows = repo.list_segments(conn, volume_id=vol)
    for i, text in ((0, "Khúc dạo"), (1, "Rin A"), (3, "Khúc đệm"), (4, "Rin B")):
        repo.set_human_translation(conn, segment_id=rows[i].id, text=text)
    _toc_epub(conn, vol, "Interlude: Rin")

    def second(name: str, data: bytes) -> bytes:
        return (
            data.replace(b"c.xhtml", b"c.xhtml#s2") if name.endswith(("nav.xhtml", "ncx")) else data
        )

    _rewrite_source(conn, vol, second)
    assert _exported_labels(conn, vol, tmp_path / "a.epub") == {"Khúc đệm: Rin B"}


@pytest.mark.parametrize("origin", ["human", "override", "unlocked"])
def test_hand_edits_are_exported_as_typed(tmp_path: Path, origin: str) -> None:
    # The machine-text polish put a space inside "Không", curled inch marks and spaced "10:Anh".
    src = "<p>“Then <i>no</i> one came,” he said. A 5 by 6 board, note 10.</p>"
    typed = 'Rồi <t1>Kh</t1>ông ai tới. Tấm 5" x 6", mục 10:Anh & em'
    conn, vol = _translated(tmp_path, [Chapter("c.xhtml", "C", src + src)])
    first, second = repo.list_segments(conn, volume_id=vol)
    repo.set_human_translation(conn, segment_id=first.id, text=typed)
    if origin == "override":  # the same source line elsewhere in the series takes the edit
        assert repo.apply_overrides(conn, volume_id=vol) == 1
        first = second
    elif origin == "unlocked":  # still your words until a machine pass replaces them
        repo.unlock_translation(conn, segment_id=first.id)
    export_volume(conn, vol, tmp_path / "a.epub", run_epubcheck=False)
    root = EpubBook.open(tmp_path / "a.epub").document("OEBPS/Text/c.xhtml").getroot()
    lines = [text_of(p) for p in root.iter(f"{XHTML}p")]
    assert lines[first.doc_index] == 'Rồi Không ai tới. Tấm 5" x 6", mục 10:Anh & em'


def test_machine_text_is_still_polished_on_export(tmp_path: Path) -> None:
    conn, vol = _translated(tmp_path, [Chapter("c.xhtml", "C", "<p>“The <i>end</i>,” I said.</p>")])
    row = repo.list_segments(conn, volume_id=vol)[0]
    repo.replace_unlocked_text(conn, segment_id=row.id, text='"Hết<t1>rồi</t1>," tôi nói.')
    export_volume(conn, vol, tmp_path / "a.epub", run_epubcheck=False)
    root = EpubBook.open(tmp_path / "a.epub").document("OEBPS/Text/c.xhtml").getroot()
    assert [text_of(p) for p in root.iter(f"{XHTML}p")] == ["“Hết rồi,” tôi nói."]


def test_loose_text_beside_blocks_is_segmented_and_exported(tmp_path: Path) -> None:
    # Text loose in a container that also holds blocks became its own
    # segment instead of staying in English.
    body = "<div>Intro words here.<p>Inside.</p>Tail words after <b>bold</b> end.</div><p>Last.</p>"
    src = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", body)])
    book = EpubBook.open(src)
    clean_book(book)
    chapters = segment_book(book)
    assert [s.skeleton.plain for s in chapters[0].segments] == [
        "Intro words here.",
        "Inside.",
        "Tail words after bold end.",
        "Last.",
    ]
    assert coverage_gaps(book, chapters) == []
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, src, books_dir=tmp_path / "books", series="S")
    for row in repo.list_segments(conn, volume_id=vol):
        repo.write_machine_translation(
            conn,
            segment_id=row.id,
            text="VI " + row.source_text,
            origin="llm",
            model="m",
            cache_key=None,
        )
    report = export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    assert (report.applied, report.mismatched) == (4, 0)
    root = EpubBook.open(tmp_path / "vi.epub").document("OEBPS/Text/c.xhtml").getroot()
    div = next(root.iter(f"{XHTML}div"))
    assert " ".join(text_of(div).split()) == (
        "VI Intro words here.VI Inside.VI Tail words after bold end."
    )


_PLAIN_CHAPTERS = [
    Chapter("c1.xhtml", "One", "<h1>One</h1><p>First chapter text.</p>"),
    Chapter("c2.xhtml", "Two", "<h1>Two</h1><p>Second chapter text.</p>"),
]


def _repacked(src: Path, edit: Callable[[str, bytes], tuple[str, bytes] | None]) -> Path:
    """A copy of ``src`` with each zip entry renamed, rewritten or (None) left out."""
    out = src.with_name(f"re-{src.name}")
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(out, "w") as zout:
        for info in zin.infolist():
            if (new := edit(info.filename, zin.read(info))) is not None:
                zout.writestr(new[0], new[1], info.compress_type)
    return out


def _import_translated(tmp_path: Path, src: Path) -> tuple[sqlite3.Connection, int]:
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, src, books_dir=tmp_path / "books", series="S")
    for row in repo.list_segments(conn, volume_id=vol):
        repo.write_machine_translation(
            conn,
            segment_id=row.id,
            text="VI " + row.source_text,
            origin="llm",
            model="m",
            cache_key=None,
        )
    return conn, vol


def _no_namespace(data: bytes) -> bytes:
    return data.replace(b' xmlns="http://www.w3.org/1999/xhtml"', b"").replace(
        b' xmlns:epub="http://www.idpf.org/2007/ops"', b""
    )


@pytest.mark.parametrize("which", ["c2.xhtml", ".xhtml"])  # one chapter; every file, nav included
def test_a_chapter_without_the_xhtml_namespace_is_translated(tmp_path: Path, which: str) -> None:
    # Review V12: it was skipped without a word and stayed English in the exported book.
    src = _repacked(
        build_epub(tmp_path / "b.epub", _PLAIN_CHAPTERS),
        lambda n, d: (n, _no_namespace(d) if n.endswith(which) else d),
    )
    conn, vol = _import_translated(tmp_path, src)
    assert [c.title for c in repo.list_chapters(conn, vol)] == ["One", "Two"]
    assert repo.latest_event(conn, volume_id=vol, kind="coverage") is None
    export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    out = EpubBook.open(tmp_path / "vi.epub")
    assert b"<p>VI Second chapter text.</p>" in out.read_bytes("OEBPS/Text/c2.xhtml")
    assert [e.label for e in out.toc()] == ["VI One", "VI Two"]


def test_broken_markup_without_a_namespace_is_repaired_as_html() -> None:
    page = b"<html><head><title>T</title></head><body><p>A<br>B</p><p>C</span></p></body></html>"
    root = parse_xml(page).getroot()
    assert [text_of(p) for p in root.iter(f"{XHTML}p")] == ["AB", "C"]
    typed = b'<!-- <html> --><html><body><p epub:type="x">A</p></body></html>'
    assert parse_xml(typed).getroot().find(f"{XHTML}body/{XHTML}p") is not None


def test_a_chapter_named_in_another_letter_case_is_found(tmp_path: Path) -> None:
    src = _repacked(
        build_epub(tmp_path / "b.epub", _PLAIN_CHAPTERS),
        lambda n, d: (n.replace("c2.xhtml", "C2.xhtml"), d),
    )
    conn, vol = _import_translated(tmp_path, src)
    assert [c.title for c in repo.list_chapters(conn, vol)] == ["One", "Two"]
    assert repo.latest_event(conn, volume_id=vol, kind="coverage") is None
    export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    out = EpubBook.open(tmp_path / "vi.epub")
    assert b"VI Second chapter text." in out.read_bytes("OEBPS/Text/C2.xhtml")
    assert [e.label for e in out.toc()] == ["VI One", "VI Two"]


@pytest.mark.parametrize("case", ["missing", "ambiguous", "no body"])
def test_an_unreadable_chapter_is_reported_at_import(tmp_path: Path, case: str) -> None:
    def edit(name: str, data: bytes) -> tuple[str, bytes] | None:
        if not name.endswith("c2.xhtml"):
            return name, data
        if case == "missing":
            return None
        return name, data.replace(b"body>", b"BODY>")

    src = _repacked(build_epub(tmp_path / "b.epub", _PLAIN_CHAPTERS), edit)
    if case == "ambiguous":  # two files differ from the manifest's name only by case
        with zipfile.ZipFile(src, "a") as zf:
            page = zf.read("OEBPS/Text/c1.xhtml")
        src = _repacked(src, lambda n, d: None if n.endswith("c2.xhtml") else (n, d))
        with zipfile.ZipFile(src, "a") as zf:
            zf.writestr("OEBPS/Text/C2.xhtml", page)
            zf.writestr("OEBPS/Text/c2.XHTML", page)
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, src, books_dir=tmp_path / "books", series="S")
    event = repo.latest_event(conn, volume_id=vol, kind="coverage")
    assert event is not None
    (gap,) = event["documents"]
    assert gap["doc"] == "OEBPS/Text/c2.xhtml"
    # A file that is not there has no letters to count.
    assert (gap["total"] > 0) == (case == "no body") and gap["missing"] == gap["total"]


_LINE = "Line {}, where the wind moved over the hill and nobody said a word."
_LINES = "<br/>\n".join(_LINE.format(i) for i in range(120))
_PARAS = "".join(f"<p>{_LINE.format(i)}</p>" for i in range(120))


def _letters_of(text: str) -> str:
    return "".join(text.split())


def _shown(body: str) -> str:
    return text_of(_block(f"<div>{re.sub('<!--.*?-->', '', body)}</div>"))


def _segments(tmp_path: Path, body: str, *, line_cuts: bool = True) -> list[Segment]:
    src = build_epub(tmp_path / "g.epub", [Chapter("g.xhtml", "G", body)])
    book = EpubBook.open(src)
    clean_book(book)
    return [s for ch in segment_book(book, line_cuts=line_cuts) for s in ch.segments]


@pytest.mark.parametrize(
    ("body", "count"),
    [
        (f"<p>{_LINES}</p>", None),  # one sentence per <br/> line
        (f"<div><h1>T</h1>{_LINES}</div>", None),  # loose text beside a heading
        (f"<h1>T</h1>{_LINES}", None),
        (
            f"<h1>T</h1>{_LINES.replace('<br/>', ' ')}",
            None,
        ),  # loose text no <br/> at all
        (f'<font size="3">{_LINES}</font>', None),
        (f"<center>{_PARAS}</center>", 120),
        (f'<h1>T</h1><font size="3"><b>{_PARAS}</b></font>', 121),
    ],
)
def test_a_chapter_without_blocks_of_its_own_is_not_one_segment(
    tmp_path: Path, body: str, count: int | None
) -> None:
    # Review V13: one line of the whole chapter failed, was sent again and paid again each run.
    segs = _segments(tmp_path, body)
    assert count is None or len(segs) == count
    assert len(segs) > 3 and all(len(s.skeleton.plain) <= SEGMENT_MAX_CHARS for s in segs)
    # Nothing lost, nothing out of order.
    assert _letters_of("".join(s.skeleton.plain for s in segs)) == _letters_of(_shown(body))


@pytest.mark.parametrize(
    "body",
    [
        "<p>One.<br/>Two.<br/>Three.</p>",
        "<div><h1>T</h1>One.<br/>Two.</div>",
        "<center><h1>Title</h1><p>Author</p></center><p>After.</p>",
        '<a href="#x"><div>Block link</div></a><p>After.</p>',
        "<p>He <b>said</b> so.</p><center>* * *</center><font>Loose words.</font>",
        _LOOSE_BODY,
        _LONG_BODY,
    ],
)
def test_ordinary_blocks_are_segmented_as_in_version_9(tmp_path: Path, body: str) -> None:
    keys = [(s.index, s.hash) for s in _segments(tmp_path, body, line_cuts=False)]
    assert [(s.index, s.hash) for s in _segments(tmp_path, body)] == keys


def test_a_chapter_of_br_lines_exports_every_line_in_place(tmp_path: Path) -> None:
    body = f"<h1>T</h1>{_LINES}<p>Between.</p><p>{_LINES}</p>"
    src = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", body)])
    conn, vol = _import_translated(tmp_path, src)
    for bilingual in (False, True):
        out = tmp_path / f"vi{bilingual}.epub"
        report = export_volume(conn, vol, out, run_epubcheck=False, bilingual=bilingual)
        assert (report.mismatched, report.untranslated, report.failed) == (0, 0, [])
        assert report.validation_warnings == []
    page = EpubBook.open(tmp_path / "viFalse.epub").document("OEBPS/Text/c.xhtml").getroot()
    body_el = page.find(f"{XHTML}body")
    assert body_el is not None
    assert _letters_of(text_of(body_el).replace("VI ", "")) == _letters_of(_shown(body))
    assert sum(1 for _ in page.iter(f"{XHTML}br")) == 2 * 119
    # The long paragraph is one pair: the whole English one above the Vietnamese one.
    both = EpubBook.open(tmp_path / "viTrue.epub").document("OEBPS/Text/c.xhtml").getroot()
    assert [text_of(p).count("VI ") for p in both.iter(f"{XHTML}p")][-2] == 0


def _import_with_version_9(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bodies: list[str]
) -> tuple[sqlite3.Connection, int]:
    from yomiflow.usecases.library import importing

    chapters = [Chapter(f"c{i}.xhtml", f"C{i}", b) for i, b in enumerate(bodies)]
    src = build_epub(tmp_path / "old.epub", chapters)
    with monkeypatch.context() as m:
        m.setattr(importing, "segment_book", functools.partial(segment_book, line_cuts=False))
        m.setattr(importing, "PIPELINE_VERSION", 9)
        return _import_translated(tmp_path, src)


_GIANT = f"<h1>T</h1>{_LINES}<p>After the lines.</p>"


def test_a_translated_volume_from_before_the_line_cuts_still_exports_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Its giant segment is paid for: the new cuts must not turn that chapter back to English.
    conn, vol = _import_with_version_9(tmp_path, monkeypatch, [_GIANT, "<p>Short.</p>"])
    for _ in range(2):  # and again: the volume is not stamped as cut by the new rules
        report = export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
        assert (report.applied, report.untranslated, report.mismatched) == (4, 0, 0)
        assert not report.pipeline_stale and report.long_untranslated == 0
        assert repo.get_volume(conn, vol).pipeline_version == 9
    page = EpubBook.open(tmp_path / "vi.epub").read_bytes("OEBPS/Text/c0.xhtml").decode()
    assert page.count("VI ") == 3 and "VI After the lines." in page


def test_an_old_volume_with_no_giant_block_is_stamped_with_the_new_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn, vol = _import_with_version_9(tmp_path, monkeypatch, [SCENE_BREAK_BODY, _LONG_BODY])
    report = export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    assert report.mismatched == 0 and report.untranslated == 0
    assert repo.get_volume(conn, vol).pipeline_version == PIPELINE_VERSION


def test_an_old_giant_that_never_got_translated_asks_for_a_reimport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    conn, vol = _import_with_version_9(tmp_path, monkeypatch, [_GIANT, "<p>Short.</p>"])
    giant = max(repo.list_segments(conn, volume_id=vol), key=lambda s: len(s.plain_text))
    conn.execute("DELETE FROM translation WHERE segment_id = ?", (giant.id,))
    report = export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    assert (report.untranslated, report.long_untranslated, report.mismatched) == (1, 1, 0)
    _warn_export(report)
    assert "reimport" in capsys.readouterr().out
    # Reimport of the same file, though most of its lines are new: nothing else is paid again.
    done = reimport_volume(conn, vol, None, books_dir=tmp_path / "books")
    assert (done.kept, done.lost, done.dropped) == (3, 0, 0) and done.untranslated > 3
    after = export_volume(conn, done.volume_id, tmp_path / "vi2.epub", run_epubcheck=False)
    assert (after.applied, after.mismatched, after.long_untranslated) == (3, 0, 0)


def test_the_reimport_advice_names_long_lines_that_would_be_paid_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    whole = "Word and " * 400  # one sentence, no line break: the new rules cannot cut it either
    bodies = [_GIANT, _GIANT.replace("Line", "Row"), f"<p>{whole}</p>"]
    conn, vol = _import_with_version_9(tmp_path, monkeypatch, bodies)
    giant = max(repo.list_segments(conn, volume_id=vol), key=lambda s: len(s.plain_text))
    conn.execute("DELETE FROM translation WHERE segment_id = ?", (giant.id,))
    report = export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    assert (report.long_untranslated, report.long_translated) == (1, 1)
    _warn_export(report)
    assert "cắt 1 đoạn quá dài đã dịch" in " ".join(capsys.readouterr().out.split())
    done = reimport_volume(conn, vol, None, books_dir=tmp_path / "books")
    assert done.lost == report.long_translated


@pytest.mark.parametrize("wrap", ["<p>{}</p>", "<p><i>{}</i></p>", "<div><b><i>{}</i></b></div>"])
def test_a_long_paragraph_inside_one_wrapper_stays_bilingual(tmp_path: Path, wrap: str) -> None:
    src = build_epub(
        tmp_path / "b.epub", [Chapter("c.xhtml", "C", "<h1>T</h1>" + wrap.format(_LINES))]
    )
    conn, vol = _import_translated(tmp_path, src)
    last = repo.list_segments(conn, volume_id=vol)[-1]
    conn.execute("DELETE FROM translation WHERE segment_id = ?", (last.id,))
    out = tmp_path / "vi.epub"
    report = export_volume(conn, vol, out, run_epubcheck=False, bilingual=True)
    assert report.bilingual_pairs == 1 and report.validation_warnings == []
    page = EpubBook.open(out).document("OEBPS/Text/c.xhtml").getroot()
    shown = text_of(page)
    # Each line twice, but once where it is still English.
    assert shown.count("Line 0,") == 2 and shown.count("Line 119,") == 1


def test_a_comment_in_a_very_long_paragraph_does_not_stop_the_import(tmp_path: Path) -> None:
    # Measuring the comment's text raised ValueError.
    segs = _segments(tmp_path, f"<p>{_LINES}<!-- page 12 --> The end.</p>")
    assert len(segs) > 3 and segs[-1].skeleton.plain.endswith("The end.")


def test_long_japanese_lines_are_cut_between_quotes(tmp_path: Path) -> None:
    line = "「風が丘を越えて行く<br/>誰も何も言わなかった」"
    src = build_epub(
        tmp_path / "j.epub", [Chapter("j.xhtml", "J", f"<p>{'<br/>'.join([line] * 60)}</p>")]
    )
    book = EpubBook.open(src)
    clean_book(book)
    segs = [s for ch in segment_book(book, lang="ja") for s in ch.segments]
    # A quote open at the limit is finished first.
    assert len(segs) > 1
    assert all(len(s.skeleton.plain) <= SEGMENT_MAX_CHARS_JA + len(line) for s in segs)
    assert all(s.skeleton.plain[0] == "「" and s.skeleton.plain[-1] == "」" for s in segs)
