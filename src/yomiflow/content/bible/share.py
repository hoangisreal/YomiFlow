"""A notebook as a file to give to somebody else, and what such a file would change here (ADR-0014).

The file carries no quotes from the book, no phrases kept as they are, style examples, open
suggestions or narrators by chapter; the reader's own notes and descriptions go along. One that
comes in is a stranger's: its size and shape are checked, and nothing of it is stored before the
reader ticked it. What is ticked goes through :func:`apply_changes`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Any, Final, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from yomiflow.content.bible.changes import (
    MAX_NAMES,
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
    Gender,
    GlossaryEntry,
    edge_key,
    slugify,
)
from yomiflow.content.bible.xungho import Relation, Rule
from yomiflow.shared.errors import Param, code_of, coded

FORMAT: Final = 1
MAX_CHARS: Final = 2_000_000
MAX_PEOPLE: Final = 1000
MAX_ENTRIES: Final = 2000  # pairs, and terms
MAX_ALL_NAMES: Final = 10_000  # with the nicknames: each is looked for in every other entry


def one_line(text: str) -> str:
    """Names and notes go into prompts line by line: a stranger's must not add lines there."""
    text = " ".join(text.split())
    if text.isprintable():
        return text
    # Nor characters nobody sees, which can also turn the reading direction of a line around.
    # The two joiners belong to the spelling of some names.
    return "".join(c for c in text if c.isprintable() or c in "\u200c\u200d")


def each_line(text: str) -> str:
    return "\n".join(map(one_line, text.splitlines()))


type _Name = Annotated[str, Field(max_length=200), AfterValidator(one_line)]
type _Words = Annotated[str, Field(max_length=40), AfterValidator(one_line)]
type _Text = Annotated[str, Field(max_length=2000), AfterValidator(one_line)]
type _Names = Annotated[list[_Name], Field(max_length=MAX_NAMES)]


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
    # Not "series", all that 0.6.2 asks of a whole notebook: it would take this for an empty one.
    title: _Name = ""
    style_notes: Annotated[str, Field(max_length=8000), AfterValidator(each_line)] = ""
    people: list[SharedPerson] = []
    pairs: list[SharedPair] = []
    terms: list[SharedTerm] = []


class ShareError(ValueError):
    """A file that is no shared notebook, or a notebook too large for one."""


def share(bible: Bible, series: str) -> SharedNotebook:
    """What of ``bible`` is given away, under the name the series has now.

    Phrases kept as they are in the source are left out: one may be a whole line of the book."""
    people = [c for c in bible.characters if one_line(c.name)]
    # Our own ids tell what a person was called before.
    names = {c.id: c.name for c in people} | {GROUP: GROUP}
    ids = {c.id: f"p{n}" for n, c in enumerate(people, 1)} | {GROUP: GROUP}
    found = SharedNotebook(
        yomiflow_notebook=FORMAT,
        title=series[:200],
        style_notes=bible.style_notes[:8000],
        people=[
            _made(
                SharedPerson,
                c.name,
                id=ids[c.id],
                name=c.name,
                name_vi=c.name_vi,
                aliases=c.aliases[:MAX_NAMES],
                gender=c.gender,
                descriptor=c.descriptor[:2000],
                narrator_self=c.narrator_self or "",
                ref_in_narration=c.ref_in_narration or "",
                notes=c.notes[:2000],
            )
            for c in people
        ],
        pairs=[
            _made(
                SharedPair,
                f"{names[e.src]} → {names[e.dst]}",
                src=ids[e.src],
                dst=ids[e.dst],
                self_term=e.self_term,
                other_term=e.other_term,
                call_name=e.call_name,
                relation=e.relation,
                # Zero stands for "from the start" in what a model answered.
                **({k: max(v, 1) for k, v in e.anchor.model_dump().items()} if e.anchor else {}),
            )
            for e in bible.edges
            if e.src in ids and e.dst in ids and e.self_term.strip() and e.other_term.strip()
        ],
        terms=[
            _made(
                SharedTerm,
                g.source,
                source=g.source,
                target=g.target,
                aliases=g.aliases[:MAX_NAMES],
                category=g.category,
                note=g.note[:2000],
            )
            for g in bible.glossary
            # Nor what stays as it is in the source: a term set of 0.6.2 did not mark kept lines.
            if g.category != KEEP_CATEGORY
            and g.says_something()
            and one_line(g.source)
            and g.target.strip()
        ],
    )
    if _too_much(found) or len(shared_text(found)) > MAX_CHARS:
        raise coded(ShareError("sổ tay quá lớn để chia sẻ"), "share_too_large")
    return found


def shared_text(shared: SharedNotebook) -> str:
    return shared.model_dump_json(indent=1, exclude_defaults=True)


def _made[T: BaseModel](kind: type[T], label: str, **fields: object) -> T:
    try:
        return kind.model_validate(fields)
    except ValidationError as err:
        why = err.errors()[0]
        raise coded(
            ShareError(f"mục {label[:60]!r} không chia sẻ được: {why['loc'][0]}: {why['msg']}"),
            "share_cannot",
            place=label[:60],
        ) from err


def _too_much(shared: SharedNotebook) -> bool:
    people, terms = shared.people, shared.terms
    names = [1 + len(p.aliases) for p in people] + [1 + len(t.aliases) for t in terms]
    return (
        len(people) > MAX_PEOPLE
        or max(len(shared.pairs), len(terms)) > MAX_ENTRIES
        or sum(names) > MAX_ALL_NAMES
    )


def read_shared(text: str) -> SharedNotebook:
    too_large = coded(ShareError("tệp sổ tay quá lớn"), "share_too_large")
    if len(text) > MAX_CHARS:
        raise too_large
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
    if _too_much(found):
        raise too_large
    return found


# ------------------------------------------------------------------ what it would change
type Kind = Literal["person", "pair", "term", "style"]
type State = Literal["new", "adds", "differs", "deleted", "unusable"]  # deleted: a proposal


class SharedField(BaseModel):
    name: str  # a field of the change: name_vi, target, self_term...
    mine: str  # "" when the notebook says nothing
    theirs: str
    start: Anchor | None = None  # of a pair: from there on, None = from the beginning


class SharedEntry(BaseModel):
    """One thing to tick, of a shared file or a proposal (`proposal.py`). ``adds`` fills blanks
    of an entry the notebook has, ``differs`` writes over what it says: a person may have one of
    each. A pair is one entry with all its stages."""

    key: str  # the same whenever this file is compared: ticks are kept by it
    kind: Kind
    label: str
    state: State
    fields: list[SharedField]
    needs: list[str] = []  # keys: a pair needs its new people
    changes: list[NotebookChange] = []  # in this order; empty: it cannot be taken
    # Why it cannot, said as an error is (``errors.<code>`` in the app).
    code: str = ""
    params: dict[str, Param] = {}


class SharedDiff(BaseModel):
    entries: list[SharedEntry]
    same: int  # entries this notebook has already


def compare(bible: Bible, shared: SharedNotebook, rules: Sequence[Rule]) -> SharedDiff:
    """What ``shared`` says that ``bible`` does not. Any choice of entries that keeps to ``needs``
    can be taken in one go and does what each of them shows, whatever else is ticked: two entries
    never write to the same place, and none counts on another it does not name."""
    diff = _Diff(bible, rules)
    diff.people(shared.people)
    diff.pairs(shared.pairs)
    diff.terms(shared.terms)
    diff.style(shared.style_notes.strip())
    return SharedDiff(entries=diff.entries, same=diff.same)


class _Diff:
    def __init__(self, bible: Bible, rules: Sequence[Rule]) -> None:
        self.entries: list[SharedEntry] = []
        self.same = 0
        self._mine, self._rules = bible, rules
        # Of a person in the file, by their id there: who that is here, and the entry adding them.
        self._people: dict[str, tuple[Character, list[str]]] = {
            GROUP: (Character(id=GROUP, name=GROUP), [])
        }
        self._called: dict[str, str] = {}  # by the file's id, for one that cannot be taken
        self._edges: dict[tuple[str, str], list[Edge]] = {}
        for e in bible.edges:
            self._edges.setdefault(e.pair(), []).append(e)

    def people(self, people: Sequence[SharedPerson]) -> None:
        names = _Owners(self._mine.characters, [p.name for p in people])
        ids = {c.id for c in self._mine.characters}
        for n, p in enumerate(people):
            key = f"person {n}"
            self._called.setdefault(p.id, p.name)
            mine = names.match(p.name, p.aliases)
            if not names.claim(mine, p.name):
                self._refuse(key, "person", p.name, "share_same_entry", {"name": p.name})
                continue
            if mine is not None:
                self._people.setdefault(p.id, (mine, []))
                said = {k: (getattr(mine, k) or "", getattr(p, k)) for k in _PERSON}
                more = names.free([p.name, *p.aliases], room=MAX_NAMES - len(mine.aliases))
                self._known(key, "person", mine, said, more)
                continue
            # An id of its own, so that a pair finds this person whoever else is ticked.
            wanted = ref = slugify(p.name)
            count = 2
            while ref in ids:
                ref, count = f"{wanted}-{count}", count + 1
            ids.add(ref)
            aliases = names.free(p.aliases, room=MAX_NAMES)
            found: dict[str, Any] = {k: v for k in _PERSON if not _blank(k, v := getattr(p, k))}
            change = PersonChange(op="add", key=ref, name=p.name, aliases=aliases, **found)
            if self._new(key, "person", p.name, {**found, "aliases": ", ".join(aliases)}, change):
                self._people.setdefault(p.id, (Character(id=ref, name=p.name), [key]))

    def terms(self, terms: Sequence[SharedTerm]) -> None:
        names = _Owners(self._mine.glossary, [t.source for t in terms])
        for n, t in enumerate(terms):
            key = f"term {n}"
            mine = names.match(t.source, t.aliases)
            if not names.claim(mine, t.source):
                self._refuse(key, "term", t.source, "share_same_entry", {"name": t.source})
                continue
            if mine is not None:
                said = {"target": (mine.target, t.target), "note": (mine.note, t.note)}
                more = names.free([t.source, *t.aliases], room=MAX_NAMES - len(mine.aliases))
                self._known(key, "term", mine, said, more)
                continue
            aliases = names.free(t.aliases, room=MAX_NAMES)
            change = TermChange(
                op="add",
                source=t.source,
                target=t.target,
                aliases=aliases,
                category="term" if t.category == KEEP_CATEGORY else t.category,
                note=t.note,
            )
            shown = {"target": t.target, "aliases": ", ".join(aliases), "note": t.note}
            self._new(key, "term", t.source, shown, change)

    def pairs(self, pairs: Sequence[SharedPair]) -> None:
        stages: dict[tuple[str, str], list[SharedPair]] = {}
        for p in pairs:
            stages.setdefault((p.src, p.dst), []).append(p)
        for n, ((src, dst), told) in enumerate(stages.items()):
            self._pair(f"pair {n}", src, dst, sorted(told, key=lambda p: p.start().key()))

    def _pair(self, key: str, src: str, dst: str, told: Sequence[SharedPair]) -> None:
        """All stages at once: a later one says what it does only after those before it."""
        # Nobody speaks as "everyone".
        ends = [None if src == GROUP else self._people.get(src), self._people.get(dst)]
        label = " → ".join(
            end[0].name if end else self._called.get(ref, ref)
            for ref, end in zip((src, dst), ends, strict=True)
        )
        for ref, end in zip((src, dst), ends, strict=True):
            if end is None:
                name = self._called.get(ref, ref)
                self._refuse(key, "pair", label, "share_person_missing", {"name": name})
                return
        people = [end[0] for end in ends if end]
        mine = self._edges.get((people[0].id, people[1].id), [])
        trial = Bible(series="", characters=people, edges=[e.model_copy(deep=True) for e in mine])
        fields: list[SharedField] = []
        changes: list[NotebookChange] = []
        for p in told:
            if not (p.self_term and p.other_term):
                self._refuse(key, "pair", label, "change_words_missing", {})
                return
            now = trial.effective_edge(people[0].id, people[1].id, p.start().key())
            said = _differing(now, p)
            if not said:
                continue
            change = _stage(now, p, said, people[0].id, people[1].id)
            try:
                apply_to(trial, change, volume=p.volume, rules=self._rules)
            except ChangeError as err:
                code, params = code_of(err) or ("", {})
                self._refuse(key, "pair", label, code, params)
                return
            changes.append(change)
            fields += _fields(said, None if p.start().key() <= _FIRST else p.start())
        if not changes:
            self.same += 1
            return
        self.entries.append(
            SharedEntry(
                key=key,
                kind="pair",
                label=label,
                state="differs" if mine else "new",
                fields=fields,
                needs=[k for end in ends if end for k in end[1]],
                changes=changes,
            )
        )

    def style(self, theirs: str) -> None:
        mine = self._mine.style_notes.strip()
        if theirs and theirs != mine:
            entry = SharedEntry(
                key="style",
                kind="style",
                label="",
                state="differs" if mine else "new",
                fields=_fields({"style_notes": (mine, theirs)}),
                changes=[StyleChange(text=theirs)],
            )
            self.entries.append(entry)

    # ------------------------------------------------------------- helpers
    def _new(
        self, key: str, kind: Kind, label: str, said: dict[str, str], change: NotebookChange
    ) -> bool:
        try:
            # Alone in a notebook: its names were made sure to be nobody else's.
            apply_to(Bible(series=""), change, volume=1, rules=self._rules)
        except ChangeError as err:
            code, params = code_of(err) or ("", {})
            self._refuse(key, kind, label, code, params)
            return False
        fields = _fields({k: ("", v) for k, v in said.items()})
        self.entries.append(
            SharedEntry(
                key=key, kind=kind, label=label, state="new", fields=fields, changes=[change]
            )
        )
        return True

    def _known(
        self,
        key: str,
        kind: Literal["person", "term"],
        mine: Character | GlossaryEntry,
        said: dict[str, tuple[str, str]],
        more: list[str],
    ) -> None:
        """An entry both have: its blanks are filled, and what differs is a thing of its own."""
        said = {
            k: (had, new)
            for k, (had, new) in said.items()
            if not _blank(k, new) and term_key(new) != term_key(had)
        }
        blanks = {k: v for k, v in said.items() if _blank(k, v[0])}
        # Two notebooks never describe somebody in the same words: no reason to ask.
        others = {k: v for k, v in said.items() if k not in blanks and k not in _FREE_TEXT}
        if not (blanks or others or more):
            self.same += 1
            return
        name, ref = (mine.name, mine.id) if isinstance(mine, Character) else (mine.source,) * 2
        make = PersonChange if isinstance(mine, Character) else TermChange

        def entry(state: State, new: dict[str, tuple[str, str]], extra: dict[str, object]) -> None:
            try:
                change = make.model_validate(
                    {"op": "edit", "key": ref, **{k: v[1] for k, v in new.items()}, **extra}
                )
            except ValidationError:  # a name it has already is longer than an edit may write
                self._refuse(f"{key} {state}", kind, name, "share_entry_long", {"name": name})
                return
            shown = {**new, "aliases": (", ".join(mine.aliases), ", ".join(more))} if extra else new
            self.entries.append(
                SharedEntry(
                    key=f"{key} {state}",
                    kind=kind,
                    label=name,
                    state=state,
                    fields=_fields(shown),
                    changes=[change],
                )
            )

        if blanks or more:
            entry("adds", blanks, {"aliases": [*mine.aliases, *more]} if more else {})
        if others:
            entry("differs", others, {})

    def _refuse(
        self, key: str, kind: Kind, label: str, code: str, params: dict[str, Param]
    ) -> None:
        self.entries.append(
            SharedEntry(
                key=key,
                kind=kind,
                label=label,
                state="unusable",
                fields=[],
                code=code,
                params=params,
            )
        )


class _Owners[T: (Character, GlossaryEntry)]:
    """Who has which name here, and which are still free for what the file brings."""

    def __init__(self, mine: Sequence[T], theirs: Sequence[str]) -> None:
        self._main: dict[str, T] = {}
        self._any: dict[str, T] = {}
        for e in mine:
            self._main.setdefault(term_key(e.names()[0] if e.names() else ""), e)
        for e in mine:
            for name in e.names():
                self._any.setdefault(term_key(name), e)
        # A main name in the file is never given away as somebody's nickname before its turn.
        self._taken = {"", *self._any, *map(term_key, theirs)}
        self._theirs = set(map(term_key, theirs)) - set(self._any)
        self._claimed: set[int | str] = set()
        self._own = ""

    def match(self, name: str, aliases: Sequence[str]) -> T | None:
        """As a volume read ahead is matched (ADR-0003): the name is one of theirs here, or a
        nickname is somebody's main name. Sharing only a nickname makes nobody the same."""
        key = term_key(name)
        found = self._main.get(key) or self._any.get(key)
        return found or next((m for a in aliases if (m := self._main.get(term_key(a)))), None)

    def claim(self, mine: T | None, name: str) -> bool:
        """False when an earlier entry of the file is about the same one."""
        ref = term_key(name) if mine is None else id(mine)
        if ref in self._claimed:
            return False
        self._claimed.add(ref)
        self._own = term_key(name) if mine is not None else ""
        return True

    def free(self, names: Sequence[str], *, room: int) -> list[str]:
        """Those nobody has yet, each once, for the entry claimed last."""
        out: list[str] = []
        for name in names:
            key = term_key(name)
            mine = key == self._own and key in self._theirs
            if len(out) < room and (mine or key not in self._taken):
                self._taken.add(key)
                self._theirs.discard(key)
                out.append(name)
        return out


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


def _blank(field: str, value: str) -> bool:
    return not value or (field == "gender" and value == "unknown")


def _differing(now: Edge | None, p: SharedPair) -> dict[str, tuple[str, str]]:
    """What ``p`` says otherwise than the words in force where it starts. A file that names no
    ``call_name`` says nothing about it."""
    had = (now.self_term, now.other_term, now.call_name) if now else ("", "", "")
    said: dict[str, tuple[str, str]] = {}
    if (had[0].lower(), had[1].lower()) != (p.self_term.lower(), p.other_term.lower()):
        said = {"self_term": (had[0], p.self_term), "other_term": (had[1], p.other_term)}
    if p.call_name and term_key(p.call_name) != term_key(had[2]):
        said["call_name"] = (had[2], p.call_name)
    return said


def _stage(
    now: Edge | None, p: SharedPair, said: dict[str, tuple[str, str]], src: str, dst: str
) -> PairChange:
    new = {k: v[1] for k, v in said.items()}
    relation = p.relation if "self_term" in new else None
    if now is not None and max(now.anchor_key(), _FIRST) == p.start().key():
        return PairChange.model_validate(
            {"op": "edit", "key": edge_key(now), "relation": relation, "start": p.start(), **new}
        )
    return PairChange(
        op="add",
        src=src,
        dst=dst,
        self_term=p.self_term,
        other_term=p.other_term,
        call_name=p.call_name or (now.call_name if now else ""),
        relation=p.relation,
        start=p.start(),
    )


def _fields(said: dict[str, tuple[str, str]], start: Anchor | None = None) -> list[SharedField]:
    return [
        SharedField(name=k, mine=mine, theirs=new, start=start)
        for k, (mine, new) in said.items()
        if new
    ]
