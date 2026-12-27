"""AI review that reads the whole volume and names the lines that are wrong (ADR-0023).

It changes no text. A finding counts only when the words it quotes are in the line: a model asked
for errors also describes some it made up. Each part of a chapter is stored once answered, so a
stopped run goes on where it was, and only what changed is read again.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import threading
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from yomiflow.content.bible.io import load_bible
from yomiflow.content.bible.model import Bible
from yomiflow.content.segment.placeholder import unescape
from yomiflow.engines.lines import TAG_RE, parse_notes, without_translator_note
from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.state import SAVE_ERRORS, Cancelled
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    CallsStoppedError,
    FatalProviderError,
    LLMError,
    MissingAPIKeyError,
)
from yomiflow.infra.llm.jsonout import ask_json
from yomiflow.infra.llm.runtime import LLMRunner, call_place
from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction

logger = logging.getLogger(__name__)

READ_EVENT = "review.read"  # the answer for one part of a chapter
PART_LINES = 40
LEAD_LINES = 3  # lines before a part, shown so that its first ones make sense
FAILED_IN_A_ROW = 4  # parts without an answer before the rest is left for another run

Kind = Literal["meaning", "address", "term", "style"]
Severity = Literal["major", "minor"]
ReviewDepth = Literal["sample", "whole"]
Progress = Callable[[float, str], None]


class FoundError(BaseModel):
    """One entry of the model's answer."""

    line: int
    kind: Kind
    severity: Severity
    quote: str
    fix: str = ""
    why: str = ""


class PartReply(BaseModel):
    errors: list[FoundError]  # required: ``{}`` must not pass for "nothing wrong"


class ReadFinding(BaseModel):
    segment_id: int
    chapter_id: int
    chapter: int  # its number in the volume
    ordinal: int
    kind: Kind
    severity: Severity
    quote: str
    suggestion: str = ""
    reason: str = ""
    line_hash: str = ""  # of the text that was read: the finding is about nothing else
    current: str = ""  # that text, filled in for a shown report only
    source: str = ""  # the line it translates, filled in for a shown report only


class ReadResult(BaseModel):
    lines_total: int = 0  # translated lines of the volume
    lines_read: int = 0
    dropped: int = 0  # findings that quoted words the line does not have
    findings: list[ReadFinding] = Field(default_factory=list)
    closed: int = 0  # findings left out of a shown report: their line was changed or locked since
    dismissed: int = 0  # left out of a shown report: the reader called them false alarms
    started_at: str = ""  # a line edited later than this was not read as it is now
    stuck: bool = False  # another run got no further: the rest is refused, not interrupted

    def count(self, severity: Severity) -> int:
        return sum(1 for f in self.findings if f.severity == severity)

    @property
    def complete(self) -> bool:
        return self.lines_read == self.lines_total

    @property
    def to_see(self) -> int:
        """Places left for the reader; what no model would read counts as one."""
        return len(self.findings) + (0 if self.complete else 1)


@dataclass(frozen=True, slots=True)
class _Part:
    chapter: repo.ChapterRow
    segs: list[repo.SegmentRow]
    texts: dict[int, str]  # by ordinal
    user: str
    key: str


def _split(segs: Sequence[repo.SegmentRow]) -> Iterator[list[repo.SegmentRow]]:
    """Parts of at most ``PART_LINES`` lines, cut between scenes where that is possible."""
    scenes: list[list[repo.SegmentRow]] = []
    for seg in segs:
        if scenes and scenes[-1][0].scene_id == seg.scene_id:
            scenes[-1].append(seg)
        else:
            scenes.append([seg])
    part: list[repo.SegmentRow] = []
    for scene in scenes:
        if part and len(part) + len(scene) > PART_LINES:
            yield part
            part = []
        part.extend(scene)
        while len(part) > PART_LINES:
            yield part[:PART_LINES]
            part = part[PART_LINES:]
    if part:
        yield part


def _parts(
    conn: sqlite3.Connection,
    volume: repo.VolumeRow,
    bible: Bible,
    *,
    system: str,
    asker: str,
    lang: str,
) -> list[_Part]:
    parts: list[_Part] = []
    for chapter in repo.list_chapters(conn, volume.id):
        segs = repo.list_segments(conn, chapter_id=chapter.id)
        trs = repo.get_translations(conn, [s.id for s in segs])
        done = [s for s in segs if s.id in trs and trs[s.id].text.strip()]
        narrator_id = bible.narrator_at(volume.ordinal, chapter.ordinal)
        start = 0
        for lines in _split(done):
            lead = done[max(0, start - LEAD_LINES) : start]
            start += len(lines)
            present = bible.present_characters(" ".join(s.plain_text for s in [*lead, *lines]))
            if narrator_id:
                present.add(narrator_id)
            for seg in lines:
                for note in parse_notes(trs[seg.id].notes or ""):
                    for code in (note.speaker, note.addressee):
                        if (who := bible.character(code)) is not None:
                            present.add(who.id)
            at = (volume.ordinal, chapter.ordinal)
            user = prompt.read_request(
                title=chapter.title,
                bible=bible,
                edges=bible.edges_for(present, (*at, lines[0].ordinal), (*at, lines[-1].ordinal)),
                narrator=bible.by_id(narrator_id) if narrator_id else None,
                lead=[(s.ordinal, s.source_text, trs[s.id].text) for s in lead],
                lines=[
                    (
                        s.ordinal,
                        s.source_text,
                        trs[s.id].text,
                        without_translator_note(trs[s.id].notes or ""),
                    )
                    for s in lines
                ],
                lang=lang,
            )
            asked = "\x1f".join(
                # The chapter: two may hold the same text ("Interlude"), each with its own lines.
                (
                    prompt.version_for(prompt.READ_VERSION, lang),
                    asker,
                    str(chapter.id),
                    system,
                    user,
                )
            )
            parts.append(
                _Part(
                    chapter=chapter,
                    segs=lines,
                    texts={s.ordinal: trs[s.id].text for s in lines},
                    user=user,
                    key=hashlib.sha256(asked.encode()).hexdigest()[:24],
                )
            )
    return parts


_QUOTES = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'", "…": "..."})


def _comparable(text: str) -> str:
    plain = unescape(TAG_RE.sub("", unicodedata.normalize("NFC", text)))
    return " ".join(plain.translate(_QUOTES).split()).casefold()


def quoted_in(quote: str, text: str) -> bool:
    """Whether the line has these whole words; quote marks, tags and case do not count."""
    wanted = _comparable(quote).strip("\"' ")
    if not wanted:
        return False
    # "anh" is not in "thanh": an address error often quotes one short pronoun.
    return re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", _comparable(text)) is not None


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def still_open(result: ReadResult, trs: Mapping[int, repo.TranslationRow]) -> ReadResult:
    """The findings whose line is as it was read; one edited by hand is the reader's."""
    left = [
        f
        for f in result.findings
        if (tr := trs.get(f.segment_id)) is not None
        and not tr.human_locked
        and f.line_hash == _hash(tr.text)
    ]
    return result.model_copy(update={"findings": left, "closed": len(result.findings) - len(left)})


def _checked(part: _Part, reply: PartReply) -> tuple[list[ReadFinding], int]:
    by_ordinal = {s.ordinal: s for s in part.segs}
    findings: list[ReadFinding] = []
    dropped = 0
    seen: set[tuple[int, str]] = set()
    for error in reply.errors:
        seg = by_ordinal.get(error.line)
        if seg is None or not quoted_in(error.quote, part.texts[error.line]):
            dropped += 1
            continue
        if (error.line, error.kind) in seen:
            continue
        seen.add((error.line, error.kind))
        findings.append(
            ReadFinding(
                segment_id=seg.id,
                chapter_id=seg.chapter_id,
                chapter=part.chapter.ordinal,
                ordinal=seg.ordinal,
                kind=error.kind,
                severity=error.severity,
                quote=error.quote.strip()[:300],
                suggestion=error.fix.strip(),
                reason=error.why.strip()[:300],
                line_hash=_hash(part.texts[error.line]),
            )
        )
    return findings, dropped


def read_volume(
    db_path: Path,
    runner: LLMRunner,
    model: str,
    volume_id: int,
    *,
    thinking: Thinking = "off",
    max_output_tokens: int = 4_000,
    concurrency: int = 4,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> ReadResult:
    """Every translated line, read against its source. A part whose call failed is not counted
    in ``lines_read`` and is asked again by the next run."""
    started_at = datetime.now(UTC).isoformat()
    with open_db(db_path) as conn:
        volume = repo.get_volume(conn, volume_id)
        lang = "ja" if volume.source_lang == "ja" else "en"
        bible = load_bible(conn, volume.series_id)
        system = prompt.read_system_prompt(bible, lang)
        parts = _parts(
            conn,
            volume,
            bible,
            system=system,
            asker=f"{runner.provider.name}:{model}:{thinking}",
            lang=lang,
        )
        stored = {
            str(e["key"]): e
            for e in repo.list_events(conn, volume_id=volume_id, kind=READ_EVENT)
            if "key" in e
        }

    answers: dict[str, tuple[list[ReadFinding], int]] = {}
    for part in parts:
        if (event := stored.get(part.key)) is not None:
            found = [ReadFinding.model_validate(f) for f in event["findings"]]
            answers[part.key] = (found, int(event.get("dropped", 0)))
    todo = [p for p in parts if p.key not in answers]
    lock = threading.Lock()
    stop = threading.Event()
    settled = len(parts) - len(todo)
    failed_in_a_row = 0

    def stopped() -> bool:
        return stop.is_set() or (cancel is not None and cancel.is_set())

    def read(part: _Part) -> None:
        nonlocal settled, failed_in_a_row
        if stopped():
            return
        try:
            with call_place(part.chapter.id, part.segs[0].scene_id):
                reply = ask_json(
                    runner,
                    model=model,
                    system=system,
                    user=part.user,
                    schema=PartReply,
                    purpose="review.read",
                    thinking=thinking,
                    max_output_tokens=max_output_tokens,
                )
        except FatalProviderError, BudgetExceededError, MissingAPIKeyError, CallsStoppedError:
            stop.set()
            raise
        except LLMError as exc:
            logger.warning("đọc soát chương %d thất bại: %s", part.chapter.id, exc)
            with lock:
                failed_in_a_row += 1
                if failed_in_a_row >= FAILED_IN_A_ROW:
                    stop.set()
        else:
            findings, dropped = _checked(part, reply)
            try:
                with open_db(db_path) as conn, transaction(conn):
                    repo.add_event(
                        conn,
                        volume_id=volume_id,
                        kind=READ_EVENT,
                        payload={
                            "key": part.key,
                            "dropped": dropped,
                            "findings": [f.model_dump() for f in findings],
                        },
                    )
            except SAVE_ERRORS:  # answers that cannot be kept are not worth asking for
                stop.set()
                raise
            with lock:
                failed_in_a_row = 0
                answers[part.key] = (findings, dropped)
        with lock:
            settled += 1
            if progress is not None:
                progress(settled / len(parts), f"đọc soát phần {settled}/{len(parts)}")

    # The first call alone: the others then find the notebook in the provider's cache.
    if todo:
        read(todo[0])
        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            futures = [pool.submit(read, part) for part in todo[1:]]
            try:
                # Short waits: Windows delivers Ctrl-C to the main thread only between them.
                while wait(futures, timeout=0.5).not_done:
                    pass
            except KeyboardInterrupt:
                stop.set()
                runner.stop_calls()
                raise  # once the calls in flight are saved
        for future in futures:
            future.result()
    if cancel is not None and cancel.is_set():
        raise Cancelled

    result = ReadResult(lines_total=sum(len(p.segs) for p in parts), started_at=started_at)
    for part in parts:
        if part.key in answers:
            findings, dropped = answers[part.key]
            result.lines_read += len(part.segs)
            result.dropped += dropped
            result.findings.extend(findings)
    # A line the reader locked is theirs, so nothing is said about it.
    with open_db(db_path) as conn:
        trs = repo.get_translations(conn, [f.segment_id for f in result.findings])
    result.findings = [
        f for f in result.findings if f.segment_id in trs and not trs[f.segment_id].human_locked
    ]
    return result
