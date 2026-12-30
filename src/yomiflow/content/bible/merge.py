"""Put what Phase 1 read in one volume into the notebook of its series (ADR-0003)."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from typing import NamedTuple

from yomiflow.content.bible.match import term_key
from yomiflow.content.bible.model import (
    OUTWEIGHS_A_GUESS,
    REFERENCE,
    Bible,
    Character,
    Edge,
    assign_codes,
    edge_key,
    free_id,
)

logger = logging.getLogger(__name__)


def _same_person(bible: Bible, nc: Character) -> Character | None:
    """The character ``nc`` is, when a canonical name ties them: ``nc``'s name is one of theirs,
    or one of ``nc``'s aliases is their name. Two people sharing only a nickname (what a third
    person calls one of them) are not merged (ADR-0003)."""
    found = bible.by_name(nc.name)
    if found is not None:
        return found
    for alias in nc.aliases:
        found = bible.by_name(alias)
        if found is not None and term_key(found.name) == term_key(alias):
            return found
    return None


class NamedLines(NamedTuple):
    """Which lines hold a name. Lines, not counts: one line can hold two names of a person."""

    translated: AbstractSet[int] = frozenset()  # in the other volumes, translated already
    here: AbstractSet[int] = frozenset()  # in the volume just read


def _lines_with(names: Iterable[str], lines: Mapping[str, NamedLines]) -> NamedLines:
    held = [lines.get(n.strip().lower(), NamedLines()) for n in names]
    return NamedLines(
        frozenset().union(*(h.translated for h in held)), frozenset().union(*(h.here for h in held))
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
                and e.terms_from not in OUTWEIGHS_A_GUESS
            )
        ]
        merged.proposals = [
            p
            for p in merged.proposals
            if not (p.source_volume == volume and p.terms_from != REFERENCE)
        ]
    id_map: dict[str, str] = {}
    strangers: set[str] = set()  # ids in ``new``: who they are mapped to may be somebody else too
    corrected: set[str] = set()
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
            taken |= set(merged.retired_codes)
            nc.code = "" if nc.code in taken else nc.code
            merged.characters.append(nc)
            # Edges of `new` still use the original id: map it to the (possibly renamed) one.
            id_map[original_id] = nc.id
            continue
        id_map[nc.id] = existing.id
        # A name someone else already answers to stays with them: with both, their lines and pairs
        # would go to whoever comes first.
        taken_names = {n for n in nc.names() if merged.by_name(n) not in (None, existing)}
        used = _lines_with([*existing.names(), *(set(nc.names()) - taken_names)], lines)
        other_gender = "unknown" not in (nc.gender, existing.gender) and (
            nc.gender != existing.gender
        )
        if other_gender and existing.id in corrected:
            continue  # the series' own person again, as a chapter's narrator, from before that
        if other_gender and (
            existing.status != "proposed" or len(used.translated) >= max(len(used.here), 1)
        ):
            # A brother and a sister share a surname, or this volume misread the person. Either
            # way the one the series knows better stays, and so do their forms of address.
            logger.info("%s: read as %s in volume %d; left out", existing.name, nc.gender, volume)
            strangers.add(nc.id)
            continue
        if other_gender:
            corrected.add(existing.id)
        if other_gender and used.translated:
            # The series misread them: what followed from that goes with it, but not their names.
            # Without translated lines nothing was weighed: the last reading may be the wrong one.
            existing.narrator_self = existing.ref_in_narration = ""
            merged.edges = [
                e
                for e in merged.edges
                if existing.id not in (e.src, e.dst)
                or e.status != "proposed"
                or e.terms_from in OUTWEIGHS_A_GUESS
            ]
        if taken_names:
            logger.info("%s: %s already name someone else; dropped", existing.name, taken_names)
        existing.aliases = sorted(
            {*existing.aliases, *(n for n in nc.names() if merged.by_name(n) is None)}
        )
        if existing.status == "proposed":
            for field in ("name_vi", "descriptor", "narrator_self", "ref_in_narration"):
                value = getattr(nc, field)
                if field != "descriptor" and used.translated and getattr(existing, field):
                    continue
                # A name taken from the user's reference translation beats the model's guess.
                if value and not (field == "name_vi" and existing.origin == REFERENCE):
                    setattr(existing, field, value)
            if nc.gender != "unknown":
                existing.gender = nc.gender
    assign_codes(merged)
    # A person left out this time keeps what an earlier run read of them in this volume.
    left_out = {id_map[s] for s in strangers} - {id_map[c] for c in id_map if c not in strangers}
    for before, now in ((old.edges, merged.edges), (old.proposals, merged.proposals)):
        now.extend(
            e.model_copy(deep=True)
            for e in before
            if e.source_volume == volume
            and left_out & {*e.pair()}
            and not corrected & {*e.pair()}
            and e not in now
        )

    # In story order, whatever order the model listed them in: each is compared with the one in
    # force before it, and "back to the old words" would be dropped if the change came later.
    for ne in sorted(new.edges, key=Edge.anchor_key):
        if ne.src in strangers or ne.dst in strangers:
            continue
        edge = ne.model_copy(
            update={
                "src": id_map.get(ne.src, ne.src),
                "dst": id_map.get(ne.dst, ne.dst),
                "source_volume": volume,
            }
        )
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
            if current.terms_from in OUTWEIGHS_A_GUESS:
                # The words stay as theirs; the relation is still useful to the reviewer.
                current.relation = current.relation or edge.relation
            elif current.status == "proposed" and edge.relation is not None:
                current.relation, current.terms_from = edge.relation, edge.terms_from
                current.suggested = edge.suggested  # the model's pair travels with its facts
        elif current.status != "proposed" or current.terms_from in OUTWEIGHS_A_GUESS:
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
        same_name = not ng.aliases and term_key(cur_g.source) == term_key(ng.source)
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
                in_use = _lines_with(other.names(), lines).translated
                if in_use and other.target != cur_g.target:
                    if used.translated or not guess:
                        continue  # translated volumes use both words, or this one is settled
                    cur_g.target = other.target
                merged.glossary.remove(other)
            if other is not cur_g:
                cur_g.aliases.append(name)
    # A rerun replaces this volume's proposed narrators instead of stacking them; reviewed stay,
    # and so does the narrator of a chapter that a partial run could not read.
    narrators = [p for p in new.pov if p.volume == volume and p.character not in strangers]
    told = {p.chapter for p in narrators}
    merged.pov = [
        p
        for p in merged.pov
        if p.volume != volume
        or p.status != "proposed"
        or not (p.chapter in told or (replace and p.character not in left_out))
    ]
    reviewed = {(p.chapter, p.scene) for p in merged.pov if p.volume == volume}
    merged.pov.extend(
        p.model_copy(update={"character": id_map.get(p.character, p.character)})
        for p in narrators
        if (p.chapter, p.scene) not in reviewed
    )
    return merged
