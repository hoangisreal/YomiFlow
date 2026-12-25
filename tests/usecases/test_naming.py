"""Which series and volume a book is guessed to belong to before it is imported."""

import pytest

from yomiflow.usecases.library.naming import Guess, guess_place, series_key

SHELF = ["Lantern Days!", "Đèn Biển", "Quiet Harbour"]


@pytest.mark.parametrize(
    ("title", "file", "collection", "guess"),
    [
        # A series on the shelf, however the book spells it.
        ("Lantern Days, Vol. 3", "a.epub", None, Guess("Lantern Days!", True, 3)),
        ("LANTERN DAYS - Volume 05 (Premium)", "a.epub", None, Guess("Lantern Days!", True, 5)),
        ("Lantern Days: Vol. 2: The Long Night", "x.epub", None, Guess("Lantern Days!", True, 2)),
        ("Den bien 4", "a.epub", None, Guess("Đèn Biển", True, 4)),
        ("Đèn biển tập 4", "a.epub", None, Guess("Đèn Biển", True, 4)),
        ("quiet_harbour_v07", "quiet_harbour_v07.txt", None, Guess("Quiet Harbour", True, 7)),
        ("Quiet Harbour 3", "a.epub", None, Guess("Quiet Harbour", True, 3)),
        ("Unknown", "Quiet Harbour (2).epub", None, Guess("Quiet Harbour", True, 2)),
        # The book's own metadata names its series.
        ("The Long Night", "a.epub", ("Lantern Days", 6), Guess("Lantern Days!", True, 6)),
        ("The Long Night", "a.epub", ("Other Days", 0), Guess("Other Days", False, None)),
        # Nothing known: what the title says, and a bare number stays part of it.
        ("Silver Fern - Volume 2 (Light Novel)", "a.epub", None, Guess("Silver Fern", False, 2)),
        ("Area 51", "a.epub", None, Guess("Area 51", False, None)),
        ("Lantern Days Gaiden", "a.epub", None, Guess("Lantern Days Gaiden", False, None)),
    ],
)
def test_guess_place(
    title: str, file: str, collection: tuple[str, int] | None, guess: Guess
) -> None:
    assert guess_place(title, file, collection, SHELF) == guess


def test_a_name_without_letters_matches_nothing() -> None:
    assert series_key("!!!") == ""
    assert guess_place("???", "???.epub", None, ["!!!"]).known is False


def test_series_that_differ_only_in_marks_are_told_apart() -> None:
    shelf = ["Star Club!", "Star Club!!", "C++", "C"]
    assert guess_place("Star Club!! Vol. 3", "a.epub", None, shelf) == Guess("Star Club!!", True, 3)
    assert guess_place("C Vol. 1", "a.epub", None, shelf) == Guess("C", True, 1)
    # Neither is meant for certain: the reader decides.
    assert guess_place("Star Club Vol. 3", "a.epub", None, shelf) == Guess("Star Club", False, 3)
    assert guess_place("バラの庭 #2", "a.epub", None, ["ハラの庭"]).known is False


def test_japanese_names_keep_their_letters() -> None:
    assert guess_place("灯台の日々 #2", "a.epub", None, ["灯台の日々"]) == Guess(
        "灯台の日々", True, 2
    )
