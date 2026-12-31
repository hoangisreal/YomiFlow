"""The chapters' facts gathered for the reduce call, and its answer turned into a notebook."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence

from yomiflow.content.bible.match import term_key
from yomiflow.content.bible.model import (
    GROUP,
    Anchor,
    Bible,
    Character,
    Edge,
    Gender,
    GlossaryEntry,
    assign_codes,
    free_id,
    slugify,
)
from yomiflow.content.bible.terms import is_address_term
from yomiflow.content.bible.xungho import (
    AddressStyle,
    Rule,
    load_rules,
)
from yomiflow.engines.prescan.cues import JA_SELF, address_shifts
from yomiflow.engines.prescan.edges import by_rule, edge_facts, edge_ok, elder_names, gender_by_name
from yomiflow.engines.prescan.schema import CastList, ChapterFacts, Reduced
from yomiflow.shared.source_lang import JA_SCRIPT

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------- helpers
def drop_self_words(bible: Bible, *, typed: Bible | None = None) -> None:
    """A word for "I" is nobody's nickname: with 僕 as one, they are in every chapter. Unless the
    reader's own entry in the notebook ``typed`` has it: somebody is known by that very word."""
    own = {
        c.id: set(c.aliases)
        for c in (typed.characters if typed is not None else [])
        if c.status != "proposed"
    }
    for person in bible.characters:
        mine = own.get(person.id, set())
        person.aliases = [
            a for a in person.aliases if a in mine or not JA_SELF.fullmatch(a.strip())
        ]


def check_reduced(reduced: Reduced, cast: CastList) -> None:
    """Refuse a reduce without characters for a book that has some.

    Every field has a default, so ``{}``, ``{"error": …}`` or the notebook wrapped in another key
    pass the schema as an empty notebook, and the whole volume would be translated with it. A
    book whose cast list is empty too may really have no named characters."""
    if any(c.name.strip() for c in reduced.characters):
        return
    if any(c.name.strip() for c in cast.characters):
        raise ValueError(
            'the top-level key "characters" is missing or empty, but the cast list names '
            'characters; "characters", "edges" and "glossary" must be top-level keys'
        )


# A cast this small may be only an unnamed narrator or a passer-by, whom reduce rightly drops.
TINY_CAST = 2


def no_characters_on_purpose(reduced: Reduced, cast: CastList) -> bool:
    """An explicit empty list (not a missing key) for a tiny cast, and no edges naming anyone."""
    named = sum(1 for c in cast.characters if c.name.strip())
    explicit = "characters" in reduced.model_fields_set and not reduced.characters
    return explicit and not reduced.edges and named <= TINY_CAST


def aggregate(
    cast: CastList,
    maps: dict[int, ChapterFacts],
    established: Sequence[str] = (),
    ja_cues: Sequence[str] = (),
    known_terms: Sequence[GlossaryEntry] = (),
) -> str:
    """Compact digest of all map results (plus what earlier volumes settled) for the reduce
    prompt."""
    pairs: dict[tuple[str, str], list[str]] = defaultdict(list)
    changes: list[str] = []
    terms: dict[str, str] = {}
    facts: dict[str, list[str]] = defaultdict(list)
    narrators: dict[int, str] = {}
    for ch_no, facts_ in sorted(maps.items()):
        if facts_.narrator:
            narrators[ch_no] = facts_.narrator
        for it in facts_.interactions:
            bucket = pairs[(it.speaker, it.addressee)]
            if len(bucket) < 5:
                bucket.append(
                    f'ch{ch_no}#{it.segment} [{it.tone}] {it.address} — "{it.quote[:120]}"'
                )
        changes += [f"ch{ch_no}#{c.segment}: {c.a}/{c.b}: {c.event}" for c in facts_.changes]
        for t in facts_.terms:
            terms.setdefault(t.term, f"{t.category}: {t.context[:80]}")
        for f in facts_.facts:
            if len(facts[f.character]) < 6 and f.fact not in facts[f.character]:
                facts[f.character].append(f.fact)
    out = ["# Cast"]
    out += [
        f"- {c.name} (aka {', '.join(c.aliases) or '-'}) {c.gender}: {c.descriptor}"
        for c in cast.characters
    ]
    out.append(f"# Narrator per chapter: {narrators or cast.narrator}")
    out.append("# Character facts")
    out += [f"- {who}: {'; '.join(fs)}" for who, fs in facts.items()]
    out.append("# Interactions (speaker → addressee)")
    for (sp, to), lines in sorted(pairs.items()):
        out.append(f"## {sp} → {to}")
        out += [f"  - {line}" for line in lines]
    out.append("# Relationship changes")
    out += [f"- {c}" for c in changes] or ["- none"]
    # Computed from the per-chapter address data above, not by a model: candidate anchors
    # (chapter#segment) for edges whose terms change mid-volume.
    out.append("# Detected address changes")
    out += [f"- {h}" for h in address_shifts(maps)] or ["- none"]
    out.append("# Terms")
    out += [f"- {t} ({info})" for t, info in terms.items()]
    if ja_cues:
        out.append("# Japanese address cues (counted by code from the original text)")
        out += list(ja_cues)
    if established:
        out.append("# Established edges (earlier volumes)")
        out += list(established)
    if known_terms:
        # The rule stands here and not in the system prompt, which a series of one language would
        # then pay for again. The checkpoint's key holds this text.
        out.append(KNOWN_TERMS_RULE)
        out += [f"- {g.source} → {g.target}" for g in known_terms]
    return "\n".join(out)


KNOWN_TERMS_RULE = """# Known terms (earlier volumes, read in another language)
When a term under "# Terms" is the same thing as one of these, its glossary entry has "source" as
written under "# Terms", "known": "<the name before the arrow, exactly>" and the same target.
Leave "known" out when unsure."""
MAX_KNOWN_TERMS = 400  # an imported term set can hold thousands


def terms_of_other_language(
    bible: Bible, lang: str, maps: Mapping[int, ChapterFacts]
) -> list[GlossaryEntry]:
    """Terms filed under a name of the series' other language. The question of a rerun must not
    change with its answer: one that was linked already is still listed, and one this volume uses
    itself never is ("VRMMO" out of a Japanese volume would count as English from then on)."""
    own = {t.term.strip().casefold() for facts in maps.values() for t in facts.terms}
    other = [
        g
        for g in bible.glossary
        if g.target
        and g.target.casefold() != g.source.casefold()
        and bool(JA_SCRIPT.search(g.source)) != (lang == "ja")
        and g.source.strip().casefold() not in own
    ]
    if len(other) > MAX_KNOWN_TERMS:
        other.sort(key=lambda g: g.status == "proposed")  # what a person reviewed goes first
    return other[:MAX_KNOWN_TERMS]


_GENDERS: dict[str, Gender] = {"male": "male", "female": "female", "other": "other"}
_GROUP_NAMES = frozenset({"*group", "group", "everyone", "all"})


def pair_lines(bible: Bible, maps: dict[int, ChapterFacts]) -> dict[str, int]:
    """Map interactions per ``src>dst`` (character ids): how much a pair talks, so the review
    list can put the pairs a reader meets most first. Capped per chapter by the map prompt, so
    it ranks pairs rather than counting lines."""
    counts: Counter[str] = Counter()
    for facts_ in maps.values():
        for it in facts_.interactions:
            a = bible.by_name(it.speaker) or bible.character(it.speaker)
            if it.addressee.strip().lower() in _GROUP_NAMES:
                dst: str | None = GROUP
            else:
                b = bible.by_name(it.addressee) or bible.character(it.addressee)
                dst = b.id if b else None
            if a is not None and dst is not None and a.id != dst:
                counts[f"{a.id}>{dst}"] += 1
    return dict(sorted(counts.items()))


def reduced_to_bible(
    reduced: Reduced,
    *,
    series: str,
    volume: int,
    rules: Sequence[Rule] | None = None,
    style: AddressStyle = "modern",
    known_terms: Sequence[GlossaryEntry] = (),
) -> Bible:
    """Bible from a reduce reply. An edge whose relation matches a rule gets the rule's terms
    (``terms_from = "rule:<id>"``, the model's own pair kept in ``suggested``); otherwise the
    model's suggestion (``"llm"``) if valid."""
    rules = load_rules() if rules is None else rules
    reduced = edge_facts(reduced)
    genders = gender_by_name(reduced)
    elders = elder_names(reduced)
    bible = Bible(series=series, address_style=style)
    for rc in reduced.characters:
        bible.characters.append(
            Character(
                id=free_id(bible, slugify(rc.name)),
                name=rc.name,
                name_vi=rc.name_vi or rc.name,
                aliases=[a for a in rc.aliases if a and a != rc.name],
                gender=_GENDERS.get(rc.gender.lower(), "unknown"),
                descriptor=rc.descriptor,
                narrator_self=rc.narrator_self or None,
                ref_in_narration=rc.ref_in_narration or None,
            )
        )
    assign_codes(bible)

    def who(ref: str) -> str | None:
        if ref.strip().lower() in _GROUP_NAMES:
            return GROUP
        c = bible.by_name(ref)
        return c.id if c else None

    seen_edges: set[tuple[str, str, int | None, int | None]] = set()
    for re_ in reduced.edges:
        src, dst = who(re_.src), who(re_.dst)
        if src is None or dst is None or src == GROUP:
            logger.info("dropping edge with unknown character: %s → %s", re_.src, re_.dst)
            continue
        call_name = re_.call_name.strip()
        terms_from = "llm"
        suggested: tuple[str, str] | None = None
        if (ruled := by_rule(re_, genders, rules, style, elders)) is not None:
            # A name the model put where a pronoun belongs is still how A calls B.
            if not call_name and re_.other_term and not is_address_term(re_.other_term):
                call_name = re_.other_term.strip()
            if re_.self_term and re_.other_term and edge_ok(re_):
                suggested = (re_.self_term.strip(), re_.other_term.strip())
            re_ = re_.model_copy(
                update={"self_term": ruled.self_term, "other_term": ruled.other_term}
            )
            terms_from = f"rule:{ruled.rule_id}"
        if not re_.self_term or not re_.other_term:
            logger.warning(
                "bỏ quan hệ xưng hô %s → %s: không có quy tắc và không có từ xưng hô",
                re_.src,
                re_.dst,
            )
            continue
        if not edge_ok(re_):
            # A name where a pronoun belongs would make the translator and QA wrong for the
            # whole pair; no edge is better than a wrong one (the reviewer can add it).
            logger.warning(
                "bỏ quan hệ xưng hô %s → %s: %r / %r không phải từ xưng hô tiếng Việt",
                re_.src,
                re_.dst,
                re_.self_term,
                re_.other_term,
            )
            continue
        key = (src, dst, re_.chapter, re_.segment)
        if key in seen_edges:  # the model sometimes repeats a pair; keep its first answer
            continue
        seen_edges.add(key)
        anchor = None
        if re_.chapter is not None and (re_.chapter > 1 or (re_.segment or 1) > 1):
            anchor = Anchor(volume=volume, chapter=re_.chapter, segment=re_.segment or 1)
        elif volume > 1:
            anchor = Anchor(volume=volume, chapter=1, segment=1)
        bible.edges.append(
            Edge(
                src=src,
                dst=dst,
                self_term=re_.self_term.strip(),
                other_term=re_.other_term.strip(),
                call_name=call_name,
                anchor=anchor,
                trigger=re_.trigger,
                evidence=re_.evidence[:3],
                source_volume=volume,
                relation=re_.relation.relation() if re_.relation else None,
                terms_from=terms_from,
                # Kept even when equal to the rule's pair: another style may have no rule for it.
                suggested=suggested,
                doubt=re_.doubt,
            )
        )
    # Only now: an edge may name the narrator by it. Kept, 僕 would find them in every chapter.
    drop_self_words(bible)
    shown = {term_key(g.source): g.source for g in known_terms}
    for g in reduced.glossary:
        source = g.source.strip()
        # Only a name from the list it was shown: an invented one would hide a new term. A reply
        # that files the term under that name itself means the same.
        known = shown.get(term_key(g.known)) or shown.get(term_key(source))
        if source and known:
            bible.glossary.append(
                GlossaryEntry(source=known, aliases=[source], target=g.target, category=g.category)
            )
        # An entry mapping a term to itself tells the translator nothing (50 of 130 measured).
        elif source and g.target and g.target.casefold() != source.casefold():
            bible.glossary.append(
                GlossaryEntry(source=source, target=g.target, category=g.category)
            )
    return bible
