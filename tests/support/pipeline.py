"""Shared MockProvider runner, translator, prescan and flagged-volume helpers."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from support.yf_helpers import fixture_volume, translator_responder
from yomiflow.content.bible.io import load_bible
from yomiflow.content.bible.model import Bible
from yomiflow.engines.prescan.phase1 import run_prescan
from yomiflow.engines.translate.engine import Translator
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.store import repo

NO_SLEEP = RetryPolicy(sleep=lambda _: None)


def make_runner(mock: MockProvider) -> LLMRunner:
    return LLMRunner(mock, retry=NO_SLEEP)


def make_translator(db: Path, mock: MockProvider, **kw: object) -> Translator:
    return Translator(db, runner=make_runner(mock), model="mock-model", concurrency=2, **kw)  # type: ignore[arg-type]


def run_mock_prescan(db: Path, vol: int, mock: MockProvider, map_model: str = "m") -> Bible:
    return run_prescan(
        db,
        vol,
        map_runner=make_runner(mock),
        map_model=map_model,
        reduce_runner=make_runner(mock),
        reduce_model="r",
    )


def flagged_volume(tmp_path: Path) -> tuple[Path, sqlite3.Connection, int, repo.SegmentRow, str]:
    """A translated fixture volume with Rin's greeting using a forbidden pronoun."""
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    run_mock_prescan(db, vol, mock)
    make_translator(db, mock).translate_volume(vol)
    code = {c.id: c.code for c in load_bible(conn, 1).characters}
    rin = next(
        s
        for s in repo.list_segments(conn, volume_id=vol)
        if s.plain_text.startswith("“Good morning")
    )
    pair = f"{code['rin']}>{code['tomo']}"
    notes = f"⟦{rin.ordinal}#1|{pair}⟧ ⟦{rin.ordinal}#2|{pair}⟧"
    repo.write_machine_translation(
        conn,
        segment_id=rin.id,
        text="“Chào,” Rin nói. “Mày ngủ ngon không?”",
        origin="llm",
        model="m",
        cache_key=None,
        notes=notes,
    )
    return db, conn, vol, rin, notes
