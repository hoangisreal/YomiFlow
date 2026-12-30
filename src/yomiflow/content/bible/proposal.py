"""Changes somebody proposes to a notebook, shown entry by entry before any is saved (ADR-0014)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from yomiflow.content.bible.changes import (
    ChangeError,
    NotebookChange,
    PairChange,
    PersonChange,
    StyleChange,
    TermChange,
    apply_to,
)
from yomiflow.content.bible.match import term_key
from yomiflow.content.bible.model import (
    GROUP,
    Anchor,
    Bible,
    Edge,
    GlossaryEntry,
    edge_key,
    free_id,
    slugify,
)
from yomiflow.content.bible.share import Kind, SharedEntry, SharedField
from yomiflow.content.bible.xungho import Rule
from yomiflow.shared.errors import Param, code_of, coded

_ORDER: Final = ("person", "pair", "term", "style")
_PERSON: Final = (
    "name",
    "name_vi",
    "gender",
    "narrator_self",
    "ref_in_narration",
    "descriptor",
    "notes",
)


def proposed_entries(
    bible: Bible, changes: Sequence[NotebookChange], *, volume: int, rules: Sequence[Rule]
) -> list[SharedEntry]:
    """What ``changes`` would do to ``bible`` in volume ``volume``, one entry for each person,
    pair or term. Whatever changes nothing is left out, so what was taken over is gone from the
    list. A model's mistakes are read as they were meant where that is plain: "add" for something
    the notebook has is an edit of it, and never takes a nickname away."""
    asked = _Asked(bible, volume)
    # People first: a pair may name one that is added further down.
    for change in sorted(changes, key=lambda c: _ORDER.index(c.kind)):
        asked.sort_in(change)
    out = [_entry(bible, a, asked.added, volume, rules) for a in asked.in_order()]
    return [e for e in out if e is not None]


class _Ask:
    """All that is asked for one person, pair, term or the style note."""

    def __init__(self, kind: Kind, ref: str, label: str) -> None:
        self.kind, self.ref, self.label = kind, ref, label
        self.changes: list[NotebookChange] = []
        self.needs: list[_Ask] = []  # the new people of a pair
        self.refused: ChangeError | None = None

    @property
    def key(self) -> str:
        return f"{self.kind} {self.ref}"


class _Asked:
    def __init__(self, bible: Bible, volume: int) -> None:
        self._bible, self._volume = bible, volume
        self._all: dict[str, _Ask] = {}
        self.added: dict[str, _Ask] = {}  # new people, by the id they get
        self._ids = bible.model_copy(update={"characters": list(bible.characters)})
        self._gone: set[str] = set()

    def in_order(self) -> list[_Ask]:
        # A person who goes takes their pairs along.
        kept = [
            a
            for a in self._all.values()
            if a.kind != "pair" or self._gone.isdisjoint(a.ref.split(">"))
        ]
        return sorted(kept, key=lambda a: _ORDER.index(a.kind))

    def sort_in(self, change: NotebookChange) -> None:
        match change:
            case PersonChange():
                self._person(change)
            case PairChange():
                self._pair(change)
            case TermChange():
                self._term(change)
            case StyleChange():
                self._ask("style", "", "").changes = [change]  # the last one stands

    def _ask(self, kind: Kind, ref: str, label: str) -> _Ask:
        ask = _Ask(kind, ref, label)
        return self._all.setdefault(ask.key, ask)

    def _refuse(self, kind: Kind, label: str) -> None:
        named = {"person": "character"}.get(kind, kind)
        self._ask(kind, f"? {label}", label).refused = coded(
            ChangeError(f"không có mục sổ tay {named} {label!r}"),
            "proposal_entry_missing",
            name=label,
        )

    def _known(self, ref: str) -> tuple[str, str] | None:
        """Id and name of a person here, or of one this list adds."""
        found = self._bible.by_id(ref) or self._bible.by_name(ref)
        if found is not None:
            return found.id, found.name
        for new_id, ask in self.added.items():
            if ref == new_id or term_key(ref) == term_key(ask.label):
                return new_id, ask.label
        return None

    def _person(self, change: PersonChange) -> None:
        name = (change.name or "").strip()
        # Renamed already, once the change was taken: by the new name.
        known = self._known(name if change.op == "add" else change.key) or self._known(name)
        if known is not None:
            if change.op == "add":
                here = self._bible.by_id(known[0])
                aliases = [*(here.aliases if here else []), *(change.aliases or [])]
                change = change.model_copy(
                    update={"op": "edit", "name": None, "aliases": aliases[:30] or None}
                )
            ask = self._ask("person", known[0], known[1])
            ask.changes.append(change.model_copy(update={"key": known[0]}))
            if change.op == "delete":
                self._gone.add(known[0])
        elif change.op == "add" and name:
            ref = free_id(self._ids, slugify(name))
            ask = self.added[ref] = self._ask("person", ref, name)
            ask.changes.append(change.model_copy(update={"key": ref}))
        elif change.op != "delete":  # nobody to delete: nothing to do
            self._refuse("person", name or change.key)

    def _pair(self, change: PairChange) -> None:
        # What a model may say is the words; a relation and a start are for the reader's own hand.
        change = change.model_copy(update={"start": None, "relation": None})
        if change.op == "add":
            ends = [
                (GROUP, GROUP) if ref == GROUP and n else self._known(ref or "")
                for n, ref in enumerate((change.src, change.dst))
            ]
            src, dst = ends
            if src is None or dst is None:
                self._refuse("pair", f"{change.src or '?'} → {change.dst or '?'}")
                return
            now = self._bible.effective_edge(src[0], dst[0], (self._volume, 1, 1))
            if now is not None:
                change = change.model_copy(
                    update={"op": "edit", "key": edge_key(now), "src": None, "dst": None}
                )
            else:
                change = change.model_copy(update={"src": src[0], "dst": dst[0]})
        else:
            edge = next((e for e in self._bible.edges if edge_key(e) == change.key), None)
            if edge is None:
                if change.op == "edit":
                    self._refuse("pair", change.key)
                return
            src, dst = (self._known(edge.src) or (edge.src,) * 2, (edge.dst, edge.dst))
            dst = self._known(edge.dst) or dst
        ask = self._ask("pair", f"{src[0]}>{dst[0]}", f"{src[1]} → {dst[1]}")
        ask.changes.append(change)
        ask.needs = [self.added[ref] for ref in (src[0], dst[0]) if ref in self.added]

    def _term(self, change: TermChange) -> None:
        change = change.model_copy(update={"category": None})
        name = ((change.source or "") if change.op == "add" else change.key).strip()
        found = self._bible.term(name) or self._bible.term(change.source or "")
        if found is not None:
            if change.op == "add":
                aliases = [*found.aliases, *(change.aliases or [])]
                change = change.model_copy(
                    update={"op": "edit", "source": None, "aliases": aliases[:30] or None}
                )
            ask = self._ask("term", found.source, found.source)
            ask.changes.append(change.model_copy(update={"key": found.source}))
        elif change.op == "add" and name:
            ask = self._ask("term", f"+ {term_key(name)}", name)
            if ask.changes:  # twice in the list: the first adds it
                change = change.model_copy(update={"op": "edit", "key": name, "source": None})
            ask.changes.append(change)
        elif change.op != "delete":
            self._refuse("term", name)


def _entry(
    bible: Bible, ask: _Ask, added: dict[str, _Ask], volume: int, rules: Sequence[Rule]
) -> SharedEntry | None:
    after = bible.model_copy(deep=True)
    try:
        if ask.refused is not None:
            raise ask.refused
        for change in [c for need in ask.needs for c in need.changes] + ask.changes:
            apply_to(after, change, volume=volume, rules=rules)
    except ChangeError as err:
        code, params = code_of(err) or ("", dict[str, Param]())
        return SharedEntry(
            key=ask.key,
            kind=ask.kind,
            label=ask.label,
            state="unusable",
            fields=[],
            code=code,
            params=params,
        )
    fields = _differences(bible, after, ask)
    if not fields:
        return None
    was, now = _there(bible, ask, bible), _there(bible, ask, after)
    return SharedEntry(
        key=ask.key,
        kind=ask.kind,
        label=ask.label,
        state="deleted" if not now else "differs" if was else "new",
        fields=fields,
        needs=[need.key for need in ask.needs],
        changes=ask.changes,
    )


def _there(before: Bible, ask: _Ask, now: Bible) -> bool:
    match ask.kind:
        case "person":
            return now.by_id(ask.ref) is not None
        case "pair":
            return any(_ref(e) == ask.ref for e in now.edges)
        case "term":
            return _term_in(before, ask, now) is not None
        case "style":
            return bool(now.style_notes.strip())


def _term_in(before: Bible, ask: _Ask, now: Bible) -> GlossaryEntry | None:
    """By its place: the change may have renamed it."""
    at = next((n for n, g in enumerate(before.glossary) if g.source == ask.ref), None)
    if at is None:
        return now.glossary[-1] if len(now.glossary) > len(before.glossary) else None
    return None if len(now.glossary) < len(before.glossary) else now.glossary[at]


def _ref(edge: Edge) -> str:
    return f"{edge.src}>{edge.dst}"


def _differences(before: Bible, after: Bible, ask: _Ask) -> list[SharedField]:
    if ask.kind == "pair":
        return _stages(before, after, ask.ref)
    had, has = _said(before, ask, before), _said(before, ask, after)
    return [
        SharedField(name=k, mine=had.get(k, ""), theirs=has.get(k, ""))
        for k in {**had, **has}
        if had.get(k, "") != has.get(k, "")
    ]


def _said(before: Bible, ask: _Ask, now: Bible) -> dict[str, str]:
    if ask.kind == "style":
        return {"style_notes": now.style_notes.strip()}
    if ask.kind == "person":
        person = now.by_id(ask.ref)
        if person is None:
            return {}
        pairs = sum(ask.ref in e.pair() for e in now.edges)
        said = {k: getattr(person, k) or "" for k in _PERSON}
        said["gender"] = "" if person.gender == "unknown" else person.gender
        # Their pairs change only when they go: the reader is told how many go along.
        return {**said, "aliases": ", ".join(person.aliases), "pairs": str(pairs or "")}
    term = _term_in(before, ask, now)
    if term is None:
        return {}
    return {
        "source": term.source,
        "target": term.target,
        "aliases": ", ".join(term.aliases),
        "note": term.note,
    }


def _stages(before: Bible, after: Bible, ref: str) -> list[SharedField]:
    src, dst = ref.split(">")
    starts = {e.anchor_key(): e.anchor for b in (before, after) for e in b.edges if _ref(e) == ref}
    out: list[SharedField] = []
    for at in sorted(starts):
        had, has = (b.effective_edge(src, dst, at) for b in (before, after))
        for k in ("self_term", "other_term", "call_name"):
            mine, theirs = getattr(had, k, ""), getattr(has, k, "")
            if mine != theirs:
                out.append(SharedField(name=k, mine=mine, theirs=theirs, start=_place(starts[at])))
    return out


def _place(anchor: Anchor | None) -> Anchor | None:
    return None if anchor is None or anchor.key() <= (1, 1, 1) else anchor
