"""Vietnamese terms of address: what may stand in an edge's self_term / other_term.

The translation prompt uses an edge as "A calls themself X and calls B Y", and QA checks quoted
speech against those words, so both must be Vietnamese pronouns or kinship/role terms. Names and
Japanese honorifics ("Aoyama-san", "Senpai") belong in ``Edge.call_name`` instead.
"""

from __future__ import annotations

import re
import unicodedata

ADDRESS_WORDS = frozenset(
    {
        # personal pronouns
        "tôi",
        "tớ",
        "mình",
        "ta",
        "tao",
        "mày",
        "cậu",
        "bạn",
        "ngươi",
        "người",
        "tui",
        "mi",
        "qua",
        "đằng",
        "ấy",
        "này",
        "đây",
        "đấy",
        "bổn",
        "trẫm",
        "khanh",
        "ngài",
        "nàng",
        "chàng",
        "hắn",
        "nó",
        "ả",
        "lão",
        "y",
        "thị",
        "bọn",
        "chúng",
        "các",
        "mấy",
        "quý",
        "cưng",
        "bé",
        "nhóc",
        "bồ",
        # kinship and role terms used as pronouns
        "em",
        "anh",
        "chị",
        "cô",
        "chú",
        "bác",
        "bố",
        "mẹ",
        "dì",
        "thím",
        "mợ",
        "dượng",
        "ông",
        "bà",
        "cụ",
        "thầy",
        "con",
        "cháu",
        "huynh",
        "đệ",
        "tỷ",
        "muội",
        "sư",
        "phụ",
        "tiểu",
        "thư",
        "nương",
        "tiền",
        "bối",
        "hậu",
        "hội",
        "trưởng",
        "chủ",
        "tịch",
        "đại",
        "nhân",
        "bệ",
        "hạ",
        "điện",
        "lớp",
        "phó",
        # honorifics Vietnamese LN translations keep as pronouns
        "senpai",
        "sensei",
        "kouhai",
        "onii-chan",
        "onee-chan",
        "onii-sama",
        "onee-sama",
    }
)
_SPLIT = re.compile(r"[\s/,;|]+")


def is_address_term(text: str) -> bool:
    """True when every word of ``text`` is a Vietnamese term of address (case-insensitive)."""
    words = [w for w in _SPLIT.split(text.strip().lower()) if w]
    return bool(words) and all(w in ADDRESS_WORDS for w in words)


# Two spellings of one syllable: the tone mark of oa, oe, uy on the last vowel or the one before.
_TONE_PLACES = {
    late: early
    for lates, earlies in (
        ("oà oá oả oã oạ", "òa óa ỏa õa ọa"),
        ("oè oé oẻ oẽ oẹ", "òe óe ỏe õe ọe"),
        ("uỳ uý uỷ uỹ uỵ", "ùy úy ủy ũy ụy"),
    )
    for late, early in zip(lates.split(), earlies.split(), strict=True)
}
# In "quỷ" the u belongs to the consonant: that spelling has no other.
_LATE_TONE = re.compile(rf"(?<!q)(?:{'|'.join(_TONE_PLACES)})")


def spelling_key(text: str) -> str:
    """``text`` for looking up a Vietnamese term: case, composed or not, and where a tone mark
    stands ("Thuỷ", "Thủy") make no difference. Not for showing."""
    low = unicodedata.normalize("NFC", text).lower()
    return _LATE_TONE.sub(lambda m: _TONE_PLACES[m.group()], low)
