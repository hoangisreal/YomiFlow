"""Source text left in a translation: English or Japanese words, echoed lines, kept phrases."""

from __future__ import annotations

import re
from collections.abc import Collection
from difflib import SequenceMatcher

from yomiflow.content.bible.model import Bible
from yomiflow.shared.source_lang import JA_RUN, JA_SCRIPT

_TAGS = re.compile(r"<\s*/?\s*t\d+\s*/?\s*>")
WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?", re.UNICODE)


EN_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "you",
        "your",
        "is",
        "are",
        "was",
        "were",
        "what",
        "this",
        "that",
        "with",
        "have",
        "has",
        "for",
        "not",
        "but",
        "my",
        "me",
        "i'm",
        "it's",
        "don't",
        "can't",
        "of",
        "to",
        "in",
        "on",
        "he",
        "she",
        "they",
        "them",
        "their",
        "there",
        "here",
        "would",
        "could",
        "should",
    }
)
# Stopwords that are also everyday Vietnamese words: "nói to", "bản in", "quả me". On their own
# they are no evidence of English; they count only beside an unambiguous English stopword, since
# "english" is a refine regression code and a false hit refuses a good edit.
EN_VI_AMBIGUOUS = frozenset({"to", "in", "me", "on"})


# A translation this similar to its source was not really translated (the model echoed it).
# Similarity, not a stopword count: stopwords are only ~40-50% of an English line.
ECHO_RATIO, ECHO_MIN_CHARS = 0.8, 20
# A letter only Vietnamese uses: its presence means the line was (at least partly) translated.
# Letters only Vietnamese writes: é, à, ô… also appear in French or Spanish words ("café").
_VI_LETTER = re.compile("[ảạăằắẳẵặầấẩẫậẻẽẹềếểễệỉĩịỏọồốổỗộơờớởỡợủũụưừứửữựỳỷỹỵđ]", re.IGNORECASE)
_LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z'-]*")
_HONORIFIC = re.compile(r"-(?:san|chan|kun|sama|senpai|sensei|dono|nee|nii|tan)$", re.IGNORECASE)


JA_ECHO_SHARE = 0.5
# The model's furigana notation (``｜gốc《cách đọc》``) or JP brackets copied into the line.
_RUBY_MARK = re.compile(r"[｜《》「」『』]")


def japanese_leftovers(vi: str) -> list[str]:
    """Runs of kana/kanji (and furigana or Japanese bracket marks) left in a translation. Names
    do not count: a Vietnamese line writes them in Latin letters (phrases kept on purpose are
    removed first)."""
    runs = list(dict.fromkeys(JA_RUN.findall(vi)))
    marks = list(dict.fromkeys(_RUBY_MARK.findall(vi)))
    return runs + (["".join(marks)] if marks else [])


def is_japanese_echo(vi: str) -> bool:
    letters = sum(1 for c in vi if c.isalpha())
    return letters > 0 and len(JA_SCRIPT.findall(vi)) / letters >= JA_ECHO_SHARE


def plain(text: str) -> str:
    return " ".join(_TAGS.sub("", text).split())


def is_echo(en: str, vi: str, allowed: Collection[str] = frozenset()) -> bool:
    """True when ``vi`` is (nearly) the English source returned unchanged.

    "The same as the source" is not enough: a line of names ("Amane-san?"), a romaji title, or one
    that already reads Vietnamese ("…-senpai đấy ạ?") is translated as far as it can be. It is an
    echo only if English words are left once names, honorifics and short romaji words are set aside.
    """
    if len(en) < ECHO_MIN_CHARS or not vi or _VI_LETTER.search(vi):
        return False
    match = SequenceMatcher(None, en.lower(), vi.lower(), autojunk=False)
    # Cheap upper bounds first: ratio() is quadratic and QA calls this for every line.
    if (
        match.real_quick_ratio() < ECHO_RATIO
        or match.quick_ratio() < ECHO_RATIO
        or match.ratio() < ECHO_RATIO
    ):
        return False
    return any(
        len(w) >= 3
        # A capitalised word is a name or romaji, unless it is plain English ("The", "Who").
        and (not w[0].isupper() or w.lower() in EN_STOPWORDS)
        and not _HONORIFIC.search(w)
        and w.lower() not in allowed
        for w in _LATIN_WORD.findall(vi)
    )


def english_leftovers(vi: str, allowed: set[str]) -> list[str]:
    words = [w for w in WORD.findall(vi.lower()) if w not in allowed]
    hits = [w for w in words if w in EN_STOPWORDS]
    if all(w in EN_VI_AMBIGUOUS for w in hits):
        return []
    return hits


def allowed_words(bible: Bible) -> set[str]:
    """Words that are not "leftover English": character names and glossary targets."""
    allowed: set[str] = set()
    for c in bible.characters:
        for n in c.names():
            allowed |= set(n.lower().split())
    for g in bible.glossary:
        if g.category != KEEP_CATEGORY:  # kept phrases count whole (keep_phrases), not per word
            allowed |= set(g.target.lower().split())
    return allowed


# Glossary entries the user marked "always keep as is" from the issue list: source == target.
# They are removed as whole phrases before the English checks, so keeping "Good Night Club" does
# not make every other "good" or "night" in the book look translated.
KEEP_CATEGORY = "keep"


def keep_phrases(bible: Bible) -> list[str]:
    phrases = {n.strip() for g in bible.glossary if g.category == KEEP_CATEGORY for n in g.names()}
    return sorted((p for p in phrases if p), key=len, reverse=True)  # longest first


def without_kept(text: str, phrases: list[str]) -> str:
    low = text.lower()
    for p in phrases:
        if p.lower() not in low:
            continue
        # Whole words only: keeping "Rei" must not eat the start of "Reiko".
        text = re.sub(rf"(?<!\w){re.escape(p)}(?!\w)", " ", text, flags=re.IGNORECASE)
    return " ".join(text.split())
