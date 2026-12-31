"""Japanese sources past segmentation (ADR-0018): prescan hints, prompts, QA and length checks.

Every Japanese line here is invented for the tests.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest
from support.epub_builder import (
    JA_BODY,
    JA_VERTICAL_CSS,
    SCENE_BREAK_BODY,
    Chapter,
    build_epub,
)
from support.yf_helpers import translator_responder

from yomiflow.content.bible.io import save_bible
from yomiflow.content.bible.merge import NamedLines, merge_bibles
from yomiflow.content.bible.model import (
    Bible,
    Character,
    GlossaryEntry,
    NounBank,
    render_dynamic_context,
    render_glossary,
)
from yomiflow.content.bible.usage import lines_with
from yomiflow.engines.prescan import chapter_map, cues, prompts
from yomiflow.engines.prescan.cues import _cue_for, japanese_address_cues
from yomiflow.engines.prescan.phase1 import run_prescan
from yomiflow.engines.prescan.reduce import reduced_to_bible
from yomiflow.engines.prescan.schema import ChapterFacts, Interaction, Reduced
from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.qa.leftovers import is_japanese_echo, japanese_leftovers
from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.parse import SHORT, length_problem
from yomiflow.infra.llm.errors import ProviderError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect, open_db
from yomiflow.usecases.library.importing import import_epub

_LINE = re.compile(r"^\[(\d+)\] (.*)$", re.MULTILINE)


def _ja_volume(tmp_path: Path) -> tuple[Path, int]:
    epub = build_epub(
        tmp_path / "ja.epub",
        [Chapter("c1.xhtml", "第一章", JA_BODY, lang="ja")],
        css=JA_VERTICAL_CSS,
        language="ja",
    )
    db = tmp_path / "s.db"
    conn = connect(db)
    vol = import_epub(conn, epub, books_dir=tmp_path / "b", series="J")
    conn.close()
    return db, vol


# ------------------------------------------------------------- English prompts unchanged
@pytest.mark.parametrize(
    ("text", "digest"),
    [
        (prompt.STYLE_GUIDE, "cc4edd065446e275"),
        (prompt.REFINE_GUIDE, "d08527970992ec0a"),
        (prompts.CAST_SYSTEM, "7bc401d37758428d"),
        (prompts.MAP_SYSTEM, "7e97de6c9362a93b"),
        (prompts.REDUCE_SYSTEM, "d8ce71b15b2cf33e"),
    ],
)
def test_english_prompts_are_byte_identical_to_before(text: str, digest: str) -> None:
    # Japanese wording lives in separate constants with their own versions, so the English
    # prompts (and every cache key built from them) stay as they were.
    assert hashlib.sha256(text.encode()).hexdigest()[:16] == digest


def test_japanese_prompts_name_the_source_and_carry_their_own_versions() -> None:
    bible = Bible(series="S")
    en, ja = prompt.system_prompt(bible), prompt.system_prompt(bible, "ja")
    assert en == prompt.system_prompt(bible, "en") and en != ja
    assert prompt.STYLE_GUIDE_JA in ja and "Hepburn" in ja
    assert prompt.version_for(prompt.PROMPT_VERSION, "en") == prompt.PROMPT_VERSION
    assert prompt.version_for(prompt.PROMPT_VERSION, "ja") == f"{prompt.PROMPT_VERSION}-ja-v1"
    assert prompts.REDUCE_SYSTEM_JA.startswith("TASK: reduce")
    assert prompts.JA_CUES_GUIDE in prompts.REDUCE_SYSTEM_JA
    assert prompts.CAST_SYSTEM_JA.startswith("TASK: cast")
    assert prompts.MAP_SYSTEM_JA.startswith("TASK: map")


# ------------------------------------------------------------------- prescan hints
def test_japanese_versions_follow_the_shared_english_text() -> None:
    # The Japanese prompts reuse English-side text (header, format rules, request wording, the
    # reduce prompt it is a variant of): a bump of the English version for a change there must
    # move the Japanese cache key too, or a Japanese volume reuses replies to the old prompt.
    for version in (
        prompt.PLAIN_PROMPT_VERSION,
        prompt.NOTES_PROMPT_VERSION,
        prompt.EXAMPLES_PROMPT_VERSION,
        prompt.PROMPT_VERSION,
        prompt.REFINE_PROMPT_VERSION,
        prompt.REVIEW_VERSION,
        prompt.REDO_VERSION,
    ):
        ja = prompt.version_for(version, "ja")
        assert ja.startswith(version + "-") and "ja" in ja
    assert prompts.REDUCE_VERSION_JA.startswith(prompts.REDUCE_VERSION + "-")


def test_address_cues_count_pronouns_and_honorifics_in_dialogue() -> None:
    maps = {
        1: ChapterFacts(
            interactions=[
                Interaction(speaker="Rin", addressee="Tomo", segment=2),
                Interaction(speaker="Rin", addressee="Tomo", segment=2),  # one line, once
                Interaction(speaker="Tomo", addressee="Rin", segment=3),
                Interaction(speaker="Tomo", addressee="Rin", segment=9),  # no such line
            ]
        )
    }
    lines = {
        (1, 2): "「私、トモ先輩に会いたかった。｜水城《みずき》さんも」と僕は思った。",
        (1, 3): "「俺は全然だよ、リンちゃん。俺もな」",
    }
    assert japanese_address_cues(maps, lines) == [
        "- Rin → Tomo: tự xưng 私×1; gọi トモ先輩×1, 水城さん×1",
        "- Tomo → Rin: tự xưng 俺×2; gọi リンちゃん×1",
    ]


def test_a_bare_title_is_counted_once_not_as_a_name() -> None:
    maps = {1: ChapterFacts(interactions=[Interaction(speaker="A", addressee="B", segment=1)])}
    assert japanese_address_cues(maps, {(1, 1): "「先輩、待って」"}) == ["- A → B: gọi 先輩×1"]


@pytest.mark.parametrize(
    ("call", "cue"),
    [
        ("佐藤先輩", 0),
        ("先輩", 0),
        ("お兄ちゃん", 1),
        ("お姉さん", 2),
        ("お嬢様", 3),
        ("田中先生", 4),
        # Plain suffixes and bare names say nothing about rank.
        ("水城さん", None),
        ("リンちゃん", None),
        ("Rin", None),
    ],
)
def test_japanese_honorifics_that_are_cues(call: str, cue: int | None) -> None:
    assert _cue_for(call) is (None if cue is None else cues._CUES[cue])


def test_prescan_of_a_japanese_volume_uses_the_japanese_prompts(tmp_path: Path) -> None:
    db, vol = _ja_volume(tmp_path)
    systems: list[str] = []
    reduce_user: list[str] = []

    def responder(request: LLMRequest) -> str:
        system, user = request.messages[0].content, request.messages[-1].content
        systems.append(system)
        if system.startswith("TASK: map"):
            said = {int(n): t for n, t in _LINE.findall(user)}
            hit = next(n for n, t in said.items() if "トモ先輩" in t)
            return json.dumps(
                {
                    "present": ["Rin", "Tomo"],
                    "interactions": [{"speaker": "Rin", "addressee": "Tomo", "segment": hit}],
                }
            )
        if system.startswith("TASK: reduce"):
            reduce_user.append(user)
        return translator_responder(request)

    runner = LLMRunner(MockProvider(responder=responder))
    run_prescan(db, vol, map_runner=runner, map_model="m", reduce_runner=runner, reduce_model="r")

    assert prompts.CAST_SYSTEM_JA in systems and prompts.MAP_SYSTEM_JA in systems
    assert prompts.REDUCE_SYSTEM_JA in systems
    assert not {prompts.CAST_SYSTEM, prompts.MAP_SYSTEM, prompts.REDUCE_SYSTEM} & set(systems)
    assert "# Japanese address cues" in reduce_user[0]
    assert "- Rin → Tomo: gọi トモ先輩×1" in reduce_user[0]
    conn = connect(db)
    done = repo.latest_event(conn, volume_id=vol, kind="prescan.done")
    conn.close()
    assert done is not None
    assert done["prompt_version"] == prompts.PROMPT_VERSION_JA
    assert done["reduce_version"] == prompts.REDUCE_VERSION_JA


def test_a_word_for_i_is_nobodys_nickname() -> None:
    # Seen with a real model: the narrator then counts as present in every chapter with 僕.
    reply = {
        "characters": [
            {"name": "Haru", "aliases": ["ハル", "僕", "ボク"], "gender": "male"},
            {"name": "Mio", "aliases": ["ミオ", "あたし", "私市"], "gender": "female"},
        ],
        "edges": [{"src": "僕", "dst": "Mio", "self_term": "tớ", "other_term": "cậu"}],
    }
    bible = reduced_to_bible(Reduced.model_validate(reply), series="S", volume=1)
    assert [c.aliases for c in bible.characters] == [["ハル"], ["ミオ", "私市"]]
    assert bible.present_characters("「僕は知らない」とミオが言った。") == {"mio"}
    # What the model said about him under that word still counts.
    assert [(e.src, e.dst) for e in bible.edges] == [("haru", "mio")]


# ------------------------------------------------------------------------------ QA
def test_japanese_leftovers_and_echo() -> None:
    assert japanese_leftovers("Lời chào của Rin.") == []
    assert japanese_leftovers("Tomo đáp: “俺 không ngủ được”.") == ["俺"]
    assert japanese_leftovers("Mizuki ｜水城《みずき》") == ["水城", "みずき", "｜《》"]
    assert japanese_leftovers("「Xin chào」") == ["「」"]
    assert is_japanese_echo("「俺は全然だよ」とトモは答えた。")
    assert not is_japanese_echo("“Tôi chẳng ngủ được gì cả,” Tomo đáp, tay cầm 俺.")


def test_verify_chapter_facts_strips_ruby_and_jp_brackets_for_japanese() -> None:
    text = "「｜水城《みずき》さん、明日の朝に駅の前で待っているからね。」"
    quote = "「水城さん、明日の朝に駅の前で待っているからね。」"
    facts = ChapterFacts(
        interactions=[Interaction(speaker="Tomo", addressee="Rin", segment=1, quote=quote)]
    )
    assert chapter_map.verify_chapter_facts(facts, text, ja=True).interactions == facts.interactions
    # Without ja=True, the furigana notation breaks exact matching of the 20-char quote.
    assert chapter_map.verify_chapter_facts(facts, text, ja=False).interactions == []


def test_normalize_quotes_converts_straight_quotes_for_japanese_source() -> None:
    from yomiflow.engines.translate.parse import normalize_quotes

    assert normalize_quotes("「おはよう」", '"Chào buổi sáng."') == "“Chào buổi sáng.”"
    assert normalize_quotes("『魔法の書』", '"Cuốn Sách Ma Thuật"') == "“Cuốn Sách Ma Thuật”"


def test_qa_of_a_japanese_volume(tmp_path: Path) -> None:
    db, vol = _ja_volume(tmp_path)
    conn = connect(db)
    segs = repo.list_segments(conn, volume_id=vol)
    tomo = next(s for s in segs if "俺は全然" in s.plain_text)
    rin = next(s for s in segs if "トモ先輩" in s.plain_text)
    town = next(s for s in segs if "小さな町" in s.plain_text)
    texts = {
        # Fine: Latin letters only, a normal length for a Japanese line.
        town.id: "Buổi sáng ở thị trấn nhỏ thật yên tĩnh.",
        # A pronoun left in Japanese script: warning, not an English-only check.
        tomo.id: "“俺 thì chẳng ngủ được gì cả,” Tomo đáp, giọng vẫn còn ngái ngủ.",
        # The source copied back: error.
        rin.id: rin.source_text,
    }
    for sid, text in texts.items():
        repo.write_machine_translation(
            conn, segment_id=sid, text=text, origin="llm", model="m", cache_key=None
        )
    issues = run_qa(conn, vol, segment_ids=list(texts))
    conn.close()
    codes = {(i.segment_id, i.code) for i in issues if i.severity != "dev"}
    assert not {c for s, c in codes if s == town.id}
    assert (tomo.id, "japanese") in codes
    assert (rin.id, "echo") in codes
    assert not {c for _, c in codes} & {"english", "untranslated"}


# ---------------------------------------------------------------------- length checks
def test_length_check_scales_japanese_characters() -> None:
    # 40 characters: too short to check when counted as English letters.
    ja = "小さな町の朝は静かだった。誰もまだ起きていない。パン屋の煙突だけが白い煙を吐いた。"
    full = (
        "Buổi sáng ở thị trấn nhỏ thật yên tĩnh. Chưa ai thức dậy cả. "
        "Chỉ có ống khói của tiệm bánh mì đang nhả ra làn khói trắng."
    )
    cut = "Buổi sáng yên tĩnh lắm."
    assert length_problem(ja, cut) is None  # the English rule misses the cut
    assert length_problem(ja, cut, lang="ja") == SHORT
    assert length_problem(ja, full, lang="ja") is None
    # Furigana readings are shown to the model, not translated: they do not count.
    ruby = (
        "｜聖剣《エクスカリバー》が｜輝《かがや》いた。"
        "｜魔王《まおう》の｜城《しろ》に｜光《ひかり》が｜満《み》ちた。"
    )
    assert (
        length_problem(ruby, "Thánh kiếm sáng rực. Ánh sáng tràn ngập lâu đài Ma Vương.", lang="ja")
        is None
    )


# ------------------------------------------------------------------- name matching
def test_names_and_terms_in_japanese_script_match_inside_words() -> None:
    from yomiflow.content.bible.match import TermMatcher
    from yomiflow.content.bible.model import Character

    bible = Bible(
        series="S",
        characters=[
            Character(id="rin", name="Rin Mizuki", aliases=["水城", "リン"]),
            Character(id="tomo", name="Tomo", aliases=["トモ"]),
        ],
    )
    assert bible.present_characters("「おはよう」と水城リンが言った。") == {"rin"}
    assert bible.present_characters("Rin Mizuki and Tomo") == {"rin", "tomo"}
    matcher = TermMatcher(["魔法の書", "Guild", "ギルド"])
    assert matcher.found("ギルドの酒場には『魔法の書』があった。") == {"魔法の書", "ギルド"}
    assert matcher.found("The guildhall") == set()  # Latin terms keep whole-word matching
    # Mono-ruby (one reading per kanji) must not hide a name or a term.
    assert bible.present_characters("｜水《みず》｜城《き》リンが来た。") == {"rin"}
    assert TermMatcher(["魔法の書"]).found("｜魔《ま》｜法《ほう》の書") == {"魔法の書"}


# ---------------------------------------------------------------- terms across languages
COUNCIL = {"source": "生徒会", "target": "Ban cán sự"}


def _series(tmp_path: Path, *languages: str, terms: list[GlossaryEntry]) -> tuple[Path, list[int]]:
    """One series with a volume per language, and a notebook that already holds ``terms``."""
    db = tmp_path / "s.db"
    conn = connect(db)
    vols = []
    for n, lang in enumerate(languages, start=1):
        body = JA_BODY if lang == "ja" else SCENE_BREAK_BODY
        epub = build_epub(
            tmp_path / f"{n}.epub",
            [Chapter("c1.xhtml", f"Chapter {n}", body, lang=lang)],
            language=lang,
        )
        vols.append(import_epub(conn, epub, books_dir=tmp_path / "b", series="S", volume=n))
    save_bible(conn, repo.get_volume(conn, vols[0]).series_id, Bible(series="S", glossary=terms))
    conn.commit()
    conn.close()
    return db, vols


def _read_ahead(
    db: Path,
    vol: int,
    *glossary: dict[str, str],
    terms: tuple[str, ...] = (),
    failing: str = "",
) -> tuple[Bible, list[str]]:
    """The notebook after reading ``vol`` ahead, and what the merge step was sent."""
    asked: list[str] = []

    def responder(request: LLMRequest) -> str:
        system, user = request.messages[0].content, request.messages[-1].content
        if system.startswith("TASK: map"):
            if failing and failing in user:
                raise ProviderError("odd", 418)
            return json.dumps({"present": ["Rin"], "terms": [{"term": t} for t in terms]})
        if system.startswith("TASK: reduce"):
            asked.append(user)
            people = [{"name": "Rin", "aliases": ["Rinny"], "gender": "female"}]
            return json.dumps({"characters": people, "glossary": glossary}, ensure_ascii=False)
        return translator_responder(request)

    runner = LLMRunner(MockProvider(responder=responder))
    bible = run_prescan(
        db,
        vol,
        map_runner=runner,
        map_model="m",
        reduce_runner=runner,
        reduce_model="r",
        checkpoint_reduce=True,
    )
    return bible, asked


def test_a_japanese_volume_takes_over_the_terms_of_the_english_ones(tmp_path: Path) -> None:
    known = [
        GlossaryEntry(source="Student Council", target="Hội học sinh", status="confirmed"),
        GlossaryEntry(source="Old Mill", target="Cối Xay Cũ"),
        GlossaryEntry(source="Miller’s Hall", target="Sảnh Thợ Xay"),
    ]
    db, (_en, ja) = _series(tmp_path, "en", "ja", terms=known)
    reply = [
        {**COUNCIL, "known": "student council"},
        {"source": "古い風車", "target": "Cối xay gió cổ", "known": "Old Mill"},
        {"source": "粉屋の館", "target": "x", "known": "Miller's Hall"},
        # Not on the list it was shown: a term of its own.
        {"source": "酒場", "target": "quán rượu", "known": "The Tavern"},
    ]
    bible, asked = _read_ahead(db, ja, *reply)
    assert [(g.source, g.aliases, g.target, g.status) for g in bible.glossary] == [
        ("Student Council", ["生徒会"], "Hội học sinh", "confirmed"),
        ("Old Mill", ["古い風車"], "Cối Xay Cũ", "proposed"),
        ("Miller’s Hall", ["粉屋の館"], "Sảnh Thợ Xay", "proposed"),
        ("酒場", [], "quán rượu", "proposed"),
    ]
    assert "- Student Council → Hội học sinh\n- Old Mill → Cối Xay Cũ" in asked[0]
    again, asked = _read_ahead(db, ja, *reply)
    assert asked == []  # what it added does not change the question
    assert again.glossary == bible.glossary


def test_an_english_volume_takes_over_the_terms_of_the_japanese_ones(tmp_path: Path) -> None:
    known = [GlossaryEntry(source="生徒会", target="Hội học sinh", status="confirmed")]
    db, (_ja, en) = _series(tmp_path, "ja", "en", terms=known)
    reply = {"source": "Student Council", "target": "Hội đồng học sinh", "known": "生徒会"}
    bible, _asked = _read_ahead(db, en, reply)
    assert [(g.source, g.aliases, g.target) for g in bible.glossary] == [
        ("生徒会", ["Student Council"], "Hội học sinh")
    ]


def test_a_term_filed_under_its_known_name_keeps_the_known_word(tmp_path: Path) -> None:
    known = [GlossaryEntry(source="Old Mill", target="Cối Xay Cũ")]
    db, (_en, ja) = _series(tmp_path, "en", "ja", terms=known)
    reply = {"source": "Old Mill", "target": "Cối xay gió cổ"}
    bible, _asked = _read_ahead(db, ja, reply)
    assert bible.glossary == known
    assert _read_ahead(db, ja, reply)[1] == []


def _translated(db: Path, vol: int, notebook: Bible, *, model: str = "m") -> None:
    """``vol`` translated by ``model``, with ``notebook`` as the notebook of its series."""
    with open_db(db) as conn:
        save_bible(conn, repo.get_volume(conn, vol).series_id, notebook)
        for seg in repo.list_segments(conn, volume_id=vol):
            repo.write_machine_translation(
                conn, segment_id=seg.id, text="x", origin="llm", model=model, cache_key=None
            )
        conn.commit()


def test_a_chapter_that_could_not_be_read_has_no_say_in_a_gender(tmp_path: Path) -> None:
    db, (first, _second) = _series(tmp_path, "en", "en", terms=[])  # Rin is in 2 lines
    chapters = [
        Chapter("c1.xhtml", "One", "<p>Rin slept.</p>"),
        Chapter("c2.xhtml", "Two", "<p>Storm.</p>" + "<p>Rinny ran.</p>" * 4),
    ]
    rin = Character(id="rin", code="ri", name="Rin", gender="male")
    _translated(db, first, Bible(series="S", characters=[rin]))
    with open_db(db) as conn:
        epub = build_epub(tmp_path / "3.epub", chapters)
        third = import_epub(conn, epub, books_dir=tmp_path / "b", series="S", volume=3)
        conn.commit()
    assert _read_ahead(db, third, failing="Storm")[0].characters[0].gender == "male"
    assert _read_ahead(db, third)[0].characters[0].gender == "female"


def test_a_term_a_translated_volume_uses_keeps_its_word(tmp_path: Path) -> None:
    hall = GlossaryEntry(source="guild hall", target="sảnh hội")
    db, (first, second) = _series(tmp_path, "en", "en", terms=[hall])
    guess = {"source": "guild hall", "target": "đại sảnh phường hội"}
    bible, _asked = _read_ahead(db, second, guess)
    assert bible.glossary[0].target == guess["target"]  # no translated line holds the old word
    old = Bible(series="S", glossary=[hall])
    _translated(db, first, old, model=repo.DRY_RUN_MODEL)  # still the source text
    assert _read_ahead(db, second, guess)[0].glossary[0].target == guess["target"]
    _translated(db, first, old)
    assert _read_ahead(db, second, guess)[0].glossary[0].target == "sảnh hội"
    # The volume that is read again does not hold itself to its own old guess.
    assert _read_ahead(db, first, guess)[0].glossary[0].target == guess["target"]


def test_a_latin_name_out_of_a_japanese_volume_is_not_asked_about_again(tmp_path: Path) -> None:
    db, (_en, ja) = _series(tmp_path, "en", "ja", terms=[])
    reply = {"source": "VRMMO", "target": "game thực tế ảo"}
    bible, first = _read_ahead(db, ja, reply, terms=("VRMMO",))
    again, second = _read_ahead(db, ja, reply, terms=("VRMMO",))
    assert (len(first), second) == (1, [])
    assert again.glossary == bible.glossary


@pytest.mark.parametrize("lang", ["en", "ja"])
def test_a_series_of_one_language_is_asked_what_it_was_before(tmp_path: Path, lang: str) -> None:
    # A Latin name in a Japanese book (and the reverse) is no sign of another edition.
    known = [
        GlossaryEntry(source="VRMMO", target="game thực tế ảo"),
        GlossaryEntry(source="生徒会", target="Hội học sinh"),
    ]
    db, (_first, second) = _series(tmp_path, lang, lang, terms=known)
    _bible, asked = _read_ahead(db, second)
    assert "Known terms" not in asked[0] and "Hội học sinh" not in asked[0]


def test_a_linked_term_stays_linked_when_the_model_forgets_it() -> None:
    old = Bible(
        series="S",
        glossary=[
            GlossaryEntry(source="Student Council", aliases=["生徒会"], target="Hội học sinh"),
            GlossaryEntry(source="Committee", target="Ủy ban"),
        ],
    )
    new = Bible(
        series="S",
        glossary=[
            GlossaryEntry(source="生徒会", target="Ban cán sự"),
            # One name cannot belong to two terms: it stays with the first.
            GlossaryEntry(source="Committee", aliases=["生徒会"], target="Ủy ban"),
        ],
    )
    merged = merge_bibles(old, new, volume=2)
    assert merged.glossary == old.glossary


def test_a_confirmed_term_is_checked_under_its_japanese_name(tmp_path: Path) -> None:
    db, vol = _ja_volume(tmp_path)
    conn = connect(db)
    segs = repo.list_segments(conn, volume_id=vol)
    pub = next(s for s in segs if "魔法の書" in s.plain_text)
    term = GlossaryEntry(
        source="Tome of Magic", aliases=["魔法の書"], target="Ma Thư", status="confirmed"
    )
    save_bible(conn, repo.get_volume(conn, vol).series_id, Bible(series="J", glossary=[term]))
    assert lines_with(Bible(series="J", glossary=[term]), "term", term.source, segs) == [pub]
    found = []
    for text in ("Quán rượu thơm mùi bánh, trên kệ có cuốn “Ma Thư”.", "Quán rượu thơm mùi bánh."):
        repo.write_machine_translation(
            conn, segment_id=pub.id, text=text, origin="llm", model="m", cache_key=None
        )
        issues = run_qa(conn, vol, segment_ids=[pub.id])
        found.append([i.message for i in issues if i.code == "glossary"])
    conn.close()
    assert found == [[], ["Thiếu thuật ngữ đã chốt: Tome of Magic → Ma Thư"]]


def test_the_translator_sees_both_names_of_a_term() -> None:
    one = GlossaryEntry(source="Student Council", target="Hội học sinh", status="confirmed")
    both = one.model_copy(update={"aliases": ["生徒会"]})
    assert "Student Council → Hội học sinh" in render_glossary(Bible(series="S", glossary=[one]))
    assert "Student Council / 生徒会 → Hội học sinh" in render_glossary(
        Bible(series="S", glossary=[both])
    )
    rare = NounBank(dynamic_glossary=[both])
    assert "Student Council / 生徒会" in render_dynamic_context(rare, "生徒会の部屋だ。")
    assert "aliases" not in Bible(series="S", glossary=[one]).canonical_json()
    # Kept as is in English, which the Japanese name does not show.
    title = GlossaryEntry(source="Twin Star", aliases=["双星"], target="Twin Star")
    assert "双星 → Twin Star" in render_glossary(Bible(series="S", glossary=[title]))


def test_a_link_never_takes_the_word_translated_volumes_use() -> None:
    settled = GlossaryEntry(source="Student Council", target="Hội học sinh", status="confirmed")
    guess = GlossaryEntry(source="生徒会", target="Ban tự trị")
    link = GlossaryEntry(source="Student Council", aliases=["生徒会"], target="Hội học sinh")

    def after(lines: dict[str, NamedLines]) -> list[tuple[str, list[str], str]]:
        old, new = (Bible(series="S", glossary=g) for g in ([settled, guess], [link]))
        merged = merge_bibles(old, new, volume=3, lines=lines)
        return [(g.source, g.aliases, g.target) for g in merged.glossary]

    assert after({"生徒会": NamedLines(translated=frozenset({7}))}) == [
        ("Student Council", [], "Hội học sinh"),
        ("生徒会", [], "Ban tự trị"),
    ]
    # Only read so far: the guess gives way.
    assert after({}) == [("Student Council", ["生徒会"], "Hội học sinh")]


def test_reading_ahead_drops_a_word_for_i_an_older_notebook_holds(tmp_path: Path) -> None:
    db, (vol,) = _series(tmp_path, "ja", terms=[])
    people = [
        Character(id="haru", name="Haru", aliases=["ハル", "僕"]),
        # Typed by the reader: somebody known by that very word.
        Character(id="crow", name="Crow", aliases=["わらわ"], status="confirmed"),
    ]
    with open_db(db) as conn:
        series = repo.get_volume(conn, vol).series_id
        save_bible(conn, series, Bible(series="S", characters=people))
        conn.commit()
    after = _read_ahead(db, vol)[0]
    assert [c.aliases for c in after.characters[:2]] == [["ハル"], ["わらわ"]]
