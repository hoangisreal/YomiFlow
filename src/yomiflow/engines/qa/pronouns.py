"""Which forms of address a line may not use, and the word pairs that only look like one."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Collection, Mapping

from yomiflow.engines.qa.leftovers import WORD

# Personal pronouns checked against the effective edge.
CHECKED_PRONOUNS = frozenset(
    {"tôi", "tao", "tớ", "ta", "mày", "ngươi", "cậu", "bạn", "tui", "mình"}
)
# Kinship pronouns also checked when forbidden by the edge, with stricter noun/3rd-person guards
# so phrases like "anh ấy", "anh trai", "anh hùng", "tiếng Anh", "Anh Tanaka" do not false-positive.
CHECKED_KINSHIP = frozenset({"anh", "em", "chị", "cô", "ông", "bà"})
THIRD_PERSON_NEXT = frozenset({"ấy", "ta", "kia", "nọ", "đó", "nhóc", "bé", "chủ"})
PLURAL_PREV = frozenset(
    {"chúng", "các", "những", "bọn", "cô", "anh", "ông", "bà", "chị", "hắn", "người", "cậu", "hai"}
)
KINSHIP_PREV = PLURAL_PREV | frozenset(
    {
        "đàn",
        "thằng",
        "con",
        "chú",
        "lão",
        "tiểu",
        "đại",
        "nhị",
        "tam",
        "một",
        "ba",
        "mấy",
        "lũ",
        "tụi",
        "trẻ",
        "làm",
        "thầy",  # "thầy cô" = teachers
        "cái",  # "cái chị đại học đó" = that woman: someone else, not the listener
        "sô",  # "sô cô la"
    }
)
KINSHIP_NEXT = THIRD_PERSON_NEXT | frozenset(
    {
        "này",
        "trai",
        "gái",
        "ruột",
        "họ",
        "rể",
        "dâu",
        "chồng",
        "vợ",
        "cả",
        "út",
        "hai",
        "ba",
        "tư",
        "nhỏ",
        "chàng",
        "nàng",
        "em",
        "chị",
        "của",
        "nhà",
        "mình",
        "tôi",
        "tớ",
        "cậu",
        "nó",
        "hắn",
        "bạn",
        "anh",
        "cô",
        "ông",
        "bà",
        "chú",
        # "cô đơn", "cô giáo", "ông nội", "bà ngoại", "ông trời", "bà già"…: words, not "you".
        "đơn",
        "độc",
        "lập",
        "đọng",
        "đặc",
        "giáo",
        "nội",
        "ngoại",
        "trời",
        "già",
        "cụ",
        "tiên",
        "hoàng",
        "chủ",
        "y",  # "cô y tá"
        "con",  # "bà con" = neighbours/folks
        "lão",  # "ông lão", "bà lão": an old man or woman
    }
)
# Kinship word + a job is someone else too. Two words, since the first alone also starts verbs
# and adverbs said to the listener ("ông bác bỏ…", "cô nhân tiện…").
JOB_NEXT = frozenset(
    {
        ("bác", "sĩ"),
        ("bảo", "vệ"),
        ("cảnh", "sát"),
        ("giám", "đốc"),
        ("hàng", "xóm"),
        ("hiệu", "trưởng"),
        ("luật", "sư"),
        ("nhân", "viên"),
        ("quản", "gia"),
        ("quản", "lý"),
        ("thư", "ký"),
        ("tài", "xế"),
        ("thần", "tượng"),
        ("phó", "chủ"),
        ("chủ", "tịch"),
        ("hội", "trưởng"),
        ("đàn", "chị"),
    }
)
# "tự mình", "một mình", "tụi mình", "nghĩ mình", "giữ mình", "nhà mình", "lòng mình":
# reflexive, plural or possessive uses, not the speaker naming themself as "mình".
MINH_PREV = frozenset(
    {
        "tự",
        "một",
        "của",
        "chính",
        "bản",
        "chúng",
        "bọn",
        "tụi",
        "hai",
        "đứa",
        "thân",
        "riêng",
        "lấy",
        "lòng",
        "nhà",
        "giữ",
        "cho",
        "nghĩ",
        "quên",
        "liều",
        "về",
        # "đặt mình vào…" = put oneself in…
        "đặt",
        # "lớp mình", "trường mình", "gia đình mình": "our" after a group the listener shares,
        # natural even for a speaker who says "tôi" (agy v2 run). "ý mình", "tim mình" stay
        # flagged: that "mình" is the speaker alone.
        "lớp",
        "trường",
        "đội",
        "nhóm",
        "khối",
        "đình",
        "xóm",
        "quê",
        "clb",
        "bộ",
    }
)
ANH_COMPOUND_PREV = frozenset(
    {"tinh", "tuấn", "tiếng", "nước", "người", "môn", "chữ", "bản", "xứ", "vương"}
)
ANH_COMPOUND_NEXT = frozenset(
    {"hùng", "dũng", "tuấn", "tài", "minh", "hào", "kiệt", "linh", "quốc", "ngữ", "văn"}
)
# "là bạn", "làm bạn", "kết bạn", "không có bạn", "bạn của anh", "tình bạn": noun, not "you".
FRIEND_PREV = frozenset(
    {
        "là",
        "làm",
        "kết",
        "các",
        "những",
        "người",
        "bạn",
        "khối",
        "nhiều",
        "có",
        "không",
        "ông",
        "anh",
        "cô",
        "mấy",
        "ít",
        "chẳng",
        "một",
        "tình",
        "đứa",
        "vài",
        # "đám bạn", "cậu bạn" (that boy), "tìm bạn": a friend (agy v2 run)
        "đám",
        "cậu",
        "tụi",
        "bọn",
        "lũ",
        "nhóm",
        "tìm",
        "kiếm",
    }
)
FRIEND_NEXT = frozenset(
    {
        "bè",
        "thân",
        "học",
        "cùng",
        "gái",
        "trai",
        "đồng",
        "khác",
        "của",
        "cũ",
        "mình",
        "tôi",
        "anh",
        "em",
        "cậu",
        "tớ",
        "nữ",
        "nam",
        "thuở",  # "bạn thuở nhỏ" = childhood friend
        "chung",  # "bạn chung lớp"
    }
)


def _adjacent(text: str, a: re.Match[str], b: re.Match[str]) -> bool:
    """True when only whitespace separates two word tokens (no comma/period/quote between them)."""
    between = text[a.end() : b.start()]
    return not between or between.isspace()


# What the speaker says of themself alone, and what makes "mình"/"ta" mean "we", "oneself" or a
# person in general instead ("Don't be too hard on yourself" → "đừng tự làm khó mình quá").
_SPEAKER = re.compile(r"\b(?:I|I[’'](?:m|d|ll|ve)|[Mm]e|[Mm]y|[Mm]ine)\b")
_NOT_SPEAKER = re.compile(
    r"\b(?:we|us|ours?|we[’']\w+|let[’']s|(?!my)\w+sel(?:f|ves)|one[’']s|people)\b", re.IGNORECASE
)
_LISTENER = re.compile(r"\b(?:you|yours?|yoursel(?:f|ves)|you[’']\w+|ya)\b", re.IGNORECASE)
# Someone a sentence talks about, whom Vietnamese names with the same words: "Cô lại quên rồi"
# is "She forgot again", said of a teacher. Per kind of person: every mention in the original,
# those that are a subject, the words that may stand for them, and the words that can stand for
# nobody else and so take up a mention.
_TALKED_ABOUT = (
    (
        re.compile(r"\b(?:she|hers?|teacher|sensei)\b", re.IGNORECASE),
        re.compile(r"\b(?:she|teacher|sensei)\b", re.IGNORECASE),
        frozenset({"cô", "chị", "bà"}),
        re.compile(r"\b(?:(?:cô|chị|bà|cậu) (?:ấy|ta)|nó|ả|nàng|con bé|cô bé)\b", re.IGNORECASE),
    ),
    (
        re.compile(r"\b(?:he|him|his)\b", re.IGNORECASE),
        re.compile(r"\bhe\b", re.IGNORECASE),
        frozenset({"anh", "ông"}),
        re.compile(
            r"\b(?:(?:anh|ông|cậu) (?:ấy|ta)|nó|hắn|gã|lão|chàng|thằng bé|cậu bé)\b", re.IGNORECASE
        ),
    ),
)
_TITLE = re.compile(r"\b(Mr|Mrs|Ms|Dr|St)\.")
_SENTENCE = re.compile(r"[^.!?…]*\w[^.!?…]*[.!?…]*")  # a closing quote alone is none
# "Sensei, wait!", "Good morning, Sensei!": the listener, not someone talked about.
_CALLED_TEACHER = re.compile(
    r"(?:^|(?<=[,—]))\W*(?:teacher|sensei)(?=\W*(?:[,!?…—]|$))", re.IGNORECASE
)
# What a word of address stands before or after: "Cô ơi", "nhớ không anh?".
_CALL_NEXT = frozenset({"ơi", "ạ", "à", "này"})
_CALL_PREV = frozenset({"không", "chưa", "nhé", "nha", "nhỉ", "chứ", "đi", "hả", "mà", "thưa"})
_FRIEND = re.compile(r"\b(?:girl|boy)?friend\w*", re.IGNORECASE)
# Words quoted inside the speech are someone else's: ‘mỗi sáng thức dậy anh đều muốn thấy em’.
_QUOTED = re.compile(r"‘[^’]{3,400}?’(?!\w)")
_OUTER_QUOTES = re.compile(r"‘(.*)’", re.DOTALL)  # British books speak in these
# Words that open a clause: what follows is its subject, not what someone was called.
_OPENS_CLAUSE = frozenset({"nhưng", "thế", "nếu", "khi"})


def sentences(text: str) -> list[tuple[int, str]]:
    """(start, sentence) for each sentence of a speech."""
    text = _TITLE.sub(r"\1 ", text)
    return [(m.start(), m.group()) for m in _SENTENCE.finditer(text)]


def _is_call(prev: str, nxt: str) -> bool:
    """Whether the word between these calls the listener: "Cô ơi", "nhớ không anh?", "…, cô."."""
    return nxt in _CALL_NEXT or (not nxt and (not prev or prev in _CALL_PREV))


class _Others:
    """How often one sentence may use a word for someone other than its speaker and listener."""

    def __init__(self, said: str, source: str, mine: set[str], theirs: set[str], sure: bool):
        self._left: list[tuple[frozenset[str], int, bool]] = []
        words = {m.group(0).lower() for m in WORD.finditer(said)}
        # "I" and "you" of the original must be there by the table's own words: otherwise the
        # word may well stand for one of them.
        if _SPEAKER.search(source) and not mine & words:
            return
        if _LISTENER.search(source) and not (sure and theirs & words):
            return
        source = _CALLED_TEACHER.sub("", source)
        for mention, subject, forms, taken in _TALKED_ABOUT:
            count = len(mention.findall(source)) - len(taken.findall(said))
            self._left.append((forms, count, bool(subject.search(source))))

    def take(self, word: str, opens: bool) -> bool:
        """Whether ``word`` can be one of them; ``opens``: it is the sentence's first word, so
        "Anh nghe hắn đi" for "Just listen to him" is the listener."""
        for i, (forms, count, subject) in enumerate(self._left):
            if word in forms and count > 0 and (subject or not opens):
                self._left[i] = (forms, count - 1, subject)
                return True
        return False


def forbidden_pronouns(
    utterance: str,
    self_term: str,
    other_term: str,
    source: str | None = None,
    also: Mapping[int, Collection[str]] | None = None,
) -> list[str]:
    """Forms of address in ``utterance`` that its pair does not use.

    ``source``: the English words it translates. They settle what the Vietnamese leaves open:
    whether "mình"/"ta" is the speaker, whether "bạn" is a friend, and whether "cô" is a woman
    the line is about. ``also``: words for someone else it turns to, by the sentence of
    ``source`` that does.
    """
    mine, theirs = set(self_term.lower().split()), set(other_term.lower().split())
    allowed = mine | theirs
    starts: list[int] = []
    others: list[_Others] = []
    turned: list[set[str]] = []
    vague: set[str] = set()  # words that count only at the head of a clause, as its subject
    if source is not None:
        if outer := _OUTER_QUOTES.fullmatch(utterance.strip()):
            utterance = outer.group(1)
        utterance = _QUOTED.sub(lambda m: "," * len(m.group()), utterance)
        if not _SPEAKER.search(source):
            allowed |= {"mình", "ta"}
        elif _NOT_SPEAKER.search(source):
            vague |= {"mình", "ta"}
        if _FRIEND.search(source):
            vague.add("bạn")
        ours, original = sentences(utterance), sentences(source)
        if sure := len(ours) == len(original):
            pairs = [(vi, en) for (_, vi), (_, en) in zip(ours, original, strict=True)]
            turned = [set((also or {}).get(k, ())) for k in range(len(ours))]
        else:  # no telling which sentence is which: the speech counts as one
            pairs = [(utterance, source)]
            turned = [set()]
        starts = [at for at, _ in ours] if sure else [0]
        others = [_Others(vi, en, mine, theirs, sure) for vi, en in pairs]
    # Word boundaries also occur inside a hyphenated noun or a chant copied intact.
    # Mask just these occurrences so an actual "cô" or "ta" elsewhere is still checked.
    utterance = re.sub(r"\b(?:sô|sóc)-cô-la\b", lambda m: "…" * len(m[0]), utterance, flags=re.I)
    if source is not None and "-" in utterance:
        chant = re.compile(r"\bta(?:-\w+){2,}\b", re.I)
        copied = {word.lower() for word in chant.findall(source)}
        utterance = chant.sub(
            lambda m: "…" * len(m[0]) if m[0].lower() in copied else m[0], utterance
        )
    tokens = list(WORD.finditer(utterance))
    found: list[str] = []
    for i, m in enumerate(tokens):
        w = m.group(0).lower()
        if w in allowed or (w not in CHECKED_PRONOUNS and w not in CHECKED_KINSHIP):
            continue
        k = max(bisect_right(starts, m.start()) - 1, 0)
        if turned and w in turned[k]:
            continue
        prev_raw = (
            tokens[i - 1].group(0) if i > 0 and _adjacent(utterance, tokens[i - 1], m) else ""
        )
        nxt_raw = (
            tokens[i + 1].group(0)
            if i + 1 < len(tokens) and _adjacent(utterance, m, tokens[i + 1])
            else ""
        )
        prev, nxt = prev_raw.lower(), nxt_raw.lower()
        if w in vague and prev and prev not in _OPENS_CLAUSE:
            continue
        if w in CHECKED_KINSHIP:
            if prev in KINSHIP_PREV or nxt in KINSHIP_NEXT:
                continue
            if w == "anh" and prev == "hoa" and nxt == "đào":
                continue  # not "anh đào đất", where đào is a verb
            if w == "anh" and (prev in ANH_COMPOUND_PREV or nxt in ANH_COMPOUND_NEXT):
                continue
            if i + 2 < len(tokens) and (nxt, tokens[i + 2].group(0).lower()) in JOB_NEXT:
                continue
            if nxt_raw and nxt_raw[0].isupper():  # "Anh Tanaka", "Chị Yuki": 3rd-person title+name
                continue
            opens = i == 0 or tokens[i - 1].start() < (starts[k] if starts else 0)
            if others and not _is_call(prev, nxt) and others[k].take(w, opens):
                continue
            found.append(w)
            continue
        if nxt in THIRD_PERSON_NEXT and w != "ta":
            continue
        if w == "cậu" and (prev == "một" or nxt == "em"):  # "một cậu con trai", "cậu em"
            continue
        if w in {"ta", "tôi"} and prev in PLURAL_PREV:  # chúng ta, cô ta, chúng tôi…
            continue
        if w == "bạn" and (nxt in FRIEND_NEXT or prev in FRIEND_PREV):
            continue
        if w == "mình" and (prev in MINH_PREV or nxt == "mẩy"):
            continue
        # After the speaker already named themself by the table ("Tôi biết mình…"), "mình" is
        # reflexive. A real run flagged it, and the refine hint turned it into "Tôi biết tôi…".
        self_terms = set(self_term.lower().split())
        if w == "mình" and any(t.group(0).lower() in self_terms for t in tokens[:i]):
            continue
        found.append(w)
    return found
