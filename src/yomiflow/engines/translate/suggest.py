"""Suggest replacement rules and notebook terms from the reader's own hand edits.

A hand edit is a verdict on the model's text: when the reader changes "tiền bối" to "senpai" in a
dozen lines, the next volume will need the same fix again. Comparing what the model wrote with
what the reader kept, phrase by phrase, shows those repeated corrections so one click turns them
into a replacement rule (ADR-0014: machine text only, never a hand edit) or a notebook term.

Pure functions, no I/O and no model call: the caller (``services``) loads the lines. Free and
offline, so it can run every time the Tools page opens.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

from pydantic import BaseModel

from yomiflow.content.bible.model import GlossaryEntry
from yomiflow.engines.qa.leftovers import EN_STOPWORDS
from yomiflow.engines.qa.pronouns import CHECKED_KINSHIP, CHECKED_PRONOUNS
from yomiflow.engines.translate.rules import apply_rules
from yomiflow.infra.store.repo import RuleRow

# A placeholder tag is one token: a change must never split or move markup.
_TOKEN = re.compile(r"</?t\d+/?>|\w+|[^\w\s]")
_TAG = re.compile(r"</?t\d+/?>")
_WORD = re.compile(r"\w")
_WORDS = re.compile(r"\w+")
_EN_WORD = re.compile(r"\w+(?:['’-]\w+)*")
# Function words never make a notebook term on their own or at its edges ("the Guild").
_FUNCTION_WORDS = (
    "a an of to in on at by as or but if so be i me my he him his she her it its we us our they "
    "them their from into then than there here who do did does had been just no yes all out up s"
)
_STOPWORDS = EN_STOPWORDS | frozenset(_FUNCTION_WORDS.split())
# Words of a form of address: a change made only of these ("anh" → "cậu", "anh ấy" → "cậu ấy")
# is about who speaks to whom (the address rules), never the translation of an English term.
_ADDRESS_WORDS = (
    CHECKED_PRONOUNS
    | CHECKED_KINSHIP
    | frozenset(
        {
            "ấy",
            "hắn",
            "nó",
            "họ",
            "chúng",
            "chú",
            "bác",
            "dì",
            "dượng",
            "mợ",
            "cháu",
            "con",
            "ngài",
            "nàng",
            "chàng",
            "huynh",
            "đệ",
            "tỷ",
            "muội",
            "gã",
            "lão",
            "mụ",
            "ả",
            "y",
            "thằng",
            "đứa",
        }
    )
)

SNIPPET_CONTEXT = 30  # characters of the line shown on each side of a change
MAX_TERM_WORDS = 4  # longest English n-gram tried as the source of a notebook term
TERM_MIN_AGREEMENT = 0.8  # share of lines with the English term whose translation agrees


@dataclass(frozen=True, slots=True)
class EditedLine:
    """One hand-edited line: what the model wrote (and the reader saw) and what they kept."""

    segment_id: int
    volume_id: int
    source_key: str  # same source text = same edit (series overrides copy it to other lines)
    source: str  # English plain text
    machine: str
    edited: str


@dataclass(frozen=True, slots=True)
class MachineLine:
    """A line still holding machine text, which a new rule would rewrite."""

    segment_id: int
    source: str
    text: str


@dataclass(frozen=True, slots=True)
class PhraseChange:
    old: str
    new: str
    before: str  # snippet of the machine line around ``old``
    after: str  # snippet of the edited line around ``new``


class SuggestionExample(BaseModel):
    segment_id: int
    volume_id: int
    before: str
    after: str


class ProposedRule(BaseModel):
    """The replacement rule a suggestion becomes (fields of ``services.RuleInput``)."""

    pattern: str
    replacement: str
    is_regex: bool
    case_sensitive: bool


class Suggestion(BaseModel):
    old: str
    new: str
    count: int  # hand-edited lines (distinct source text) with this exact change
    also_changes: int  # unedited machine lines of the series the rule would also rewrite
    examples: list[SuggestionExample]
    rule: ProposedRule
    # English term the change translates, when every example's source clearly names one; then
    # the suggestion can also become a notebook entry (source_term → new).
    source_term: str | None = None


def tokens(text: str) -> list[re.Match[str]]:
    return list(_TOKEN.finditer(text))


def _is_word(tok: re.Match[str]) -> bool:
    return bool(_WORD.match(tok.group())) and not _TAG.fullmatch(tok.group())


def _snippet(text: str, start: int, end: int) -> str:
    lo, hi = max(0, start - SNIPPET_CONTEXT), min(len(text), end + SNIPPET_CONTEXT)
    # Cut at a space so a snippet never starts mid-syllable.
    if lo > 0 and (cut := text.find(" ", lo, start)) != -1:
        lo = cut + 1
    if hi < len(text) and (cut := text.rfind(" ", end, hi)) != -1:
        hi = cut
    body = _TAG.sub("", text[lo:hi]).strip()
    return ("…" if lo > 0 else "") + body + ("…" if hi < len(text) else "")


def _blocks(opcodes: Sequence[tuple[str, int, int, int, int]]) -> list[list[int]]:
    """Changed spans ``[i1, i2, j1, j2]``. A one-token equal run between a deletion and an
    insertion is a reworded phrase ("thủ lĩnh hội" → "hội trưởng" keeps "hội"), so the two
    sides join; two plain replacements around a word stay separate edits."""
    blocks: list[list[int]] = []
    kinds: list[str] = []
    gap: tuple[int, int] | None = None  # length of the equal run since the last block
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            gap = (i2 - i1, j2 - j1)
            continue
        if (
            blocks
            and gap == (1, 1)
            and "replace" not in (kinds[-1], tag)
            and blocks[-1][1] + 1 == i1
        ):
            blocks[-1][1], blocks[-1][3] = i2, j2
            kinds[-1] = "merged"
        else:
            blocks.append([i1, i2, j1, j2])
            kinds.append(tag)
        gap = None
    return blocks


def _only_punctuation_differs(old: str, new: str) -> bool:
    def letters(s: str) -> str:
        return "".join(ch for ch in s if ch.isalnum())

    return letters(old) == letters(new)


def phrase_changes(machine: str, edited: str, *, max_words: int = 6) -> list[PhraseChange]:
    """Word-level differences between a machine line and its hand edit, as replaced phrases.

    Vietnamese writes one syllable per space-separated token, so a term is usually several
    tokens; adjacent changed tokens form one phrase. A pure insertion or deletion takes the next
    (or previous) word as context, because a rule needs something to find and deleting a bare
    word everywhere would be reckless. Whitespace and punctuation-only changes, changes that
    touch markup, and rewrites longer than ``max_words`` words are left out.
    """
    a_text, b_text = unicodedata.normalize("NFC", machine), unicodedata.normalize("NFC", edited)
    ta, tb = tokens(a_text), tokens(b_text)
    matcher = SequenceMatcher(None, [t.group() for t in ta], [t.group() for t in tb], False)
    out: list[PhraseChange] = []
    for i1, i2, j1, j2 in _blocks(matcher.get_opcodes()):
        if i1 == i2 or j1 == j2:  # insertion or deletion: borrow an unchanged neighbour word
            if (
                i2 < len(ta)
                and j2 < len(tb)
                and _is_word(ta[i2])
                and ta[i2].group() == tb[j2].group()
            ):
                i2, j2 = i2 + 1, j2 + 1
            elif (
                i1 > 0
                and j1 > 0
                and _is_word(ta[i1 - 1])
                and ta[i1 - 1].group() == tb[j1 - 1].group()
            ):
                i1, j1 = i1 - 1, j1 - 1
            else:
                continue
        old_toks, new_toks = ta[i1:i2], tb[j1:j2]
        if any(_TAG.fullmatch(t.group()) for t in (*old_toks, *new_toks)):
            continue
        if sum(map(_is_word, old_toks)) > max_words or sum(map(_is_word, new_toks)) > max_words:
            continue
        old = a_text[old_toks[0].start() : old_toks[-1].end()]
        new = b_text[new_toks[0].start() : new_toks[-1].end()]
        if not any(map(_is_word, old_toks)) or _only_punctuation_differs(old, new):
            continue
        out.append(
            PhraseChange(
                old=old,
                new=new,
                before=_snippet(a_text, old_toks[0].start(), old_toks[-1].end()),
                after=_snippet(b_text, new_toks[0].start(), new_toks[-1].end()),
            )
        )
    return out


def _regex_literal(text: str) -> str:
    # re.escape also escapes spaces and letters' neighbours: readable in the rules list matters.
    return re.sub(r"([\\.^$*+?{}\[\]|()])", r"\\\1", text)


def proposed_rule(old: str, new: str) -> ProposedRule:
    """A case-sensitive whole-word rule: a plain substring rule "anh" → "cậu" would also hit
    "nhanh", and ignoring case would lowercase a capitalised "Tiền bối" into "senpai".

    When the new text keeps the old around it (an insertion: "Rin" → "chị Rin"), the rule skips
    places already written that way, or a line the model got right would become "chị chị Rin".
    """
    head = r"\b" if _WORD.match(old[0]) else ""
    tail = r"\b" if _WORD.match(old[-1]) else ""
    if old in new:
        at = new.index(old)
        before, after = new[:at], new[at + len(old) :]
        # Self-repeating insertion ("Rin" → "Rin Rin"): also guard the last copy's prefix so
        # the second word in an already-written "Rin Rin" is not expanded again.
        if new.count(old) > 1:
            last = new.rfind(old)
            before = before or new[:last]
            after = after or new[last + len(old) :]
        # Lookbehind needs a fixed width: an escaped literal is one.
        head = (f"(?<!{_regex_literal(before)})" if before else "") + head
        tail += f"(?!{_regex_literal(after)})" if after else ""
    return ProposedRule(
        pattern=head + _regex_literal(old) + tail,
        replacement=new.replace("\\", "\\\\"),
        is_regex=True,
        case_sensitive=True,
    )


def _covered_by_rules(old: str, new: str, rules: Sequence[RuleRow]) -> bool:
    """A rule already rewrites this phrase, or one the reader wrote targets it (even if off)."""
    proposed = proposed_rule(old, new).pattern
    if any(
        (not r.is_regex and r.pattern.casefold() == old.casefold())
        or (r.is_regex and r.pattern == proposed)
        for r in rules
    ):
        return True
    return apply_rules(old, old, rules)[0] != old


def _ngrams(source: str) -> set[str]:
    words = [w.casefold() for w in _EN_WORD.findall(source)]
    grams: set[str] = set()
    for n in range(1, MAX_TERM_WORDS + 1):
        for i in range(len(words) - n + 1):
            gram = words[i : i + n]
            if gram[0] in _STOPWORDS or gram[-1] in _STOPWORDS or gram[0].isdigit():
                continue
            grams.add(" ".join(gram))
    return grams


class _Corpus:
    """Lines indexed by word, so a suggestion only searches the lines holding all its words
    instead of every line of the series (tens of thousands) once per suggestion."""

    def __init__(self, texts: Sequence[str]) -> None:
        self.texts = texts
        self.index: dict[str, set[int]] = defaultdict(set)
        for i, text in enumerate(texts):
            for word in _WORDS.findall(text):
                self.index[word].add(i)

    def count(self, pattern: str, phrase: str) -> int:
        """Lines where ``pattern``, a whole-word pattern of ``phrase``, matches: only lines
        holding every word of ``phrase`` are searched."""
        compiled = re.compile(pattern)
        hits = set.intersection(*(self.index.get(w, set()) for w in _WORDS.findall(phrase)))
        return sum(1 for i in hits if compiled.search(self.texts[i]))


def _whole(text: str) -> str:
    """``text`` as a regex matching it as whole words (Unicode: "em" is not in "xem")."""
    head = r"(?<!\w)" if _WORD.match(text[0]) else ""
    tail = r"(?!\w)" if _WORD.match(text[-1]) else ""
    return head + re.escape(text) + tail


def _term_candidates(old: str, new: str, group: Sequence[EditedLine]) -> set[str]:
    """English n-grams in every example's source that could be what ``new`` translates.

    A word the hand edit carries over outside ``new`` (a name, "Kael") belongs to another part
    of the sentence, so n-grams with it are dropped: "Guild Master Kael" is not the term. A
    change of address ("anh" → "cậu") has no term: the source's shared word is then usually
    the person's name, and the notebook would translate that name as a pronoun.
    """
    words = old.casefold().split() + new.casefold().split()
    if all(w.strip(".,!?…") in _ADDRESS_WORDS for w in words):
        return set()
    common = set.intersection(*(_ngrams(e.source) for e in group))
    new_low = new.casefold()
    carried = {
        w.casefold()
        for e in group
        for w in _EN_WORD.findall(e.edited)
        if not re.search(rf"\b{re.escape(w.casefold())}\b", new_low)
    }
    return {g for g in common if not any(w in carried for w in g.split())}


def _gram_index(sources: Sequence[str], wanted: set[str]) -> dict[str, set[int]]:
    """For each wanted n-gram, the lines whose source has it (one pass over the series)."""
    firsts = {g.split(" ", 1)[0] for g in wanted}
    index: dict[str, set[int]] = defaultdict(set)
    for i, source in enumerate(sources):
        words = [w.casefold() for w in _EN_WORD.findall(source)]
        for at, word in enumerate(words):
            if word not in firsts:
                continue
            for n in range(1, MAX_TERM_WORDS + 1):
                gram = " ".join(words[at : at + n])
                if gram in wanted:
                    index[gram].add(i)
    return index


def _source_term(
    candidates: set[str], index: dict[str, set[int]], agree: set[int], source: str
) -> str | None:
    """The candidate n-gram whose lines translate it with the change's old or new text
    (``agree``, ≥ 80 %); None unless one clearly wins."""
    scored: list[tuple[float, int, str]] = []
    for gram in candidates:
        hits = index.get(gram)
        if not hits:
            continue
        ratio = len(hits & agree) / len(hits)
        if ratio >= TERM_MIN_AGREEMENT:
            scored.append((ratio, len(hits), gram))
    if not scored:
        return None
    best_ratio, best_support = max((r, n) for r, n, _ in scored)
    tied = sorted((g for r, n, g in scored if (r, n) == (best_ratio, best_support)), key=len)
    longest = tied[-1]
    # Shorter tied grams inside the longest are the same term seen partly; others are rivals.
    if any(f" {g} " not in f" {longest} " for g in tied[:-1]):
        return None
    # Keep the book's own spelling ("Guild Master"), not the casefolded key.
    words = longest.split()
    surface = re.compile(
        r"\b" + r"\W+".join(re.escape(w) for w in words) + r"\b", re.IGNORECASE
    ).search(source)
    return surface.group() if surface else longest


def suggest(
    edits: Sequence[EditedLine],
    machine: Sequence[MachineLine],
    *,
    rules: Sequence[RuleRow] = (),
    glossary: Sequence[GlossaryEntry] = (),
    dismissed: Collection[tuple[str, str]] = (),
    min_count: int = 2,
    max_examples: int = 3,
    max_words: int = 6,
    only: tuple[str, str] | None = None,
) -> list[Suggestion]:
    """Repeated (old → new) corrections in ``edits``, most frequent first.

    ``count`` is the number of distinct edited source lines with the change (a hand edit the
    series copied onto the same sentence elsewhere counts once). Changes already handled by a
    rule, a notebook entry translated as ``new``, or dismissed by the reader are left out.
    ``only`` computes just that one change (looking up the suggestion a click names).
    """
    seen_sources: set[str] = set()
    unique_edits: list[EditedLine] = []
    groups: dict[tuple[str, str], list[tuple[EditedLine, PhraseChange]]] = defaultdict(list)
    for edit in edits:
        if edit.source_key in seen_sources or edit.machine == edit.edited:
            continue
        seen_sources.add(edit.source_key)
        unique_edits.append(edit)
        once: set[tuple[str, str]] = set()
        for change in phrase_changes(edit.machine, edit.edited, max_words=max_words):
            key = (change.old, change.new)
            if key not in once and (only is None or key == only):
                once.add(key)
                groups[key].append((edit, change))

    targets = {g.target.strip().casefold() for g in glossary if g.target.strip()}
    blocked = set(dismissed)
    kept = [
        (old, new, members)
        for (old, new), members in groups.items()
        if len(members) >= min_count
        and (old, new) not in blocked
        and new.strip().casefold() not in targets
        and not _covered_by_rules(old, new, rules)
    ]
    if not kept:
        return []

    # Every count below is one regex pass over a joined corpus, never a loop over all lines
    # per suggestion: a long series has tens of thousands of lines.
    machine_text = _Corpus([m.text for m in machine])
    candidates = {
        (old, new): _term_candidates(old, new, [e for e, _ in members])
        if len(members) > 1
        else set()
        for old, new, members in kept
    }
    wanted = set().union(*candidates.values())
    index: dict[str, set[int]] = {}
    translated: list[str] = []
    if wanted:
        # Every distinct translated line (hand edit or machine text), for term agreement.
        index = _gram_index([e.source for e in unique_edits] + [m.source for m in machine], wanted)
        translated = [e.edited.casefold() for e in unique_edits] + [
            m.text.casefold() for m in machine
        ]

    out: list[Suggestion] = []
    for old, new, members in kept:
        rule = proposed_rule(old, new)
        term = None
        if grams := candidates[(old, new)]:
            low = (old.casefold(), new.casefold())
            either = re.compile("|".join(map(_whole, low)))
            # Only the lines of the candidate terms matter for their agreement.
            pool = set().union(*(index.get(g, set()) for g in grams))
            agree = {
                i
                for i in pool
                if any(w in translated[i] for w in low) and either.search(translated[i])
            }
            term = _source_term(grams, index, agree, members[0][0].source)
        out.append(
            Suggestion(
                old=old,
                new=new,
                count=len(members),
                also_changes=machine_text.count(rule.pattern, old),
                examples=[
                    SuggestionExample(
                        segment_id=e.segment_id,
                        volume_id=e.volume_id,
                        before=c.before,
                        after=c.after,
                    )
                    for e, c in members[:max_examples]
                ],
                rule=rule,
                source_term=term,
            )
        )
    out.sort(key=lambda s: (-s.count, -s.also_changes, s.old.casefold(), s.new))
    return out
