"""Changes somebody proposes to a notebook, shown entry by entry before any is saved (ADR-0014)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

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
    KEEP_CATEGORY,
    Anchor,
    Bible,
    Character,
    Edge,
    GlossaryEntry,
    edge_key,
    free_id,
    slugify,
)
from yomiflow.content.bible.share import Kind, SharedEntry, SharedField, each_line, one_line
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
    bible: Bible,
    changes: Sequence[NotebookChange],
    *,
    volume: int,
    rules: Sequence[Rule],
    people: Mapping[str, str] | None = None,
) -> list[SharedEntry]:
    """What ``changes`` would do to ``bible`` in volume ``volume``, one entry for each person,
    pair or term. Whatever changes nothing is left out, so what was taken over is gone from the
    list. A model's mistakes are read as they were meant where that is plain: "add" for something
    the notebook has is an edit of it, and never takes a nickname away.

    Any choice of the usable entries can be saved. ``people`` is id → name when the model was
    asked: an id is given again once its person is deleted, and must not pass for the old one."""
    asked = _Asked(bible, volume, changes, people)
    # People first: a pair may name one that is added further down.
    for change in sorted(changes, key=lambda c: _ORDER.index(c.kind)):
        asked.sort_in(change)
    out: list[SharedEntry] = []
    together = bible.model_copy(deep=True)
    for ask in asked.in_order():
        entry = _entry(bible, ask, volume, rules)
        if entry is not None and entry.changes:
            try:  # two may each be fine and still want the same name
                for change in ask.changes:
                    apply_to(together, change, volume=volume, rules=rules)
            except ChangeError as err:
                entry = _unusable(ask, err)
        if entry is not None:
            ask.usable = bool(entry.changes)
            out.append(entry)
    return out


class _Ask:
    """All that is asked for one person, pair, term or the style note."""

    def __init__(self, kind: Kind, ref: str, label: str, mark: str = "") -> None:
        self.kind, self.ref, self.label = kind, ref, label
        self.mark = mark  # "+" a new term, "?" nothing here: never the key of what is there
        self.usable = True
        self.changes: list[NotebookChange] = []
        self.needs: list[_Ask] = []  # the new people of a pair
        self.refused: ChangeError | None = None

    @property
    def key(self) -> str:
        return f"{self.kind}{self.mark} {self.ref}"


class _Asked:
    def __init__(
        self,
        bible: Bible,
        volume: int,
        changes: Sequence[NotebookChange],
        people: Mapping[str, str] | None,
    ) -> None:
        self._bible, self._volume = bible, volume
        self._people = people
        # The names each may have by now: the one of then, and the one this very list gives.
        self._names = {ref: {term_key(name)} for ref, name in (people or {}).items()}
        for c in changes:
            if isinstance(c, PersonChange) and c.op == "edit" and c.name:
                for ref, name in (people or {}).items():
                    if c.key == ref or _alike(c.key, name):
                        self._names[ref].add(term_key(c.name))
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
        match change := _plain(change):
            case PersonChange():
                self._person(change)
            case PairChange():
                self._pair(change)
            case TermChange():
                self._term(change)
            case StyleChange():
                self._ask("style", "", "").changes = [change]  # the last one stands

    def _ask(self, kind: Kind, ref: str, label: str, mark: str = "") -> _Ask:
        ask = _Ask(kind, ref, label, mark)
        return self._all.setdefault(ask.key, ask)

    def _refuse(self, kind: Kind, label: str) -> None:
        named = {"person": "character"}.get(kind, kind)
        label = one_line(label)
        self._ask(kind, label, label, "?").refused = coded(
            ChangeError(f"không có mục sổ tay {named} {label!r}"),
            "proposal_entry_missing",
            name=label,
        )

    def _known(self, ref: str) -> tuple[str, str] | None:
        """Id and name of a person here, or of one this list adds."""
        # Whom the model was told of by that id or name: nobody else, whatever they are called now.
        meant = self._meant(ref)
        now = [self._bible.by_id(i) for i in meant or [ref]]
        if not meant:
            now.append(self._bible.by_name(ref))
        for found in now:
            if found is not None and self._same(found):
                return found.id, found.name
        if ref in (self._people or {}):
            return None
        for new_id, ask in self.added.items():
            if ref == new_id or term_key(ref) == term_key(ask.label):
                return new_id, ask.label
        return None

    def _meant(self, ref: str) -> list[str]:
        """Ids of the people who had this id, or else this name, when the model was asked."""
        people = self._people or {}
        return [ref] if ref in people else [i for i, n in people.items() if _alike(n, ref)]

    def _same(self, person: Character) -> bool:
        if person.id not in self._names:
            return self._people is None or person.id not in self._people
        return not self._names[person.id].isdisjoint(map(term_key, person.names()))

    def _person(self, change: PersonChange) -> None:
        name = (change.name or "").strip()
        known = self._known(name if change.op == "add" else change.key)
        if known is None and not self._meant(change.key):
            known = self._known(name)  # a key made up, or of somebody this very list renames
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
            self._ids.characters.append(Character(id=ref, name=name))
            ask = self.added[ref] = self._ask("person", ref, name)
            ask.changes.append(change.model_copy(update={"key": ref}))
        elif change.op != "delete":  # nobody to delete: nothing to do
            self._refuse("person", name or change.key)

    def _pair(self, change: PairChange) -> None:
        # What a model may say is the words; a relation and a start are for the reader's own hand.
        # Nor may it clear them: the rule table would pick others, by what else is ticked.
        words = {k: getattr(change, k) or None for k in ("self_term", "other_term")}
        change = change.model_copy(update={"start": None, "relation": None, **words})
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
            src = self._known(edge.src)
            dst = (GROUP, GROUP) if edge.dst == GROUP else self._known(edge.dst)
            if src is None or dst is None:
                self._refuse("pair", change.key)
                return
            now = self._bible.effective_edge(edge.src, edge.dst, (self._volume, 1, 1))
            if change.op == "edit" and now is not None and edge.anchor_key() < now.anchor_key():
                # Other words have replaced these by now, maybe the ones asked for here.
                change = change.model_copy(update={"key": edge_key(now)})
        ask = self._ask("pair", f"{src[0]}>{dst[0]}", f"{src[1]} → {dst[1]}")
        last = ask.changes[-1] if ask.changes else None
        if (
            isinstance(last, PairChange)
            and (last.op, last.key) == (change.op, change.key)
            and change.op != "delete"
        ):
            # One pair in two parts. Made one after the other, the first starts a new stage from
            # this volume on, and the second would be about the stage before it.
            said = {k: v for k, v in change if v is not None}
            ask.changes[-1] = last.model_copy(update=said)
        else:
            ask.changes.append(change)
        ask.needs = [self.added[ref] for ref in (src[0], dst[0]) if ref in self.added]

    def _term(self, change: TermChange) -> None:
        change = change.model_copy(update={"category": None})
        name = ((change.source or "") if change.op == "add" else change.key).strip()
        found = self._bible.term(name) or self._bible.term(change.source or "")
        if found is not None and found.category == KEEP_CATEGORY:
            # The model does not know of it, and it may be a line of the book: the entry goes by
            # the model's own word.
            self._ask("term", name, name, "?").refused = coded(
                ChangeError(f"“{name}” đã là tên của một cụm giữ nguyên"),
                "change_name_taken",
                name=name,
                owner=found.source,
            )
        elif found is not None:
            if change.op == "add":
                aliases = [*found.aliases, *(change.aliases or [])]
                change = change.model_copy(
                    update={"op": "edit", "source": None, "aliases": aliases[:30] or None}
                )
            ask = self._ask("term", found.source, found.source)
            ask.changes.append(change.model_copy(update={"key": found.source}))
        elif change.op == "add" and name:
            ask = self._ask("term", term_key(name), name, "+")
            if ask.changes:  # twice in the list: the first adds it
                change = change.model_copy(update={"op": "edit", "key": name, "source": None})
            ask.changes.append(change)
        elif change.op != "delete":
            self._refuse("term", name)


def _alike(one: str, other: str) -> bool:
    return term_key(one) == term_key(other)


def _plain(change: NotebookChange) -> NotebookChange:
    """Names and notes go into prompts line by line, so what a model writes may not add lines."""
    if isinstance(change, StyleChange):
        return change.model_copy(update={"text": each_line(change.text)})
    said: dict[str, Any] = {}
    for name, value in change:
        if name not in ("kind", "op", "key") and isinstance(value, str):
            said[name] = one_line(value)
        elif isinstance(value, list):
            said[name] = [one_line(v) for v in value]
    return change.model_copy(update=said)


def _entry(bible: Bible, ask: _Ask, volume: int, rules: Sequence[Rule]) -> SharedEntry | None:
    after = _working_copy(bible, ask)
    try:
        if ask.refused is not None:
            raise ask.refused
        for need in ask.needs:
            if not need.usable:
                raise coded(
                    ChangeError(f"không có nhân vật {need.label!r}"),
                    "proposal_entry_missing",
                    name=need.label,
                )
        for change in [c for need in ask.needs for c in need.changes] + ask.changes:
            apply_to(after, change, volume=volume, rules=rules)
    except ChangeError as err:
        return _unusable(ask, err)
    fields = _differences(bible, after, ask)
    if not fields:
        return None
    # Also one of several stages of a pair: whatever goes, the reader ticks it by hand.
    goes = not _there(bible, ask, after) or any(
        c.kind != "style" and c.op == "delete" for c in ask.changes
    )
    return SharedEntry(
        key=ask.key,
        kind=ask.kind,
        label=ask.label,
        state="deleted" if goes else "differs" if _there(bible, ask, bible) else "new",
        fields=fields,
        needs=[need.key for need in ask.needs],
        changes=ask.changes,
    )


def _unusable(ask: _Ask, err: ChangeError) -> SharedEntry:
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


def _working_copy(bible: Bible, ask: _Ask) -> Bible:
    """A notebook in which ``ask`` can be tried. Only what it may write to is copied: a whole one
    for each entry of a long notebook takes seconds."""
    return bible.model_copy(
        update={
            "characters": [
                c.model_copy(deep=True) if ask.kind == "person" and c.id == ask.ref else c
                for c in bible.characters
            ],
            "edges": [
                e.model_copy(deep=True) if ask.kind == "pair" and _ref(e) == ask.ref else e
                for e in bible.edges
            ],
            "glossary": [
                g.model_copy(deep=True) if ask.kind == "term" and g.source == ask.ref else g
                for g in bible.glossary
            ],
            "proposals": list(bible.proposals),
            "pov": list(bible.pov),
            "retired_codes": list(bible.retired_codes),
        }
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
    named = (n for n, g in enumerate(before.glossary) if g.source == ask.ref and not ask.mark)
    at = next(named, None)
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
        SharedField(name=k, mine=_text(had.get(k, "")), theirs=_text(has.get(k, "")))
        for k in {**had, **has}
        if had.get(k, "") != has.get(k, "")
    ]


def _text(value: str | list[str]) -> str:
    return value if isinstance(value, str) else ", ".join(value)


def _said(before: Bible, ask: _Ask, now: Bible) -> dict[str, str | list[str]]:
    if ask.kind == "style":
        return {"style_notes": now.style_notes.strip()}
    if ask.kind == "person":
        person = now.by_id(ask.ref)
        if person is None:
            return {}
        pairs = sum(ask.ref in e.pair() for e in now.edges)
        said = {k: getattr(person, k) or "" for k in _PERSON}
        said["gender"] = "" if person.gender == "unknown" else person.gender
        # These change only when the person goes: the reader is told how many go along.
        narrated = len({(p.volume, p.chapter) for p in now.pov if p.character == person.id})
        return {
            **said,
            "aliases": person.aliases or "",
            "pairs": str(pairs or ""),
            "chapters": str(narrated or ""),
        }
    term = _term_in(before, ask, now)
    if term is None:
        return {}
    return {
        "source": term.source,
        "target": term.target,
        "aliases": term.aliases or "",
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
