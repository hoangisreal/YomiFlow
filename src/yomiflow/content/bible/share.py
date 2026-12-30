"""A notebook as a file to give to somebody else, and what such a file would change here (ADR-0014).

The file carries no text of the book: no quotes, style examples, open suggestions or narrators by
chapter. One that comes in is a stranger's: its size and shape are checked, and nothing of it is
stored before the reader ticked it. What is ticked goes through :func:`apply_changes`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Final, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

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
    Character,
    Gender,
    GlossaryEntry,
    edge_key,
)
from yomiflow.content.bible.xungho import Relation, Rule
from yomiflow.shared.errors import Param, code_of, coded

FORMAT: Final = 1
MAX_CHARS: Final = 2_000_000


def _one_line(text: str) -> str:
    """Names and notes go into prompts line by line: a stranger's must not add lines there."""
    return " ".join(text.split())


type _Name = Annotated[str, Field(max_length=200), AfterValidator(_one_line)]
type _Words = Annotated[str, Field(max_length=40), AfterValidator(_one_line)]
type _Text = Annotated[str, Field(max_length=2000), AfterValidator(_one_line)]
type _Names = Annotated[list[_Name], Field(max_length=30)]


class _Shared(BaseModel):
    model_config = ConfigDict(extra="ignore")


class SharedPerson(_Shared):
    id: _Name  # only ties the pairs of this file to its people
    name: Annotated[_Name, Field(min_length=1)]
    name_vi: _Name = ""
    aliases: _Names = []
    gender: Gender = "unknown"
    descriptor: _Text = ""
    narrator_self: _Words = ""
    ref_in_narration: _Words = ""
    notes: _Text = ""


class SharedPair(_Shared):
    src: _Name
    dst: _Name  # a person's id here, or "*group"
    self_term: _Words
    other_term: _Words
    call_name: _Name = ""
    relation: Relation | None = None
    # Where it starts.
    volume: Annotated[int, Field(ge=1, le=9999)] = 1
    chapter: Annotated[int, Field(ge=1, le=99999)] = 1
    segment: Annotated[int, Field(ge=1, le=9999999)] = 1

    def start(self) -> Anchor:
        return Anchor(volume=self.volume, chapter=self.chapter, segment=self.segment)


class SharedTerm(_Shared):
    source: Annotated[_Name, Field(min_length=1)]
    target: _Name
    aliases: _Names = []
    category: _Name = "term"
    note: _Text = ""


class _Version(_Shared):
    yomiflow_notebook: int  # of this format; also tells the file from any other JSON


class SharedNotebook(_Version):
    series: _Name = ""
    style_notes: Annotated[str, Field(max_length=8000)] = ""
    people: Annotated[list[SharedPerson], Field(max_length=1000)] = []
    pairs: Annotated[list[SharedPair], Field(max_length=2000)] = []
    terms: Annotated[list[SharedTerm], Field(max_length=2000)] = []


class ShareError(ValueError):
    """A file that is no shared notebook, or a notebook too large for one."""


def share(bible: Bible) -> SharedNotebook:
    """What of ``bible`` is given away."""
    try:
        return SharedNotebook(
            yomiflow_notebook=FORMAT,
            series=bible.series[:200],
            style_notes=bible.style_notes[:8000],
            people=[
                SharedPerson(
                    id=c.id,
                    name=c.name,
                    name_vi=c.name_vi,
                    aliases=c.aliases[:30],
                    gender=c.gender,
                    descriptor=c.descriptor[:2000],
                    narrator_self=c.narrator_self or "",
                    ref_in_narration=c.ref_in_narration or "",
                    notes=c.notes[:2000],
                )
                for c in bible.characters
            ],
            pairs=[
                SharedPair(
                    src=e.src,
                    dst=e.dst,
                    self_term=e.self_term,
                    other_term=e.other_term,
                    call_name=e.call_name,
                    relation=e.relation,
                    **(e.anchor.model_dump() if e.anchor else {}),
                )
                for e in bible.edges
            ],
            terms=[
                SharedTerm(
                    source=g.source,
                    target=g.target,
                    aliases=g.aliases[:30],
                    category=g.category,
                    note=g.note[:2000],
                )
                for g in bible.glossary
                if g.target
            ],
        )
    except ValidationError as err:
        why = err.errors()[0]
        where = ".".join(map(str, why["loc"]))
        raise coded(
            ShareError(f"sổ tay có mục không chia sẻ được: {where}: {why['msg']}"),
            "share_cannot",
            place=where,
        ) from err


def read_shared(text: str) -> SharedNotebook:
    if len(text) > MAX_CHARS:
        raise coded(ShareError("tệp sổ tay quá lớn"), "share_too_large")
    try:
        # The version alone first: a later format may look different in the rest.
        version = _Version.model_validate_json(text).yomiflow_notebook
        found = SharedNotebook.model_validate_json(text) if version == FORMAT else None
    except ValidationError as err:
        raise coded(
            ShareError("đây không phải tệp sổ tay do YomiFlow chia sẻ"), "share_not_notebook"
        ) from err
    if found is None:
        raise coded(
            ShareError("tệp sổ tay này từ một bản YomiFlow mới hơn; hãy cập nhật"), "share_newer"
        )
    return found


# ------------------------------------------------------------------ what it would change
type Kind = Literal["person", "pair", "term", "style"]
type State = Literal["new", "adds", "differs", "unusable"]


class SharedField(BaseModel):
    name: str  # a field of the change: name_vi, target, self_term...
    mine: str  # "" when the notebook says nothing
    theirs: str


class SharedEntry(BaseModel):
    """One thing to tick. ``adds`` fills blanks of an entry the notebook has, ``differs`` writes
    over what it says: a person may have one of each."""

    kind: Kind
    label: str
    state: State
    fields: list[SharedField]
    needs: list[int] = []  # places in the list: a pair needs its new people
    volume: int | None = None  # where a pair starts, None = from the beginning
    chapter: int | None = None
    change: NotebookChange | None = None
    # Why it cannot be taken, said as an error is (``errors.<code>`` in the app).
    code: str = ""
    params: dict[str, Param] = {}


class SharedDiff(BaseModel):
    entries: list[SharedEntry]
    same: int  # entries this notebook has already


def compare(bible: Bible, shared: SharedNotebook, rules: Sequence[Rule]) -> SharedDiff:
    """What ``shared`` says that ``bible`` does not. Every ``new`` and ``adds`` entry can be taken
    at once, and so can any part of them that keeps to ``needs``."""
    diff = _Diff(bible, rules)
    for person in shared.people:
        diff.person(person)
    for pair in shared.pairs:
        diff.pair(pair)
    for term in shared.terms:
        diff.term(term)
    diff.style(shared.style_notes.strip())
    return SharedDiff(entries=diff.entries, same=diff.same)


class _Diff:
    def __init__(self, bible: Bible, rules: Sequence[Rule]) -> None:
        self.entries: list[SharedEntry] = []
        self.same = 0
        self._mine, self._rules = bible, rules
        self._trial = bible.model_copy(deep=True)  # with everything new taken so far
        self._persons = _by_name(bible.characters)
        self._terms = _by_name(bible.glossary)
        self._taken = {"person": set(self._persons), "term": set(self._terms)}
        # Id in the file → what to call the person in a change, and the entries that adds them.
        self._people: dict[str, tuple[str, list[int]]] = {GROUP: (GROUP, [])}

    def person(self, p: SharedPerson) -> None:
        mine = _first(self._persons, [p.name, *p.aliases])
        if mine is None:
            found = {k: v for k in _PERSON if (v := getattr(p, k)) not in _SILENT}
            aliases = self._new_names("person", p.aliases, but=p.name)
            change = PersonChange(op="add", name=p.name, aliases=aliases, **found)
            if self._new("person", p.name, {**found, "aliases": ", ".join(aliases)}, change):
                self._taken["person"] |= {term_key(n) for n in (p.name, *aliases)}
                self._people.setdefault(p.id, (p.name, [len(self.entries) - 1]))
            return
        self._people.setdefault(p.id, (mine.id, []))
        self._known(
            "person",
            mine,
            {k: (getattr(mine, k) or "", getattr(p, k)) for k in _PERSON},
            self._new_names("person", [p.name, *p.aliases]),
        )

    def term(self, t: SharedTerm) -> None:
        mine = _first(self._terms, [t.source, *t.aliases])
        if mine is None:
            aliases = self._new_names("term", t.aliases, but=t.source)
            change = TermChange(
                op="add",
                source=t.source,
                target=t.target,
                aliases=aliases,
                category=t.category,
                note=t.note,
            )
            shown = {"target": t.target, "aliases": ", ".join(aliases), "note": t.note}
            if self._new("term", t.source, shown, change):
                self._taken["term"] |= {term_key(n) for n in (t.source, *aliases)}
            return
        self._known(
            "term",
            mine,
            {"target": (mine.target, t.target), "note": (mine.note, t.note)},
            self._new_names("term", [t.source, *t.aliases]),
        )

    def pair(self, p: SharedPair) -> None:
        start = p.start()
        entry = SharedEntry(
            kind="pair",
            label=" → ".join(self._people.get(ref, (ref, []))[0] for ref in (p.src, p.dst)),
            state="new",
            fields=[],
            volume=None if start.key() <= _FIRST else p.volume,
            chapter=None if start.key() <= _FIRST else p.chapter,
        )
        for ref in (p.src, p.dst):
            if ref not in self._people:
                self._refuse(entry, "notebook_entry_missing", {"kind": "character", "key": ref})
                return
        (src, need_src), (dst, need_dst) = self._people[p.src], self._people[p.dst]
        entry.needs = [*need_src, *need_dst]
        entry.label = f"{self._name(src)} → {self._name(dst)}"
        add = PairChange(
            op="add",
            src=src,
            dst=dst,
            self_term=p.self_term,
            other_term=p.other_term,
            call_name=p.call_name,
            relation=p.relation,
            start=start,
        )
        shown = {"self_term": p.self_term, "other_term": p.other_term, "call_name": p.call_name}
        now = None if entry.needs else self._mine.effective_edge(src, dst, start.key())
        if now is None:
            entry.fields = _fields({k: ("", v) for k, v in shown.items()})
            self._take(entry, add)
            return
        words = (now.self_term.lower(), now.other_term.lower())
        if words == (p.self_term.lower(), p.other_term.lower()):
            if p.call_name and not now.call_name:
                entry.state = "adds"
                entry.fields = _fields({"call_name": ("", p.call_name)})
                key = edge_key(now)
                self._take(
                    entry,
                    PairChange(
                        op="edit", key=key, call_name=p.call_name, start=now.anchor or start
                    ),
                )
            else:
                self.same += 1
            return
        entry.state = "differs"
        entry.fields = _fields({k: (getattr(now, k), v) for k, v in shown.items()})
        if max(now.anchor_key(), _FIRST) == start.key():
            add = add.model_copy(
                update={"op": "edit", "key": edge_key(now), "src": None, "dst": None}
            )
        self._take(entry, add)

    def style(self, theirs: str) -> None:
        mine = self._mine.style_notes.strip()
        if theirs and theirs != mine:
            fields = _fields({"style_notes": (mine, theirs)})
            state: State = "differs" if mine else "new"
            self._take(
                SharedEntry(kind="style", label="", state=state, fields=fields),
                StyleChange(text=theirs),
            )

    # ------------------------------------------------------------- helpers
    def _new(self, kind: Kind, label: str, said: dict[str, str], change: NotebookChange) -> bool:
        fields = _fields({k: ("", v) for k, v in said.items()})
        return self._take(SharedEntry(kind=kind, label=label, state="new", fields=fields), change)

    def _known(
        self,
        kind: Literal["person", "term"],
        mine: Character | GlossaryEntry,
        said: dict[str, tuple[str, str]],
        more: list[str],
    ) -> None:
        """An entry both have: its blanks are filled, and what differs is a thing of its own."""
        said = {
            k: (had, new)
            for k, (had, new) in said.items()
            if new not in _SILENT and term_key(new) != term_key(had)
        }
        blanks = {k: v for k, v in said.items() if v[0] in _SILENT}
        # Two notebooks never describe somebody in the same words: no reason to ask.
        others = {k: v for k, v in said.items() if k not in blanks and k not in _FREE_TEXT}
        if not (blanks or others or more):
            self.same += 1
            return
        name, key = (mine.name, mine.id) if isinstance(mine, Character) else (mine.source,) * 2
        make = PersonChange if isinstance(mine, Character) else TermChange
        if blanks or more:
            new = {k: v[1] for k, v in blanks.items()}
            extra = {"aliases": [*mine.aliases, *more][:30]} if more else {}
            fields = _fields({**blanks, "aliases": (", ".join(mine.aliases), ", ".join(more))})
            self._taken[kind] |= {term_key(n) for n in more}
            self._take(
                SharedEntry(kind=kind, label=name, state="adds", fields=fields),
                make.model_validate({"op": "edit", "key": key, **new, **extra}),
            )
        if others:
            self._take(
                SharedEntry(kind=kind, label=name, state="differs", fields=_fields(others)),
                make.model_validate(
                    {"op": "edit", "key": key, **{k: v[1] for k, v in others.items()}}
                ),
            )

    def _new_names(
        self, kind: Literal["person", "term"], names: Sequence[str], *, but: str = ""
    ) -> list[str]:
        """Those nobody has yet, each once."""
        seen, out = {*self._taken[kind], term_key(but), ""}, []
        for name in names:
            if (key := term_key(name)) not in seen:
                seen.add(key)
                out.append(name)
        return out

    def _name(self, ref: str) -> str:
        person = self._mine.by_id(ref)
        return person.name if person else ref

    def _take(self, entry: SharedEntry, change: NotebookChange) -> bool:
        """Lists the entry, tried first: one the notebook refuses must not fail all of them."""
        into = self._trial
        if entry.state == "differs":  # taken only when asked for, so tried apart
            into = Bible(series="")
            if isinstance(change, PairChange):
                into.characters = self._mine.characters
                into.edges = [e.model_copy() for e in self._mine.edges]
            else:
                entry.change = change
                self.entries.append(entry)
                return True
        people, edges, terms = len(into.characters), len(into.edges), len(into.glossary)
        try:
            apply_to(into, change, volume=1, rules=self._rules)
        except ChangeError as err:
            # An entry is added before it is refused.
            del into.characters[people:], into.edges[edges:], into.glossary[terms:]
            code, params = code_of(err) or ("", {})
            self._refuse(entry, code, params)
            return False
        entry.change = change
        self.entries.append(entry)
        return True

    def _refuse(self, entry: SharedEntry, code: str, params: dict[str, Param]) -> None:
        self.entries.append(
            entry.model_copy(update={"state": "unusable", "code": code, "params": params})
        )


_FIRST: Final = (1, 1, 1)
_PERSON: Final = (
    "name_vi",
    "gender",
    "narrator_self",
    "ref_in_narration",
    "descriptor",
    "notes",
)
_FREE_TEXT: Final = ("descriptor", "notes", "note")
_SILENT: Final = ("", "unknown")


def _by_name[T: (Character, GlossaryEntry)](entries: Sequence[T]) -> dict[str, T]:
    """The main name first: it wins over the same word as somebody's nickname."""
    out: dict[str, T] = {}
    for pick in (slice(0, 1), slice(1, None)):
        for e in entries:
            for name in e.names()[pick]:
                out.setdefault(term_key(name), e)
    return out


def _first[T](known: dict[str, T], names: Sequence[str]) -> T | None:
    return next((known[k] for n in names if (k := term_key(n)) in known), None)


def _fields(said: dict[str, tuple[str, str]]) -> list[SharedField]:
    return [SharedField(name=k, mine=mine, theirs=new) for k, (mine, new) in said.items() if new]
