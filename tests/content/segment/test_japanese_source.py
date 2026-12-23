"""Translating from the Japanese original (ADR-0018): detection, segmentation, export layout.

Every Japanese line here is invented for the tests.
"""

from __future__ import annotations

import re
import sqlite3
import zipfile
from pathlib import Path

import pytest
from lxml import etree
from support.epub_builder import (
    CALIBRE_CSS,
    CALIBRE_SOUP_BODY,
    FOOTNOTE_BODY,
    JA_BODY,
    JA_VERTICAL_CSS,
    RUBY_BODY,
    SCENE_BREAK_BODY,
    Chapter,
    build_epub,
)

from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.css import clean_book, horizontal_css
from yomiflow.content.segment.placeholder import build_skeleton, ruby_text
from yomiflow.content.segment.structure import (
    Segment,
    estimate_tokens,
    segment_book,
    split_utterances,
)
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.shared import source_lang
from yomiflow.usecases.library.export import export_volume
from yomiflow.usecases.library.importing import import_epub
from yomiflow.usecases.library.reimport import reimport_volume

_TAG = re.compile(r"</?t\d+/?>")


def _ja_epub(path: Path, *, language: str = "ja", body: str = JA_BODY) -> Path:
    return build_epub(
        path,
        [Chapter("c1.xhtml", "第一章", body, lang="ja")],
        css=JA_VERTICAL_CSS,
        language=language,
        page_progression="rtl",
        meta_extra='    <meta name="primary-writing-mode" content="vertical-rl"/>\n',
    )


def _segments(path: Path, lang: source_lang.SourceLang = "en") -> list[Segment]:
    book = EpubBook.open(path)
    clean_book(book)
    return [s for ch in segment_book(book, lang=lang) for s in ch.segments]


# ------------------------------------------------------------------ language detection
@pytest.mark.parametrize(
    ("value", "want"),
    [("ja", "ja"), ("ja-JP", "ja"), ("JPN", "ja"), ("en-US", "en"), ("fr", None), (None, None)],
)
def test_normalize_language_tags(value: str | None, want: str | None) -> None:
    assert source_lang.normalize(value) == want


def test_detection_checks_the_label_against_the_text() -> None:
    ja_text = "「おはよう」と彼女は言った。今日はいい天気だ。"
    en_text = "Good morning, she said. What a nice day."
    assert source_lang.detect("ja", ja_text) == "ja"
    assert source_lang.detect("ja-JP", en_text) == "en"  # an English book labelled ja
    assert source_lang.detect("en", ja_text) == "ja"  # a TXT converted with the default label
    assert source_lang.detect(None, ja_text) == "ja"
    assert source_lang.detect("en", en_text) == "en"
    # A few Japanese words in English prose are not a Japanese book.
    assert source_lang.detect("en", en_text * 20 + " 先輩") == "en"


# ------------------------------------------------------------------ ruby and skeletons
def _el(xml: str) -> etree._Element:
    return etree.fromstring(f'<p xmlns="http://www.w3.org/1999/xhtml">{xml}</p>')


def test_ruby_reading_is_shown_once_in_aozora_notation() -> None:
    p = _el("<ruby>水城<rp>(</rp><rt>みずき</rt><rp>)</rp></ruby>")
    assert ruby_text(p[0]) == "｜水城《みずき》"
    # Per-character <rb>/<rt> pairs read as one word.
    p = _el("<ruby><rb>水</rb><rt>みず</rt><rb>城</rb><rt>き</rt></ruby>")
    assert ruby_text(p[0]) == "｜水城《みずき》"
    # Emphasis dots and an empty annotation carry no reading: the base alone.
    assert ruby_text(_el("<ruby>本当<rt>・・</rt></ruby>")[0]) == "本当"
    assert ruby_text(_el("<ruby>本当<rt/></ruby>")[0]) == "本当"


def test_japanese_skeleton_has_no_placeholder_for_ruby() -> None:
    block = _el("「<ruby>水城<rt>みずき</rt></ruby>さん」と<i>彼</i>は言った。")
    ja = build_skeleton(block, ruby_inline=True)
    assert ja.text == "「｜水城《みずき》さん」と<t1>彼</t1>は言った。"
    assert list(ja.tokens) == [1]
    # English keeps today's skeleton: ruby is a pair with its <rt> copied whole.
    en = build_skeleton(block)
    assert en.text == "「<t1>水城<t2/></t1>さん」と<t3>彼</t3>は言った。"


# ------------------------------------------------------------------ segmentation
def test_japanese_dialogue_thoughts_and_scenes(tmp_path: Path) -> None:
    src = _ja_epub(tmp_path / "ja.epub")
    book = EpubBook.open(src)
    clean_book(book)
    chapters = segment_book(book, lang="ja")
    scenes = chapters[0].scenes
    assert len(scenes) == 2  # ◇　◇　◇ is a scene break
    segs = chapters[0].segments
    by_text = {s.skeleton.plain: s for s in segs}
    hello = next(s for t, s in by_text.items() if t.startswith("「おはよう"))
    assert [u.text for u in hello.utterances] == ["「おはよう、トモ先輩。よく眠れましたか？」"]
    assert "｜水城《みずき》リン" in hello.skeleton.plain and not hello.skeleton.tokens
    thought = next(s for t, s in by_text.items() if t.startswith("（"))
    assert [u.kind for u in thought.utterances] == ["thought"]
    voice = next(s for t, s in by_text.items() if t.startswith("『聞こえる"))
    assert [u.kind for u in voice.utterances] == ["speech"]
    tavern = next(s for t, s in by_text.items() if t.startswith("ギルド"))
    # 『title』 in narration is no speech; emphasis dots vanish; <rb> ruby keeps its reading.
    assert tavern.utterances == []
    assert (
        tavern.skeleton.plain
        == "ギルドの酒場はパンの｜匂《にお》いがした。棚には『魔法の書』があった。"
    )


def test_a_long_japanese_paragraph_is_cut_at_sentence_ends(tmp_path: Path) -> None:
    sentences = [f"これは{i}番目の長い文で、物語はまだまだ続いていくのだった。" for i in range(40)]
    body = "<p>" + "".join(sentences) + "</p>"
    segs = _segments(_ja_epub(tmp_path / "long.epub", body=body), "ja")
    assert len(segs) > 1
    assert all(len(s.skeleton.plain) <= 600 for s in segs)
    assert all(s.skeleton.plain.endswith("。") for s in segs)
    assert "".join(s.skeleton.plain for s in segs) == "".join(sentences)
    # As English the same paragraph has no sentence end followed by a space: left whole.
    assert len(_segments(_ja_epub(tmp_path / "long2.epub", body=body))) == 1


def test_japanese_tokens_count_kana_and_kanji() -> None:
    assert estimate_tokens("おはよう", "ja") == 4
    assert estimate_tokens("Rin おはよう", "ja") == 5
    assert estimate_tokens("Good morning") == estimate_tokens("Good morning", "en") == 3


@pytest.mark.parametrize(
    "body", [SCENE_BREAK_BODY, CALIBRE_SOUP_BODY, FOOTNOTE_BODY, RUBY_BODY, JA_BODY]
)
def test_english_segmentation_is_unchanged(tmp_path: Path, body: str) -> None:
    """The default and an explicit "en" give exactly today's segments (text, utterances)."""
    src = build_epub(tmp_path / "en.epub", [Chapter("c.xhtml", "C", body)], css=CALIBRE_CSS)

    def shape(segs: list[Segment]) -> list[tuple[str, int, str, list[tuple[str, str]]]]:
        return [
            (s.doc_path, s.index, s.text, [(u.kind, u.text) for u in s.utterances]) for s in segs
        ]

    book = EpubBook.open(src)
    clean_book(book)
    default = [s for ch in segment_book(book) for s in ch.segments]
    assert shape(default) == shape(_segments(src, "en"))
    if body == RUBY_BODY:
        assert default[0].text == "The <t1>Holy Sword<t2/><t3/><t4/></t1> shone."


# ------------------------------------------------------------------ import, reimport, export
def test_import_detects_japanese_and_can_be_overridden(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    books = tmp_path / "books"
    ja = import_epub(conn, _ja_epub(tmp_path / "ja.epub"), books_dir=books, series="J")
    assert repo.get_volume(conn, ja).source_lang == "ja"
    segs = repo.list_segments(conn, volume_id=ja)
    assert any("｜水城《みずき》" in s.source_text for s in segs)
    # Labelled English (as a converted TXT is), written in Japanese: still Japanese.
    mis = import_epub(
        conn, _ja_epub(tmp_path / "mis.epub", language="en"), books_dir=books, series="M"
    )
    assert repo.get_volume(conn, mis).source_lang == "ja"
    forced = import_epub(
        conn, _ja_epub(tmp_path / "f.epub"), books_dir=books, series="F", source_lang="en"
    )
    assert repo.get_volume(conn, forced).source_lang == "en"
    en_src = build_epub(tmp_path / "en.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    en = import_epub(conn, en_src, books_dir=books, series="E")
    assert repo.get_volume(conn, en).source_lang == "en"
    # English is the absence of a record, as for every volume made before this feature.
    assert repo.latest_event(conn, volume_id=en, kind=source_lang.EVENT_KIND) is None
    assert {v.id: v.source_lang for v in repo.list_volumes(conn)}[ja] == "ja"


def test_reimport_keeps_the_language_unless_told_otherwise(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    books = tmp_path / "books"
    vol = import_epub(conn, _ja_epub(tmp_path / "ja.epub"), books_dir=books, series="J")
    report = reimport_volume(conn, vol, None, books_dir=books)
    assert repo.get_volume(conn, report.volume_id).source_lang == "ja"
    again = reimport_volume(conn, report.volume_id, None, books_dir=books, source_lang="en")
    assert repo.get_volume(conn, again.volume_id).source_lang == "en"


def _translate_all(conn: sqlite3.Connection, volume_id: int) -> None:
    for s in repo.list_segments(conn, volume_id=volume_id):
        tags = "".join(_TAG.findall(s.source_text))
        repo.set_human_translation(conn, segment_id=s.id, text=f"Câu dịch {s.ordinal}{tags}")


def test_export_of_a_japanese_book_is_horizontal_vietnamese(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, _ja_epub(tmp_path / "ja.epub"), books_dir=tmp_path / "b", series="J")
    _translate_all(conn, vol)
    out = tmp_path / "vi.epub"
    report = export_volume(conn, vol, out, run_epubcheck=False)
    assert report.applied and not report.mismatched and not report.failed
    with zipfile.ZipFile(out) as zf:
        opf = zf.read("OEBPS/content.opf").decode()
        css = zf.read("OEBPS/Styles/style.css").decode()
        doc = zf.read("OEBPS/Text/c1.xhtml").decode()
    assert 'page-progression-direction="ltr"' in opf and "<dc:language>vi</dc:language>" in opf
    assert 'content="horizontal-lr"' in opf
    assert "vertical" not in css and "break-all" not in css
    assert "writing-mode: horizontal-tb" in css and "text-combine-upright: none" in css
    assert 'lang="vi"' in doc and 'lang="ja"' not in doc
    # The furigana went with the Japanese words: no <rt>, no reading in the book.
    assert "<rt" not in doc and "みずき" not in doc and "Câu dịch" in doc


def test_english_export_does_not_touch_layout(tmp_path: Path) -> None:
    src = build_epub(
        tmp_path / "en.epub",
        [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)],
        css="p { word-break: break-all; }\n",
    )
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, src, books_dir=tmp_path / "b", series="E")
    _translate_all(conn, vol)
    export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    with zipfile.ZipFile(tmp_path / "vi.epub") as zf:
        assert zf.read("OEBPS/Styles/style.css").decode() == "p { word-break: break-all; }\n"


def test_horizontal_css_rewrites_only_layout() -> None:
    text, n = horizontal_css(
        "a{-webkit-writing-mode:vertical-rl}b{writing-mode:tb-rl;line-break:anywhere}"
        "c{text-orientation:upright;my-writing-mode:vertical-rl}"
    )
    assert n == 3
    assert text == (
        "a{-webkit-writing-mode:horizontal-tb}b{writing-mode:horizontal-tb;line-break:normal}"
        "c{text-orientation:upright;my-writing-mode:vertical-rl}"
    )


# ------------------------------------------------------------------------------- CLI
def test_cli_detects_and_overrides_the_source_language(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from yomiflow.interfaces import cli

    epub = str(_ja_epub(tmp_path / "ja.epub"))
    data = str(tmp_path / "d")
    assert cli.main(["--data-dir", data, "inspect", epub]) == 0
    assert "source language ja" in capsys.readouterr().out
    assert cli.main(["--data-dir", data, "inspect", epub, "--source-lang", "en"]) == 0
    assert "source language en" in capsys.readouterr().out
    assert (
        cli.main(["--data-dir", data, "import", epub, "--series", "J", "--source-lang", "en"]) == 0
    )
    assert "source language en" in capsys.readouterr().out
    assert cli.main(["--data-dir", data, "reimport", "1", "--source-lang", "ja"]) == 0
    assert "volume 2 replaces volume 1" in capsys.readouterr().out
    conn = connect(tmp_path / "d" / "yomiflow.db")
    assert repo.get_volume(conn, 2).source_lang == "ja"
    conn.close()
    with pytest.raises(SystemExit):
        cli.main(["--data-dir", data, "import", epub, "--series", "J", "--source-lang", "fr"])


def test_export_turns_style_elements_and_attributes_horizontal(tmp_path: Path) -> None:
    """Vertical layout set in a document's own <style> or a style="" attribute goes too."""
    src = build_epub(
        tmp_path / "ja.epub",
        [
            Chapter(
                "c1.xhtml",
                "第一章",
                f'<div style="-epub-writing-mode: vertical-rl; color: red">{JA_BODY}</div>',
                lang="ja",
                head_extra="<style>body { -webkit-writing-mode: VERTICAL-RL !important; }</style>",
            )
        ],
        css="p { margin: 0; }\n",
        language="ja",
        page_progression="rtl",
    )
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, src, books_dir=tmp_path / "b", series="J")
    _translate_all(conn, vol)
    export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    with zipfile.ZipFile(tmp_path / "vi.epub") as zf:
        doc = zf.read("OEBPS/Text/c1.xhtml").decode()
    assert "vertical" not in doc.lower()
    assert "-webkit-writing-mode: horizontal-tb !important" in doc
    assert 'style="-epub-writing-mode: horizontal-tb; color: red"' in doc


def test_ruby_inside_inline_markup_never_reaches_the_export(tmp_path: Path) -> None:
    body = (
        "<p>彼は<em><ruby>聖剣<rp>（</rp><rt>せいけん</rt><rp>）</rp></ruby>を抜いた</em>。"
        "それは<ruby><rb>光</rb><rt>ひかり</rt></ruby>だった。</p>"
    )
    conn = connect(tmp_path / "s.db")
    vol = import_epub(
        conn, _ja_epub(tmp_path / "ja.epub", body=body), books_dir=tmp_path / "b", series="J"
    )
    (seg,) = repo.list_segments(conn, volume_id=vol)
    assert (
        seg.source_text == "彼は<t1>｜聖剣《せいけん》を抜いた</t1>。それは｜光《ひかり》だった。"
    )
    _translate_all(conn, vol)
    report = export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    assert report.applied == 1 and not report.failed
    with zipfile.ZipFile(tmp_path / "vi.epub") as zf:
        doc = zf.read("OEBPS/Text/c1.xhtml").decode()
    assert "<ruby" not in doc and "<rt" not in doc and "せいけん" not in doc and "ひかり" not in doc


def test_a_line_with_no_letters_gets_vietnamese_marks(tmp_path: Path) -> None:
    """「……」 (a silent reply) has nothing to translate, so it is no segment; the export must
    not ship Japanese brackets in the Vietnamese book."""
    body = "<p>「行こう」</p>\n<p>「……」</p>\n<p>　『！？』</p>\n<p>◇　◇　◇</p>\n<p>「うん」</p>"
    conn = connect(tmp_path / "s.db")
    vol = import_epub(
        conn, _ja_epub(tmp_path / "ja.epub", body=body), books_dir=tmp_path / "b", series="J"
    )
    assert len(repo.list_segments(conn, volume_id=vol)) == 2
    _translate_all(conn, vol)
    export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    with zipfile.ZipFile(tmp_path / "vi.epub") as zf:
        doc = zf.read("OEBPS/Text/c1.xhtml").decode()
    assert "<p>“…”</p>" in doc and "<p>\u3000“?!”</p>" in doc and "◇" in doc
    assert not set("「」『』！？") & set(doc)


def test_an_english_line_with_no_letters_is_left_alone(tmp_path: Path) -> None:
    body = "<p>“Go,” she said.</p>\n<p>「……」</p>"
    src = build_epub(tmp_path / "en.epub", [Chapter("c1.xhtml", "One", body)])
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, src, books_dir=tmp_path / "b", series="E")
    _translate_all(conn, vol)
    export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    with zipfile.ZipFile(tmp_path / "vi.epub") as zf:
        assert "<p>「……」</p>" in zf.read("OEBPS/Text/c1.xhtml").decode()


def test_resumed_run_refuses_another_source_language(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Rerunning ``run`` resumes the imported volume: a --source-lang it does not have must not
    be dropped silently (a paid run would translate with the wrong language)."""
    from yomiflow.interfaces import cli

    epub = str(_ja_epub(tmp_path / "ja.epub"))
    data = ["--data-dir", str(tmp_path / "d"), "--dry-run"]
    assert cli.main([*data, "run", epub, "--series", "J"]) == 0
    capsys.readouterr()
    assert cli.main([*data, "run", epub, "--series", "J", "--source-lang", "en"]) == 2
    assert "reimport 1 --source-lang en" in capsys.readouterr().err
    assert cli.main([*data, "run", epub, "--series", "J", "--source-lang", "ja"]) == 0


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("「彼は『行くな』と言った」と彼女は笑った。", [("speech", "「彼は『行くな』と言った」")]),
        ("「まだ終わってない", [("speech", "「まだ終わってない")]),  # unclosed: to the end
        ("「行こう」「うん」", [("speech", "「行こう」"), ("speech", "「うん」")]),
        ("「……」", []),  # nothing said: no utterance to attribute
        ("――そして、誰もいなくなった。", []),
        ("「ﾊﾛｰ😀」", [("speech", "「ﾊﾛｰ😀」")]),  # half-width katakana and emoji
        ("（なんで……）", [("thought", "（なんで……）")]),
        ("棚には『魔法の書』があった。", []),  # a title in narration is no voice
    ],
)
def test_japanese_utterance_edge_cases(text: str, want: list[tuple[str, str]]) -> None:
    assert [(u.kind, u.text) for u in split_utterances(text, lang="ja")] == want


def test_detection_on_mixed_books() -> None:
    en = "The knight raised her sword and the crowd fell silent at once. " * 60
    lyrics = "「さくら さくら やよいの そらは」"
    # An English book quoting a Japanese song is still English, labelled or not.
    assert source_lang.detect("en", en + lyrics) == "en"
    assert source_lang.detect("ja", en + lyrics) == "en"  # metadata copied from the original
    ja = "「おはよう」と彼女は言った。今日はいい天気だ。" * 40
    # A Japanese book with an English copyright page in front is still Japanese.
    assert (
        source_lang.detect("ja", "Copyright 2026 Example Press. All rights reserved. " + ja) == "ja"
    )
    assert source_lang.detect(None, "Copyright 2026. " * 5 + ja) == "ja"


def test_japanese_ruby_with_gaiji_image_keeps_placeholder() -> None:
    block = _el('<ruby><img class="gaiji" src="g1.png" alt=""/><rt>しか</rt></ruby>が来た。')
    ja = build_skeleton(block, ruby_inline=True)
    assert "<t" in ja.text and ja.text.endswith("が来た。")
    assert any(d.tag.endswith("}img") for tok in ja.tokens.values() for d in tok.template.iter())


def test_reimport_switching_source_language_drops_old_prescan(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    books = tmp_path / "books"
    vol = import_epub(conn, _ja_epub(tmp_path / "ja.epub"), books_dir=books, series="J")
    repo.add_event(conn, volume_id=vol, kind="prescan.done", payload={"prompt_version": "p1-ja-v1"})
    repo.add_event(conn, volume_id=vol, kind="bible.approved", payload={})
    switched = reimport_volume(conn, vol, None, books_dir=books, source_lang="en")
    assert repo.get_volume(conn, switched.volume_id).source_lang == "en"
    assert repo.latest_event(conn, volume_id=switched.volume_id, kind="prescan.done") is None
    assert not repo.bible_approved(conn, switched.volume_id)


def test_long_japanese_paragraph_prefers_breaking_outside_quotes(tmp_path: Path) -> None:
    lead = "これは前提となる説明の文であり、静かな朝の出来事を丁寧に描写している。" * 10
    quote = "「" + "ここで長い台詞が始まるので途中で切らないでほしい。" * 10 + "」"
    tail = "そして物語は穏やかに次の場面へと移っていくのだった。"
    segs = _segments(_ja_epub(tmp_path / "quote.epub", body=f"<p>{lead}{quote}{tail}</p>"), "ja")
    assert len(segs) >= 2
    assert segs[0].skeleton.plain == lead
    assert quote in segs[1].skeleton.plain
    assert "".join(s.skeleton.plain for s in segs) == lead + quote + tail
    # A single monologue longer than SEGMENT_MAX_CHARS_JA still splits at a sentence end.
    mono = "「" + "これはとても長い独白の一文で、まだまだ話が続いていく。" * 30 + "」"
    mono_segs = _segments(_ja_epub(tmp_path / "mono.epub", body=f"<p>{mono}</p>"), "ja")
    assert len(mono_segs) > 1
    assert all(len(s.skeleton.plain) <= 600 for s in mono_segs)


def test_bilingual_export_of_japanese_book_preserves_source_marks_and_lang(tmp_path: Path) -> None:
    body = "<p>「行こう」</p>\n<p>「……」</p>\n<p>「うん」</p>"
    src = _ja_epub(tmp_path / "ja.epub", language="vi", body=body)
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, src, books_dir=tmp_path / "b", series="J", source_lang="ja")
    _translate_all(conn, vol)
    out = tmp_path / "bi.epub"
    report = export_volume(conn, vol, out, run_epubcheck=False, bilingual=True)
    assert report.bilingual and report.bilingual_pairs == 2
    with zipfile.ZipFile(out) as zf:
        doc = zf.read("OEBPS/Text/c1.xhtml").decode()
    assert "<p>“…”</p>" in doc
    assert 'class="yf-src"' in doc and 'lang="ja"' in doc
    assert "「行こう」" in doc and "「うん」" in doc


def test_japanese_chapter_title_strips_ruby(tmp_path: Path) -> None:
    src = build_epub(
        tmp_path / "ruby-title.epub",
        [Chapter("c1.xhtml", "｜眉山《びざん》", "<p>本文です。</p>", lang="ja")],
        language="ja",
    )
    book = EpubBook.open(src)
    clean_book(book)
    chapters = segment_book(book, lang="ja")
    assert chapters[0].title == "眉山"
