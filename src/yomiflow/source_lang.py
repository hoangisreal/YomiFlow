"""The language a volume is translated from: English (the default) or Japanese (ADR-0018).

One volume has one source language, chosen at import: the EPUB's ``dc:language`` checked
against its text, or the user's ``--source-lang``. Segmentation depends on it (ruby, sentence
ends, token estimates), so it is fixed for the life of a volume; changing it means a reimport.
"""

from __future__ import annotations

import re
from typing import Literal

SourceLang = Literal["en", "ja"]
SOURCE_LANGS: tuple[SourceLang, ...] = ("en", "ja")
DEFAULT_LANG: SourceLang = "en"
# Store key: one ``event`` row per volume (no migration; ``repo._VOLUME_SELECT`` reads it).
EVENT_KIND = "source.lang"

# Kana and kanji: what a Japanese line is written in. The katakana middle dot (U+30FB) is left
# out: it also joins romanised names in a Vietnamese line ("Rin・Mizuki").
JA_SCRIPT_CLASS = (
    "\u3005\u3006\u303b"  # 々 〆 〻
    "\u3041-\u309f"  # hiragana
    "\u30a1-\u30fa\u30fc-\u30ff"  # katakana (incl. ー)
    "\u31f0-\u31ff"  # katakana phonetic extensions
    "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"  # kanji
    "\uff66-\uff9f"  # half-width katakana
)
JA_SCRIPT = re.compile(f"[{JA_SCRIPT_CLASS}]")
JA_RUN = re.compile(f"[{JA_SCRIPT_CLASS}]+")
_KANA = re.compile("[\u3041-\u309f\u30a1-\u30fa\u30fc-\u30ff\uff66-\uff9f]")

# Japanese prose is 30-60% kana; English never has any. A labelled book needs only a little
# (a real Japanese text), an unlabelled or mislabelled one (a TXT converted as "en") a lot.
KANA_SHARE_LABELLED = 0.02
KANA_SHARE_UNLABELLED = 0.2


def normalize(value: str | None) -> SourceLang | None:
    """``ja``, ``ja-JP``, ``jpn``, ``Japanese`` → "ja"; ``en…`` → "en"; anything else None."""
    if not value:
        return None
    primary = value.strip().lower().replace("_", "-").split("-")[0]
    if primary in {"ja", "jp", "jpn", "japanese"}:
        return "ja"
    if primary in {"en", "eng", "english"}:
        return "en"
    return None


def kana_share(text: str) -> float:
    """Share of kana among the letters of ``text`` (0 when it has none)."""
    letters = sum(1 for c in text if c.isalpha())
    if not letters:
        return 0.0
    return len(_KANA.findall(text)) / letters


def detect(label: str | None, sample: str) -> SourceLang:
    """The source language from the OPF label checked against a sample of the text.

    The label alone is not trusted: a TXT converted to EPUB is labelled "en" whatever it holds,
    and fan builds copy metadata from another edition.
    """
    share = kana_share(sample)
    if normalize(label) == "ja" and share >= KANA_SHARE_LABELLED:
        return "ja"
    return "ja" if share >= KANA_SHARE_UNLABELLED else "en"


def is_japanese(lang: str) -> bool:
    return lang == "ja"


RUBY_READING = re.compile(r"《[^》]*》|｜")


def strip_ruby(text: str) -> str:
    """``text`` with the ``｜base《reading》`` furigana marks dropped, keeping the base."""
    return RUBY_READING.sub("", text)
