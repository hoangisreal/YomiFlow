"""QA findings: run the checks, page through the issues, resolve or switch them off."""

from __future__ import annotations

import functools
import logging
import sqlite3
from collections import Counter
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import edge_key
from yomiflow.engines.qa.checks import SWITCHABLE_CODES, run_qa
from yomiflow.engines.qa.leftovers import EN_STOPWORDS, plain
from yomiflow.engines.qa.line_checks import Issue, spoken, unambiguous_notes, who_to_whom
from yomiflow.engines.translate import reviewer
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import Settings
from yomiflow.usecases.services.segments import SegmentView, _segment_views

logger = logging.getLogger(__name__)


def qa(settings: Settings, volume_id: int, *, chapter_ids: list[int] | None = None) -> list[Issue]:
    """Run the checks; ``chapter_ids`` looks only at those chapters (a trial, a partial run)."""
    with open_db(settings.db_path) as conn:
        return qa_chapters(conn, volume_id, chapter_ids)


def qa_chapters(
    conn: sqlite3.Connection, volume_id: int, chapter_ids: list[int] | None
) -> list[Issue]:
    """:func:`run_qa` on some chapters, or (None) on the volume. The lines of chapters nobody
    asked to translate are no findings: a trial of one chapter listed the rest of the book."""
    if chapter_ids is None:
        return run_qa(conn, volume_id)
    ids = [s.id for c in chapter_ids for s in repo.list_segments(conn, chapter_id=c)]
    return run_qa(conn, volume_id, segment_ids=ids)


def _checked_if_cut_short[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Check the lines again when a step that mends them ends early (Stop, Ctrl-C, an empty
    budget); its args are ``(settings, volume_id, ...)``. A step checks them itself once it is
    done, but until then a line it has mended stays on the list, and the next run pays for it
    again."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return fn(*args, **kwargs)
        except BaseException:
            settings, volume_id = args[0], args[1]
            assert isinstance(settings, Settings) and isinstance(volume_id, int)
            try:
                with open_db(settings.db_path) as conn:
                    # Not the lines still to be translated, or translated again: a finding there
                    # would have the next step pay to mend a text about to be replaced.
                    ids = [s.id for s in repo.list_segments(conn, volume_id=volume_id)]
                    trs = repo.get_translations(conn, ids)
                    ids = [i for i, tr in trs.items() if tr.flag not in repo.OLD_TEXT_FLAGS]
                    run_qa(conn, volume_id, segment_ids=ids)
            except Exception as exc:  # what ended the step is what the user has to see
                logger.warning("chưa kiểm tra lại được tập %d: %s", volume_id, exc)
            raise

    return wrapper


def list_issues(
    settings: Settings, volume_id: int, *, include_resolved: bool = False
) -> list[repo.QaIssueRow]:
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        return repo.list_qa_issues(conn, volume_id=volume_id, include_resolved=include_resolved)


IssueGroup = Literal["certain", "notebook", "guess"]
# Findings the notebook decides (an address pair, a confirmed term): "check the notebook".
NOTEBOOK_CODES = frozenset({"pronoun", "glossary"})


def issue_group(issue: repo.QaIssueRow) -> IssueGroup:
    """How sure a finding is, as the finished volume page groups them."""
    if issue.severity == "error":
        return "certain"
    return "notebook" if issue.code in NOTEBOOK_CODES else "guess"


class IssueKind(BaseModel):
    code: str
    issues: int
    lines: int  # distinct lines carrying it


class AddressEvidence(BaseModel):
    key: str
    related: int
    flagged: int
    segment_id: int
    chapter_id: int
    example: str


def _address_evidence(
    conn: sqlite3.Connection,
    volume_id: int,
    every: list[repo.QaIssueRow],
    page: list[repo.QaIssueRow],
) -> dict[int, list[AddressEvidence]]:
    """Join a stored volume warning to today's dialogue notes, not to a guessed first edge.
    A pair can have several successive forms of address. Show the evidence for each separately."""
    suspects = {
        i.id: i.message.removeprefix("Cặp xưng hô ").split(":")[0].split(" bị ")[0]
        for i in page
        if i.code == "bible_suspect"
    }
    if not suspects:
        return {}
    vol = repo.get_volume(conn, volume_id)
    bible = load_bible(conn, vol.series_id)
    flagged = {(i.segment_id, i.message.split(":")[0]) for i in every if i.code == "pronoun"}
    chapters = {c.id: c.ordinal for c in repo.list_chapters(conn, volume_id)}
    segments = repo.list_segments(conn, volume_id=volume_id)
    trs = repo.get_translations(conn, [s.id for s in segments])
    speech = Counter(
        u.segment_id
        for u in repo.list_utterances(conn, [s.id for s in segments])
        if u.kind == "speech"
    )
    groups: dict[tuple[str, str], dict[int, AddressEvidence]] = {}
    for s in segments:
        tr = trs.get(s.id)
        if not tr or not tr.notes or tr.human_locked:
            continue
        quotes = spoken(plain(tr.text))
        if len(quotes) != speech[s.id]:
            continue
        for note in unambiguous_notes(tr.notes):
            pair = who_to_whom(bible, note.speaker, note.addressee)
            if not pair or not 1 <= note.utterance <= len(quotes):
                continue
            speaker, dst = pair
            label = f"{speaker.code}→{note.addressee}"
            if label not in suspects.values():
                continue
            edge = bible.effective_edge(
                speaker.id, dst, (vol.ordinal, chapters[s.chapter_id], s.ordinal)
            )
            if edge is None:
                continue
            key = edge_key(edge)
            rows = groups.setdefault((label, key), {})
            rows[s.id] = AddressEvidence(
                key=key,
                related=1,
                flagged=int((s.id, label) in flagged),
                segment_id=s.id,
                chapter_id=s.chapter_id,
                example=plain(tr.text)[:320],
            )
    out: dict[int, list[AddressEvidence]] = {}
    for iid, label in suspects.items():
        for (name, _), rows in groups.items():
            if name != label:
                continue
            sample = max(rows.values(), key=lambda r: r.flagged)
            out.setdefault(iid, []).append(
                sample.model_copy(
                    update={"related": len(rows), "flagged": sum(r.flagged for r in rows.values())}
                )
            )
    return out


class IssueItem(BaseModel):
    address: list[AddressEvidence] | None = None
    issue: repo.QaIssueRow
    line: SegmentView | None  # the flagged line (None for a volume-level finding)
    before: str | None  # the lines around it, as shown (translation, else the source)
    after: str | None
    resolvable: bool  # an AI review would take it on


class IssuePage(BaseModel):
    """One page of a volume's open issues, with the counts the inbox needs for all of them."""

    total: int  # issues matching the filter
    kinds: list[IssueKind]  # every open issue of the volume, by code (filter ignored)
    resolvable: int  # of these, how many an AI review would take on (job "resolve-issues")
    segment_ids: list[int]  # distinct lines of the matching issues, in issue order
    items: list[IssueItem]


def issue_page(
    settings: Settings,
    volume_id: int,
    *,
    code: str | None = None,
    group: IssueGroup | None = None,
    offset: int = 0,
    limit: int = 50,
) -> IssuePage:
    """Open issues filtered by code or group, ``limit`` of them from ``offset`` with their
    lines; instead of every issue and every line of the book."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        every = repo.list_qa_issues(conn, volume_id=volume_id)
        kinds: dict[str, tuple[int, set[int]]] = {}
        for i in every:
            n, lines = kinds.get(i.code, (0, set()))
            if i.segment_id is not None:
                lines.add(i.segment_id)
            kinds[i.code] = (n + 1, lines)
        translations = repo.get_translations(conn, list({x for _, s in kinds.values() for x in s}))
        for_ai = {i.id for i in reviewer.resolvable(every, translations)}
        chosen = [
            i
            for i in every
            if (code is None or i.code == code) and (group is None or issue_group(i) == group)
        ]
        page = chosen[offset : offset + limit]
        evidence = _address_evidence(conn, volume_id, every, page)
        wanted = {i.segment_id for i in page if i.segment_id is not None}
        order: list[int] = []
        if wanted:
            order = [
                r[0]
                for r in conn.execute(
                    "SELECT id FROM segment WHERE volume_id = ? ORDER BY chapter_id, ordinal",
                    (volume_id,),
                )
            ]
        at = {sid: n for n, sid in enumerate(order)}
        near = {
            order[n + d] for sid in wanted for d in (-1, 1) if 0 <= (n := at[sid]) + d < len(order)
        }
        segs = {s.id: s for s in repo.get_segments(conn, sorted(wanted | near))}
        views = {
            v.segment.id: v
            for v in _segment_views(conn, volume_id, [segs[s] for s in sorted(wanted)])
        }
        shown = repo.get_translations(conn, sorted(near))

    def text(n: int) -> str | None:
        if not 0 <= n < len(order):
            return None
        sid = order[n]
        tr = shown.get(sid) or (views[sid].translation if sid in views else None)
        return tr.text if tr else segs[sid].plain_text

    items = [
        IssueItem(
            issue=i,
            address=evidence.get(i.id),
            line=views.get(i.segment_id) if i.segment_id is not None else None,
            before=text(at[i.segment_id] - 1) if i.segment_id is not None else None,
            after=text(at[i.segment_id] + 1) if i.segment_id is not None else None,
            resolvable=i.id in for_ai,
        )
        for i in page
    ]
    return IssuePage(
        total=len(chosen),
        kinds=[IssueKind(code=c, issues=n, lines=len(s)) for c, (n, s) in sorted(kinds.items())],
        resolvable=len(for_ai),
        segment_ids=list(dict.fromkeys(i.segment_id for i in chosen if i.segment_id is not None)),
        items=items,
    )


def rerun_qa(settings: Settings, volume_id: int) -> list[repo.QaIssueRow]:
    """Run the offline checks again and return the open issues (no LLM call)."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        run_qa(conn, volume_id)
        return repo.list_qa_issues(conn, volume_id=volume_id)


class KeptPhrase(BaseModel):
    added: bool  # False when the notebook already kept it
    issues: list[repo.QaIssueRow]  # the volume's open issues after the checks ran again


def keep_phrase(settings: Settings, volume_id: int, phrase: str) -> KeptPhrase:
    """Teach the notebook a phrase to leave untranslated (a title, a name, a sound effect).

    Saved as a confirmed glossary entry with source == target, so translation keeps it too, and the
    English checks skip it as a whole phrase (``leftovers.keep_phrases``). The checks run again, so
    every other line flagged only for it clears at once.
    """
    from yomiflow.content.bible.model import KEEP_CATEGORY, GlossaryEntry

    phrase = phrase.strip()
    if not phrase or phrase.casefold() in EN_STOPWORDS:
        # "the" kept as is would hide every English leftover and go into every prompt.
        raise coded(
            ValueError(f"“{phrase}” là tiếng Anh thường, không phải tên hay danh xưng cần giữ"),
            "keep_plain_english",
            phrase=phrase,
        )
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        vol = repo.get_volume(conn, volume_id)
        with transaction(conn):
            bible = load_bible(conn, vol.series_id)
            key = phrase.casefold()
            same = [g for g in bible.glossary if key in (n.strip().casefold() for n in g.names())]
            added = not any(g.category == KEEP_CATEGORY for g in same)
            if added:
                # The user's choice wins over a term the notebook translated: it becomes kept.
                # Its names in the other language keep their translation.
                source = phrase
                for g in same:
                    source = next(n.strip() for n in g.names() if n.strip().casefold() == key)
                    others = [n for n in g.names() if n.strip().casefold() != key]
                    if others:
                        g.source, *g.aliases = others
                    else:
                        bible.glossary.remove(g)
                bible.glossary.append(
                    GlossaryEntry(
                        source=source, target=source, category=KEEP_CATEGORY, status="confirmed"
                    )
                )
                save_bible(conn, vol.series_id, bible)
        run_qa(conn, volume_id)
        return KeptPhrase(added=added, issues=repo.list_qa_issues(conn, volume_id=volume_id))


class QaRule(BaseModel):
    code: str
    on: bool


def qa_rules(settings: Settings, volume_id: int) -> list[QaRule]:
    """The style checks of this volume's series and whether each runs (all on by default)."""
    with open_db(settings.db_path) as conn:
        off = repo.qa_rules_off(conn, repo.get_volume(conn, volume_id).series_id)
    return [QaRule(code=c, on=c not in off) for c in sorted(SWITCHABLE_CODES)]


def set_qa_rule(settings: Settings, volume_id: int, code: str, on: bool) -> list[QaRule]:
    """Switch one style check on or off for the whole series, then re-check every active volume
    of it (free): open findings drive paid steps (fix_pronouns, refine hints), so a volume left
    with findings of a check switched off would still pay to act on them."""
    if code not in SWITCHABLE_CODES:
        raise coded(ValueError(f"không tắt được mục soát {code!r}"), "check_required", check=code)
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        series_id = repo.get_volume(conn, volume_id).series_id
        with transaction(conn):
            repo.set_qa_rule(conn, series_id, code, on=on)
        for vol in repo.list_volumes(conn, series_id=series_id):
            run_qa(conn, vol.id)
    return qa_rules(settings, volume_id)


def resolve_issue(settings: Settings, issue_id: int) -> repo.QaIssueRow:
    with open_db(settings.db_path) as conn:
        repo.get_qa_issue(conn, issue_id)
        repo.resolve_qa_issue(conn, issue_id)
        return repo.get_qa_issue(conn, issue_id)
