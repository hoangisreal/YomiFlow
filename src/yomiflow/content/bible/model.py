"""Series bible: characters, directed address edges, glossary, POV; snapshots.

Edges are directed (A→B): how A refers to itself and to B when speaking to B. An edge may be
anchored at a position (volume, chapter, segment ordinal); the effective edge for a position is
the latest anchor at or before it, so a relationship change ("from chapter 3 they use tao/mày")
is just a second, later-anchored edge.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import Final, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from yomiflow.content.bible.xungho import (
    AddressStyle,
    Relation,
    Resolved,
    Rule,
    is_elder,
    known_gender,
    resolve,
)
from yomiflow.shared.source_lang import JA_SCRIPT, strip_ruby

logger = logging.getLogger(__name__)

Status = Literal["proposed", "confirmed", "pinned"]
# Where an unreviewed value came from: "" = Phase 1 or a person, "reference" = the Vietnamese
# translation the user supplied (ADR-0017). A rerun of Phase 1 does not replace such a value.
Origin = Literal["", "reference"]
Gender = Literal["male", "female", "unknown", "other"]
GROUP = "*group"
REFERENCE: Final = (
    "reference"  # ``Edge.terms_from`` / ``origin`` of values learnt from a translation
)

USER: Final = "user"  # ``Edge.terms_from`` of words a person wrote
# Words no guess of a model replaces, reviewed or not: it may only suggest others.
_OUTWEIGHS_A_GUESS = (REFERENCE, USER)


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Character(_Model):
    id: str
    code: str = ""
    name: str
    name_vi: str = ""
    aliases: list[str] = Field(default_factory=list)
    descriptor: str = ""
    gender: Gender = "unknown"
    narrator_self: str | None = None  # how they call themselves when narrating (tôi, tớ, ta…)
    ref_in_narration: str | None = None  # third-person reference in narration (cậu, cô, hắn…)
    notes: str = ""
    status: Status = "proposed"
    # Codes of characters merged into this one: stored utterance notes still use them.
    old_codes: list[str] = Field(default_factory=list)
    # Left out of the JSON while empty, so bibles saved before them keep their digest.
    origin: Origin = Field(default="", exclude_if=lambda v: v == "")
    evidence: list[str] = Field(default_factory=list, exclude_if=lambda v: not v)

    def names(self) -> list[str]:
        return [n for n in [self.name, *self.aliases] if n]


class Anchor(_Model):
    model_config = ConfigDict(frozen=True, extra="ignore")
    volume: int = 1
    chapter: int = 1
    segment: int = 1

    def key(self) -> tuple[int, int, int]:
        return (self.volume, self.chapter, self.segment)


class Edge(_Model):
    src: str
    dst: str  # character id or "*group"
    self_term: str  # Vietnamese term A uses for themself (see bible.terms)
    other_term: str  # Vietnamese term A uses for B in the second person
    call_name: str = ""  # name/honorific A calls B by ("Aoyama-san", "Senpai"), kept as is
    anchor: Anchor | None = None  # None = from the very beginning
    trigger: str = ""
    status: Status = "proposed"
    evidence: list[str] = Field(default_factory=list)
    source_volume: int | None = None
    # Facts the terms were derived from, and where they came from: "rule:<id>", "llm" or "user"
    # (ADR-0004). Left out of the JSON while empty, so bibles saved before these
    # fields keep their digest (stored scene turns are keyed on it).
    relation: Relation | None = Field(default=None, exclude_if=lambda v: v is None)
    terms_from: str = Field(default="", exclude_if=lambda v: v == "")
    # The model's own pair when a rule replaced it: switching the style to one with no rule
    # for this pair falls back to it without rerunning Phase 1.
    suggested: tuple[str, str] | None = Field(default=None, exclude_if=lambda v: v is None)
    # Why a person should look at this edge even though a rule chose its words (an honorific
    # that overrode the model's reading…), in plain Vietnamese; "" = nothing to doubt.
    doubt: str = Field(default="", exclude_if=lambda v: v == "")

    def pair(self) -> tuple[str, str]:
        return (self.src, self.dst)

    def anchor_key(self) -> tuple[int, int, int]:
        return self.anchor.key() if self.anchor else (0, 0, 0)


class GlossaryEntry(_Model):
    source: str
    target: str
    category: str = "term"
    status: Status = "proposed"
    note: str = ""
    # Its names in the series' other language ("生徒会" beside "Student Council", ADR-0018).
    aliases: list[str] = Field(default_factory=list, exclude_if=lambda v: not v)
    origin: Origin = Field(default="", exclude_if=lambda v: v == "")
    evidence: list[str] = Field(default_factory=list, exclude_if=lambda v: not v)

    def names(self) -> list[str]:
        return [n for n in [self.source, *self.aliases] if n.strip()]

    def says_something(self) -> bool:
        """Whether it tells the translator more than the source text does by itself."""
        same = self.target.casefold()
        return bool(self.target) and any(n.casefold() != same for n in self.names())


# Style examples go into every translate request's cached prefix: a few short passages.
MAX_STYLE_EXAMPLES = 5
MAX_EXAMPLE_CHARS = 1200


class StyleExample(_Model):
    """A short passage of the user's reference translation: English and how it was rendered."""

    source: str
    target: str
    chapter: int | None = None  # where it came from, for the reviewer


class ScenePov(_Model):
    volume: int
    chapter: int
    scene: int  # 0 = the whole chapter
    character: str
    status: Status = "proposed"  # confirmed = set by the reviewer; Phase 1 reruns keep it


class Bible(_Model):
    series: str
    style_notes: str = ""
    # Address-term convention; left out of the JSON while "modern" so old digests hold.
    address_style: AddressStyle = Field(default="modern", exclude_if=lambda v: v == "modern")
    # Translator's notes (ADR-0019): off by default and left out of the JSON while off, so the
    # digest, the system prompt and every cache key stay what they were before the option.
    translator_notes: bool = Field(default=False, exclude_if=lambda v: not v)
    characters: list[Character] = Field(default_factory=list)
    edges: list[Edge] = Field(default_factory=list)
    glossary: list[GlossaryEntry] = Field(default_factory=list)
    pov: list[ScenePov] = Field(default_factory=list)
    proposals: list[Edge] = Field(default_factory=list)  # suggestions that conflict with pins
    # Passages from the user's reference translation shown to the translator (ADR-0017).
    style_examples: list[StyleExample] = Field(default_factory=list, exclude_if=lambda v: not v)

    # ---------------------------------------------------------------- lookups
    def volumes_named(self) -> set[int]:
        """Every volume number an entry refers to."""
        edges = [*self.edges, *self.proposals]
        return (
            {e.anchor.volume for e in edges if e.anchor is not None}
            | {e.source_volume for e in edges if e.source_volume is not None}
            | {p.volume for p in self.pov}
        )

    def by_id(self, ref: str) -> Character | None:
        return next((c for c in self.characters if c.id == ref), None)

    def by_name(self, ref: str) -> Character | None:
        """Find by name or alias only. Use this to match *new* names: short codes would collide."""
        low = ref.strip().lower()
        return next((c for c in self.characters if low in (n.lower() for n in c.names())), None)

    def term(self, name: str) -> GlossaryEntry | None:
        """The glossary entry with this name, in either language."""
        key = name.strip().casefold()
        named = (g for g in self.glossary if key in (n.strip().casefold() for n in g.names()))
        return next(named, None)

    def character(self, ref: str) -> Character | None:
        """Find who a model means in a note: by code, id, name or alias. One person's code can be
        another's name (Yuki is ``yu`` beside a Yu), so what is written exactly like a code comes
        first, then an exact name; upper and lower case are ignored only when nothing fits."""
        exact, low = ref.strip(), ref.strip().lower()
        if not exact:
            return None
        for c in self.characters:  # nearly every note: worth not building the rest
            if c.code == exact:
                return c
        ways: tuple[Callable[[Character], bool], ...] = (
            lambda c: exact == c.id,
            lambda c: exact in c.names(),
            lambda c: low == c.code.lower(),
            lambda c: low == c.id.lower(),
            lambda c: low in (n.lower() for n in c.names()),
            lambda c: low in (o.lower() for o in c.old_codes),
        )
        return next((c for fits in ways for c in self.characters if fits(c)), None)

    def effective_edge(self, src: str, dst: str, at: tuple[int, int, int]) -> Edge | None:
        best: Edge | None = None
        start: tuple[int, ...] = ()  # sorts before every anchor
        for e in self.edges:
            # QA asks for each note of a book: no call for the many edges of other pairs.
            if e.src == src and e.dst == dst and start <= (key := e.anchor_key()) <= at:
                best, start = e, key
        return best

    def edges_for(
        self, ids: set[str], at: tuple[int, int, int], until: tuple[int, int, int]
    ) -> list[Edge]:
        """Edges among ``ids`` in force at ``at`` plus those that start before ``until``."""
        out: list[Edge] = []
        pairs = {e.pair() for e in self.edges if e.src in ids and (e.dst in ids or e.dst == GROUP)}
        for src, dst in sorted(pairs):
            current = self.effective_edge(src, dst, at)
            if current is not None:
                out.append(current)
            out.extend(
                e
                for e in self.edges
                if e.pair() == (src, dst) and at < e.anchor_key() <= until and e is not current
            )
        return out

    def narrator_at(self, volume: int, chapter: int) -> str | None:
        """Character id of the chapter's first-person narrator, if known.

        A reviewed entry wins; a reviewed entry with an empty character means "no narrator".
        """
        found = [p for p in self.pov if (p.volume, p.chapter, p.scene) == (volume, chapter, 0)]
        found.sort(key=lambda p: p.status != "confirmed")
        return (found[0].character or None) if found else None

    def present_characters(self, text: str) -> set[str]:
        low = text.lower()
        # Furigana marks split a name ("｜水《みず》｜城《き》"): match Japanese names bare.
        bare = strip_ruby(low)
        found: set[str] = set()
        for c in self.characters:
            for name in c.names():
                # Japanese runs words together: "水城" in "水城リンが" (ADR-0018).
                if (
                    name.lower() in bare
                    if JA_SCRIPT.search(name)
                    else re.search(rf"(?<!\w){re.escape(name.lower())}(?!\w)", low)
                ):
                    found.add(c.id)
                    break
        return found

    # ---------------------------------------------------------------- snapshots
    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )

    def digest(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()[:24]


def slugify(name: str) -> str:
    norm = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", norm.lower()).strip("-") or "x"


def free_id(bible: Bible, wanted: str, *, first: int = 2) -> str:
    """``wanted``, or with a number from ``first`` on when somebody has it: every name in kanji
    comes to the same id."""
    ref, n = wanted, first
    while bible.by_id(ref) is not None:
        ref, n = f"{wanted}-{n}", n + 1
    return ref


def assign_codes(bible: Bible) -> None:
    """Give every character a unique short code (2-3 letters) used in utterance notes."""
    used = {c.code for c in bible.characters if c.code}
    used |= {o for c in bible.characters for o in c.old_codes}  # never re-issue a merged code
    for c in bible.characters:
        if c.code:
            continue
        letters = re.sub(r"[^a-z]", "", slugify(c.name).replace("-", ""))
        words = [w for w in slugify(c.name).split("-") if w]
        # Yuki is not "yu" beside a Yu: a model writes one where it means the other.
        named = {n.lower() for o in bible.characters if o is not c for n in o.names()}
        candidates = []
        if len(words) >= 2:
            candidates.append(words[0][0] + words[1][0])
        candidates += [letters[:2], letters[0] + letters[-1:] if letters else "", letters[:3]]
        code = next((x for x in candidates if len(x) >= 2 and x not in used | named), "")
        n = 1
        while not code or code in used | named:
            code = f"{(letters or 'c')[:1]}{n}"
            n += 1
        c.code = code
        used.add(code)


def edge_key(e: Edge) -> str:
    """Stable identity of an edge across renders and API calls: pair and anchor."""
    return f"{e.src}>{e.dst}@" + ".".join(str(n) for n in e.anchor_key())


def derive_terms(bible: Bible, edge: Edge, rules: Sequence[Rule]) -> Resolved | None:
    """The rule-table pair for ``edge``'s relation and the two characters' genders, if any."""
    if edge.relation is None:
        return None
    a, b = bible.by_id(edge.src), bible.by_id(edge.dst)
    return resolve(
        edge.relation,
        a_gender=known_gender(a.gender, a.ref_in_narration) if a else "unknown",
        b_gender=known_gender(b.gender, b.ref_in_narration) if b else "unknown",
        rules=rules,
        style=bible.address_style,
        a_elder=is_elder(a.ref_in_narration if a else None),
        b_elder=is_elder(b.ref_in_narration if b else None),
    )


def take_rule(edge: Edge, ruled: Resolved) -> None:
    """Give ``edge`` the rule's words. ``suggested`` only ever holds the *model's* pair: words
    the model chose are kept there before the rule replaces them, so a later style or relation
    without a rule can go back to them."""
    if edge.terms_from == "llm" and edge.suggested is None:
        edge.suggested = (edge.self_term, edge.other_term)
    edge.self_term, edge.other_term = ruled.self_term, ruled.other_term
    edge.terms_from = f"rule:{ruled.rule_id}"


def rederive(bible: Bible, edge: Edge, rules: Sequence[Rule]) -> bool:
    """Words for a machine-decided edge under the bible's current style; True if they changed.

    A rule decides when one matches; otherwise the model's own pair (``suggested``, or the
    current words when the model chose them) and the edge is marked ``llm`` so the review list
    shows it. Words a person typed (``user`` or no source) are never touched.
    """
    if not (edge.terms_from.startswith("rule:") or edge.terms_from == "llm"):
        return False
    before = (edge.self_term, edge.other_term)
    if (ruled := derive_terms(bible, edge, rules)) is not None:
        take_rule(edge, ruled)
    else:
        if edge.suggested is not None:
            edge.self_term, edge.other_term = edge.suggested
        # A bible from before ``suggested`` keeps the old rule's words, but no rule of this
        # style decides them any more: label them so the pair goes to review.
        edge.terms_from = "llm"
    return (edge.self_term, edge.other_term) != before


def apply_style(bible: Bible, style: AddressStyle, rules: Sequence[Rule]) -> list[Edge]:
    """Switch the convention and re-derive every machine-decided edge; returns the edges (not
    proposals) whose words changed. Switching back restores the earlier words."""
    bible.address_style = style
    for proposal in bible.proposals:
        rederive(bible, proposal, rules)
    return [edge for edge in bible.edges if rederive(bible, edge, rules)]


def remap_volumes(bible: Bible, moves: Mapping[int, int], released: Collection[int] = ()) -> Bible:
    """A copy whose entries follow volumes to their new numbers (old number → new number).

    ``released``: numbers of volumes no longer in the series that now go to another one. What
    Phase 1 said about them must not pass for the newcomer's: narrators are dropped, and terms
    stay as the series' own, from no volume in particular. Their anchor is now a place in the
    newcomer and follows it; the newcomer's own terms win at the same place.
    """
    out = bible.model_copy(deep=True)
    # The later edge wins a tie (``effective_edge``).
    out.edges.sort(key=lambda e: e.source_volume not in released)
    for edge in [*out.edges, *out.proposals]:
        if edge.anchor is not None and edge.anchor.volume in moves:
            edge.anchor = edge.anchor.model_copy(update={"volume": moves[edge.anchor.volume]})
        if edge.source_volume in released:
            edge.source_volume = None
        elif edge.source_volume is not None:
            edge.source_volume = moves.get(edge.source_volume, edge.source_volume)
    out.pov = [p for p in out.pov if p.volume not in released]
    for pov in out.pov:
        pov.volume = moves.get(pov.volume, pov.volume)
    return out


def established_edges(bible: Bible, volume: int) -> list[str]:
    """Edges in force when ``volume`` starts, as reduce input lines (English canonical names).

    Reduce used to see only the current volume's maps, so volume 2 could flip a reviewed
    ``tớ/cậu`` to ``tôi/cậu``. Edges this volume itself produced are left out: a rerun
    replaces them anyway.
    """

    def name(ref: str) -> str:
        if ref == GROUP:
            return "*group"
        c = bible.by_id(ref)
        return c.name if c else ref

    start = (volume, 0, 0)
    lines = []
    for src, dst in sorted({e.pair() for e in bible.edges if e.source_volume != volume}):
        e = bible.effective_edge(src, dst, start)
        if e is None or e.source_volume == volume:
            continue
        call = f', calls "{e.call_name}"' if e.call_name else ""
        terms = f"{e.self_term}/{e.other_term}{call}"
        lines.append(f"- {name(src)} → {name(dst)}: {terms} [{e.status}]")
    return lines


def confirm_volume_edges(bible: Bible, volume: int) -> int:
    """The reviewer approved this volume's bible: its proposed edges become confirmed, so a
    later volume can only propose a change. The review also settles this volume's doubts, so
    a later volume's run does not stop on them again. Returns how many edges changed."""
    n = 0
    for e in bible.edges:
        if e.source_volume != volume or (e.status != "proposed" and not e.doubt):
            continue
        if e.status == "proposed":
            e.status = "confirmed"
        e.doubt = ""
        n += 1
    return n


def _same_person(bible: Bible, nc: Character) -> Character | None:
    """The character ``nc`` is, when a canonical name ties them: ``nc``'s name is one of theirs,
    or one of ``nc``'s aliases is their name. Two people sharing only a nickname (what a third
    person calls one of them) are not merged (ADR-0003)."""
    found = bible.by_name(nc.name)
    if found is not None:
        return found
    for alias in nc.aliases:
        found = bible.by_name(alias)
        if found is not None and found.name.strip().lower() == alias.strip().lower():
            return found
    return None


class NamedLines(NamedTuple):
    """How many lines hold a name."""

    translated: int = 0  # in the other volumes of the series, translated already
    here: int = 0  # in the volume just read


def _lines_with(names: Iterable[str], lines: Mapping[str, NamedLines]) -> NamedLines:
    counts = [lines.get(n.strip().lower(), NamedLines()) for n in names]
    return NamedLines(
        max((c.translated for c in counts), default=0), max((c.here for c in counts), default=0)
    )


def merge_bibles(
    old: Bible,
    new: Bible,
    *,
    volume: int,
    replace: bool = True,
    lines: Mapping[str, NamedLines] | None = None,
) -> Bible:
    """Merge a freshly reduced bible into the series bible.

    Pinned/confirmed characters and pinned edges are never overwritten: a conflicting new edge
    becomes a proposal. Both directions of an edge are kept independently.

    ``lines`` (by lower-cased name) keeps the words translated volumes use, reviewed or not: in
    automatic mode nobody reviews, and every volume used to rename the people and terms of those
    before it.
    """
    lines = lines or {}
    merged = old.model_copy(deep=True)
    # A rerun of Phase 1 for this volume replaces its earlier unreviewed output instead of
    # stacking edges with different anchors next to it; reviewed edges stay. A partial
    # run (a chapter map failed) does not replace: it would drop that chapter's edges.
    if replace:
        # Edges a person wrote, or learnt from their reference, are not this run's output.
        merged.edges = [
            e
            for e in merged.edges
            if not (
                e.source_volume == volume
                and e.status == "proposed"
                and e.terms_from not in _OUTWEIGHS_A_GUESS
            )
        ]
        merged.proposals = [
            p
            for p in merged.proposals
            if not (p.source_volume == volume and p.terms_from != REFERENCE)
        ]
    id_map: dict[str, str] = {}
    strangers: set[str] = set()
    for nc in new.characters:
        existing = _same_person(merged, nc)
        if existing is None:
            original_id = nc.id
            nc = nc.model_copy(deep=True)
            # A nickname someone else already answers to is ambiguous: keep it with them.
            shared = {a for a in nc.aliases if merged.by_name(a) is not None}
            if shared:
                logger.info("%s: aliases %s already name someone else; dropped", nc.name, shared)
                nc.aliases = [a for a in nc.aliases if a not in shared]
            nc.id = free_id(merged, nc.id, first=volume)
            # Codes of merged-away characters stay taken: old notes still use them.
            taken = {c.code for c in merged.characters} | {
                o for c in merged.characters for o in c.old_codes
            }
            taken |= {n.lower() for c in merged.characters for n in c.names()}  # see assign_codes
            nc.code = "" if nc.code in taken else nc.code
            merged.characters.append(nc)
            # Edges of `new` still use the original id: map it to the (possibly renamed) one.
            id_map[original_id] = nc.id
            continue
        id_map[nc.id] = existing.id
        used = _lines_with([*existing.names(), *nc.names()], lines)
        other_gender = "unknown" not in (nc.gender, existing.gender) and (
            nc.gender != existing.gender
        )
        if other_gender and used.translated >= max(used.here, 1):
            # A brother and a sister share a surname, or this volume misread the person. Either
            # way the one the series knows better stays, and so do their forms of address.
            logger.info("%s: read as %s in volume %d; left out", existing.name, nc.gender, volume)
            strangers.add(existing.id)
            continue
        # A name someone else already answers to stays with them: with both, their lines and pairs
        # would go to whoever comes first.
        ours = {a for a in nc.names() if merged.by_name(a) in (None, existing)}
        if dropped := set(nc.names()) - ours:
            logger.info("%s: %s already name someone else; dropped", existing.name, dropped)
        existing.aliases = sorted((set(existing.aliases) | ours) - {existing.name})
        if existing.status == "proposed":
            for field in ("name_vi", "descriptor", "narrator_self", "ref_in_narration"):
                value = getattr(nc, field)
                if (
                    field != "descriptor"
                    and used.translated
                    and not other_gender
                    and getattr(existing, field)
                ):
                    continue
                # A name taken from the user's reference translation beats the model's guess.
                if value and not (field == "name_vi" and existing.origin == REFERENCE):
                    setattr(existing, field, value)
            if nc.gender != "unknown":
                existing.gender = nc.gender
    assign_codes(merged)

    # In story order, whatever order the model listed them in: each is compared with the one in
    # force before it, and "back to the old words" would be dropped if the change came later.
    for ne in sorted(new.edges, key=Edge.anchor_key):
        edge = ne.model_copy(
            update={
                "src": id_map.get(ne.src, ne.src),
                "dst": id_map.get(ne.dst, ne.dst),
                "source_volume": volume,
            }
        )
        if edge.src in strangers or edge.dst in strangers:
            continue
        if edge.src == edge.dst:  # two names of one person
            continue
        current = merged.effective_edge(edge.src, edge.dst, edge.anchor_key())
        if current is None:
            merged.edges.append(edge)
        elif (current.self_term, current.other_term, current.call_name) == (
            edge.self_term,
            edge.other_term,
            edge.call_name,
        ):
            # Same terms AND same call name: nothing changed. Comparing pronouns alone dropped
            # every anchored change of name/honorific (measured: 0 of 16 anchors survived).
            current.evidence = list(dict.fromkeys(current.evidence + edge.evidence))[:6]
            # Same words, fresh facts: an unreviewed edge takes them (a bible from before
            # red-v3 would otherwise never get relations); a reviewed one keeps its own.
            if current.terms_from in _OUTWEIGHS_A_GUESS:
                # The words stay as theirs; the relation is still useful to the reviewer.
                current.relation = current.relation or edge.relation
            elif current.status == "proposed" and edge.relation is not None:
                current.relation, current.terms_from = edge.relation, edge.terms_from
                current.suggested = edge.suggested  # the model's pair travels with its facts
        elif current.status != "proposed" or current.terms_from in _OUTWEIGHS_A_GUESS:
            # A reviewed edge is the user's decision, as are words they wrote; those seen in their
            # reference translation are evidence a model's guess does not outweigh: only suggest.
            same = (volume, edge_key(edge))  # each try after a failed chapter suggests it again
            if any(
                p.terms_from == REFERENCE and (p.source_volume, edge_key(p)) == same
                for p in merged.proposals
            ):
                continue  # one suggestion is shown, and the reference's outweighs a guess
            merged.proposals = [
                p for p in merged.proposals if (p.source_volume, edge_key(p)) != same
            ]
            merged.proposals.append(edge)
        elif current.anchor_key() == edge.anchor_key():
            merged.edges[merged.edges.index(current)] = edge
        else:
            merged.edges.append(edge)

    for ng in new.glossary:
        cur_g = next((g for n in ng.names() if (g := merged.term(n)) is not None), None)
        if cur_g is None:
            if ng.target:
                merged.glossary.append(ng.model_copy(deep=True))
            continue
        # The volumes before this one were translated with the words it has: another name for it
        # does not change them.
        same_name = not ng.aliases and cur_g.source.casefold() == ng.source.casefold()
        used = _lines_with(cur_g.names(), lines)
        guess = cur_g.status == "proposed" and cur_g.origin != REFERENCE
        if same_name and guess and not (used.translated and cur_g.target):
            cur_g.target = ng.target
        for name in ng.names():
            other = merged.term(name)
            if other is not None and other is not cur_g:
                # Read before anything linked the two. A guess gives way to the entry it belongs
                # to; what a person or their translation settled stays an entry of its own.
                if other.status != "proposed" or other.origin == REFERENCE or other.aliases:
                    continue
                merged.glossary.remove(other)
            if other is not cur_g:
                cur_g.aliases.append(name)
    # A rerun replaces this volume's proposed narrators instead of stacking them; reviewed stay,
    # and so does the narrator of a chapter that a partial run could not read.
    told = {p.chapter for p in new.pov if p.volume == volume}
    merged.pov = [
        p
        for p in merged.pov
        if p.volume != volume or p.status != "proposed" or not (replace or p.chapter in told)
    ]
    reviewed = {(p.chapter, p.scene) for p in merged.pov if p.volume == volume}
    merged.pov.extend(
        p.model_copy(update={"character": id_map.get(p.character, p.character)})
        for p in new.pov
        if p.volume == volume and (p.chapter, p.scene) not in reviewed
    )
    return merged


def render_characters(bible: Bible) -> str:
    return "\n".join(_format_character_line(c) for c in bible.characters) or "- (chưa có)"


def render_glossary(bible: Bible) -> str:
    """Reviewed terms are binding; unreviewed ones are suggestions. Presenting every reduce
    guess as binding forced calques of ordinary nouns ("family restaurant" → "Nhà hàng gia
    đình"), and entries mapping a term to itself only cost tokens. Insertion order is kept
    stable so appending new terms never invalidates earlier prefix cache."""

    entries = [g for g in bible.glossary if g.says_something()]
    fixed = [g for g in entries if g.status != "proposed"]
    hints = [g for g in entries if g.status == "proposed"]
    out = [_format_glossary_line(g) for g in fixed]
    if hints:
        out.append("Gợi ý (dùng nếu tự nhiên trong câu, được diễn đạt khác):")
        out += [_format_glossary_line(g) for g in hints]
    return "\n".join(out) or "- (chưa có)"


def render_edges(bible: Bible, edges: list[Edge]) -> str:
    def who(ref: str) -> str:
        if ref == GROUP:
            return "*group"
        c = bible.by_id(ref)
        return c.code if c else ref

    lines = []
    for e in edges:
        since = (
            f" (từ chương {e.anchor.chapter} đoạn {e.anchor.segment}"
            + (f": {e.trigger}" if e.trigger else "")
            + ")"
            if e.anchor
            else ""
        )
        name = f"; gọi tên: {e.call_name}" if e.call_name else ""
        lines.append(f"- {who(e.src)}→{who(e.dst)}: {e.self_term} / {e.other_term}{name}{since}")
    return "\n".join(lines) or "- (chưa có)"


def bible_problems(bible: Bible) -> list[str]:
    """Structural faults a hand-written bible can have (an edited JSON, an API client).

    ``by_id``/``character`` return the first match, so a duplicate id or code silently sends
    one character's pronouns to another; an edge to an unknown id is never used.
    """
    problems: list[str] = []
    ids = [c.id for c in bible.characters]
    codes = [c.code.lower() for c in bible.characters if c.code]
    for label, values in (("id", ids), ("code", codes)):
        dup = sorted({v for v in values if values.count(v) > 1})
        if dup:
            problems.append(f"{label} trùng: {', '.join(dup)}")
    # Two sources spelled alike are an old fault that saving must not trip over; another name is
    # new, and one that belongs to two terms asks a line for both translations.
    for g in bible.glossary:
        for alias in g.aliases:
            if any(
                o is not g and alias.casefold() in map(str.casefold, o.names())
                for o in bible.glossary
            ):
                problems.append(f"tên {alias!r} thuộc hai thuật ngữ")
    known = set(ids)
    for e in [*bible.edges, *bible.proposals]:
        for ref in (e.src, e.dst):
            if ref not in known and ref != GROUP:
                problems.append(f"cạnh {e.src}→{e.dst}: không có nhân vật {ref!r}")
    for p in bible.pov:
        if p.character and p.character not in known:
            problems.append(f"người kể chương {p.chapter}: không có nhân vật {p.character!r}")
    if len(bible.style_examples) > MAX_STYLE_EXAMPLES:
        problems.append(f"quá {MAX_STYLE_EXAMPLES} đoạn văn mẫu")
    if any(
        len(x.source) > MAX_EXAMPLE_CHARS or len(x.target) > MAX_EXAMPLE_CHARS
        for x in bible.style_examples
    ):
        problems.append(f"đoạn văn mẫu dài quá {MAX_EXAMPLE_CHARS} ký tự")
    return problems


def changed_characters(old: Bible, new: Bible) -> set[str]:
    """Characters whose Vietnamese rendering or address edges changed (they need re-translation)."""
    changed: set[str] = set()
    before = {c.id: c for c in old.characters}
    for c in new.characters:
        o = before.get(c.id)
        # names(): a merge hands the survivor new aliases, so scenes naming them change hands
        if o is None or (o.name_vi, o.gender, o.narrator_self, o.ref_in_narration, o.names()) != (
            c.name_vi,
            c.gender,
            c.narrator_self,
            c.ref_in_narration,
            c.names(),
        ):
            changed.add(c.id)

    # call_name is part of the signature: render_edges sends it to the model ("gọi tên: …"),
    # so renaming "Senpai" to a given name leaves every translated scene on the old name.
    def sig(b: Bible) -> set[tuple[str, str, str, str, str, tuple[int, int, int]]]:
        return {
            (e.src, e.dst, e.self_term, e.other_term, e.call_name, e.anchor_key()) for e in b.edges
        }

    for src, dst, *_ in sig(old) ^ sig(new):
        changed.add(src)
        if dst != GROUP:
            changed.add(dst)

    # A new narrator changes every "I" of their chapters.
    def povs(b: Bible) -> set[tuple[int, int, int, str]]:
        return {(p.volume, p.chapter, p.scene, p.character) for p in b.pov}

    changed |= {who for *_, who in povs(old) ^ povs(new) if who}
    # Merged or deleted ids match no scene any more: only survivors can be re-translated.
    return {cid for cid in changed if new.by_id(cid) is not None}


def former_narrators(old: Bible, new: Bible, volume: int) -> dict[str, list[int]]:
    """Who told which chapters of ``volume`` before and no longer does. They are rarely named in
    their own chapters, so once ``new`` is saved nothing else leads to these."""
    told: dict[str, list[int]] = {}
    for chapter in sorted({p.chapter for p in old.pov if p.volume == volume}):
        who = old.narrator_at(volume, chapter)
        if who is not None and who != new.narrator_at(volume, chapter):
            told.setdefault(who, []).append(chapter)
    return told


# ------------------------------------------------------------------ Dynamic Noun Bank (NoBAT)
DEFAULT_CORE_CHARS = 20
DEFAULT_CORE_GLOSSARY = 60


class NounBank(BaseModel):
    """Split between Tier 1 core entries (cached) and Tier 3 secondary entries (matched per scene).

    Keeps the invariant system prefix compact on long series while ensuring rare characters and
    terms still reach the prompt whenever they appear in the current scene (NoBAT pattern).
    """

    core_characters: list[Character] = Field(default_factory=list)
    dynamic_characters: list[Character] = Field(default_factory=list)
    core_glossary: list[GlossaryEntry] = Field(default_factory=list)
    dynamic_glossary: list[GlossaryEntry] = Field(default_factory=list)


def _format_character_line(c: Character) -> str:
    name = c.name if not c.name_vi or c.name_vi == c.name else f"{c.name} → {c.name_vi}"
    aka = f" (còn gọi: {', '.join(c.aliases)})" if c.aliases else ""
    bits = [f"{c.code} | {name}{aka}", c.gender]
    if c.descriptor:
        bits.append(c.descriptor)
    if c.narrator_self:
        bits.append(f"khi kể chuyện xưng: {c.narrator_self}")
    if c.ref_in_narration:
        bits.append(f"lời kể gọi là: {c.ref_in_narration}")
    return "- " + " | ".join(bits)


def _format_glossary_line(g: GlossaryEntry) -> str:
    note = g.note.strip()
    return f"- {' / '.join(g.names())} → {g.target}" + (f" ({note})" if note else "")


def split_noun_bank(
    bible: Bible,
    *,
    core_chars: int = DEFAULT_CORE_CHARS,
    core_glossary: int = DEFAULT_CORE_GLOSSARY,
) -> NounBank:
    """Rank characters by edge/POV participation and keep confirmed glossary entries in core."""
    char_score: dict[str, int] = {c.id: 0 for c in bible.characters}
    for e in bible.edges:
        if e.src in char_score:
            char_score[e.src] += 2
        if e.dst in char_score:
            char_score[e.dst] += 2
    for p in bible.pov:
        if p.character in char_score:
            char_score[p.character] += 5
    # Stable tie-breaker: preserve original insertion order for equally scored entries.
    ranked_chars = sorted(
        enumerate(bible.characters),
        key=lambda pair: (-char_score.get(pair[1].id, 0), pair[0]),
    )
    core_c_ids = {c.id for _, c in ranked_chars[:core_chars]}
    entries = [g for g in bible.glossary if g.says_something()]
    fixed = [g for g in entries if g.status != "proposed"]
    proposed = [g for g in entries if g.status == "proposed"]
    ordered_g = fixed + proposed
    return NounBank(
        core_characters=[c for c in bible.characters if c.id in core_c_ids],
        dynamic_characters=[c for c in bible.characters if c.id not in core_c_ids],
        core_glossary=ordered_g[:core_glossary],
        dynamic_glossary=ordered_g[core_glossary:],
    )


def render_character_list(characters: list[Character]) -> str:
    return "\n".join(_format_character_line(c) for c in characters) or "- (chưa có)"


def render_glossary_list(entries: list[GlossaryEntry]) -> str:
    filtered = [g for g in entries if g.says_something()]
    fixed = [g for g in filtered if g.status != "proposed"]
    hints = [g for g in filtered if g.status == "proposed"]
    out = [_format_glossary_line(g) for g in fixed]
    if hints:
        out.append("Gợi ý (dùng nếu tự nhiên trong câu, được diễn đạt khác):")
        out += [_format_glossary_line(g) for g in hints]
    return "\n".join(out) or "- (chưa có)"


def _term_in_text(term: str, low: str, bare: str) -> bool:
    needle = term.lower()
    if JA_SCRIPT.search(term):
        return needle in bare
    return re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", low) is not None


def match_dynamic_characters(bank: NounBank, text: str) -> list[Character]:
    if not bank.dynamic_characters or not text:
        return []
    low = text.lower()
    bare = strip_ruby(low)
    hits: list[Character] = []
    for c in bank.dynamic_characters:
        if any(name and _term_in_text(name, low, bare) for name in c.names()):
            hits.append(c)
    return hits


def match_dynamic_glossary(bank: NounBank, text: str) -> list[GlossaryEntry]:
    if not bank.dynamic_glossary or not text:
        return []
    low = text.lower()
    bare = strip_ruby(low)
    return [g for g in bank.dynamic_glossary if any(_term_in_text(n, low, bare) for n in g.names())]


def render_dynamic_context(bank: NounBank, text: str) -> str:
    """Render secondary characters and glossary terms that actually appear in ``text``."""
    chars = match_dynamic_characters(bank, text)
    terms = match_dynamic_glossary(bank, text)
    parts: list[str] = []
    if chars:
        parts.append(
            "Nhân vật phụ xuất hiện:\n" + "\n".join(_format_character_line(c) for c in chars)
        )
    if terms:
        parts.append("Thuật ngữ xuất hiện:\n" + render_glossary_list(terms))
    return "\n".join(parts)
