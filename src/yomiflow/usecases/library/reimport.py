"""Segment a volume again from its source or a corrected file, carrying its translation over."""

from __future__ import annotations

import re
import sqlite3
import tempfile
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from difflib import SequenceMatcher
from pathlib import Path

from pydantic import BaseModel, Field

from yomiflow.content.segment.structure import (
    SESSION_TOKEN_CAP,
)
from yomiflow.engines.align.learn import REPLY_EVENT
from yomiflow.engines.lines import check_line
from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.carry import carry_reviews
from yomiflow.infra.store import repo
from yomiflow.shared.errors import coded
from yomiflow.shared.source_lang import SourceLang
from yomiflow.usecases.library.importing import (
    PreparedImport,
    prepare_import,
    source_file,
    store_volume,
    warn_if_guessed,
    write_volume,
)


class LostEdit(BaseModel):
    segment_id: int  # in the archived volume
    source: str
    text: str


# Share of the new book's paragraphs that must match the volume for a reimport to be taken as
# the same book (a fixed edition) rather than another one.
SAME_BOOK_SHARE = 0.5


class ReimportReport(BaseModel):
    volume_id: int
    archived_volume_id: int
    kept: int = 0  # translations carried to the new segmentation (locked ones included)
    locked_kept: int = 0
    locked_tag_mismatch: list[int] = Field(default_factory=list)  # new segment ids to fix by hand
    dropped: int = 0  # machine text whose placeholders no longer fit: retranslate
    lost: int = 0  # translated segments with no counterpart in the new segmentation
    untranslated: int = 0  # segments of the new volume without any translation
    locked_lost: list[LostEdit] = Field(default_factory=list)  # hand edits with no new home
    # New segment ids of hand edits placed on a repeated or moved paragraph: worth a look.
    locked_moved: list[int] = Field(default_factory=list)


_NOTE_NO = re.compile(r"⟦\s*\d+#")


def reimport_volume(
    conn: sqlite3.Connection,
    volume_id: int,
    src: Path | None,
    *,
    books_dir: Path,
    session_cap: int = SESSION_TOKEN_CAP,
    encoding: str | None = None,
    source_name: str | None = None,
    force: bool = False,
    source_lang: SourceLang | None = None,
) -> ReimportReport:
    """Re-segment a volume (its stored source, or a fixed book) and carry translations over.

    A new volume replaces the old one, which is archived untouched (ADR-0001).
    Segments match by (document, source hash), then by plain text, in book order.
    The volume keeps its source language unless ``source_lang`` changes it (ADR-0018).
    """
    repo.require_active(conn, volume_id)
    if src is None and encoding:
        # The library keeps an EPUB, already decoded: only the TXT itself can be read again.
        raise ValueError(
            "--encoding chỉ dùng được khi đưa lại tệp TXT: reimport <id> <tệp.txt> --encoding <tên>"
        )
    old_vol = repo.get_volume(conn, volume_id)
    lang: SourceLang = source_lang or ("ja" if old_vol.source_lang == "ja" else "en")
    if src is None:
        # The stored source is always the EPUB the library keeps; the volume keeps the digest
        # of what the user imported (a TXT's), or that TXT could be imported again unnoticed.
        with prepare_import(
            source_file(old_vol.source_path, books_dir),
            books_dir,
            session_cap,
            source_digest=old_vol.source_sha256,
            lang=lang,
        ) as prep:
            return _reimport_prepared(conn, volume_id, prep, src=None, force=force)
    from yomiflow.content.formats import ensure_epub

    with tempfile.TemporaryDirectory(prefix="yomiflow-import-") as work:
        converted = ensure_epub(src, Path(work), encoding=encoding, name=source_name)
        warn_if_guessed(source_name or src.name, converted.encoding, converted.guessed_encoding)
        with prepare_import(
            converted.path,
            books_dir,
            session_cap,
            source_digest=converted.source_sha256,
            lang=lang,
            name=source_name or src.name,
        ) as prep:
            return _reimport_prepared(conn, volume_id, prep, src=src, force=force)


def _in_same_order(old: list[str], new: list[str]) -> list[tuple[int, int]]:
    """Positions (old, new) of the equal lines that stand in the same order in both lists, so
    the neighbours of a repeated line tell which copy it is."""
    # Equal ends are most of an edition; the matcher is slow on many equal lines.
    head = tail = 0
    while head < min(len(old), len(new)) and old[head] == new[head]:
        head += 1
    while tail < min(len(old), len(new)) - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    pairs = [(i, i) for i in range(head)]
    pairs += [(len(old) - i, len(new) - i) for i in range(1, tail + 1)]
    a, b = old[head : len(old) - tail], new[head : len(new) - tail]
    for block in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        pairs += [(head + block.a + k, head + block.b + k) for k in range(block.size)]
    return pairs


def _reimport_prepared(
    conn: sqlite3.Connection, volume_id: int, prep: PreparedImport, *, src: Path | None, force: bool
) -> ReimportReport:
    # Everything below is one write transaction, reads included: a double submit or a job
    # writing to the old volume meanwhile cannot slip between the check and the copy.
    with write_volume(conn, prep):
        repo.require_active(conn, volume_id)
        old = repo.get_volume(conn, volume_id)
        old_segs = repo.list_segments(conn, volume_id=volume_id)
        old_trs = repo.get_translations(conn, [s.id for s in old_segs])
        by_hash: dict[tuple[str, str], deque[repo.SegmentRow]] = defaultdict(deque)
        by_text: dict[str, deque[repo.SegmentRow]] = defaultdict(deque)
        for s in old_segs:
            by_hash[(s.doc_path, s.source_hash)].append(s)
            by_text[s.plain_text].append(s)
        used: set[int] = set()
        new_segs = [seg for ch in prep.chapters for seg in ch.segments]
        # One to one, as they are carried over below: a "* * *" the old book has once says nothing
        # about sixty of them. Equal hashes have equal text.
        matched = (
            Counter(s.plain_text for s in old_segs)
            & Counter(seg.skeleton.plain for seg in new_segs)
        ).total()
        # The volume's own file is the same book whatever share matches: newer rules can cut one
        # giant segment into more pieces than the volume has other lines.
        same_file = prep.digest == old.source_sha256
        other_book = bool(old_segs) and not same_file and matched < len(new_segs) * SAME_BOOK_SHARE
        if other_book and not force:
            # A fixed edition shares most paragraphs; another volume of the series shares almost
            # none and would silently replace this one (test report 2026-12-15).
            raise coded(
                ValueError(
                    f"{src.name if src else 'tệp nguồn'} có vẻ là sách khác: chỉ {matched}/"
                    f"{len(new_segs)} đoạn khớp với tập {volume_id}; hãy nhập thành tập mới "
                    "(dòng lệnh: --force để vẫn thay tập này)"
                ),
                "reimport_other_book",
                matched=matched,
                total=len(new_segs),
                volume=volume_id,
            )

        def take(
            queue: deque[repo.SegmentRow], where: Callable[[repo.SegmentRow], int], at: int
        ) -> tuple[repo.SegmentRow | None, bool]:
            """The free old segment nearest the new one (a repeated paragraph has several), and
            whether there was a choice to make."""
            free = [s for s in queue if s.id not in used]
            if not free:
                return None, False
            s = min(free, key=lambda s: abs(where(s) - at))  # ties: the earliest, as before
            used.add(s.id)
            return s, len(free) > 1

        repo.archive_volume(conn, volume_id)
        new_id, rows = store_volume(
            conn,
            prep,
            series_id=old.series_id,
            ordinal=old.ordinal,
            # Another book brings its own title; a fixed edition keeps the one the user knows.
            title=prep.title if other_book and prep.title else old.title,
        )
        report = ReimportReport(volume_id=new_id, archived_volume_id=volume_id)
        new_ordinal = {r.id: r.ordinal for r in repo.list_segments(conn, volume_id=new_id)}
        # Volume-wide reading order: a segment's ordinal counts within its chapter only, and the
        # text fallback pairs lines across chapters.
        old_pos = {s.id: i for i, s in enumerate(old_segs)}

        def volume_pos(s: repo.SegmentRow) -> int:
            return old_pos[s.id]

        # Lines that kept their order first, so their neighbours tell repeated ones apart: with
        # a paragraph added above, the nearest "No." is the next one, and two swapped places.
        same_doc: dict[int, repo.SegmentRow] = {}
        for doc in {seg.doc_path for seg, _id in rows}:
            was = [s for s in old_segs if s.doc_path == doc]
            now = [(pos, seg.hash) for pos, (seg, _id) in enumerate(rows) if seg.doc_path == doc]
            for i, k in _in_same_order([s.source_hash for s in was], [h for _pos, h in now]):
                same_doc[now[k][0]] = was[i]
        used.update(s.id for s in same_doc.values())
        # Then the lines of renamed or split documents, by text over the whole volume.
        left = [s for s in old_segs if s.id not in used]
        rest = [(pos, seg.skeleton.plain) for pos, (seg, _id) in enumerate(rows)]
        rest = [(pos, text) for pos, text in rest if pos not in same_doc]
        pairs = _in_same_order([s.plain_text for s in left], [text for _pos, text in rest])
        same_text = {rest[k][0]: left[i] for i, k in pairs}
        used.update(s.id for s in same_text.values())

        carried: dict[int, int] = {}  # old segment → the new one that has its translation
        for pos, (seg, seg_id) in enumerate(rows):
            queue = by_hash[(seg.doc_path, seg.hash)]
            match, choice = same_doc.get(pos), len(queue) > 1
            if match is None and pos not in same_text:
                match, choice = take(queue, _doc_index, seg.index)
            # A paragraph that changed document, or one of several repeats that shifted, may
            # sit somewhere else now: a hand edit landing there is listed for a look.
            moved = choice and match is not None and match.doc_index != seg.index
            if match is None:
                copies = by_text[seg.skeleton.plain]
                match, choice = same_text.get(pos), len(copies) > 1
                if match is None:
                    match, choice = take(copies, volume_pos, pos)
                moved = match is not None and (choice or match.doc_path != seg.doc_path)
            tr = old_trs.get(match.id) if match is not None else None
            if match is None or tr is None:
                continue
            fits = check_line(seg.text, tr.text) is None
            if not fits and not tr.human_locked:
                report.dropped += 1  # machine text: retranslate rather than ship broken tags
                continue
            notes = _NOTE_NO.sub(f"⟦{new_ordinal[seg_id]}#", tr.notes)
            if tr.raw_text is not None and check_line(seg.text, tr.raw_text) is not None:
                # Rules start from raw_text: it must fit the new markup as well as text does.
                tr = tr.model_copy(update={"raw_text": None})
            repo.carry_translation(conn, segment_id=seg_id, tr=tr, notes=notes)
            repo.carry_dismissals(conn, from_segment=match.id, to_segment=seg_id, text=tr.text)
            carried[match.id] = seg_id
            report.kept += 1
            if tr.human_locked:
                report.locked_kept += 1
                if not fits:
                    report.locked_tag_mismatch.append(seg_id)
                if moved:
                    report.locked_moved.append(seg_id)
        unmatched = [s for s in old_segs if s.id in old_trs and s.id not in used]
        report.lost = len(unmatched)
        # A hand edit whose source paragraph changed has nowhere to go: list it, never drop it
        # silently (it stays readable in the archived volume).
        report.locked_lost = [
            LostEdit(segment_id=s.id, source=s.plain_text[:200], text=old_trs[s.id].text)
            for s in unmatched
            if old_trs[s.id].human_locked
        ]
        repo.move_costs(conn, from_volume=volume_id, to_volume=new_id)
        # Paid for, and found again by the text it is about.
        repo.move_events(conn, from_volume=volume_id, to_volume=new_id, kind=REPLY_EVENT)
        if old.source_lang == prep.lang:
            # Switching source language requires a fresh Phase 1 run (ADR-0018).
            _carry_phase1(conn, volume_id, new_id)
        repo.apply_overrides(conn, volume_id=new_id)  # before the turns: they replay this text
        _rebuild_turns(conn, new_id)
        carry_reviews(conn, old_volume=volume_id, new_volume=new_id, lines=carried)
        repo.carry_volume_dismissals(conn, from_volume=volume_id, to_volume=new_id)
        segs = repo.list_segments(conn, volume_id=new_id)
        current = repo.settled(repo.get_translations(conn, [s.id for s in segs]))
        report.untranslated = len(segs) - len(current)
        if asked := repo.open_start_over(conn, volume_id):
            # The marks of a start-over came along: so does what it asked for.
            repo.add_event(
                conn, volume_id=new_id, kind=repo.START_OVER_EVENT, payload=asked.payload
            )
        status = old.status
        if segs and not report.untranslated:
            status = "translated"
        elif status == "translated":
            status = "translating"  # lines to translate again: "translated" would hide them
        repo.set_volume_status(conn, new_id, status)
        repo.add_event(conn, volume_id=new_id, kind="reimport", payload=report.model_dump())
        repo.add_event(conn, volume_id=volume_id, kind="replaced", payload={"by": new_id})
    return report


def _doc_index(s: repo.SegmentRow) -> int:
    return s.doc_index


def _carry_phase1(conn: sqlite3.Connection, old_id: int, new_id: int) -> None:
    """Reading ahead and its review follow a reimport: the series notebook did not change, so
    the new volume must not pay for Phase 1 again nor ask for approval again. Map checkpoints
    follow only chapters whose text is unchanged (a rerun maps the others again)."""

    def chapters(vol: int) -> dict[tuple[int, tuple[str, ...]], int]:
        return {
            (
                c.ordinal,
                tuple(s.source_hash for s in repo.list_segments(conn, chapter_id=c.id)),
            ): c.id
            for c in repo.list_chapters(conn, vol)
        }

    new = chapters(new_id)
    same = {old: new[key] for key, old in chapters(old_id).items() if key in new}
    repo.carry_prescan(conn, from_volume=old_id, to_volume=new_id, chapters=same)
    # The carried text is as old as before: scenes waiting for a notebook change still wait.
    repo.note_bible_change(
        conn,
        new_id,
        repo.pending_bible_changes(conn, old_id),
        narrated=repo.narrated_before(conn, old_id),
    )
    done = repo.latest_event(conn, volume_id=old_id, kind="prescan.done")
    if done is None or not repo.phase1_done(conn, old_id):  # never read, or to be read again
        return
    approved = repo.bible_approved(conn, old_id)
    repo.add_event(conn, volume_id=new_id, kind="prescan.done", payload=done)
    if approved:
        repo.add_event(conn, volume_id=new_id, kind="bible.approved", payload={})


def _rebuild_turns(conn: sqlite3.Connection, volume_id: int) -> None:
    """Stored session turns for scenes that are fully translated, as the engine writes them.

    Without them the engine would translate those scenes again on the next run.
    """
    for ch in repo.list_chapters(conn, volume_id):
        for sc in repo.list_scenes(conn, ch.id):
            segs = repo.list_segments(conn, scene_id=sc.id)
            trs = repo.get_translations(conn, [s.id for s in segs])
            if not segs or len(trs) != len(segs):
                continue
            need = [s for s in segs if not trs[s.id].human_locked]
            utts = repo.list_utterances(conn, [s.id for s in need])
            ordinal = {s.id: s.ordinal for s in need}
            utt_ids = [
                f"{ordinal[u.segment_id]}#{u.idx}" + ("(nghĩ)" if u.kind == "thought" else "")
                for u in utts
            ]
            request = prompt.scene_request(sc.ordinal, [s.ordinal for s in need], utt_ids)
            # base_text: the replayed answer is the model's own (pre-rules) text, as the engine
            # stores it; rule output replayed as its words would be rewritten twice later.
            response = "\n".join(
                f"[{s.ordinal}] {trs[s.id].base_text}"
                + (f" {trs[s.id].notes}" if trs[s.id].notes else "")
                for s in segs
            )
            repo.put_scene_turn(
                conn,
                scene_id=sc.id,
                request=request,
                response=response,
                snapshot_hash="reimport",
                model=next((trs[s.id].model for s in segs if trs[s.id].model), "") or "",
            )
