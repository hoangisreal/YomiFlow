"""Shared helpers for pipeline tests: a fixture volume in a temp DB and a fake translator."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from support.epub_builder import (
    CALIBRE_CSS,
    CALIBRE_SOUP_BODY,
    FOOTNOTE_BODY,
    SCENE_BREAK_BODY,
    Chapter,
    build_epub,
)
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store.db import connect
from yomiflow.usecases.library.importing import import_epub

_SOURCE = re.compile(r"^\[(\d+)\] (.*)$", re.MULTILINE)
_IDS = re.compile(r"\[(\d+)\]")


def fixture_volume(
    tmp_path: Path, *, series: str = "Fixture"
) -> tuple[Path, sqlite3.Connection, int]:
    epub = build_epub(
        tmp_path / "src.epub",
        [
            Chapter("ch01.xhtml", "Chapter One", SCENE_BREAK_BODY),
            Chapter("ch02.xhtml", "Chapter Two", CALIBRE_SOUP_BODY + "\n" + FOOTNOTE_BODY),
        ],
        css=CALIBRE_CSS,
    )
    db = tmp_path / "state.db"
    conn = connect(db)
    vol = import_epub(conn, epub, books_dir=tmp_path / "books", series=series)
    return db, conn, vol


def fake_vi(text: str) -> str:
    """Deterministic "translation" that keeps placeholders: prefix every text run with "VI·"."""
    return "VI·" + text


def translator_responder(request: LLMRequest) -> str:
    """Answers translate/repair requests by "translating" the requested source lines."""
    system = request.messages[0].content
    if system.startswith("TASK: cast"):
        return json.dumps(
            {
                "narrator": None,
                "characters": [
                    {"name": "Rin", "gender": "female", "descriptor": "guide"},
                    {"name": "Tomo", "gender": "male", "descriptor": "traveller"},
                ],
            }
        )
    if system.startswith("TASK: map"):
        return json.dumps({"present": ["Rin", "Tomo"], "interactions": []})
    if system.startswith("TASK: reduce"):
        return json.dumps(
            {
                "characters": [
                    {"name": "Rin", "gender": "female", "ref_in_narration": "cô"},
                    {"name": "Tomo", "gender": "male", "ref_in_narration": "cậu"},
                ],
                "edges": [
                    {"src": "Rin", "dst": "Tomo", "self_term": "tớ", "other_term": "cậu"},
                    {"src": "Tomo", "dst": "Rin", "self_term": "tôi", "other_term": "cô"},
                ],
                "glossary": [{"source": "guild hall", "target": "hội quán"}],
            }
        )
    chapter = request.messages[1].content
    source = {int(n): t for n, t in _SOURCE.findall(chapter)}
    wanted = [int(n) for n in _IDS.findall(request.messages[-1].content.splitlines()[0])]
    return "\n".join(f"[{n}] {fake_vi(source[n])}" for n in wanted)
