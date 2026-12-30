"""What the model answers in Phase 1, read leniently."""

from __future__ import annotations

from typing import Annotated

from pydantic import AliasChoices, BaseModel, BeforeValidator, Field

from yomiflow.content.bible.xungho import (
    Relation,
    lenient_relation,
)


# ---------------------------------------------------------------------------- schemas
# Models sometimes answer ``null`` for a field they could not fill. One such value must not
# reject a whole (paid) reply: nulls become empty values, and empty edges are dropped later.
def _none_to(empty: object) -> BeforeValidator:
    return BeforeValidator(lambda v: empty if v is None else v)


Str = Annotated[str, _none_to("")]
Int = Annotated[int, _none_to(0)]
StrList = Annotated[
    list[str], BeforeValidator(lambda v: [] if v is None else [v] if isinstance(v, str) else v)
]


class CastMember(BaseModel):
    name: Str
    aliases: StrList = Field(default_factory=list)
    gender: Str = "unknown"
    descriptor: Str = ""


class CastList(BaseModel):
    characters: list[CastMember] = Field(default_factory=list)
    narrator: str | None = None


# Field aliases: models often rename keys ("from"/"to") even with a template; accept the
# common spellings instead of failing a paid call on a key name.
class Interaction(BaseModel):
    speaker: Str = Field(validation_alias=AliasChoices("speaker", "from", "source", "src"))
    addressee: Str = Field(
        validation_alias=AliasChoices("addressee", "to", "target", "dst", "listener")
    )
    segment: Int = 0
    quote: Str = ""
    address: Str = ""  # how the speaker refers to self/addressee in English (names, honorifics)
    tone: Str = ""  # polite / casual / rude / intimate / formal / childish


class RelationChange(BaseModel):
    a: Str = Field(validation_alias=AliasChoices("a", "from", "character_a", "src", "speaker"))
    b: Str = Field(validation_alias=AliasChoices("b", "to", "character_b", "dst", "addressee"))
    segment: Int = 0
    event: Str = ""


class Term(BaseModel):
    term: Str
    category: Str = "term"
    context: Str = ""


class Fact(BaseModel):
    character: Str = Field(validation_alias=AliasChoices("character", "name", "who"))
    fact: Str = Field(validation_alias=AliasChoices("fact", "text", "detail"))


class ChapterFacts(BaseModel):
    present: StrList = Field(default_factory=list)
    narrator: str | None = None
    interactions: list[Interaction] = Field(default_factory=list)
    changes: list[RelationChange] = Field(default_factory=list)
    terms: list[Term] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)


class ReducedCharacter(BaseModel):
    name: Str
    name_vi: Str = ""
    aliases: StrList = Field(default_factory=list)
    gender: Str = "unknown"
    descriptor: Str = ""
    narrator_self: str | None = None
    ref_in_narration: str | None = None


def _loose_str(v: object) -> str:
    """A list → its first item, anything else → text: an odd value must not reject the reply."""
    if isinstance(v, list):
        v = v[0] if v else ""
    return "" if v is None else str(v)


LooseStr = Annotated[str, BeforeValidator(_loose_str)]


def _loose_relation(v: object) -> object:
    """A bare string is taken as the bond; any other non-object means "no facts"."""
    if isinstance(v, str):
        return {"bond": v}
    return v if isinstance(v, dict) else None


class ReducedRelation(BaseModel):
    """Facts about A→B as the model wrote them; checked leniently by :func:`lenient_relation`."""

    bond: LooseStr = ""
    age: LooseStr = ""
    tone: LooseStr = ""

    def relation(self) -> Relation:
        return lenient_relation(self.bond, self.age, self.tone)


class ReducedEdge(BaseModel):
    src: Str
    dst: Str
    # Only a fallback since red-v3: the rule table decides when the relation matches a rule.
    self_term: Str = ""
    other_term: Str = ""
    relation: Annotated[ReducedRelation | None, BeforeValidator(_loose_relation)] = None
    call_name: Str = Field(
        default="", validation_alias=AliasChoices("call_name", "name_call", "address_name")
    )
    chapter: int | None = None
    segment: int | None = None
    trigger: Str = ""
    evidence: StrList = Field(default_factory=list)
    # Set by the code, never asked of the model: why this edge needs a person (honorific_facts).
    doubt: Str = ""


class ReducedGlossary(BaseModel):
    source: Str
    target: Str
    category: Str = "term"
    # The name, in another language, that an earlier volume gave the same thing.
    # Left out while empty: the stored replies of a one-language series stay what they were.
    known: Str = Field(default="", exclude_if=lambda v: v == "")


class EdgeFixes(BaseModel):
    edges: list[ReducedEdge] = Field(default_factory=list)


class Reduced(BaseModel):
    characters: list[ReducedCharacter] = Field(default_factory=list)
    edges: list[ReducedEdge] = Field(default_factory=list)
    glossary: list[ReducedGlossary] = Field(default_factory=list)
