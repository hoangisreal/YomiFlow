"""Which series and volume a book belongs to, guessed from what it says and what is on the shelf.
Only a suggestion: the reader sees it before the import (ADR-0028)."""

import re
import unicodedata
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import NamedTuple

from yomiflow.usecases.library.importing import (
    MAX_VOLUME,
    VOL_NUMBER,
    guess_volume_number,
    infer_series_name,
)

_VOICING = "\u3099\u309a"  # the marks that tell ガ from カ: letters, not accents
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
    return "".join(ch for ch in plain if ch.isalnum() or ch in _VOICING)


def _exact(name: str) -> str:
    return " ".join(unicodedata.normalize("NFC", name).casefold().split())


def _finder(shelf: Sequence[str]) -> Callable[[Sequence[str]], str | None]:
    """Looks names up on the shelf: as they are written first, then by their key. A key that two
    series share ("Star Club!" and "Star Club!!") settles nothing."""
    exact = {_exact(name): name for name in shelf}
    by_key: dict[str, set[str]] = {}
    for name in shelf:
        by_key.setdefault(series_key(name), set()).add(name)

    def find(texts: Sequence[str]) -> str | None:
        for text in texts:
            if found := exact.get(_exact(text)):
                return found
        for text in texts:
            key = series_key(text)
            if key and len(names := by_key.get(key, set())) == 1:
                return next(iter(names))
        return None

    return find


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
    find = _finder(shelf)
    texts = [named, infer_series_name(title), before_number(title), title, before_number(stem)]
    if found := find(texts):
        return Guess(found, True, volume)
    for text in (title, stem.replace("_", " ")):
        m = _BARE_NUMBER.match(text.strip())
        if m and (found := find([m.group(1)])):
            return Guess(found, True, volume or int(m.group(2)))
    fresh = named.strip() or before_number(title) or infer_series_name(title)
    return Guess(fresh, False, volume)
