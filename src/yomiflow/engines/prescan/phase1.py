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
from yomiflow.content.bible.match import TermMatcher
from yomiflow.content.bible.merge import NamedLines, merge_bibles
from yomiflow.content.bible.model import (
    Bible,
    Character,
    GlossaryEntry,
    ScenePov,
    apply_style,
    established_edges,
    free_id,
)
from yomiflow.content.bible.xungho import AddressStyle, Rule, load_rules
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
from yomiflow.engines.prescan.prompts import MAP_MAX_OUTPUT_REASONING, prompts_for
from yomiflow.engines.prescan.reduce import (
    aggregate,
    check_reduced,
    drop_self_words,
    no_characters_on_purpose,
    pair_lines,
    reduced_to_bible,
    terms_of_other_language,
)
from yomiflow.engines.prescan.schema import CastList, ChapterFacts, Reduced
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    ConnectionLostError,
    FatalProviderError,
    LLMError,
    MissingAPIKeyError,
    RateLimitError,
)
from yomiflow.infra.llm.jsonout import BadJSONError, ask_json
from yomiflow.infra.llm.keys import redact
from yomiflow.infra.llm.runtime import LLMRunner, StopSignal, call_place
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
        return _ReadAhead(
            conn,
            db_path,
            volume_id,
            map_runner=map_runner,
            map_model=map_model,
            reduce_runner=reduce_runner,
            reduce_model=reduce_model,
            concurrency=concurrency,
            progress=progress or (lambda _p, _m: None),
            cancel=cancel or threading.Event(),
            before_call=before_call or (lambda _model: None),
            rules=load_rules() if rules is None else rules,
            checkpoint_reduce=checkpoint_reduce,
            compact_reduce=compact_reduce,
        ).run()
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


class _ReadAhead:
    """One run of Phase 1 over a volume. :meth:`run` names the steps in order; each takes what
    the one before it gave, and stores what it paid for before the next begins."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        db_path: Path,
        volume_id: int,
        *,
        map_runner: LLMRunner,
        map_model: str,
        reduce_runner: LLMRunner,
        reduce_model: str,
        concurrency: int,
        progress: Progress,
        cancel: threading.Event,
        before_call: Callable[[str], None],
        rules: Sequence[Rule],
        checkpoint_reduce: bool,
        compact_reduce: bool,
    ) -> None:
        self.conn = conn
        self.db_path = db_path
        self.volume_id = volume_id
        self.map_runner = map_runner
        self.map_model = map_model
        self.reduce_runner = reduce_runner
        self.reduce_model = reduce_model
        self.concurrency = concurrency
        self.progress = progress
        self.cancel = cancel
        self.before_call = before_call
        self.rules = rules
        self.checkpoint_reduce = checkpoint_reduce

        self.volume = repo.get_volume(conn, volume_id)
        self.ja = self.volume.source_lang == "ja"
        self.prompts = prompts_for(ja=self.ja, compact_reduce=compact_reduce)
        self.dry = map_runner.provider.name == repo.DRY_RUN_MODEL
        self.chapters = repo.list_chapters(conn, volume_id)
        limit = self.prompts.map_max_chars
        self.parts = {
            ch.id: split_for_map(chapter_scenes(conn, ch.id), limit) for ch in self.chapters
        }
        self.texts = {cid: "\n".join(p) for cid, p in self.parts.items()}

        # What the parallel map calls share. The lock guards the first three; ``room`` is only a
        # hint, and a call that reads an old one asks again with more.
        self.lock = threading.Lock()
        self.maps: dict[int, ChapterFacts] = {}
        self.failed: dict[int, str] = {}
        self.first_error: LLMError | None = None
        self.room = OutputRoom()  # one for the run: a chapter starts with what the last needed
        if map_runner.thinking not in {None, "off", "low"}:
            self.room.tokens = MAP_MAX_OUTPUT_REASONING  # or the first reply is cut, and paid for

    # The progress texts are translated by the app (desktop/app/src/lib/jobs/progress.ts).
    def run(self) -> Bible:
        self.progress(0.02, "cast list")
        cast = self._cast()
        self._map_chapters(cast)
        self.progress(0.85, "reduce")
        reduced, stage = self._reduce(cast)
        style = self._series_bible().address_style  # the reader's choice decides which rules apply
        fresh = reduced_to_bible(
            self._fix_pairs(reduced, stage, style),
            series=self.volume.series_name,
            volume=self.volume.ordinal,
            rules=self.rules,
            style=style,
            known_terms=self.known_terms,
        )
        self._name_narrators(fresh)
        # Together: a program that ends in between would leave a new notebook under the approval
        # of the old one.
        with transaction(self.conn):
            merged = self._merge(fresh, style)
            self._finish(merged)
        self.progress(1.0, "done")
        return merged

    def _series_bible(self) -> Bible:
        return load_bible(self.conn, self.volume.series_id)

    # ------------------------------------------------------------------ checkpoints
    # Their keys carry the prompt version and model: results of an older prompt or another model
    # must not be reused silently. Untagged ones from before are simply ignored.
    def _stage(self, step: str) -> str:
        return f"{step}@{self.prompts.version}@{self.map_model}"

    def _map_stage(self, ch: repo.ChapterRow) -> str:
        # A chapter mapped in parts gets its own key: a checkpoint written before the split
        # existed covers only the chapter's first MAP_MAX_CHARS and must not be reused. Short
        # chapters keep the old key, so the fix does not re-map (and re-bill) every volume.
        n = len(self.parts[ch.id])
        return self._stage("map") if n == 1 else f"{self._stage('map')}@{n}parts"

    def _stored(self, stage: str) -> str | None:
        return repo.get_prescan(self.conn, volume_id=self.volume_id, stage=stage)

    def _store(self, stage: str, data: str) -> None:
        repo.put_prescan(self.conn, volume_id=self.volume_id, stage=stage, data=data)

    # ------------------------------------------------------------------ cast
    def _cast(self) -> CastList:
        stage = self._stage("cast")
        raw = self._stored(stage)
        if raw is not None:
            return CastList.model_validate_json(raw)
        self.before_call(self.map_model)
        sample = sample_text(
            [self.texts[ch.id] for ch in self.chapters], self.prompts.cast_max_chars
        )
        if self.ja:
            # Earlier volumes (often from the English edition) named the cast already: a
            # Japanese volume must reuse those names, or the notebook splits each person in two.
            known = [
                f"- {c.name} (aka {', '.join(c.aliases) or '-'})"
                for c in self._series_bible().characters
            ]
            if known:
                sample = "# Known characters\n" + "\n".join(known) + "\n\n# Text\n" + sample
        cast = ask_json(
            self.map_runner,
            model=self.map_model,
            system=self.prompts.cast_system,
            user=sample,
            schema=CastList,
            purpose="prescan.cast",
        )
        self._store(stage, cast.model_dump_json())
        return cast

    # ------------------------------------------------------------------ map
    def _map_chapters(self, cast: CastList) -> None:
        """Fill ``maps``: what each chapter says, from its checkpoint or from the model."""
        cast_text = "\n".join(
            f"- {c.name} (aka {', '.join(c.aliases) or '-'}): {c.descriptor}"
            for c in cast.characters
        )
        todo = []
        for ch in self.chapters:
            cached = repo.get_prescan(
                self.conn, volume_id=self.volume_id, stage=self._map_stage(ch), chapter_id=ch.id
            )
            if cached is None:
                todo.append(ch)
                continue
            self.maps[ch.ordinal] = verify_chapter_facts(
                ChapterFacts.model_validate_json(cached), self.texts[ch.id], ja=self.ja
            )

        def map_one(ch: repo.ChapterRow) -> None:
            with call_place(ch.id):
                self._map_one(ch, cast_text)

        def halt() -> None:
            self.cancel.set()  # also ends the wait for off-peak hours
            self.map_runner.stop_calls()

        # The chapters share the system prompt and the cast list: the first call puts both in
        # the cache.
        run_pool(map_one, todo, workers=self.concurrency, halt=halt, first_alone=True)
        if self.cancel.is_set():
            raise Cancelled
        if self.failed:
            repo.add_event(
                self.conn,
                volume_id=self.volume_id,
                kind="prescan.map_failed",
                payload={"chapters": {str(k): v for k, v in sorted(self.failed.items())}},
            )
        if self.failed and not self.maps:
            # One chapter's own error (a lost connection first, else the first to fail): it keeps
            # its kind (and so the app's message, e.g. "no connection") instead of one English
            # line wrapping a class name.
            assert self.first_error is not None
            raise self.first_error

    def _map_one(self, ch: repo.ChapterRow, cast_text: str) -> None:
        if self.cancel.is_set():
            return
        self.before_call(self.map_model)
        try:
            facts = verify_chapter_facts(
                self._read_chapter(ch, cast_text), self.texts[ch.id], ja=self.ja
            )
        except FatalProviderError, BudgetExceededError, MissingAPIKeyError:
            raise  # every other chapter would fail the same way
        except LLMError as exc:
            if (
                isinstance(self.cancel, StopSignal)
                and self.cancel.resumable
                and isinstance(exc, ConnectionLostError | RateLimitError)
            ):
                raise  # preserve completed maps; don't reduce an incomplete notebook
            # One chapter must not block the bible: reduce works from the rest, and the
            # next run retries only this chapter (no checkpoint was written for it).
            logger.warning("đọc trước chương %d lỗi: %s", ch.ordinal, exc)
            with self.lock:
                # A lost connection wins: it is what the person can fix, and the reason
                # the other chapters failed too.
                if self.first_error is None or (
                    isinstance(exc, ConnectionLostError)
                    and not isinstance(self.first_error, ConnectionLostError)
                ):
                    self.first_error = exc
                # Stored in the event and shown by the app: a vendor reply may quote the key.
                self.failed[ch.ordinal] = redact(str(exc))[:300]
            return
        self._store_facts(self._map_stage(ch), ch, facts)
        with self.lock:
            self.maps[ch.ordinal] = facts
            done, total = len(self.maps), len(self.chapters)
            self.progress(0.05 + 0.75 * done / total, f"map {done}/{total}")

    def _read_chapter(self, ch: repo.ChapterRow, cast_text: str) -> ChapterFacts:
        """What the model says about a chapter. Segment numbers stay chapter-wide, so the parts
        of a long one merge like the halves of a truncated reply and reduce sees one chapter."""
        heading = f"Chapter {ch.ordinal}: {ch.title}"
        units = self.parts[ch.id]
        if len(units) == 1:
            return self._ask_facts(cast_text, heading, units[0])
        logger.info(
            "chương %d dài %d ký tự: đọc trước thành %d phần",
            ch.ordinal,
            len(self.texts[ch.id]),
            len(units),
        )
        return merge_facts(
            [
                self._read_part(ch, cast_text, f"{heading} (part {n}/{len(units)})", unit)
                for n, unit in enumerate(units, start=1)
            ]
        )

    def _read_part(
        self, ch: repo.ChapterRow, cast_text: str, heading: str, text: str
    ) -> ChapterFacts:
        """One part of a long chapter, stored by itself: a run that ends before the last part
        (Ctrl-C, budget, a failed call) does not pay for this one again. The key holds the text:
        a reimport keeps a chapter's checkpoints even when a scene break moved the cut."""
        stage = f"{self._map_stage(ch)}#{hashlib.sha256(text.encode()).hexdigest()[:16]}"
        with open_db(self.db_path) as worker:
            stored = repo.get_prescan(
                worker, volume_id=self.volume_id, stage=stage, chapter_id=ch.id
            )
        if stored is not None:
            return ChapterFacts.model_validate_json(stored)
        if self.cancel.is_set():  # the parts before this one are stored
            raise Cancelled
        with call_place(ch.id):  # a place of its own: a stop ends the chapter after this part
            facts = self._ask_facts(cast_text, heading, text)
        self._store_facts(stage, ch, facts)
        return facts

    def _ask_facts(self, cast_text: str, heading: str, text: str) -> ChapterFacts:
        return map_text(
            self.map_runner,
            self.map_model,
            cast_text,
            heading,
            text,
            system=self.prompts.map_system,
            room=self.room,
        )

    def _store_facts(self, stage: str, ch: repo.ChapterRow, facts: ChapterFacts) -> None:
        with open_db(self.db_path) as worker:  # called by the pool's threads
            repo.put_prescan(
                worker,
                volume_id=self.volume_id,
                stage=stage,
                chapter_id=ch.id,
                data=facts.model_dump_json(),
            )

    # ------------------------------------------------------------------ reduce
    def _reduce(self, cast: CastList) -> tuple[Reduced, str | None]:
        """The notebook of this volume as the model puts it together, and its checkpoint's key."""
        user = self._reduce_request(cast)
        stage: str | None = None
        if self.checkpoint_reduce and not self.dry:
            version, model = self.prompts.reduce_version, self.reduce_model
            digest = hashlib.sha256(f"{version}\x1f{model}\x1f{user}".encode()).hexdigest()[:16]
            stage = f"reduce@{version}@{model}@{digest}"
        reduced = self._stored_reduce(stage, cast) if stage else None
        if reduced is None:
            reduced = self._ask_reduce(user, cast)
            if stage:
                self._store(stage, reduced.model_dump_json())
        return reduced, stage

    def _reduce_request(self, cast: CastList) -> str:
        cues: list[str] = []
        if self.ja:
            lines = {
                (ch.ordinal, seg.ordinal): seg.plain_text
                for ch in self.chapters
                for seg in repo.list_segments(self.conn, chapter_id=ch.id)
            }
            cues = japanese_address_cues(self.maps, lines)
        known = established_edges(self._series_bible(), self.volume.ordinal)
        # Kept for the reply, which may name only what it was shown: another volume can add a term
        # while the model answers.
        self.known_terms = self._known_terms()
        return aggregate(cast, self.maps, known, cues, self.known_terms)

    def _known_terms(self) -> list[GlossaryEntry]:
        """What volumes in the other language named; nothing in a series of one language."""
        lang = self.volume.source_lang
        volumes = repo.list_volumes(self.conn, series_id=self.volume.series_id, archived=True)
        if all(v.source_lang == lang for v in volumes):
            return []
        return terms_of_other_language(self._series_bible(), lang, self.maps)

    def _stored_reduce(self, stage: str, cast: CastList) -> Reduced | None:
        raw = self._stored(stage)
        if raw is None:
            return None
        stored = Reduced.model_validate_json(raw)
        try:
            # The stored form spells out every key, so ``{}`` looks explicit too: only one with
            # terms in it was surely meant.
            if not (stored.glossary and no_characters_on_purpose(stored, cast)):
                check_reduced(stored, cast)
        except ValueError:  # stored before replies were checked: ask again
            logger.warning("bỏ sổ tay trống đã lưu của tập %d, hỏi lại model", self.volume_id)
            return None
        return stored

    def _ask_reduce(self, user: str, cast: CastList) -> Reduced:
        self.before_call(self.reduce_model)
        asked = 0

        def check(reply: Reduced) -> None:
            nonlocal asked
            asked += 1
            if asked > 1 and no_characters_on_purpose(reply, cast):
                return  # told that the list was empty, the model says so again
            check_reduced(reply, cast)

        try:
            return ask_json(
                self.reduce_runner,
                model=self.reduce_model,
                system=self.prompts.reduce_system,
                user=user,
                schema=Reduced,
                purpose="prescan.reduce",
                max_output_tokens=32_000,
                check=check,
            )
        except BadJSONError as exc:
            raise coded(
                BadJSONError(
                    f"{self.reduce_model} không trả về sổ tay dùng được (thiếu nhân vật hoặc sai "
                    "định dạng); chạy lại đọc trước, hoặc chọn model khác cho bước này"
                ),
                "notebook_unusable",
                model=self.reduce_model,
            ) from exc

    def _fix_pairs(self, reduced: Reduced, stage: str | None, style: AddressStyle) -> Reduced:
        """Ask again for pairs without usable words; the replies are kept beside ``stage``."""
        fixes: dict[str, str] | None = None
        if stage is not None:
            stage = f"{stage}#edges"
            fixes = json.loads(self._stored(stage) or "{}")
        paid = dict(fixes or {})
        fixed = fix_edges(
            self.reduce_runner,
            self.reduce_model,
            reduced,
            self.rules,
            style,
            before_call=lambda: self.before_call(self.reduce_model),
            stored=fixes,
        )
        if stage and fixes != paid:
            self._store(stage, json.dumps(fixes, ensure_ascii=False))
        return fixed

    # ------------------------------------------------------------------ the notebook
    def _name_narrators(self, fresh: Bible) -> None:
        series_bible = self._series_bible()
        for ch_no, facts in sorted(self.maps.items()):
            if not facts.narrator:
                continue
            # Reduce may leave a recurring narrator out of a later volume: the series bible's id
            # is valid after the merge too.
            narrator = _named(facts.narrator, fresh, series_bible)
            if narrator is None:
                logger.warning(
                    "chương %d: người kể %r không khớp nhân vật nào", ch_no, facts.narrator
                )
                continue
            if narrator not in fresh.characters:
                # Under an id nobody has in ``fresh``: the merge finds the person by name again.
                new_id = free_id(fresh, narrator.id)
                narrator = narrator.model_copy(deep=True, update={"id": new_id})
                fresh.characters.append(narrator)
            fresh.pov.append(
                ScenePov(volume=self.volume.ordinal, chapter=ch_no, scene=0, character=narrator.id)
            )

    def _lines_naming(self, old: Bible, fresh: Bible) -> dict[str, NamedLines]:
        """Which lines hold each name of the two notebooks, for ``merge_bibles``."""
        elsewhere = repo.translated_sources(
            self.conn, self.volume.series_id, but_volume=self.volume_id
        )
        matcher = TermMatcher(
            name
            for bible in (old, fresh)
            for names in (
                *(c.names() for c in bible.characters),
                *(g.names() for g in bible.glossary),
            )
            for name in names
        )
        there: dict[str, set[int]] = {}
        for n, text in enumerate(elsewhere):
            for name in matcher.found(text):
                there.setdefault(name, set()).add(n)
        if not there:
            return {}
        here: dict[str, set[int]] = {}
        unread = {ch.id for ch in self.chapters if ch.ordinal in self.failed}
        for n, chapter, text in repo.segment_texts(self.conn, self.volume_id):
            if chapter not in unread:  # ``fresh`` says nothing about it
                for name in matcher.found(text):
                    here.setdefault(name, set()).add(n)
        return {
            name: NamedLines(there.get(name, set()), here.get(name, set()))
            for name in there.keys() | here.keys()
        }

    def _merge(self, fresh: Bible, style: AddressStyle) -> Bible:
        """The series' notebook with this volume in it. A --dry-run reads nothing: merging its
        empty result would drop this volume's pairs waiting for review (release audit)."""
        if self.dry:
            return self._series_bible()
        # Load, merge and save in one write transaction: two Phase 1 runs of the same series
        # (two volumes, or CLI and web) would otherwise overwrite each other's bible.
        with transaction(self.conn):
            series_bible = self._series_bible()
            if series_bible.address_style != style:
                # The user switched style while the reduce call ran: derive for the one in force.
                apply_style(fresh, series_bible.address_style, self.rules)
            # Read by a version that kept them, and copied from there with a chapter's narrator.
            drop_self_words(series_bible, typed=series_bible)
            drop_self_words(fresh)
            merged = merge_bibles(
                series_bible,
                fresh,
                volume=self.volume.ordinal,
                replace=not self.failed,
                # Counted under the write lock (0.15 s for five volumes): a line translated in
                # between would keep a word that this merge replaces.
                lines=self._lines_naming(series_bible, fresh),
            )
            drop_self_words(merged, typed=series_bible)  # somebody read under that name this time
            save_bible(self.conn, self.volume.series_id, merged)
        return merged

    def _finish(self, merged: Bible) -> None:
        if repo.get_volume(self.conn, self.volume_id).status == "imported":
            # Only a first prescan moves the volume on: a rerun (new notebook, a fixed chapter)
            # must not show a translated volume as merely prescanned.
            repo.set_volume_status(self.conn, self.volume_id, "prescanned")
        if self.dry and repo.phase1_done(self.conn, self.volume_id):
            return  # a new Phase 1 event would withdraw "approved"
        repo.add_event(
            self.conn,
            volume_id=self.volume_id,
            kind="prescan.done",
            payload={
                "characters": len(merged.characters),
                "edges": len(merged.edges),
                "map_failed": sorted(self.failed),  # shown by CLI and the web job; rerun to retry
                "prompt_version": self.prompts.version,
                "reduce_version": self.prompts.reduce_version,
                # A --dry-run notebook is empty: a paid run must read ahead again
                # (repo.prescan_done).
                "dry_run": self.dry,
                "pair_lines": pair_lines(merged, self.maps),
            },
        )
