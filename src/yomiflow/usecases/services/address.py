"""Forms of address: the rules, the review table and the series style (ADR-0004)."""

from __future__ import annotations

import sqlite3

from pydantic import BaseModel

from yomiflow.content.bible.changes import from_volume_on
from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import (
    GROUP,
    REFERENCE,
    Bible,
    Edge,
    Status,
    apply_style,
    derive_terms,
    edge_key,
    take_rule,
)
from yomiflow.content.bible.terms import is_address_term
from yomiflow.content.bible.xungho import (
    AGE_LABELS,
    BOND_LABELS,
    TONE_LABELS,
    AddressStyle,
    Relation,
    Rule,
    load_rules,
)
from yomiflow.engines.qa.volume_checks import refine_pushback, spoken_pairs
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.shared.errors import coded
from yomiflow.shared.paths import config_dir
from yomiflow.usecases.config import Settings
from yomiflow.usecases.services.notebook import BibleConflictError, _check_again, _note_changes


def address_rules() -> list[Rule]:
    """The shipped address-term rules with the user's ``<config>/xungho.toml`` applied."""
    return load_rules(config_dir() / "xungho.toml")


class AddressSuggestion(BaseModel):
    """The pair this volume's translation uses on purpose instead of the notebook's."""

    self_term: str
    other_term: str
    lines: int  # lines that speak so …
    total: int  # … of the pair's lines whose words tell the two apart


class AddressRow(BaseModel):
    """One address edge in the review list (ADR-0004)."""

    key: str  # send it back to change this edge's relation
    src: str
    dst: str
    src_name: str
    dst_name: str
    self_term: str
    other_term: str
    call_name: str
    volume: int | None  # where this way of talking starts; None = from the beginning
    chapter: int | None
    relation: Relation | None
    relation_label: str  # the relation in plain Vietnamese, "" when unknown
    terms_from: str
    source: str  # where the words come from, in plain Vietnamese
    status: Status
    lines: int  # how much the pair talks (Phase 1 map), to rank pairs
    needs_review: bool  # unreviewed and not decided by a rule, or doubted: look at these first
    doubt: str  # why this pair is doubted (honorific vs model…), "" when nothing is
    suggestion: AddressSuggestion | None  # take it or keep the pair: ``set_edge_words``


class AddressReview(BaseModel):
    revision: str  # the bible's digest: a change is refused if the bible moved on
    rows: list[AddressRow]


class RelationSaved(BaseModel):
    revision: str
    changed_characters: list[str]  # their scenes need a "bible-retranslate" job
    row: AddressRow


def _relation_label(rel: Relation | None) -> str:
    if rel is None:
        return ""
    return " · ".join((BOND_LABELS[rel.bond], AGE_LABELS[rel.age], TONE_LABELS[rel.tone]))


def _terms_source(edge: Edge, labels: dict[str, str]) -> str:
    if edge.terms_from.startswith("rule:"):
        rid = edge.terms_from.removeprefix("rule:")
        return f"Quy tắc: {labels.get(rid, rid)}"
    if edge.terms_from == "user":
        return "Bạn chọn"
    if edge.terms_from == "llm":
        return "Model đoán"
    if edge.terms_from == REFERENCE:
        return "Bản dịch tham khảo"
    return "Chưa có quan hệ"  # a bible from before relations existed


def _past(bible: Bible, edge: Edge, volume: int) -> bool:
    """Other words have replaced it by this volume; only an earlier one can still change it."""
    now = bible.effective_edge(edge.src, edge.dst, (volume, 1, 1))
    return now is not None and edge.anchor_key() < now.anchor_key()


def address_rows(
    conn: sqlite3.Connection, volume_id: int, bible: Bible, rules: list[Rule]
) -> list[AddressRow]:
    """Edges to review first (unreviewed and not rule-made), then the pairs that talk most."""
    done = repo.latest_event(conn, volume_id=volume_id, kind="prescan.done") or {}
    lines: dict[str, int] = done.get("pair_lines") or {}
    labels = {r.id: r.label for r in rules}
    # The editor's refused edits are a second voice against an edge (ADR-0004).
    pushback = {k: p.reason() for k, p in refine_pushback(conn, volume_id, bible).items()}
    suggestions = {
        k: AddressSuggestion(
            self_term=p.self_term, other_term=p.other_term, lines=p.lines, total=p.total
        )
        for k, p in spoken_pairs(conn, volume_id, bible).items()
    }

    def doubt(e: Edge) -> str:
        if e.status == "pinned" or e.terms_from == "user":
            return ""
        return " · ".join(r for r in (e.doubt, pushback.get(edge_key(e), "")) if r)

    def name(ref: str) -> str:
        if ref == GROUP:
            return "*group"
        c = bible.by_id(ref)
        return (c.name_vi or c.name) if c else ref

    ordinal = repo.get_volume(conn, volume_id).ordinal
    rows = [
        AddressRow(
            key=edge_key(e),
            src=e.src,
            dst=e.dst,
            src_name=name(e.src),
            dst_name=name(e.dst),
            self_term=e.self_term,
            other_term=e.other_term,
            call_name=e.call_name,
            volume=e.anchor.volume if e.anchor else None,
            chapter=e.anchor.chapter if e.anchor else None,
            relation=e.relation,
            relation_label=_relation_label(e.relation),
            terms_from=e.terms_from,
            source=_terms_source(e, labels),
            status=e.status,
            lines=int(lines.get(f"{e.src}>{e.dst}", 0)),
            # Pinned or typed by the user = decided; rule-made words follow their facts unless
            # those facts are doubted (an honorific overrode the model's reading).
            needs_review=e.status != "pinned"
            and e.terms_from != "user"
            and (
                not e.terms_from.startswith("rule:") or bool(doubt(e)) or edge_key(e) in suggestions
            )
            and not _past(bible, e, ordinal),
            doubt=doubt(e),
            suggestion=suggestions.get(edge_key(e)),
        )
        for e in bible.edges
    ]
    rows.sort(key=lambda r: (not r.needs_review, -r.lines, r.src_name, r.dst_name, r.key))
    return rows


def address_review(settings: Settings, volume_id: int) -> AddressReview:
    rules = address_rules()
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, repo.get_volume(conn, volume_id).series_id)
        return AddressReview(
            revision=bible.digest(), rows=address_rows(conn, volume_id, bible, rules)
        )


def flagged_pairs(settings: Settings, volume_id: int) -> int:
    """This volume's address pairs carrying a doubt the user has not settled; the pipeline waits
    on them. An earlier volume's doubts do not stop every later run: that volume's own review
    (approve) settles them, and its pushback is counted against its own attempts."""
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        bible = load_bible(conn, vol.series_id)
        pushback = refine_pushback(conn, volume_id, bible)
    return sum(
        1
        for e in bible.edges
        if e.status != "pinned"
        and e.terms_from != "user"
        and ((e.doubt and e.source_volume == vol.ordinal) or edge_key(e) in pushback)
        and not _past(bible, e, vol.ordinal)
    )


def _edge_to_edit(old: Bible, key: str, revision: str | None) -> tuple[Bible, Edge]:
    """A copy of the notebook and the one edge of it that ``key`` names; refuses a notebook that
    moved on since ``revision``."""
    if revision is not None and old.digest() != revision:
        raise coded(
            BibleConflictError("sổ tay đã đổi từ lúc bạn mở; tải lại rồi sửa tiếp"),
            "bible_changed",
        )
    new = old.model_copy(deep=True)
    found = [e for e in new.edges if edge_key(e) == key]
    if not found:
        raise coded(
            ValueError(f"không có cặp xưng hô {key!r} trong sổ tay"),
            "edge_missing",
            key=key,
        )
    if len(found) > 1:
        # Editing "the first" of two edges on one pair and anchor would be a guess.
        raise coded(
            ValueError(f"cặp xưng hô {key!r} bị trùng trong sổ tay; sửa ở bảng xưng hô trước"),
            "edge_duplicate",
            key=key,
        )
    return new, found[0]


def set_edge_words(
    settings: Settings,
    volume_id: int,
    key: str,
    self_term: str,
    other_term: str,
    *,
    revision: str | None,
) -> RelationSaved:
    """Give one edge the words the user picked, usually a row's ``suggestion``, or its own words
    to keep them against one; either way the pair is settled.

    An edge that came with an earlier volume keeps its words there: the new ones start with this
    volume. The suggested pair is what the lines already say, so taking it offers no paid
    retranslation; the free checks run again and name the few lines that differ."""
    words = (self_term.strip().lower(), other_term.strip().lower())
    rules = address_rules()
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        with transaction(conn):
            old = load_bible(conn, vol.series_id)
            new, edge = _edge_to_edit(old, key, revision)
            # Kept as stored: an imported notebook may hold a name or a capital letter.
            keep = words == (edge.self_term.strip().lower(), edge.other_term.strip().lower())
            if not keep and not all(map(is_address_term, words)):
                raise coded(
                    ValueError(f"không phải từ xưng hô tiếng Việt: {self_term!r}/{other_term!r}"),
                    "address_words_invalid",
                    words=f"{self_term}/{other_term}",
                )
            spoken = spoken_pairs(conn, volume_id, old).get(key)
            if not keep:
                edge = from_volume_on(new, edge, vol.ordinal)
                edge.self_term, edge.other_term = words
            edge.terms_from, edge.status, edge.doubt = "user", "pinned", ""
            save_bible(conn, vol.series_id, new)
            saved = load_bible(conn, vol.series_id)
            agreed = spoken is not None and words == (spoken.self_term, spoken.other_term)
            # A running job goes on writing the old pair: its lines will need the offer.
            quiet = keep or (agreed and not repo.job_holds_old_notebook(conn, volume_id))
            changed = [] if quiet else _note_changes(conn, volume_id, old, saved)
        _check_again(conn, volume_id)
        saved_key = edge_key(edge)
        row = next(r for r in address_rows(conn, volume_id, saved, rules) if r.key == saved_key)
    return RelationSaved(revision=saved.digest(), changed_characters=changed, row=row)


def set_edge_relation(
    settings: Settings,
    volume_id: int,
    key: str,
    relation: Relation,
    *,
    revision: str | None,
) -> RelationSaved:
    """Set what A is to B on one edge; the rule table then picks the words and the edge is
    pinned (the user decided). With no matching rule the words stay, the edge is confirmed
    (Phase 1 may then only propose) and stays in the "to review" group for the user to type the
    words. An edge that came with an earlier volume keeps its words there, as with
    ``set_edge_words``. ``revision=None`` skips the stale check (the web form, which saves inside
    one transaction anyway)."""
    rules = address_rules()
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        with transaction(conn):
            old = load_bible(conn, vol.series_id)
            new, edge = _edge_to_edit(old, key, revision)
            edge = from_volume_on(new, edge, vol.ordinal)
            edge.relation = relation
            edge.doubt = ""  # the user looked and decided
            if (ruled := derive_terms(new, edge, rules)) is not None:
                take_rule(edge, ruled)  # keeps the model's own pair in ``suggested``
                edge.status = "pinned"
            else:
                # The words are not the rule's any more (if they ever were); the relation is
                # still the user's decision, so a Phase 1 rerun may only propose a change.
                if edge.terms_from.startswith("rule:"):
                    edge.terms_from = "llm"
                if edge.status == "proposed":
                    edge.status = "confirmed"
            save_bible(conn, vol.series_id, new)
            saved = load_bible(conn, vol.series_id)
            changed = _note_changes(conn, volume_id, old, saved)
        _check_again(conn, volume_id)
        saved_key = edge_key(edge)
        row = next(r for r in address_rows(conn, volume_id, saved, rules) if r.key == saved_key)
    return RelationSaved(
        revision=saved.digest(),
        changed_characters=changed,
        row=row,
    )


class StyleSaved(BaseModel):
    revision: str
    address_style: AddressStyle
    changed_edges: int  # rule-decided pairs whose words changed
    changed_characters: list[str]  # their scenes need a "bible-retranslate" job


def set_address_style(
    settings: Settings, volume_id: int, style: AddressStyle, *, revision: str | None
) -> StyleSaved:
    """Switch the series' address convention (modern light novel / classic novel) and re-derive
    every pair the rule table decided; words a person typed stay (ADR-0004)."""
    rules = address_rules()
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        with transaction(conn):
            old = load_bible(conn, vol.series_id)
            if revision is not None and old.digest() != revision:
                raise coded(
                    BibleConflictError("sổ tay đã đổi từ lúc bạn mở; tải lại rồi sửa tiếp"),
                    "bible_changed",
                )
            new = old.model_copy(deep=True)
            edges = apply_style(new, style, rules)
            save_bible(conn, vol.series_id, new)
            saved = load_bible(conn, vol.series_id)
            changed = _note_changes(conn, volume_id, old, saved)
        if edges:
            _check_again(conn, volume_id)
    return StyleSaved(
        revision=saved.digest(),
        address_style=saved.address_style,
        changed_edges=len(edges),
        changed_characters=changed,
    )
