"""Which series and volume a book belongs to, guessed from what it says and what is on the shelf.
Only a suggestion: the reader sees it before the import (ADR-0028)."""

import re
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from yomiflow.usecases.library.importing import (
    MAX_VOLUME,
    VOL_NUMBER,
    guess_volume_number,
    infer_series_name,
)

# "Lantern Days 3", "Lantern Days (3)": a bare number counts only when a series of that name is on
# the shelf; on its own it may be part of the title ("Area 51").
_BARE_NUMBER = re.compile(r"^(.*?)[\s,(\[]+0*([1-9]\d{0,2})[)\]]?$")


class Guess(NamedTuple):
    series: str
    known: bool  # a series on the shelf
    volume: int | None


def series_key(name: str) -> str:
    """What two spellings of one series share: letters and digits, without case, marks and
    punctuation ("Lantern Days!" and "lantern days")."""
    plain = unicodedata.normalize("NFKD", name).casefold().replace("đ", "d")
    return "".join(ch for ch in plain if ch.isalnum())


def before_number(title: str) -> str:
    """The part of a title before its volume number ("Lantern Days - Volume 5 (Premium)")."""
    m = VOL_NUMBER.search(title)
    return title[: m.start()].strip(" -\u2013\u2014:,([") if m else ""


def guess_place(
    title: str, file_name: str, collection: tuple[str, int] | None, shelf: Sequence[str]
) -> Guess:
    """``collection``: the series and place the book's own metadata names, when it does."""
    stem = Path(file_name).stem
    volume = guess_volume_number(title) or guess_volume_number(stem)
    named, place = collection or ("", 0)
    if volume is None and 1 <= place <= MAX_VOLUME:
        volume = place
    by_key = {key: name for name in reversed(shelf) if (key := series_key(name))}
    texts = [named, infer_series_name(title), before_number(title), title, before_number(stem)]
    for text in texts:
        if found := by_key.get(series_key(text)):
            return Guess(found, True, volume)
    for text in (title, stem.replace("_", " ")):
        m = _BARE_NUMBER.match(text.strip())
        if m and (found := by_key.get(series_key(m.group(1)))):
            return Guess(found, True, volume or int(m.group(2)))
    fresh = named.strip() or before_number(title) or infer_series_name(title)
    return Guess(fresh, False, volume)
