"""One combined pass finds every glossary term / name, exactly like one search per term."""

import random
import time

import pytest

from yomiflow.content.bible.match import TermMatcher
from yomiflow.content.bible.model import (
    Bible,
    Character,
    GlossaryEntry,
    NounBank,
    match_dynamic_glossary,
)
from yomiflow.engines.qa.line_checks import term_pattern


def _naive(terms: list[str], text: str) -> set[str]:
    return {t.lower() for t in terms if t.strip() and term_pattern(t).search(text)}


def test_finds_nested_overlapping_and_case_blind_terms() -> None:
    terms = ["Sun", "Sun Festival", "Festival", "festival day", "Mr. Kei", "Kei", "-san", "C++"]
    m = TermMatcher(terms)
    text = "At the SUN FESTIVAL day, mr. kei-san wrote C++ but not Sunday or Keiko."
    assert m.found(text) == _naive(terms, text)
    assert m.found("Sunday Keiko") == set()
    assert m.found("") == set()


def test_matches_one_search_per_term_on_random_text() -> None:
    rng = random.Random(4)
    alphabet = "ab- .é'"
    terms = list(
        {"".join(rng.choice(alphabet) for _ in range(rng.randint(1, 4))) for _ in range(60)}
    )
    m = TermMatcher(terms)
    for _ in range(400):
        text = "".join(rng.choice(alphabet + "AB") for _ in range(rng.randint(0, 30)))
        assert m.found(text) == _naive(terms, text), (text, terms)


@pytest.mark.parametrize("terms", [[], ["", "  "]])
def test_no_terms_find_nothing(terms: list[str]) -> None:
    assert TermMatcher(terms).found("anything at all") == set()


def test_scales_to_a_large_notebook() -> None:
    # 300 terms x 12,000 lines took ~25 s with one regex per term.
    terms = [f"Term{i} Word" if i % 2 else f"Name{i}" for i in range(400)]
    m = TermMatcher(terms)
    line = "Some text with Name10 and Term11 Word, nothing else of note here at all. " * 2
    t = time.perf_counter()
    for _ in range(12_000):
        m.found(line)
    assert time.perf_counter() - t < 3.0
    assert m.found(line) == {"name10", "term11 word"}


def test_a_capital_dotted_i_is_found_like_the_per_term_search() -> None:
    # "İ".lower() is two characters: lower-casing before compiling lost the name.
    terms = ["İzmir", "Rin"]
    matcher = TermMatcher(terms)
    for text in ["İzmir and Rin", "izmir", "IZMIR", "nothing here"]:
        want = {t.lower() for t in terms if term_pattern(t).search(text)}
        assert matcher.found(text) == want, text
    assert "İzmir".lower() in matcher.found("İzmir")


def test_a_name_is_found_whichever_apostrophe_the_book_prints() -> None:
    assert TermMatcher(["Demon Lord's Castle"]).found("The Demon Lord’s castle!") == {
        "demon lord's castle"  # as the notebook spells it: lookups key on that
    }
    assert TermMatcher(["Demon Lord’s Castle"]).found("the demon lord's castle") == {
        "demon lord’s castle"
    }
    smith = Character(id="smith", name="Smith", aliases=["Rin's father"])
    castle = GlossaryEntry(source="Demon Lord's Castle", target="lâu đài Ma Vương")
    text = "Rin’s father saw the Demon Lord’s Castle."
    assert Bible(series="S", characters=[smith]).present_characters(text) == {"smith"}
    assert match_dynamic_glossary(NounBank(dynamic_glossary=[castle]), text) == [castle]
