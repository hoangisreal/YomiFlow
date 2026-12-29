"""Pronoun pairs between characters: checked against the rules, fixed or inherited."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Sequence

from yomiflow.content.bible.terms import is_address_term
from yomiflow.content.bible.xungho import (
    Resolved,
    Rule,
    is_elder,
    known_gender,
    load_rules,
    resolve,
)
from yomiflow.engines.prescan.cues import honorific_facts
from yomiflow.engines.prescan.prompts import (
    EDGE_FIX_SYSTEM,
    MAP_MAX_OUTPUT,
    MAP_MAX_OUTPUT_REASONING,
)
from yomiflow.engines.prescan.schema import EdgeFixes, Reduced, ReducedEdge
from yomiflow.infra.llm.errors import (
    FatalProviderError,
    ProviderError,
    RefusalError,
    TruncatedError,
)
from yomiflow.infra.llm.jsonout import ask_json
from yomiflow.infra.llm.runtime import LLMRunner

logger = logging.getLogger(__name__)


def edge_ok(edge: ReducedEdge) -> bool:
    return is_address_term(edge.self_term) and is_address_term(edge.other_term)


# Period/fantasy style: the rule table only covers modern settings so far, so a model
# suggesting these keeps its pair (ADR-0004, red-v3) and the pair goes to review.
_ARCHAIC = frozenset(
    {"ta", "ngươi", "huynh", "đệ", "tỷ", "muội", "trẫm", "khanh", "ngài", "bổn", "nương", "lão"}
)


def gender_by_name(reduced: Reduced) -> dict[str, str]:
    """Lower-cased name or alias → gender, to resolve rules before the bible exists."""
    out: dict[str, str] = {}
    for c in reduced.characters:
        gender = known_gender(c.gender.strip().lower() or "unknown", c.ref_in_narration)
        for n in [c.name, *c.aliases]:
            out.setdefault(n.strip().lower(), gender)
    return out


def elder_names(reduced: Reduced) -> frozenset[str]:
    """Lower-cased names and aliases of the characters the narration calls ông, bà…"""
    return frozenset(
        n.strip().lower()
        for c in reduced.characters
        if is_elder(c.ref_in_narration)
        for n in [c.name, *c.aliases]
    )


def by_rule(
    edge: ReducedEdge,
    genders: dict[str, str],
    rules: Sequence[Rule],
    style: str = "modern",
    elders: frozenset[str] = frozenset(),
) -> Resolved | None:
    """The rule-table pair for this edge, or None (no facts, no rule, or archaic style)."""
    if edge.relation is None:
        return None
    words = f"{edge.self_term} {edge.other_term}".lower().split()
    if any(w in _ARCHAIC for w in words):
        return None
    return resolve(
        edge.relation.relation(),
        a_gender=genders.get(edge.src.strip().lower(), "unknown"),
        b_gender=genders.get(edge.dst.strip().lower(), "unknown"),
        rules=rules,
        style=style,
        a_elder=edge.src.strip().lower() in elders,
        b_elder=edge.dst.strip().lower() in elders,
    )


def inherit_pair_facts(reduced: Reduced) -> Reduced:
    """An edge without facts or words (an anchored change of call name: the prompt asks for a
    relation only "if it changes too") takes them from the pair's first edge that has them."""

    def pair(e: ReducedEdge) -> tuple[str, str]:
        return (e.src.strip().lower(), e.dst.strip().lower())

    base: dict[tuple[str, str], ReducedEdge] = {}
    for e in sorted(reduced.edges, key=lambda e: (e.chapter or 0, e.segment or 0)):
        if e.relation is not None or (e.self_term and e.other_term):
            base.setdefault(pair(e), e)
    edges = []
    for e in reduced.edges:
        src = base.get(pair(e))
        if src is not None and src is not e and e.relation is None and not e.self_term:
            e = e.model_copy(
                update={
                    "relation": src.relation,
                    "self_term": src.self_term,
                    "other_term": src.other_term,
                }
            )
        edges.append(e)
    return reduced.model_copy(update={"edges": edges})


def edge_facts(reduced: Reduced) -> Reduced:
    """Facts the code can fill or correct before the rule table reads them."""
    return honorific_facts(inherit_pair_facts(reduced))


def fix_edges(
    runner: LLMRunner,
    model: str,
    reduced: Reduced,
    rules: Sequence[Rule] | None = None,
    style: str = "modern",
    *,
    before_call: Callable[[], None] = lambda: None,
    stored: dict[str, str] | None = None,
) -> Reduced:
    """One targeted repair call for edges whose terms are names, not Vietnamese pronouns.

    The first paid run put "Aoyama-san"/"Senpai" in other_term for most edges, which left the
    translator without a pronoun and made QA flag correct lines. Fixing only the bad edges is a
    small call; anything still wrong is dropped later in :func:`reduced_to_bible`. Edges the
    rule table decides are skipped: their terms are replaced anyway. Since red-v3 the model
    may leave the terms empty; a pair no rule covers (a colleague, an unknown gender) is
    repaired here too instead of vanishing from the bible.

    A model that does not manage loses the pairs. One that could not be asked (no budget, no
    connection, a refused key) ends the step instead: the reduce reply is kept, so trying again
    asks only this. ``stored`` keeps the reply by its request.
    """
    rules = load_rules() if rules is None else rules
    reduced = edge_facts(reduced)
    genders = gender_by_name(reduced)
    elders = elder_names(reduced)
    bad = [
        i
        for i, e in enumerate(reduced.edges)
        if not (e.self_term and e.other_term and edge_ok(e))
        and by_rule(e, genders, rules, style, elders) is None
    ]
    if not bad:
        return reduced
    logger.warning(
        "%d quan hệ xưng hô thiếu từ tiếng Việt và không quy tắc nào quyết định; "
        "đang nhờ model sửa",
        len(bad),
    )
    cast = "\n".join(f"- {c.name} ({c.gender}): {c.descriptor}" for c in reduced.characters)
    payload = json.dumps(
        [reduced.edges[i].model_dump(exclude={"evidence"}) for i in bad], ensure_ascii=False
    )
    user = f"# Nhân vật\n{cast}\n\n# Cạnh cần sửa\n{payload}"
    key = hashlib.sha256(f"{model}\x1f{EDGE_FIX_SYSTEM}\x1f{user}".encode()).hexdigest()[:16]
    if stored is not None and key in stored:
        fixes = EdgeFixes.model_validate_json(stored[key])
    else:
        before_call()
        try:
            fixes = ask_json(
                runner,
                model=model,
                system=EDGE_FIX_SYSTEM,
                user=user,
                schema=EdgeFixes,
                purpose="prescan.fix_edges",
                # The same room as for a chapter: thinking counts too, and a cut reply loses the
                # pairs.
                max_output_tokens=MAP_MAX_OUTPUT
                if runner.thinking in {None, "off"}
                else MAP_MAX_OUTPUT_REASONING,
            )
        except FatalProviderError:
            raise
        except (RefusalError, TruncatedError, ProviderError) as exc:
            logger.warning("sửa quan hệ xưng hô thất bại (%s); các quan hệ lỗi sẽ bị bỏ", exc)
            return reduced
        if stored is not None:
            stored[key] = fixes.model_dump_json()
    by_key = {(f.src, f.dst, f.chapter, f.segment): f for f in fixes.edges}
    edges = list(reduced.edges)
    for i in bad:
        old = edges[i]
        new = by_key.get((old.src, old.dst, old.chapter, old.segment))
        if new is not None and edge_ok(new):
            edges[i] = old.model_copy(
                update={
                    "self_term": new.self_term,
                    "other_term": new.other_term,
                    "call_name": new.call_name
                    or old.call_name
                    or ("" if is_address_term(old.other_term) else old.other_term),
                }
            )
    return reduced.model_copy(update={"edges": edges})
