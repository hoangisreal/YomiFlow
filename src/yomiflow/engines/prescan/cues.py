"""Evidence about forms of address that code reads from the source, without the model."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from yomiflow.content.bible.xungho import (
    AGE_LABELS,
    BOND_LABELS,
)
from yomiflow.engines.prescan.chapter_map import QUOTED
from yomiflow.engines.prescan.schema import ChapterFacts, Interaction, Reduced, ReducedEdge
from yomiflow.shared.source_lang import strip_ruby


@dataclass(frozen=True, slots=True)
class _Cue:
    """An honorific that ends a call name and says the caller is on the lower side (vai dưới)."""

    pattern: re.Pattern[str]
    only: frozenset[str] | None  # bonds the cue applies to; None = all but ``skip``
    skip: frozenset[str] = frozenset()
    bond_from: frozenset[str] = frozenset()  # bonds that contradict the cue …
    bond_to: str = ""  # … and become this one
    gender: str = ""  # whom the word can name; a listener of the other gender is not meant


def _end(words: str, ja: str = "") -> re.Pattern[str]:
    # The honorific ends the call name: "Mori-senpai", "Senpai"; "Senpaiko" is a name.
    # Japanese script has no separator: "佐藤先輩" (a call name the model left unromanised).
    if ja:
        return re.compile(rf"(?:(?:^|[\s-])(?:{words})|(?:{ja}))$", re.IGNORECASE)
    return re.compile(rf"(?:^|[\s-])(?:{words})$", re.IGNORECASE)


_NOT_FAMILY_WORDS = frozenset({"parent_child", "teacher", "lovers", "master_servant"})

# First match wins, so the family words (onii-sama ends in -sama) come before the titles.
# Bare "-sama" is no cue at all: shop staff say it to customers (ADR-0004).
_CUES = (
    _Cue(
        _end(r"senpai|sempai", "先輩|せんぱい|センパイ"),
        None,
        skip=frozenset({"sibling", "parent_child", "teacher"}),
        bond_from=frozenset({"classmate"}),
        bond_to="senior_junior",
    ),
    # People also call an older neighbour onee-san: the age moves, the bond stays.
    _Cue(
        _end(
            r"o?nii(?:-?(?:chan|san|sama|tan))?|aniki|aniue|big (?:brother|bro)",
            "お?兄(?:ちゃん|さん|様|さま|貴|上)|お?(?:にい|にぃ)(?:ちゃん|さん|さま)",
        ),
        None,
        skip=_NOT_FAMILY_WORDS,
        gender="male",
    ),
    _Cue(
        _end(
            r"o?nee(?:-?(?:chan|san|sama|tan))?|aneki|aneue|big (?:sister|sis)",
            "お?姉(?:ちゃん|さん|様|さま|貴|上)|お?(?:ねえ|ねぇ)(?:ちゃん|さん|さま)",
        ),
        None,
        skip=_NOT_FAMILY_WORDS,
        gender="female",
    ),
    # A title only overrides a vague bond; friends calling each other "milady" in jest stay.
    _Cue(
        _end(
            r"my lord|milord|milady|my lady|your (?:highness|majesty|grace|excellency)"
            r"|young (?:master|lady|mistress)|ojou-?sama|bocchama|botchan|goshujin-?sama"
            r"|hime-?sama|ou-?sama|denka|heika",
            "お嬢(?:様|さま)|ご主人(?:様|さま)|旦那様|若様|坊ちゃま|坊っちゃん|姫様|王様|殿下|陛下",
        ),
        frozenset({"unknown", "stranger", "work", "master_servant"}),
        bond_from=frozenset({"unknown", "stranger", "work"}),
        bond_to="master_servant",
    ),
    # Doctors and authors are "sensei" too: the age moves, the bond stays.
    _Cue(_end(r"sensei", "先生"), None, skip=frozenset({"sibling", "parent_child", "lovers"})),
)


def _cue_for(call_name: str) -> _Cue | None:
    name = call_name.strip()
    return next((c for c in _CUES if c.pattern.search(name)), None) if name else None


def honorific_facts(reduced: Reduced) -> Reduced:
    """A calls B by a cue honorific → B is on the upper side: A→B ``younger``, B→A ``older``.

    The book's own word beats the model's reading: two flash reduces of one volume gave a pair
    ``senior_junior`` once and ``friend/same`` (→ tớ/cậu) once although he calls her
    "…-senpai". Honorifics are evidence, not law (ADR-0004), so each cue has a
    scope, and an edge the cue changed carries ``doubt`` and goes to the top of review. A pair
    calling each other by cues carries no signal, and neither does a family word of the other
    gender: "Onii-san" said to a little girl is what the speaker calls himself.
    """
    genders = {
        name.strip().lower(): c.gender for c in reduced.characters for name in (c.name, *c.aliases)
    }

    def pair(e: ReducedEdge) -> tuple[str, str]:
        return (e.src.strip().lower(), e.dst.strip().lower())

    lower: dict[tuple[str, str], tuple[_Cue, str]] = {}
    for e in reduced.edges:
        if (cue := _cue_for(e.call_name)) is not None:
            listener = genders.get(pair(e)[1])
            if cue.gender and listener in {"male", "female"} and listener != cue.gender:
                continue
            lower.setdefault(pair(e), (cue, e.call_name.strip()))
    lower = {(a, b): v for (a, b), v in lower.items() if (b, a) not in lower}
    if not lower:
        return reduced
    edges = []
    for e in reduced.edges:
        a, b = pair(e)
        hit = lower.get((a, b)) or lower.get((b, a))
        if hit is not None and e.relation is not None:
            cue, call = hit
            old = e.relation.relation()
            applies = old.bond in cue.only if cue.only is not None else old.bond not in cue.skip
            if applies:
                age = "younger" if (a, b) in lower else "older"
                bond = cue.bond_to if old.bond in cue.bond_from else old.bond
                if (bond, age) != (old.bond, old.age):
                    upper, under = (e.dst, e.src) if age == "younger" else (e.src, e.dst)
                    doubt = (
                        f"Kính ngữ “{call}”: {upper} ở vai trên {under}; model ghi "
                        f"“{BOND_LABELS[old.bond]} · {AGE_LABELS[old.age]}”"
                    )
                    rel = e.relation.model_copy(update={"bond": bond, "age": age})
                    e = e.model_copy(update={"relation": rel, "doubt": doubt})
        edges.append(e)
    return reduced.model_copy(update={"edges": edges})


MAX_SHIFT_HINTS = 40


def called_name(address: str) -> str | None:
    """The name/term used, from a map ``address`` such as "calls him 'Sensei', dry".

    The field is prose with tone and self-pronoun remarks; only the first quoted form says what
    is called. A bare short value ("Tomo-san") is taken as is; anything else is unusable.
    """
    text = " ".join(address.split())
    if m := QUOTED.search(text):
        return m.group(1).strip()
    return text if text and len(text.split()) <= 3 and "," not in text else None


def address_shifts(maps: dict[int, ChapterFacts]) -> list[str]:
    """Where a pair's way of addressing each other changes for good, as anchor hints.

    Per ordered pair, the chapter's most frequent called name is compared with the established
    one. A new name counts only if it is used again the next time the pair speaks (or it is the
    last time): one-off teasing must not move the anchor, and tone commentary is ignored.
    """
    per_pair: dict[tuple[str, str], list[tuple[int, int, str, str]]] = defaultdict(list)
    for ch_no, facts_ in sorted(maps.items()):
        by_pair: dict[tuple[str, str], list[tuple[Interaction, str]]] = defaultdict(list)
        for it in facts_.interactions:
            name = called_name(it.address)
            if it.speaker and it.addressee and name:
                by_pair[(it.speaker, it.addressee)].append((it, name))
        for pair, its in by_pair.items():
            counts = Counter(name.lower() for _it, name in its)
            top = counts.most_common(1)[0][0]
            first, shown = next((it, n) for it, n in its if n.lower() == top)
            per_pair[pair].append((ch_no, first.segment, top, shown))
    hints: list[str] = []
    for (src, dst), seq in sorted(per_pair.items()):
        # Compared with the established form, so returning after a one-off is not a change.
        cur_key, cur_shown = seq[0][2], seq[0][3]
        for i in range(1, len(seq)):
            ch_no, seg, key, shown = seq[i]
            lasting = i + 1 == len(seq) or seq[i + 1][2] == key
            if key != cur_key and lasting:
                hints.append(f'ch{ch_no}#{seg}: {src} → {dst} gọi "{shown}" (trước: "{cur_shown}")')
                cur_key, cur_shown = key, shown
    return hints[:MAX_SHIFT_HINTS]


# Counted from the original text for Japanese sources (ADR-0018): first-person pronouns and
# name suffixes in each mapped interaction's paragraph. 余, 我 and うち are left out: as parts of
# everyday words (余計, 我慢, うちの) they would be counted as pronouns.
JA_SELF = re.compile(
    r"俺|オレ|おれ|僕|ボク|ぼく|わたくし|私|わたし|あたし|アタシ|あたい|拙者|わし|儂|わらわ|妾|吾輩|わがはい|オイラ|おいら"
)
_JA_NAME_CHARS = "\u30a1-\u30fa\u30fc\u4e00-\u9fff\u3005"
_JA_BARE_CALL = re.compile(
    rf"(?<![{_JA_NAME_CHARS}])(?:先輩|せんぱい|センパイ|お兄ちゃん|お兄さん|お兄様|兄さん|兄貴|お姉ちゃん"
    r"|お姉さん|お姉様|姉さん|姉貴|お嬢様|ご主人様|旦那様|先生)"
)
_JA_SUFFIXED = re.compile(
    rf"(?<![{_JA_NAME_CHARS}])[{_JA_NAME_CHARS}]{{1,6}}"
    r"(?:さん|くん|君|ちゃん|先輩|せんぱい|様|さま|先生|殿|たん)"
)
_JA_DIALOGUE = re.compile(r"「([^」]*)」?")
MAX_JA_CUES_PER_PAIR = 4


def japanese_address_cues(
    maps: dict[int, ChapterFacts], lines: dict[tuple[int, int], str]
) -> list[str]:
    """Per speaker → addressee: the self pronouns and called forms found in the dialogue of
    the paragraphs the map cited for that pair (``lines``: (chapter, segment) → plain text).

    The map model names who speaks; the code counts the words, so a pair's "俺" or "先輩"
    reaches reduce even when the model's own address note left it out.
    """
    selfs: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    calls: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for ch_no, facts_ in maps.items():
        seen: set[tuple[str, str, int]] = set()
        for it in facts_.interactions:
            key = (it.speaker, it.addressee, it.segment)
            text = lines.get((ch_no, it.segment))
            if not it.speaker or not it.addressee or text is None or key in seen:
                continue
            seen.add(key)
            text = strip_ruby(text)
            speech = " ".join(_JA_DIALOGUE.findall(text)) or text
            pair = (it.speaker, it.addressee)
            selfs[pair].update(JA_SELF.findall(speech))
            taken: list[tuple[int, int]] = []
            for m in _JA_BARE_CALL.finditer(speech):
                calls[pair][m.group(0)] += 1
                taken.append(m.span())
            for m in _JA_SUFFIXED.finditer(speech):
                if not any(a < m.end() and m.start() < b for a, b in taken):
                    calls[pair][m.group(0)] += 1
    out: list[str] = []
    for pair in sorted(set(selfs) | set(calls)):
        parts = []
        if selfs[pair]:
            top = selfs[pair].most_common(MAX_JA_CUES_PER_PAIR)
            parts.append("tự xưng " + ", ".join(f"{w}×{n}" for w, n in top))
        if calls[pair]:
            top = calls[pair].most_common(MAX_JA_CUES_PER_PAIR)
            parts.append("gọi " + ", ".join(f"{w}×{n}" for w, n in top))
        if parts:
            out.append(f"- {pair[0]} → {pair[1]}: {'; '.join(parts)}")
    return out
