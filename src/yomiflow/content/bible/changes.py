"""Changes to a notebook, one entry at a time: a person adds, edits or deletes one (ADR-0014).

Every way in gives the same list of :data:`NotebookChange` to :func:`apply_changes`, so an edit by
hand, a shared file and a model's proposal follow the same rules. Pure: nothing is stored here.
A field left out (``None``) keeps what the entry says; an empty text clears it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from yomiflow.content.bible.match import term_key
from yomiflow.content.bible.model import (
    GROUP,
    USER,
    Anchor,
    Bible,
    Character,
    Edge,
    Gender,
    GlossaryEntry,
    assign_codes,
    derive_terms,
    edge_key,
    free_id,
    slugify,
    take_rule,
)
from yomiflow.content.bible.terms import is_address_term
from yomiflow.content.bible.xungho import Relation, Rule
from yomiflow.shared.errors import coded

# Plain aliases: a ``type`` statement would put each under its own name into the OpenAPI schema.
Op = Literal["add", "edit", "delete"]
Name = Annotated[str, Field(max_length=200)]
MAX_NAMES: Final = 30  # of one entry, besides its main one
Names = Annotated[list[Name], Field(max_length=MAX_NAMES)]
Words = Annotated[str, Field(max_length=40)]
Text = Annotated[str, Field(max_length=2000)]
MAX_CHANGES: Final = 10_000  # all a shared notebook can hold (share.py), in one go


class _Change(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PersonChange(_Change):
    kind: Literal["person"] = "person"
    op: Op
    # Character.id; for a person of the same list, their name. Of a new one: the id to get.
    key: str = ""
    name: Name | None = None
    name_vi: Name | None = None
    aliases: Names | None = None
    gender: Gender | None = None
    descriptor: Text | None = None
    narrator_self: Words | None = None
    ref_in_narration: Words | None = None
    notes: Text | None = None


class PairChange(_Change):
    kind: Literal["pair"] = "pair"
    op: Op
    key: str = ""  # edge_key
    # Only for a new pair: a character's id or name, "*group" for the one spoken to.
    src: Name | None = None
    dst: Name | None = None
    self_term: Words | None = None
    other_term: Words | None = None
    call_name: Name | None = None
    relation: Relation | None = None
    # Where a new pair starts (left out: with this volume). An edit that names it changes that very
    # entry, also for the volumes before this one: how a shared notebook is taken over.
    start: Anchor | None = None


class TermChange(_Change):
    kind: Literal["term"] = "term"
    op: Op
    key: Name = ""  # any name of the entry
    source: Name | None = None
    target: Name | None = None
    aliases: Names | None = None
    category: Name | None = None
    note: Text | None = None


class StyleChange(_Change):
    kind: Literal["style"] = "style"
    text: Annotated[str, Field(max_length=8000)]


type NotebookChange = Annotated[
    PersonChange | PairChange | TermChange | StyleChange, Field(discriminator="kind")
]


class ChangeError(ValueError):
    """A change the notebook cannot take; nothing of its list is applied."""


def apply_changes(
    bible: Bible, changes: Sequence[NotebookChange], *, volume: int, rules: Sequence[Rule]
) -> Bible:
    """A copy of ``bible`` with ``changes`` made in order, as an edit of volume ``volume``.

    Raises :class:`ChangeError` at the first one that cannot be made. Whatever is added or edited
    counts as decided by a person, so reading ahead may only propose something else.
    """
    out = bible.model_copy(deep=True)
    for change in changes:
        apply_to(out, change, volume=volume, rules=rules)
    assign_codes(out)
    return out


def apply_to(bible: Bible, change: NotebookChange, *, volume: int, rules: Sequence[Rule]) -> None:
    """One change made in ``bible`` itself, which is left half changed when it is refused."""
    match change:
        case PersonChange():
            _change_person(bible, change)
        case PairChange():
            _change_pair(bible, change, volume, rules)
        case TermChange():
            _change_term(bible, change)
        case StyleChange():
            bible.style_notes = change.text.strip()


def from_volume_on(bible: Bible, edge: Edge, volume: int) -> Edge:
    """The edge to edit so that volumes before ``volume`` keep their words: ``edge`` itself, or a
    copy added to ``bible`` that starts with this volume.

    Raises :class:`ChangeError` for a pair whose words another one has replaced by then: the edit
    would change only the earlier volumes."""
    start = Anchor(volume=volume, chapter=1, segment=1)
    # Whatever volume it was read in: one of volume 1 counts from the start also as volume 2.
    if volume <= 1 or edge.anchor_key() >= start.key():
        return edge
    if bible.effective_edge(edge.src, edge.dst, start.key()) is not edge:
        raise coded(
            ChangeError(f"cặp {edge_key(edge)} chỉ còn dùng ở tập trước; mở tập đó để sửa"),
            "edge_past",
            volume=volume,
        )
    split = edge.model_copy(update={"anchor": start, "source_volume": volume}, deep=True)
    bible.edges.append(split)
    if edge.source_volume == volume:
        # Read here under an earlier number. What stays is for the volumes before: reading this one
        # ahead again must not take it away, nor its doubt stop this one.
        edge.source_volume, edge.doubt = None, ""
    return split


# ---------------------------------------------------------------------- people
def _change_person(bible: Bible, change: PersonChange) -> None:
    if change.op == "add":
        name = _named(change.name)
        person = Character(id=free_id(bible, slugify(change.key or name)), name=name)
        bible.characters.append(person)
    else:
        found = bible.by_id(change.key) or bible.by_name(change.key)
        if found is None:
            raise _missing("character", change.key)
        person = found
    if change.op == "delete":
        bible.characters.remove(person)
        bible.retired_codes += [c for c in (person.code, *person.old_codes) if c]
        for edges in (bible.edges, bible.proposals):
            edges[:] = [e for e in edges if person.id not in e.pair()]
        bible.pov = [p for p in bible.pov if p.character != person.id]
        return
    if change.name is not None:
        person.name = _named(change.name)
    if change.name is not None or change.aliases is not None:
        # Again without the main name, which may have been one of them until now.
        aliases = person.aliases if change.aliases is None else change.aliases
        person.aliases = _names(aliases, but=person.name)
        _only_owner(person, bible.characters)
    if change.name_vi is not None:
        person.name_vi = change.name_vi.strip()
    if change.gender is not None:
        person.gender = change.gender
    if change.descriptor is not None:
        person.descriptor = change.descriptor.strip()
    if change.narrator_self is not None:
        person.narrator_self = change.narrator_self.strip() or None
    if change.ref_in_narration is not None:
        person.ref_in_narration = change.ref_in_narration.strip() or None
    if change.notes is not None:
        person.notes = change.notes.strip()
    if person.status == "proposed":
        person.status = "confirmed"


# ----------------------------------------------------------------------- pairs
def _change_pair(bible: Bible, change: PairChange, volume: int, rules: Sequence[Rule]) -> None:
    if change.op == "add":
        edge = _new_pair(bible, change, volume)
    else:
        found = [e for e in bible.edges if edge_key(e) == change.key]
        if not found:
            raise coded(
                ChangeError(f"không có cặp xưng hô {change.key!r} trong sổ tay"),
                "edge_missing",
                key=change.key,
            )
        if change.op == "delete" and len({e.pair() for e in found}) == 1:
            # Of two under one key the last is in force, so that is the one the reader sees.
            bible.edges = [e for e in bible.edges if e is not found[-1]]
            # A suggestion was made against the pair that is gone.
            left = {e.pair() for e in bible.edges}
            gone = found[0].pair()
            bible.proposals = [p for p in bible.proposals if p.pair() != gone or gone in left]
            return
        if len(found) > 1:  # editing "the first" of two would be a guess
            raise coded(
                ChangeError(f"cặp xưng hô {change.key!r} bị trùng trong sổ tay"),
                "edge_duplicate",
                key=change.key,
            )
        edge = found[0]
    before = (edge.self_term, edge.other_term)
    words = (
        before[0] if change.self_term is None else change.self_term.strip().lower(),
        before[1] if change.other_term is None else change.other_term.strip().lower(),
    )
    # Words kept as they are stay valid: an older notebook may hold a name there.
    typed = tuple(map(str.lower, before)) != tuple(map(str.lower, words)) and any(words)
    settled = typed
    fresh = [w for w, was in zip(words, before, strict=True) if w.lower() != was.lower()]
    if typed and all(words) and not all(map(is_address_term, fresh)):
        shown = "/".join(words)
        raise coded(
            ChangeError(f"không phải từ xưng hô tiếng Việt: {shown}"),
            "address_words_invalid",
            words=shown,
        )
    cleared = not any(words)  # both: the rule table is to pick them
    given = typed or cleared or change.relation or change.call_name is not None
    if change.op == "edit" and given and change.start is None:
        edge = from_volume_on(bible, edge, volume)
    if change.call_name is not None:
        edge.call_name = change.call_name.strip()
    if change.relation is not None:
        edge.relation, edge.doubt = change.relation, ""
    if typed:
        edge.self_term, edge.other_term = words
        edge.terms_from = USER
    elif cleared or change.relation is not None:
        if (ruled := derive_terms(bible, edge, rules)) is not None:
            take_rule(edge, ruled)
            settled = True
        elif edge.terms_from.startswith("rule:"):
            edge.terms_from = "llm"  # the words are not the rule's any more: to be reviewed
    if (cleared and not settled) or not (edge.self_term and edge.other_term):
        raise coded(
            ChangeError("cặp xưng hô cần cả hai từ: tự xưng và gọi người kia"),
            "change_words_missing",
        )
    if settled:
        edge.status, edge.doubt = "pinned", ""
    elif edge.status == "proposed":
        edge.status = "confirmed"


def _new_pair(bible: Bible, change: PairChange, volume: int) -> Edge:
    src, dst = _person_id(bible, change.src), _person_id(bible, change.dst, group=True)
    if src == dst:
        raise coded(ChangeError("một cặp xưng hô cần hai người khác nhau"), "change_pair_self")
    first = Anchor(volume=1, chapter=1, segment=1)
    start = change.start or Anchor(volume=max(volume, 1), chapter=1, segment=1)
    anchor = None if start.key() <= first.key() else start
    edge = Edge(
        src=src, dst=dst, self_term="", other_term="", anchor=anchor, source_volume=start.volume
    )
    now = bible.effective_edge(src, dst, start.key())
    if change.start and now is not None and max(now.anchor_key(), first.key()) != start.key():
        now = None  # another stage of the same two people, asked for by name
    if now is not None:
        raise coded(
            ChangeError(f"sổ tay đã có cặp {edge_key(now)}; sửa cặp đó"),
            "change_pair_exists",
            key=edge_key(now),
        )
    bible.edges.append(edge)
    return edge


def _person_id(bible: Bible, ref: str | None, *, group: bool = False) -> str:
    wanted = _named(ref)
    if group and wanted == GROUP:
        return GROUP
    found = bible.by_id(wanted) or bible.by_name(wanted)
    if found is None:
        raise _missing("character", wanted)
    return found.id


# ----------------------------------------------------------------------- terms
def _change_term(bible: Bible, change: TermChange) -> None:
    if change.op == "add":
        entry = GlossaryEntry(source=_named(change.source), target="")
        bible.glossary.append(entry)
    else:
        # By the very spelling first: an older notebook may hold two that differ in case only.
        found = next((g for g in bible.glossary if g.source == change.key), None)
        found = found or bible.term(change.key)
        if found is None:
            raise _missing("term", change.key)
        entry = found
    if change.op == "delete":
        bible.glossary = [g for g in bible.glossary if g is not entry]
        return
    if change.source is not None:
        entry.source = _named(change.source)
    if change.source is not None or change.aliases is not None:
        aliases = entry.aliases if change.aliases is None else change.aliases
        entry.aliases = _names(aliases, but=entry.source)
        _only_owner(entry, bible.glossary)
    if change.target is not None or change.op == "add":
        entry.target = (change.target or "").strip()
        if not entry.target:
            raise coded(ChangeError("thuật ngữ cần có bản dịch"), "change_target_missing")
    if change.category is not None:
        entry.category = change.category.strip() or "term"
    if change.note is not None:
        entry.note = change.note.strip()
    if entry.status == "proposed":
        entry.status = "confirmed"


# --------------------------------------------------------------------- helpers
def _named(text: str | None) -> str:
    if text is None or not text.strip():
        raise coded(ChangeError("mục sổ tay cần có tên"), "change_name_missing")
    return text.strip()


def _names(names: Sequence[str], *, but: str) -> list[str]:
    """Trimmed, each once, without the main name."""
    out: list[str] = []
    for name in (n.strip() for n in names):
        if name and not _holds([but, *out], name):
            out.append(name)
    return out


def _holds(names: Sequence[str], name: str) -> bool:
    return term_key(name) in map(term_key, names)


def _only_owner[T: (Character, GlossaryEntry)](entry: T, entries: Sequence[T]) -> None:
    mine = {term_key(name): name for name in entry.names()}
    for other in entries:
        if other is not entry:
            for name in other.names():
                if (key := term_key(name)) in mine:
                    raise _taken(mine[key], other.names()[0])


def _taken(name: str, owner: str) -> ChangeError:
    return coded(
        ChangeError(f"“{name}” đã là tên của mục “{owner}”"),
        "change_name_taken",
        name=name,
        owner=owner,
    )


def _missing(kind: str, key: str) -> ChangeError:
    return coded(
        ChangeError(f"không có mục sổ tay {kind} {key!r}"),
        "notebook_entry_missing",
        kind=kind,
        key=key,
    )


def reshape_person(
    bible: Bible, source: str, target: str, *, split: bool
) -> tuple[Bible, list[str]]:
    """Preview a merge into target, or split the selected alias off into a new character."""
    out = bible.model_copy(deep=True)
    person = out.by_id(source)
    if person is None:
        raise _missing("character", source)
    if split:
        if target not in person.aliases:
            raise _missing("alias", target)
        person.aliases.remove(target)
        _change_person(out, PersonChange(op="add", name=target))
        assign_codes(out)
        return out, []
    kept = out.by_id(target)
    if kept is None or kept is person:
        raise _missing("character", target)
    out.characters.remove(person)
    kept.aliases = _names([*kept.aliases, *person.names()], but=kept.name)
    _only_owner(kept, out.characters)
    kept.old_codes = list(
        dict.fromkeys(c for c in [*kept.old_codes, person.code, *person.old_codes] if c)
    )
    if kept.status == "proposed":
        kept.status = "confirmed"
    for pov in out.pov:
        if pov.character == source:
            pov.character = target
    conflicts = []
    for edges in (out.proposals, out.edges):
        moving = [e for e in edges if source in e.pair()]
        edges[:] = [e for e in edges if source not in e.pair()]
        for e in moving:
            if e.src == source:
                e.src = target
            if e.dst == source:
                e.dst = target
            if e.src == e.dst:
                conflicts.append(f"{edge_key(e)}: {e.self_term}/{e.other_term}")
        moved = [e for e in moving if e.src != e.dst]
        if edges is out.proposals:
            edges.extend(moved)
            continue
        # Replay both histories in story order. At the same anchor prefer reviewed
        # rules, then the survivor. A later guess cannot supersede a reviewed rule.
        pairs = {e.pair() for e in moved}
        history = [e for e in edges if e.pair() in pairs] + moved
        edges[:] = [e for e in edges if e.pair() not in pairs]
        for e in sorted(history, key=lambda e: (e.anchor_key(), not e.settled())):
            current = out.effective_edge(e.src, e.dst, e.anchor_key())
            if current and (
                current.anchor_key() == e.anchor_key() or (current.settled() and not e.settled())
            ):
                conflicts.append(f"{edge_key(e)}: {e.self_term}/{e.other_term}")
                out.proposals.append(e)
            else:
                edges.append(e)
    return out, conflicts
