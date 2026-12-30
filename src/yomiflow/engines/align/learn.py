"""Learn names, terms and forms of address from aligned pairs; pick style examples.

The one paid step of the feature (ADR-0017): batches of confidently aligned English/Vietnamese
pairs go to the notebook model (the Phase 1 map route, same budget, lock and JSON validation).
Every answer is checked against the Vietnamese text it claims to quote before it counts, and
what survives lands in the series notebook as *proposed* entries with evidence: the user
reviews them like Phase 1 results, and nothing they already set is overwritten.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import sqlite3
import threading
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from yomiflow.content.bible.model import (
    GROUP,
    MAX_EXAMPLE_CHARS,
    MAX_STYLE_EXAMPLES,
    REFERENCE,
    Anchor,
    Bible,
    Character,
    Edge,
    GlossaryEntry,
    StyleExample,
    free_id,
    slugify,
)
from yomiflow.content.bible.terms import is_address_term
from yomiflow.engines.align.store import HIGH_CONFIDENCE, ReferenceAlignment
from yomiflow.engines.pool import run_pool
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    FatalProviderError,
    LLMError,
    MissingAPIKeyError,
)
from yomiflow.infra.llm.jsonout import ask_json
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.store import repo

# The off-peak gate and the job runner already know this one: a stop before merging.
from yomiflow.shared.errors import Cancelled

logger = logging.getLogger(__name__)

LEARN_VERSION = "lrn-v1"
LEARN_VERSION_JA = f"{LEARN_VERSION}-ja-v1"
LEARN_HEADER = "TASK: learn reference"
REPLY_EVENT = "reference.reply"  # one batch's answer, until a run has heard them all
# Input per call (English + Vietnamese characters) and for the whole volume: a volume is
# ~1M characters of both, but names and address pairs repeat; dialogue carries them.
BATCH_CHARS = 30_000
MAX_LEARN_CHARS = 240_000
MAX_OUTPUT_TOKENS = 8_000
OUTPUT_TOKENS_GUESS = 1_500  # per batch, for the estimate
CHARS_PER_TOKEN = 3.5  # mixed English/Vietnamese
MIN_EVIDENCE_CHARS = 6
MAX_EVIDENCE = 3

_INTRO = """You compare an English light novel (usually translated from Japanese) with a Vietnamese
translation of it that readers already know. Pairs of paragraphs are numbered [k]: "EN" is the
English, "VI" the Vietnamese. Report how THIS Vietnamese translation renders things, only what
the Vietnamese text actually shows:
- names: each character's name in English and exactly as the Vietnamese text writes it.
- terms: proper nouns and setting-specific terms other than people (places, skills, items,
  organisations, titles), English and the Vietnamese used. Skip ordinary words and terms left
  identical to the English."""
_SPEAKERS = """Use the English names
  from the known characters for speaker and listener; "*group" when talking to several people."""
# The JSON keys stay "en": the reply has one shape whatever the source.
_INTRO_JA = """You compare a Japanese light novel, in the original Japanese, with a Vietnamese
translation of it that readers already know. Pairs of paragraphs are numbered [k]: "JA" is the
Japanese (｜base《reading》 is furigana), "VI" the Vietnamese. Report how THIS Vietnamese
translation renders things, only what the Vietnamese text actually shows:
- names: each character's name ("en": romanised as under "Known characters"; for a new one in
  modified Hepburn without macrons, family name first) and exactly as the Vietnamese text
  writes it.
- terms: proper nouns and setting-specific terms other than people (places, skills, items,
  organisations, titles): "en" is the term as the Japanese text writes it, without furigana,
  and "vi" the Vietnamese used. Skip ordinary words."""
_SPEAKERS_JA = """Use the romanised
  names from the known characters for speaker and listener; "*group" when talking to several
  people."""

LEARN_SYSTEM = f"""{LEARN_HEADER}
{_INTRO}
- address: for every speaker → listener pair in the dialogue, the word the speaker uses for
  themself (self) and for the listener (other) in the VIETNAMESE line. Only Vietnamese pronouns
  or kinship words (tôi, tớ, mình, tao, cậu, bạn, mày, anh, em, chị, cô, ông, ta, ngươi...); a
  name or honorific the speaker calls the listener by goes in call_name. {_SPEAKERS}
- evidence: copy an exact excerpt (at most 20 words) of the VI text that shows the entry, and
  give its pair number.
Never guess: leave out anything the text does not show. At most 40 names, 40 terms and 60
address entries.
Return JSON only, exactly in this shape (every list may be empty):
{{"names": [{{"en": "...", "vi": "...", "pair": 1, "evidence": "..."}}],
 "terms": [{{"en": "...", "vi": "...", "category": "place|skill|item|organisation|title|term",
            "pair": 1, "evidence": "..."}}],
 "address": [{{"speaker": "...", "listener": "...", "self": "...", "other": "...",
              "call_name": "", "pair": 1, "evidence": "..."}}]}}"""
LEARN_SYSTEM_JA = LEARN_SYSTEM.replace(_INTRO, _INTRO_JA).replace(_SPEAKERS, _SPEAKERS_JA)


def learn_prompt(lang: str) -> tuple[str, str]:
    """(system prompt, its version) for a volume's source language (ADR-0018)."""
    if lang == "ja":
        return LEARN_SYSTEM_JA, LEARN_VERSION_JA
    return LEARN_SYSTEM, LEARN_VERSION


def _str(v: object) -> object:
    # NFC like the reference text (reader.py): a model may answer "tớ" as t + o + combining
    # marks, which would fail every comparison and land in the notebook as a lookalike.
    if isinstance(v, str):
        return unicodedata.normalize("NFC", v)
    return "" if v is None else v


Loose = Annotated[str, BeforeValidator(_str)]


class LearnedName(BaseModel):
    en: Loose = ""
    vi: Loose = ""
    pair: int | None = None
    evidence: Loose = ""


class LearnedTerm(LearnedName):
    category: Loose = "term"


class LearnedAddress(BaseModel):
    model_config = ConfigDict(populate_by_name=True)  # "self"/"other" in the JSON
    speaker: Loose = ""
    listener: Loose = ""
    self_term: Loose = Field(default="", alias="self")
    other_term: Loose = Field(default="", alias="other")
    call_name: Loose = ""
    pair: int | None = None
    evidence: Loose = ""


class LearnReply(BaseModel):
    names: list[LearnedName] = Field(default_factory=list)
    terms: list[LearnedTerm] = Field(default_factory=list)
    address: list[LearnedAddress] = Field(default_factory=list)


# ------------------------------------------------------------------ batches
@dataclass(frozen=True, slots=True)
class PairText:
    chapter: int
    en: str
    vi: str


_QUOTE = re.compile(r"[“”\"«»「」]")


def learn_pairs(conn: sqlite3.Connection, alignment: ReferenceAlignment) -> list[PairText]:
    """Confident pairs in book order; past MAX_LEARN_CHARS, those with dialogue or names."""
    text = {s.id: s.plain_text for s in repo.list_segments(conn, volume_id=alignment.volume_id)}
    pairs: list[PairText] = []
    for ch in alignment.chapters:
        if ch.en_ordinal is None:
            continue
        for p in ch.pairs:
            if p.score < HIGH_CONFIDENCE:
                continue
            en = " ".join(text.get(i, "") for i in p.en).strip()
            vi = " ".join(ch.vi_paragraphs[i] for i in p.vi if i < len(ch.vi_paragraphs)).strip()
            if en and vi:
                pairs.append(PairText(ch.en_ordinal, en, vi))
    if sum(len(p.en) + len(p.vi) for p in pairs) <= MAX_LEARN_CHARS:
        return pairs
    rich = [p for p in pairs if _QUOTE.search(p.vi) or re.search(r"\b[A-Z][a-z]+", p.en[1:])]
    total = sum(len(p.en) + len(p.vi) for p in rich)
    if total <= MAX_LEARN_CHARS:
        return rich
    # Every n-th pair, so the whole book (later chapters' new names) is still seen.
    return rich[:: math.ceil(total / MAX_LEARN_CHARS)]


def batches(pairs: Sequence[PairText], limit: int = BATCH_CHARS) -> list[list[PairText]]:
    out: list[list[PairText]] = []
    size = 0
    for p in pairs:
        n = len(p.en) + len(p.vi)
        if out and size + n <= limit:
            out[-1].append(p)
            size += n
        else:
            out.append([p])
            size = n
    return out


def batch_message(batch: Sequence[PairText], known: Sequence[str], lang: str = "en") -> str:
    source = "JA" if lang == "ja" else "EN"
    lines = ["Known characters: " + (", ".join(known) if known else "(none yet)"), ""]
    for k, p in enumerate(batch, start=1):
        lines += [f"[{k}] {source}: {p.en}", f"[{k}] VI: {p.vi}"]
    return "\n".join(lines)


def estimate_tokens(pairs: Sequence[PairText]) -> tuple[int, int, int]:
    """(calls, input tokens, output tokens) of a learn run over ``pairs``."""
    groups = batches(pairs)
    chars = sum(len(p.en) + len(p.vi) for p in pairs) + len(groups) * len(LEARN_SYSTEM)
    return len(groups), int(chars / CHARS_PER_TOKEN), len(groups) * OUTPUT_TOKENS_GUESS


# ------------------------------------------------------------------ checking answers
_NORM = str.maketrans(
    {"“": '"', "”": '"', "‘": "'", "’": "'", "\u2014": "-", "\u2013": "-", "…": "..."}
)


def _norm(text: str) -> str:
    # casefold() can decompose (e.g. "ẞ"), so NFC comes last, after it.
    return unicodedata.normalize("NFC", " ".join(text.translate(_NORM).casefold().split()))


def _has_word(haystack: str, word: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(_norm(word))}(?!\w)", haystack) is not None


def _grounded(evidence: str, batch: Sequence[PairText], pair: int | None) -> str:
    """The parts of the excerpt that really are in the Vietnamese text (of its pair, when the
    number is valid); "" when one is not. Bits too short to prove anything may add a word."""
    where = [batch[pair - 1]] if pair is not None and 0 < pair <= len(batch) else batch
    hay = " ".join(_norm(p.vi) for p in where)
    # Whole words only: "anh về" is not in "nhanh về".
    pieces = [re.sub(r"^\W+|\W+$", "", x) for x in _norm(evidence).split("...")]
    long = [x for x in pieces if len(x) >= MIN_EVIDENCE_CHARS]
    if not long or not all(_has_word(hay, x) for x in long):
        return ""
    return " ... ".join(x for x in pieces if x in long or (x and _has_word(hay, x)))


@dataclass
class Tally:
    """Answers that passed the checks, counted across batches."""

    names: dict[str, Counter[str]] = field(default_factory=dict)
    terms: dict[str, Counter[str]] = field(default_factory=dict)
    address: dict[tuple[str, str], Counter[tuple[str, str, str]]] = field(default_factory=dict)
    spelling: dict[str, str] = field(default_factory=dict)  # casefold → first spelling seen
    categories: dict[str, str] = field(default_factory=dict)
    evidence: dict[str, list[str]] = field(default_factory=dict)
    dropped: int = 0

    def _spell(self, name: str) -> str:
        name = " ".join(name.split())
        return self.spelling.setdefault(name.casefold(), name)

    def _quote(self, key: str, text: str) -> None:
        found = self.evidence.setdefault(key, [])
        text = " ".join(text.split())
        if text and text not in found and len(found) < MAX_EVIDENCE:
            found.append(text)

    def add(self, reply: LearnReply, batch: Sequence[PairText]) -> None:
        vi_text = _norm(" ".join(p.vi for p in batch))
        for n in reply.names:
            if not (n.en.strip() and n.vi.strip()) or not _has_word(vi_text, n.vi):
                self.dropped += 1
                continue
            en = self._spell(n.en)
            self.names.setdefault(en.casefold(), Counter())[" ".join(n.vi.split())] += 1
            self._quote(
                f"name:{en.casefold()}", n.evidence if _grounded(n.evidence, batch, n.pair) else ""
            )
        for t in reply.terms:
            if (
                not (t.en.strip() and t.vi.strip())
                or t.vi.casefold().strip() == t.en.casefold().strip()
                or not _has_word(vi_text, t.vi)
            ):
                self.dropped += 1
                continue
            en = self._spell(t.en)
            self.terms.setdefault(en.casefold(), Counter())[" ".join(t.vi.split())] += 1
            self.categories.setdefault(en.casefold(), t.category or "term")
            self._quote(
                f"term:{en.casefold()}", t.evidence if _grounded(t.evidence, batch, t.pair) else ""
            )
        for a in reply.address:
            words = (a.self_term.strip().lower(), a.other_term.strip().lower())
            shown = _grounded(a.evidence, batch, a.pair)
            if (
                not (a.speaker.strip() and a.listener.strip())
                or not all(is_address_term(w) for w in words)
                # The quote must show the words, or it proves nothing about them.
                or not any(_has_word(shown, w) for w in words)
            ):
                self.dropped += 1
                continue
            speaker = self._spell(a.speaker)
            listener = (
                GROUP
                if a.listener.strip().lower() in {"*group", "group"}
                else self._spell(a.listener)
            )
            key = (speaker.casefold(), listener.casefold())
            call = " ".join(a.call_name.split())
            self.address.setdefault(key, Counter())[(words[0], words[1], call)] += 1
            self._quote(f"address:{key[0]}>{key[1]}", a.evidence)


# ------------------------------------------------------------------ merge into the notebook
class MergeReport(BaseModel):
    added: int = 0  # new characters, terms and address pairs
    updated: int = 0  # unreviewed entries that took the translation's words
    confirmed: int = 0  # entries the translation agrees with (evidence added)
    proposals: int = 0  # differ from what you reviewed: suggested, not applied
    kept: list[str] = Field(default_factory=list)  # what differs from your choices, readable


def merge_learned(bible: Bible, tally: Tally, *, volume: int) -> MergeReport:
    """Put what was learnt into ``bible`` as proposed entries; reviewed ones are never changed.

    A value the user reviewed (confirmed/pinned, or address words they chose) that the
    translation contradicts stays as it is: the difference becomes a proposal (edges) or a line
    in the report. Unreviewed values (Phase 1 guesses) take the translation's words.
    """
    report = MergeReport()

    def name_of(key: str) -> str:
        return tally.spelling.get(key, key)

    def character(key: str) -> Character:
        en = name_of(key)
        found = bible.by_name(en)
        if found is None:
            found = Character(id=free_id(bible, slugify(en)), name=en, origin=REFERENCE)
            bible.characters.append(found)
            report.added += 1
        return found

    for key, votes in tally.names.items():
        vi = votes.most_common(1)[0][0]
        evidence = tally.evidence.get(f"name:{key}", [])
        existing = bible.by_name(name_of(key))
        if existing is None:
            c = character(key)
            c.name_vi, c.evidence = vi, evidence
            continue
        if existing.name_vi == vi:
            existing.evidence = list(dict.fromkeys(existing.evidence + evidence))[:MAX_EVIDENCE]
            if existing.status == "proposed":  # a later guess must not replace it
                existing.origin = REFERENCE
            report.confirmed += 1
        elif existing.status != "proposed":
            report.kept.append(
                f"{existing.name}: bạn chọn “{existing.name_vi}”, bản dịch viết “{vi}”"
            )
        else:
            existing.name_vi, existing.origin, existing.evidence = vi, REFERENCE, evidence
            report.updated += 1

    character_names = {n.casefold() for c in bible.characters for n in c.names()}
    for key, votes in tally.terms.items():
        if key in character_names:
            continue  # a name is a character, not a glossary term
        vi = votes.most_common(1)[0][0]
        evidence = tally.evidence.get(f"term:{key}", [])
        g = bible.term(key)
        if g is None:
            bible.glossary.append(
                GlossaryEntry(
                    source=name_of(key),
                    target=vi,
                    category=tally.categories.get(key, "term"),
                    origin=REFERENCE,
                    evidence=evidence,
                )
            )
            report.added += 1
        elif g.target == vi:
            g.evidence = list(dict.fromkeys(g.evidence + evidence))[:MAX_EVIDENCE]
            if g.status == "proposed":
                g.origin = REFERENCE
            report.confirmed += 1
        elif g.status != "proposed":
            report.kept.append(f"{g.source}: bạn chọn “{g.target}”, bản dịch viết “{vi}”")
        elif g.source.casefold() != key:
            # Found by its name in the other language: the volumes in that one keep their word.
            report.kept.append(f"{g.source}: sổ tay ghi “{g.target}”, bản dịch viết “{vi}”")
        else:
            g.target, g.origin, g.evidence = vi, REFERENCE, evidence
            report.updated += 1

    anchor = None if volume <= 1 else Anchor(volume=volume, chapter=1, segment=1)
    for (src_key, dst_key), pair_votes in tally.address.items():
        self_term, other_term, call = pair_votes.most_common(1)[0][0]
        src = character(src_key)
        dst_id = GROUP if dst_key == GROUP else character(dst_key).id
        if src.id == dst_id:
            continue
        evidence = tally.evidence.get(f"address:{src_key}>{dst_key}", [])
        edge = Edge(
            src=src.id,
            dst=dst_id,
            self_term=self_term,
            other_term=other_term,
            call_name=call,
            anchor=anchor,
            evidence=evidence,
            source_volume=volume,
            terms_from=REFERENCE,
        )
        current = bible.effective_edge(src.id, dst_id, edge.anchor_key())
        if current is None:
            bible.edges.append(edge)
            report.added += 1
        elif (current.self_term, current.other_term) == (self_term, other_term):
            current.evidence = list(dict.fromkeys(current.evidence + evidence))[:6]
            changed_call = False
            if current.status == "proposed" and current.terms_from != "user":
                # Seen in the translation: a Phase 1 rerun must not change these words now.
                current.terms_from = REFERENCE
                if not current.call_name and call:
                    current.call_name = call
                    changed_call = True
            if changed_call:
                report.updated += 1
            else:
                report.confirmed += 1
        elif current.status != "proposed" or current.terms_from == "user":
            if not any(
                (p.src, p.dst, p.self_term, p.other_term) == (src.id, dst_id, self_term, other_term)
                for p in bible.proposals
            ):
                bible.proposals.append(edge)
                report.proposals += 1
            dst_name = "*group" if dst_id == GROUP else name_of(dst_key)
            report.kept.append(
                f"{src.name} → {dst_name}: bạn chọn {current.self_term}/{current.other_term}, "
                f"bản dịch dùng {self_term}/{other_term}"
            )
        elif current.anchor_key() != edge.anchor_key():
            # An earlier volume's guess: it still holds up to here, so this volume's words start
            # a new anchor (as merge_bibles does) instead of rewriting how earlier volumes read.
            bible.edges.append(edge)
            report.added += 1
        else:
            current.self_term, current.other_term = self_term, other_term
            current.call_name = call or current.call_name
            current.terms_from, current.evidence = REFERENCE, evidence
            current.suggested, current.doubt = None, ""
            report.updated += 1
    return report


# ------------------------------------------------------------------ the paid run


def ask_batches(
    runner: LLMRunner,
    model: str,
    groups: Sequence[Sequence[PairText]],
    known: Sequence[str],
    *,
    concurrency: int,
    progress: Callable[[float, str], None],
    cancel: threading.Event,
    before_call: Callable[[str], None],
    lang: str = "en",
    stored: Mapping[str, LearnReply] | None = None,
    keep: Callable[[str, LearnReply], None] | None = None,
) -> tuple[Tally, int]:
    """Ask every batch; returns the checked answers and how many batches failed.

    ``keep`` gets each answer as it comes, under its batch's key. Handed back as ``stored``, it is
    not asked, and paid, for again after a run that stopped."""
    system, _version = learn_prompt(lang)
    # Without the names known so far: they only help the spelling, and a run adds to them.
    asked = ("\x1f".join((model, system, batch_message(g, [], lang))) for g in groups)
    keys = [hashlib.sha256(text.encode()).hexdigest() for text in asked]
    replies = {k: stored[key] for k, key in enumerate(keys) if stored and key in stored}
    failed: list[LLMError] = []
    lock = threading.Lock()
    stop = threading.Event()
    done = len(replies)

    def one(k: int) -> None:
        nonlocal done
        if cancel.is_set():
            return
        before_call(model)
        if cancel.is_set() or stop.is_set():  # another batch failed for all during the wait
            return
        try:
            reply = ask_json(
                runner,
                model=model,
                system=system,
                user=batch_message(groups[k], known, lang),
                schema=LearnReply,
                purpose="reference.learn",
                max_output_tokens=MAX_OUTPUT_TOKENS,
            )
        except FatalProviderError, BudgetExceededError, MissingAPIKeyError:
            stop.set()
            raise  # every other batch would fail the same way
        except LLMError as exc:
            logger.warning("học từ bản dịch: lô %d lỗi: %s", k + 1, exc)
            with lock:
                failed.append(exc)
            return
        if keep is not None:
            keep(keys[k], reply)
        with lock:
            replies[k] = reply
            done += 1
            # A fixed form the app translates (desktop/app/src/lib/jobs/progress.ts).
            progress(0.05 + 0.9 * done / len(groups), f"học {done}/{len(groups)}")

    def halt() -> None:
        cancel.set()  # also ends the wait for off-peak hours
        runner.stop_calls()

    todo = [k for k in range(len(groups)) if k not in replies]
    run_pool(one, todo, workers=concurrency, halt=halt)
    if cancel.is_set():
        raise Cancelled
    if failed and not replies:
        raise failed[0]
    tally = Tally()
    for k in sorted(replies):  # batch order, whatever order the answers came in
        tally.add(replies[k], groups[k])
    return tally, len(failed)


# ------------------------------------------------------------------ style examples
EXAMPLE_MIN_WORDS = 30
EXAMPLE_MAX_WORDS = 120
EXAMPLE_MIN_SCORE = 0.7
EXAMPLE_MAX_PAIRS = 4
AUTO_EXAMPLES = 4


class ExampleCandidate(BaseModel):
    id: str  # "<chapter>-<first English segment id>": send it back to choose this passage
    chapter: int
    source: str
    target: str
    words: int
    dialogue: int  # quoted lines in the Vietnamese


def _words(text: str) -> int:
    return len(text.split())


def example_candidates(
    conn: sqlite3.Connection, alignment: ReferenceAlignment
) -> list[ExampleCandidate]:
    """Short passages of consecutive confident pairs, rich in dialogue, best first."""
    text = {s.id: s.plain_text for s in repo.list_segments(conn, volume_id=alignment.volume_id)}
    found: list[tuple[int, ExampleCandidate]] = []
    for ch in alignment.chapters:
        if ch.en_ordinal is None:
            continue
        pairs = ch.pairs
        for start in range(len(pairs)):
            en_parts: list[str] = []
            vi_parts: list[str] = []
            best: ExampleCandidate | None = None
            for p in pairs[start : start + EXAMPLE_MAX_PAIRS]:
                if p.score < EXAMPLE_MIN_SCORE:
                    break
                en_parts.append(" ".join(text.get(i, "") for i in p.en))
                vi_parts.append(" ".join(ch.vi_paragraphs[i] for i in p.vi))
                source, target = "\n".join(en_parts), "\n".join(vi_parts)
                words = _words(target)
                if (
                    words > EXAMPLE_MAX_WORDS
                    or len(source) > MAX_EXAMPLE_CHARS
                    or len(target) > MAX_EXAMPLE_CHARS
                ):
                    break
                dialogue = sum(1 for part in vi_parts if _QUOTE.search(part))
                if words >= EXAMPLE_MIN_WORDS and dialogue:
                    best = ExampleCandidate(
                        id=f"{ch.en_ordinal}-{pairs[start].en[0]}",
                        chapter=ch.en_ordinal,
                        source=source,
                        target=target,
                        words=words,
                        dialogue=dialogue,
                    )
            if best is not None:
                address = sum(
                    1 for w in re.findall(r"\w+", best.target.lower()) if is_address_term(w)
                )
                found.append((best.dialogue * 3 + min(address, 6), best))
    found.sort(key=lambda x: (-x[0], x[1].chapter, x[1].id))
    return [c for _, c in found]


def auto_examples(candidates: Sequence[ExampleCandidate]) -> list[ExampleCandidate]:
    """The best passage of each chapter, the best few chapters, in reading order."""
    seen: set[int] = set()
    picked: list[ExampleCandidate] = []
    for c in candidates:  # best first
        if c.chapter in seen:
            continue
        seen.add(c.chapter)
        picked.append(c)
        if len(picked) == min(AUTO_EXAMPLES, MAX_STYLE_EXAMPLES):
            break
    return sorted(picked, key=lambda c: (c.chapter, c.id))


def as_examples(chosen: Sequence[ExampleCandidate]) -> list[StyleExample]:
    return [StyleExample(source=c.source, target=c.target, chapter=c.chapter) for c in chosen]
