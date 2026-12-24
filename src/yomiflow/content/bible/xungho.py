"""Address terms from relationship facts (ADR-0004).

The model only answers factual questions about a pair A→B (how they are related, who is older,
how A talks to B); a deterministic rule table turns those facts into the Vietnamese pair. Two
prompt rounds showed that letting the model pick the words falls back on its habits (tôi/cậu for
every classmate, chị/anh for a couple), while rules are the same for every novel and visible.

Defaults ship in ``xungho.toml`` next to this file; ``<config>/xungho.toml`` may replace a rule
(same ``id``) or add rules, which are tried first.
"""

import functools
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from yomiflow.content.bible.terms import is_address_term
from yomiflow.shared.errors import coded

Bond = Literal[
    "unknown",
    "stranger",
    "classmate",
    "friend",
    "childhood_friend",
    "lovers",
    "sibling",
    "parent_child",
    "senior_junior",
    "teacher",
    "work",
    "rival",
    "master_servant",
]
Age = Literal["unknown", "older", "same", "younger"]
Tone = Literal["unknown", "polite", "warm", "teasing", "rough", "cold"]
GenderValue = Literal["unknown", "male", "female", "other"]
# Which convention the book's Vietnamese follows (ADR-0004).
AddressStyle = Literal["modern", "classic"]

BONDS: tuple[str, ...] = get_args(Bond)
STYLES: tuple[str, ...] = get_args(AddressStyle)
STYLE_LABELS: dict[str, str] = {
    "modern": "Light novel hiện đại (học đường, đời thường)",
    "classic": "Tiểu thuyết cổ điển / văn học dịch",
}
AGES: tuple[str, ...] = get_args(Age)
TONES: tuple[str, ...] = get_args(Tone)

# Shown to the user (review screen, bible editor) and to the model (Phase 1 prompt).
BOND_LABELS: dict[str, str] = {
    "unknown": "Chưa rõ",
    "stranger": "Người lạ / mới gặp",
    "classmate": "Bạn cùng lớp / cùng khối",
    "friend": "Bạn bè",
    "childhood_friend": "Bạn thuở nhỏ",
    "lovers": "Người yêu / vợ chồng",
    "sibling": "Anh chị em ruột",
    "parent_child": "Cha mẹ / con",
    "senior_junior": "Tiền bối / hậu bối",
    "teacher": "Thầy cô / học trò",
    "work": "Đồng nghiệp, cấp trên / cấp dưới",
    "rival": "Đối thủ / kẻ thù",
    "master_servant": "Chủ / tớ, bề trên / bề dưới (vua quan, quý tộc, người hầu)",
}
# "age" is standing (vai vế) as Vietnamese address sees it: years, school year, or rank — a
# young lady is "older" than her old butler, a teacher than any student (ADR-0004).
AGE_LABELS: dict[str, str] = {
    "unknown": "Chưa rõ",
    "older": "A ở vai trên B (lớn tuổi hơn, khóa trên, bề trên)",
    "same": "Ngang vai (cùng tuổi / cùng khối)",
    "younger": "A ở vai dưới B (nhỏ tuổi hơn, khóa dưới, bề dưới)",
}
TONE_LABELS: dict[str, str] = {
    "unknown": "Chưa rõ",
    "polite": "Lịch sự",
    "warm": "Thân thiện",
    "teasing": "Hay cà khịa, chí chóe",
    "rough": "Suồng sã, mày-tao",
    "cold": "Lạnh nhạt, giữ khoảng cách",
}


class Relation(BaseModel):
    """What A is to B, seen from A (one direction of a pair)."""

    model_config = ConfigDict(extra="ignore", frozen=True)
    bond: Bond = "unknown"
    age: Age = "unknown"  # A compared with B; same school year counts as "same"
    tone: Tone = "unknown"  # how A talks to B


_SPELLINGS = {
    "lover": "lovers",
    "couple": "lovers",
    "siblings": "sibling",
    "classmates": "classmate",
    "friends": "friend",
    "childhood_friends": "childhood_friend",
    "senpai": "senior_junior",
    "kouhai": "senior_junior",
    "teacher_student": "teacher",
    "colleague": "work",
    "coworker": "work",
    "rivals": "rival",
    "master": "master_servant",
    "servant": "master_servant",
    "lord": "master_servant",
    "maid": "master_servant",
    "butler": "master_servant",
}


def _pick(value: str, allowed: tuple[str, ...]) -> str:
    key = "_".join(value.strip().lower().replace("-", " ").split())
    key = _SPELLINGS.get(key, key)
    return key if key in allowed else "unknown"


def lenient_relation(bond: str, age: str, tone: str) -> Relation:
    """A relation from model output: a value outside the lists becomes "unknown" (no rule then
    matches and the pair goes to review) instead of rejecting a whole paid reply."""
    return Relation.model_validate(
        {"bond": _pick(bond, BONDS), "age": _pick(age, AGES), "tone": _pick(tone, TONES)}
    )


class RulesError(ValueError):
    """The rule file cannot be used; the message says which rule and why."""


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    bond: list[Bond] = Field(default_factory=list)  # empty = any value
    age: list[Age] = Field(default_factory=list)
    tone: list[Tone] = Field(default_factory=list)
    a_gender: list[GenderValue] = Field(default_factory=list)
    b_gender: list[GenderValue] = Field(default_factory=list)
    # Whether the narration calls them ông, bà… (``is_elder``); None = either.
    a_elder: bool | None = None
    b_elder: bool | None = None
    # Empty = modern only, so rules written before styles (and users' files) keep meaning
    # what they meant; a classic book uses only rules that opt in.
    style: list[AddressStyle] = Field(default_factory=list)
    terms: tuple[str, str]  # (A's word for themself, A's word for B)

    @field_validator("terms")
    @classmethod
    def _address_terms(cls, terms: tuple[str, str]) -> tuple[str, str]:
        for t in terms:
            if not is_address_term(t):
                raise ValueError(f"không phải từ xưng hô tiếng Việt: {t!r}")
        return (terms[0].strip(), terms[1].strip())

    @property
    def self_term(self) -> str:
        return self.terms[0]

    @property
    def other_term(self) -> str:
        return self.terms[1]

    def matches(
        self,
        rel: Relation,
        a_gender: str,
        b_gender: str,
        style: str = "modern",
        *,
        a_elder: bool = False,
        b_elder: bool = False,
    ) -> bool:
        if style not in (self.style or ["modern"]):
            return False
        if self.a_elder not in (None, a_elder) or self.b_elder not in (None, b_elder):
            return False
        checks: tuple[tuple[list[str], str], ...] = (
            (list(self.bond), rel.bond),
            (list(self.age), rel.age),
            (list(self.tone), rel.tone),
            (list(self.a_gender), a_gender),
            (list(self.b_gender), b_gender),
        )
        return all(not allowed or value in allowed for allowed, value in checks)


_ELDER_WORDS = {"ông": "male", "lão": "male", "bà": "female", "cụ": ""}


def is_elder(ref_in_narration: str | None) -> bool:
    """The story calls them ông, bà, lão, cụ: past the age of tớ/cậu and anh/em with friends."""
    return (ref_in_narration or "").strip().lower().split(" ")[0] in _ELDER_WORDS


def known_gender(gender: str, ref_in_narration: str | None) -> str:
    """``gender``, or what "ông"/"bà" in the narration tells when the notebook does not know."""
    word = (ref_in_narration or "").strip().lower().split(" ")[0]
    return _ELDER_WORDS.get(word) or gender if gender == "unknown" else gender


@dataclass(frozen=True, slots=True)
class Resolved:
    self_term: str
    other_term: str
    rule_id: str

    def pair(self) -> tuple[str, str]:
        return (self.self_term, self.other_term)


def _parse(text: str, where: str) -> list[Rule]:
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise coded(
            RulesError(f"{where}: TOML lỗi: {exc}"), "rules_bad_toml", where=where, reason=str(exc)
        ) from exc
    rules: list[Rule] = []
    for i, item in enumerate(raw.get("rule", [])):
        try:
            rules.append(Rule.model_validate(item))
        except ValidationError as exc:
            # A local config file the user wrote: naming the rejected value helps them fix it.
            why = "; ".join(
                f"{'.'.join(map(str, e['loc'])) or 'rule'}: {e['msg']}"
                f" (giá trị: {e.get('input')!r})"
                for e in exc.errors()
            )
            name = item.get("id", f"#{i + 1}") if isinstance(item, dict) else f"#{i + 1}"
            raise coded(
                RulesError(f"{where}: quy tắc {name}: {why}"),
                "rules_bad_rule",
                where=where,
                name=name,
                reason=str(why),
            ) from exc
    ids = [r.id for r in rules]
    if dup := sorted({x for x in ids if ids.count(x) > 1}):
        raise coded(
            RulesError(f"{where}: id trùng: {', '.join(dup)}"),
            "rules_duplicate_ids",
            where=where,
            ids=", ".join(dup),
        )
    return rules


@functools.cache
def default_rules() -> tuple[Rule, ...]:
    text = (resources.files("yomiflow.content.bible") / "xungho.toml").read_text(encoding="utf-8")
    return tuple(_parse(text, "xungho.toml mặc định"))


def load_rules(user_file: Path | None = None) -> list[Rule]:
    """Default rules, with the user's file applied: same id replaces in place, new ids go first."""
    rules = list(default_rules())
    if user_file is None or not user_file.is_file():
        return rules
    user = _parse(user_file.read_text(encoding="utf-8"), str(user_file))
    by_id = {r.id: r for r in user}

    def override(default: Rule) -> Rule:
        mine = by_id.pop(default.id, default)
        # A file written before styles ("keep the id, change the words") must not take a
        # family rule out of classic books: an override without ``style`` keeps the default's.
        # The same for one written before the elder conditions.
        kept = {
            name: getattr(default, name)
            for name in ("style", "a_elder", "b_elder")
            if name not in mine.model_fields_set or (name == "style" and not mine.style)
        }
        return mine.model_copy(update=kept)

    replaced = [override(r) for r in rules]
    return [r for r in user if r.id in by_id] + replaced


def resolve(
    rel: Relation,
    *,
    a_gender: str,
    b_gender: str,
    rules: Sequence[Rule],
    style: str = "modern",
    a_elder: bool = False,
    b_elder: bool = False,
) -> Resolved | None:
    """The first rule matching this relation, or None: then a person (or the model) must choose."""
    if rel.age == "same":  # an old man's friend of his age is old, whatever the story calls them
        a_elder = b_elder = a_elder or b_elder
    for rule in rules:
        if rule.matches(rel, a_gender, b_gender, style, a_elder=a_elder, b_elder=b_elder):
            return Resolved(rule.self_term, rule.other_term, rule.id)
    return None
