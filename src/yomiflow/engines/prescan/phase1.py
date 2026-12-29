"""Phase 1: cast list → per-chapter map (English facts + quotes) → reduce into a bible.

Map results are checkpointed per chapter, so a killed run resumes without paying twice.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
from collections.abc import Callable, Sequence
from pathlib import Path

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import (
    Bible,
    Character,
    ScenePov,
    apply_style,
    established_edges,
    free_id,
    merge_bibles,
)
from yomiflow.content.bible.xungho import (
    Rule,
    load_rules,
)
from yomiflow.engines.pool import run_pool
from yomiflow.engines.prescan.chapter_map import (
    OutputRoom,
    chapter_scenes,
    map_text,
    merge_facts,
    sample_text,
    split_for_map,
    verify_chapter_facts,
)
from yomiflow.engines.prescan.cues import japanese_address_cues
from yomiflow.engines.prescan.edges import fix_edges
from yomiflow.engines.prescan.prompts import (
    CAST_MAX_CHARS,
    CAST_MAX_CHARS_JA,
    CAST_SYSTEM,
    CAST_SYSTEM_JA,
    MAP_MAX_CHARS,
    MAP_MAX_CHARS_JA,
    MAP_MAX_OUTPUT_REASONING,
    MAP_SYSTEM,
    MAP_SYSTEM_JA,
    PROMPT_VERSION,
    PROMPT_VERSION_JA,
    REDUCE_SYSTEM,
    REDUCE_SYSTEM_COMPACT,
    REDUCE_SYSTEM_COMPACT_JA,
    REDUCE_SYSTEM_JA,
    REDUCE_VERSION,
    REDUCE_VERSION_COMPACT,
    REDUCE_VERSION_JA,
)
from yomiflow.engines.prescan.reduce import (
    aggregate,
    check_reduced,
    no_characters_on_purpose,
    pair_lines,
    reduced_to_bible,
)
from yomiflow.engines.prescan.schema import CastList, ChapterFacts, Reduced
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    ConnectionLostError,
    FatalProviderError,
    LLMError,
    MissingAPIKeyError,
)
from yomiflow.infra.llm.jsonout import BadJSONError, ask_json
from yomiflow.infra.llm.keys import redact
from yomiflow.infra.llm.runtime import LLMRunner, call_place
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect, open_db, transaction
from yomiflow.shared.errors import Cancelled, coded

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------- run
Progress = Callable[[float, str], None]


def run_prescan(
    db_path: Path,
    volume_id: int,
    *,
    map_runner: LLMRunner,
    map_model: str,
    reduce_runner: LLMRunner,
    reduce_model: str,
    concurrency: int = 4,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
    before_call: Callable[[str], None] | None = None,
    rules: Sequence[Rule] | None = None,
    checkpoint_reduce: bool = False,
    compact_reduce: bool = False,
) -> Bible:
    """``before_call(model)`` runs before each paid step (cast, every map, reduce): the
    off-peak gate waits there, and raises :class:`Cancelled` when the user stops.
    ``rules``: the address-term table (default: the shipped one).
    ``checkpoint_reduce``: reuse a stored reduce reply when the aggregated input, reduce
    version and model are unchanged (avoids paying for reduce twice on resume).
    ``compact_reduce``: opt-in compact reduce schema (``red-v5-compact``) for blind A/B."""
    conn = connect(db_path)
    try:
        return _run(
            conn,
            db_path,
            volume_id,
            map_runner,
            map_model,
            reduce_runner,
            reduce_model,
            concurrency,
            progress or (lambda _p, _m: None),
            cancel or threading.Event(),
            before_call or (lambda _model: None),
            load_rules() if rules is None else rules,
            checkpoint_reduce=checkpoint_reduce,
            compact_reduce=compact_reduce,
        )
    finally:
        conn.close()


def _named(who: str, *bibles: Bible) -> Character | None:
    """Whom a chapter means by ``who``: somebody's own name before a nickname, in any of the
    bibles, and a nickname before a code, which can be the name of somebody else."""
    low = who.strip().lower()
    ways: tuple[Callable[[Bible], Character | None], ...] = (
        lambda b: next((c for c in b.characters if c.name.strip().lower() == low), None),
        lambda b: b.by_name(who),
        lambda b: b.character(who),
    )
    return next((c for find in ways for b in bibles if (c := find(b)) is not None), None)


def _run(
    conn: sqlite3.Connection,
    db_path: Path,
    volume_id: int,
    map_runner: LLMRunner,
    map_model: str,
    reduce_runner: LLMRunner,
    reduce_model: str,
    concurrency: int,
    progress: Progress,
    cancel: threading.Event,
    before_call: Callable[[str], None],
    rules: Sequence[Rule],
    *,
    checkpoint_reduce: bool = False,
    compact_reduce: bool = False,
) -> Bible:
    volume = repo.get_volume(conn, volume_id)
    ja = volume.source_lang == "ja"
    chapters = repo.list_chapters(conn, volume_id)
    map_limit = MAP_MAX_CHARS_JA if ja else MAP_MAX_CHARS
    parts = {ch.id: split_for_map(chapter_scenes(conn, ch.id), map_limit) for ch in chapters}
    texts = {cid: "\n".join(p) for cid, p in parts.items()}
    prompt_version, reduce_version = (
        (PROMPT_VERSION_JA, REDUCE_VERSION_JA) if ja else (PROMPT_VERSION, REDUCE_VERSION)
    )
    if compact_reduce:
        reduce_version = f"{REDUCE_VERSION_COMPACT}-ja" if ja else REDUCE_VERSION_COMPACT
    cast_system, map_system = (CAST_SYSTEM_JA, MAP_SYSTEM_JA) if ja else (CAST_SYSTEM, MAP_SYSTEM)

    # Checkpoints carry the prompt version and model: results of an older prompt or another
    # model must not be reused silently. Untagged ones from before are simply ignored.
    tag = f"@{prompt_version}@{map_model}"
    cast_stage, map_stage = "cast" + tag, "map" + tag

    def stage_of(ch: repo.ChapterRow) -> str:
        # A chapter mapped in parts gets its own key: a checkpoint written before the split
        # existed covers only the chapter's first MAP_MAX_CHARS and must not be reused. Short
        # chapters keep the old key, so the fix does not re-map (and re-bill) every volume.
        n = len(parts[ch.id])
        return map_stage if n == 1 else f"{map_stage}@{n}parts"

    # These progress texts are translated by the app (desktop/app/src/lib/jobs/progress.ts).
    progress(0.02, "cast list")
    raw = repo.get_prescan(conn, volume_id=volume_id, stage=cast_stage)
    if raw is None:
        before_call(map_model)
        sample = sample_text(
            [texts[ch.id] for ch in chapters], CAST_MAX_CHARS_JA if ja else CAST_MAX_CHARS
        )
        if ja:
            # Earlier volumes (often from the English edition) named the cast already: a
            # Japanese volume must reuse those names, or the notebook splits each person in two.
            known_cast = [
                f"- {c.name} (aka {', '.join(c.aliases) or '-'})"
                for c in load_bible(conn, volume.series_id).characters
            ]
            if known_cast:
                sample = "# Known characters\n" + "\n".join(known_cast) + "\n\n# Text\n" + sample
        cast = ask_json(
            map_runner,
            model=map_model,
            system=cast_system,
            user=sample,
            schema=CastList,
            purpose="prescan.cast",
        )
        repo.put_prescan(conn, volume_id=volume_id, stage=cast_stage, data=cast.model_dump_json())
    else:
        cast = CastList.model_validate_json(raw)
    cast_text = "\n".join(
        f"- {c.name} (aka {', '.join(c.aliases) or '-'}): {c.descriptor}" for c in cast.characters
    )

    maps: dict[int, ChapterFacts] = {}
    todo = []
    for ch in chapters:
        cached = repo.get_prescan(conn, volume_id=volume_id, stage=stage_of(ch), chapter_id=ch.id)
        if cached is not None:
            maps[ch.ordinal] = verify_chapter_facts(
                ChapterFacts.model_validate_json(cached), texts[ch.id], ja=ja
            )
        else:
            todo.append(ch)
    done = len(maps)
    lock = threading.Lock()

    room = OutputRoom()  # one for the run: the next chapter starts with what this one needed
    if map_runner.thinking not in {None, "off", "low"}:
        room.tokens = MAP_MAX_OUTPUT_REASONING  # or the first reply is cut off, and paid for
    failed: dict[int, str] = {}
    first_error: LLMError | None = None

    def map_part(ch: repo.ChapterRow, heading: str, text: str) -> ChapterFacts:
        """One part of a long chapter, stored by itself: a run that ends before the last part
        (Ctrl-C, budget, a failed call) does not pay for this one again. The key holds the text:
        a reimport keeps a chapter's checkpoints even when a scene break moved the cut."""
        stage = f"{stage_of(ch)}#{hashlib.sha256(text.encode()).hexdigest()[:16]}"
        with open_db(db_path) as worker:
            stored = repo.get_prescan(worker, volume_id=volume_id, stage=stage, chapter_id=ch.id)
        if stored is not None:
            return ChapterFacts.model_validate_json(stored)
        if cancel.is_set():  # the parts before this one are stored
            raise Cancelled
        with call_place(ch.id):
            facts = map_text(
                map_runner, map_model, cast_text, heading, text, system=map_system, room=room
            )
        with open_db(db_path) as worker:
            repo.put_prescan(
                worker,
                volume_id=volume_id,
                stage=stage,
                chapter_id=ch.id,
                data=facts.model_dump_json(),
            )
        return facts

    def map_one(ch: repo.ChapterRow) -> None:
        nonlocal done, first_error
        if cancel.is_set():
            return
        before_call(map_model)
        heading = f"Chapter {ch.ordinal}: {ch.title}"
        units = parts[ch.id]
        if len(units) > 1:
            logger.info(
                "chương %d dài %d ký tự: đọc trước thành %d phần",
                ch.ordinal,
                len(texts[ch.id]),
                len(units),
            )
        try:
            # Segment numbers stay chapter-wide, so the parts' facts merge like the halves of a
            # truncated reply and reduce still sees one chapter.
            if len(units) == 1:
                facts = map_text(
                    map_runner,
                    map_model,
                    cast_text,
                    heading,
                    units[0],
                    system=map_system,
                    room=room,
                )
            else:
                facts = merge_facts(
                    [
                        map_part(ch, f"{heading} (part {n}/{len(units)})", unit)
                        for n, unit in enumerate(units, start=1)
                    ]
                )
            facts = verify_chapter_facts(facts, texts[ch.id], ja=ja)
        except FatalProviderError, BudgetExceededError, MissingAPIKeyError:
            raise  # every other chapter would fail the same way
        except LLMError as exc:
            # One chapter must not block the bible: reduce works from the rest, and the
            # next run retries only this chapter (no checkpoint was written for it).
            logger.warning("đọc trước chương %d lỗi: %s", ch.ordinal, exc)
            with lock:
                # A lost connection wins: it is what the person can fix, and the reason
                # the other chapters failed too.
                if first_error is None or (
                    isinstance(exc, ConnectionLostError)
                    and not isinstance(first_error, ConnectionLostError)
                ):
                    first_error = exc
                # Stored in the event and shown by the app: a vendor reply may quote the key.
                failed[ch.ordinal] = redact(str(exc))[:300]
            return
        worker = connect(db_path)
        try:
            repo.put_prescan(
                worker,
                volume_id=volume_id,
                stage=stage_of(ch),
                chapter_id=ch.id,
                data=facts.model_dump_json(),
            )
        finally:
            worker.close()
        with lock:
            maps[ch.ordinal] = facts
            done += 1
            progress(0.05 + 0.75 * done / max(len(chapters), 1), f"map {done}/{len(chapters)}")

    def map_placed(ch: repo.ChapterRow) -> None:
        with call_place(ch.id):
            map_one(ch)

    def halt() -> None:
        cancel.set()  # also ends the wait for off-peak hours
        map_runner.stop_calls()

    # The chapters share MAP_SYSTEM and the cast list: the first call puts both in the cache.
    run_pool(map_placed, todo, workers=concurrency, halt=halt, first_alone=True)
    if cancel.is_set():
        raise Cancelled
    if failed:
        repo.add_event(
            conn,
            volume_id=volume_id,
            kind="prescan.map_failed",
            payload={"chapters": {str(k): v for k, v in sorted(failed.items())}},
        )
    if failed and not maps:
        # One chapter's own error (a lost connection first, else the first to fail): it keeps
        # its kind (and so the app's message, e.g. "no connection") instead of one English
        # line wrapping a class name.
        assert first_error is not None
        raise first_error
    progress(0.85, "reduce")
    ja_cues: list[str] = []
    if ja:
        lines = {
            (ch.ordinal, seg.ordinal): seg.plain_text
            for ch in chapters
            for seg in repo.list_segments(conn, chapter_id=ch.id)
        }
        ja_cues = japanese_address_cues(maps, lines)
    reduce_user = aggregate(
        cast,
        maps,
        established_edges(load_bible(conn, volume.series_id), volume.ordinal),
        ja_cues,
    )
    dry = map_runner.provider.name == repo.DRY_RUN_MODEL
    reduce_stage: str | None = None
    cached_reduce: str | None = None
    if checkpoint_reduce and not dry:
        digest = hashlib.sha256(
            f"{reduce_version}\x1f{reduce_model}\x1f{reduce_user}".encode()
        ).hexdigest()[:16]
        reduce_stage = f"reduce@{reduce_version}@{reduce_model}@{digest}"
        cached_reduce = repo.get_prescan(conn, volume_id=volume_id, stage=reduce_stage)
    stored: Reduced | None = None
    if cached_reduce is not None:
        stored = Reduced.model_validate_json(cached_reduce)
        try:
            # The stored form spells out every key, so ``{}`` looks explicit too: only one with
            # terms in it was surely meant.
            if not (stored.glossary and no_characters_on_purpose(stored, cast)):
                check_reduced(stored, cast)
        except ValueError:  # stored before replies were checked: ask again
            logger.warning("bỏ sổ tay trống đã lưu của tập %d, hỏi lại model", volume_id)
            stored = None
    if stored is not None:
        reduced = stored
    else:
        before_call(reduce_model)
        reduce_sys = (
            (REDUCE_SYSTEM_COMPACT_JA if ja else REDUCE_SYSTEM_COMPACT)
            if compact_reduce
            else (REDUCE_SYSTEM_JA if ja else REDUCE_SYSTEM)
        )
        asked = 0

        def check(reply: Reduced) -> None:
            nonlocal asked
            asked += 1
            if asked > 1 and no_characters_on_purpose(reply, cast):
                return  # told that the list was empty, the model says so again
            check_reduced(reply, cast)

        try:
            reduced = ask_json(
                reduce_runner,
                model=reduce_model,
                system=reduce_sys,
                user=reduce_user,
                schema=Reduced,
                purpose="prescan.reduce",
                max_output_tokens=32_000,
                check=check,
            )
        except BadJSONError as exc:
            raise coded(
                BadJSONError(
                    f"{reduce_model} không trả về sổ tay dùng được (thiếu nhân vật hoặc sai "
                    "định dạng); chạy lại đọc trước, hoặc chọn model khác cho bước này"
                ),
                "notebook_unusable",
                model=reduce_model,
            ) from exc
        if reduce_stage is not None:
            repo.put_prescan(
                conn,
                volume_id=volume_id,
                stage=reduce_stage,
                data=reduced.model_dump_json(),
            )
    # The convention the user chose for this series decides which rules apply.
    style = load_bible(conn, volume.series_id).address_style
    fixes_stage = None if reduce_stage is None else f"{reduce_stage}#edges"
    fixes: dict[str, str] | None = None
    if fixes_stage is not None:
        fixes = json.loads(repo.get_prescan(conn, volume_id=volume_id, stage=fixes_stage) or "{}")
    paid = dict(fixes or {})
    reduced = fix_edges(
        reduce_runner,
        reduce_model,
        reduced,
        rules,
        style,
        before_call=lambda: before_call(reduce_model),
        stored=fixes,
    )
    if fixes_stage is not None and fixes != paid:
        data = json.dumps(fixes, ensure_ascii=False)
        repo.put_prescan(conn, volume_id=volume_id, stage=fixes_stage, data=data)
    fresh = reduced_to_bible(
        reduced, series=volume.series_name, volume=volume.ordinal, rules=rules, style=style
    )
    series_bible = load_bible(conn, volume.series_id)
    for ch_no, facts_ in sorted(maps.items()):
        if not facts_.narrator:
            continue
        # Reduce may leave a recurring narrator out of a later volume: the series bible's id is
        # valid after the merge too.
        narrator = _named(facts_.narrator, fresh, series_bible)
        if narrator is None:
            logger.warning("chương %d: người kể %r không khớp nhân vật nào", ch_no, facts_.narrator)
            continue
        if narrator not in fresh.characters:
            # Under an id nobody has in ``fresh``: the merge finds the person by name again.
            narrator = narrator.model_copy(deep=True, update={"id": free_id(fresh, narrator.id)})
            fresh.characters.append(narrator)
        fresh.pov.append(
            ScenePov(volume=volume.ordinal, chapter=ch_no, scene=0, character=narrator.id)
        )
    # A --dry-run reads nothing: merging its empty result would drop this volume's pairs
    # waiting for review, and a new Phase 1 event would withdraw "approved" (release audit).
    known = repo.phase1_done(conn, volume_id)
    if dry:
        merged = load_bible(conn, volume.series_id)
    else:
        # Load, merge and save in one write transaction: two Phase 1 runs of the same series
        # (two volumes, or CLI and web) would otherwise overwrite each other's bible.
        with transaction(conn):
            series_bible = load_bible(conn, volume.series_id)
            if series_bible.address_style != style:
                # The user switched style while the reduce call ran: derive for the one in force.
                apply_style(fresh, series_bible.address_style, rules)
            merged = merge_bibles(series_bible, fresh, volume=volume.ordinal, replace=not failed)
            save_bible(conn, volume.series_id, merged)
    if repo.get_volume(conn, volume_id).status == "imported":
        # Only a first prescan moves the volume on: a rerun (new notebook, a fixed chapter)
        # must not show a translated volume as merely prescanned.
        repo.set_volume_status(conn, volume_id, "prescanned")
    if dry and known:
        progress(1.0, "done")
        return merged
    repo.add_event(
        conn,
        volume_id=volume_id,
        kind="prescan.done",
        payload={
            "characters": len(merged.characters),
            "edges": len(merged.edges),
            "map_failed": sorted(failed),  # shown by CLI and the web job; rerun to retry
            "prompt_version": prompt_version,
            "reduce_version": reduce_version,
            # A --dry-run notebook is empty: a paid run must read ahead again (repo.prescan_done).
            "dry_run": dry,
            "pair_lines": pair_lines(merged, maps),
        },
    )
    progress(1.0, "done")
    return merged
