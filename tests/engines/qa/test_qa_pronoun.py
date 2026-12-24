"""Pronoun QA (ADR-0007): fewer false pronoun warnings, and address drift in pairs
the bible has no edge for (pronoun_flip)."""

import functools
from pathlib import Path

import pytest
from support.yf_helpers import fixture_volume

from yomiflow.content.bible.io import save_bible
from yomiflow.content.bible.model import Bible, Character, Edge, assign_codes
from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.qa.leftovers import is_echo, without_kept
from yomiflow.engines.qa.line_checks import called_words
from yomiflow.engines.qa.pronouns import forbidden_pronouns
from yomiflow.infra.store import repo


@pytest.mark.parametrize(
    ("utterance", "expected"),
    [
        # Measured on the agy v2 run (55 warnings, mostly these): "mình" = "our" after a
        # group noun, reflexive after a verb of placing; "bạn" = a friend.
        ("“Lớp mình có ba người thôi.”", []),
        ("“Trường mình cũng vậy.”", []),
        ("“Đội mình thua rồi.”", []),
        ("“Gia đình mình ở quê.”", []),
        ("“Đặt mình vào vị trí cậu ấy xem.”", []),
        ("“Bạn thuở nhỏ của tôi đấy.”", []),
        ("“Đám bạn cậu ồn quá.”", []),
        ("“Cậu bạn hôm qua đâu rồi?”", []),
        ("“Đi tìm bạn mới đi.”", []),
        ("“Hai đứa là bạn chung lớp.”", []),
        # Still real slips: the speaker's own "my"/"I" and "you".
        ("“Ý mình là thế.”", ["mình"]),
        ("“Mình đi trước nhé.”", ["mình"]),
        ("“Bạn tốt nhất đừng nói.”", ["bạn"]),
        ("“Bạn đi đâu đấy?”", ["bạn"]),
    ],
)
def test_fewer_false_pronoun_warnings(utterance: str, expected: list[str]) -> None:
    assert forbidden_pronouns(utterance, "tôi", "cậu") == expected


@pytest.mark.parametrize(
    ("utterance", "expected"),
    [
        # A user report (2026-12-13): "cái chị …" points at someone else, not the listener.
        ("“Cái chị đại học mà cậu kể là ai vậy?”", []),
        ("“Thế, cái anh hôm qua là ai?”", []),
        ("“Chị ơi, đợi đã!”", ["chị"]),  # still the listener
    ],
)
def test_a_classifier_marks_a_third_person(utterance: str, expected: list[str]) -> None:
    assert forbidden_pronouns(utterance, "tớ", "cậu") == expected


@pytest.mark.parametrize(
    ("en", "vi", "echo"),
    [
        # A user report (2026-12-13): lines that are only names, honorifics or a romaji title
        # are "the same as the source" and still translated.
        ("Ah, Hoshizora-senpai, is that you?", "A, Hoshizora-senpai đấy ạ?", False),
        ("Whoa, uh, Kiriha-chan...?", "Oa, ơ, Kiriha-chan…?", False),
        ("—mane-san. Amane-san?", "—mane-san. Amane-san?", False),
        ("Hoshi no Kanata wa Tooku", "Hoshi no Kanata wa Tooku", False),
        # Real echoes: English words left as they were ("and" should have become "và").
        ("Amane Kiriha and Rei Hoshizora", "Amane Kiriha and Rei Hoshizora", True),
        ("The morning was quiet in town.", "The morning was quiet in town.", True),
        ("Good morning, everybody!", "Good morning, everybody!", True),
        ("Hoshizora-senpai, wait for me!", "Hoshizora-senpai, wait for me!", True),
        # Capitalised English words are still English, not names.
        (
            "Chapter One: The Girl Who Lived Next Door",
            "Chapter One: The Girl Who Lived Next Door",
            True,
        ),
        # A French accent is not Vietnamese.
        ("We met at the café near the station.", "We met at the café near the station.", True),
    ],
)
def test_echo_ignores_names_honorifics_and_romaji(en: str, vi: str, echo: bool) -> None:
    assert is_echo(en, vi, {"amane", "kiriha", "rei", "hoshizora"}) is echo


def _speech_volume(
    tmp_path: Path, lines: tuple[str, str], edges: list[Edge], to: str = ""
) -> tuple[list[str], list[str]]:
    """Speech segments say ``lines[0]`` in the first half and ``lines[1]`` after; returns the
    messages of pronoun_flip and pronoun issues."""
    _db, conn, vol = fixture_volume(tmp_path)
    bible = Bible(
        series="S",
        characters=[Character(id="rin", name="Rin"), Character(id="tomo", name="Tomo")],
        edges=edges,
    )
    assign_codes(bible)
    save_bible(conn, 1, bible)
    rin, tomo = bible.characters[0].code, to or bible.characters[1].code
    segs = repo.list_segments(conn, volume_id=vol)
    spoken = [
        s for s in segs if any(u.kind == "speech" for u in repo.list_utterances(conn, [s.id]))
    ]
    assert len(spoken) >= 2
    for n, s in enumerate(segs):
        speech = [u for u in repo.list_utterances(conn, [s.id]) if u.kind == "speech"]
        if speech:
            line = lines[0] if spoken.index(s) < len(spoken) // 2 else lines[1]
            text = " ".join(line for _ in speech)
            notes = " ".join(f"⟦{s.ordinal}#{u.idx}|{rin}>{tomo}⟧" for u in speech)
        else:
            text, notes = f"Đoạn tường thuật {n}.", ""
        repo.write_machine_translation(
            conn, segment_id=s.id, text=text, origin="llm", model="m", cache_key=None, notes=notes
        )
    issues = run_qa(conn, vol)
    return (
        [i.message for i in issues if i.code == "pronoun_flip"],
        [i.message for i in issues if i.code == "pronoun"],
    )


def test_a_pair_without_an_edge_that_switches_address_is_flagged(tmp_path: Path) -> None:
    flips, _ = _speech_volume(tmp_path, ("“Tớ hỏi cậu đấy.”", "“Anh hỏi em đấy.”"), [])
    assert len(flips) == 1
    assert "cậu" in flips[0] and "anh" in flips[0] and "chưa ghi cặp xưng hô" in flips[0]


def test_kinship_words_of_one_pair_are_one_register(tmp_path: Path) -> None:
    # "em" to self and "anh" to the other belong together: not a switch.
    flips, _ = _speech_volume(tmp_path, ("“Em đi nhé.”", "“Anh chờ chút.”"), [])
    assert flips == []


def test_talking_to_a_group_is_not_a_switch(tmp_path: Path) -> None:
    # Real agy v2 run: the narrator says "em" to juniors and "cậu" to classmates, both "*group".
    flips, _ = _speech_volume(tmp_path, ("“Em hỏi đấy.”", "“Cậu hỏi đấy.”"), [], to="*group")
    assert flips == []


def test_pairs_with_an_edge_are_left_to_the_pronoun_check(tmp_path: Path) -> None:
    edge = Edge(src="rin", dst="tomo", self_term="tớ", other_term="cậu", status="confirmed")
    flips, pronoun = _speech_volume(tmp_path, ("“Tớ hỏi cậu đấy.”", "“Anh hỏi em đấy.”"), [edge])
    assert flips == [] and pronoun  # the existing check already names the slip


def test_a_kept_phrase_is_only_removed_as_a_whole_word() -> None:
    kept = ["Starlight Cafe", "Rei"]
    assert without_kept("Rei met Reiko at Starlight Cafe.", kept) == "met Reiko at ."
    assert without_kept("Nothing else.", ["the"]) == "Nothing else."


@pytest.mark.parametrize(
    ("said", "pair", "source", "bad"),
    [
        # Someone the line is about, with the listener and the speaker in the table's words.
        ("Cô lại quên chìa khóa rồi.", ("tớ", "cậu"), "She forgot her keys again.", []),
        ("Cậu đừng lo, cô không giận đâu.", ("tớ", "cậu"), "Don't worry, she isn't mad.", []),
        ("Là anh lớp trên dẫn em đi đấy.", ("chị", "em"), "He's the one who showed you.", []),
        ("Tớ gặp chị phó chủ tịch rồi.", ("tớ", "cậu"), "I met the vice president.", []),
        ("Sai rồi, cậu em.", ("chị", "em"), "Wrong, my boy.", []),
        ("Sao một cậu con trai như anh lại khóc?", ("em", "anh"), "Why would a boy cry?", []),
        # The word may stand for "you" or "I", which the line has in no other way: still a slip.
        ("Cô thấy cô ấy chưa?", ("tớ", "cậu"), "Did you see her?", ["cô"]),
        ("Anh sẽ đánh bại hắn.", ("tôi", "cậu"), "I'll beat him.", ["anh"]),
        ("Cô đi đâu đấy?", ("tớ", "cậu"), "Where are you going?", ["cô"]),
        # Each sentence is judged by its own original.
        ("Cảm ơn anh! Ông ấy tuyệt lắm.", ("tớ", "cậu"), "Thanks! He's great.", ["anh"]),
        ("Cảm ơn anh, ông ấy tuyệt lắm.", ("tớ", "cậu"), "Thanks! He's great.", ["anh"]),
        ("Anh nghe hắn đi.", ("tớ", "cậu"), "Just listen to him.", ["anh"]),
        ("Anh cứ nghe đi.", ("tớ", "cậu"), "Just listen to him.", ["anh"]),
        (
            "Tớ đã bảo cậu là anh ấy sẽ tới. Anh không nghe à?",
            ("tớ", "cậu"),
            "I told you he'd come. Didn't you listen?",
            ["anh"],
        ),
        # Calling the listener by the wrong word, beside a "he" or "she" said some other way.
        ("Cô ơi, đợi đã!", ("em", "thầy"), "Sensei, wait!", ["cô"]),
        ("Chào buổi sáng cô!", ("em", "thầy"), "Good morning, Sensei!", ["cô"]),
        ("Ông ấy nói sẽ đến mà, anh.", ("tớ", "cậu"), "He said he'd come.", ["anh"]),
        ("Hắn mất chìa khóa, nhớ không anh?", ("tớ", "cậu"), "He lost his keys, eh?", ["anh"]),
        ("Đừng nói nhé, cô.", ("tớ", "cậu"), "Don't tell her.", ["cô"]),
        # Quotes and commas do not make a sentence more on one side.
        (
            "‘Cô lại quên rồi. Cậu đến không?’",
            ("tớ", "cậu"),
            "‘She forgot again. Are you coming?’",
            [],
        ),
    ],
)
def test_someone_the_line_talks_about_is_not_the_listener(
    said: str, pair: tuple[str, str], source: str, bad: list[str]
) -> None:
    assert forbidden_pronouns(said, *pair, source) == bad


def test_a_speaker_may_turn_to_someone_else_by_name() -> None:
    bible = Bible(
        series="S",
        characters=[
            Character(id="a", code="an", name="Aki"),
            Character(id="b", code="bo", name="Botan"),
            Character(id="c", code="ch", name="Chika"),
        ],
        edges=[
            Edge(src="a", dst="b", self_term="tôi", other_term="bà"),
            Edge(src="a", dst="c", self_term="anh", other_term="em"),
        ],
    )
    at = (1, 1, 1)
    turned = functools.partial(called_words, bible, "a", "b", at)
    assert turned("Shut up. Oh, hey, Chika-chan!") == {1: {"anh", "em"}}
    assert turned("Chika! Watch out!") == {0: {"anh", "em"}}
    for talked_about in (
        "I saw Chika with you.",
        "My sister, Chika, told me about you.",
        "I went with Dora, Chika, and Emi.",
        "Who? Chika.",
        "Hey, Botan!",
    ):
        assert turned(talked_about) == {}
    # Only the sentence that calls her: the next one is to the listener again.
    said = "Chào em, Chika! Còn em thì sao?"
    source = "Hey, Chika! And how about you?"
    assert forbidden_pronouns(said, "tôi", "bà", source, turned(source)) == ["em"]
    # No telling which sentence calls her: then no word is excused.
    said = "Chào Chika! Botan, em đến không, anh đợi."
    source = "Hey, Chika! Botan, are you coming? I'll wait."
    assert forbidden_pronouns(said, "tôi", "bà", source, turned(source)) == ["em", "anh"]
