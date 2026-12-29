"""Small helpers the command handlers share."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING

from yomiflow.interfaces.cli.output import _OUT, ExitCode, _say_error, _say_warning
from yomiflow.usecases.config import Settings

if TYPE_CHECKING:
    from yomiflow.engines.translate.state import RunStats
    from yomiflow.infra.store.repo import VolumeRow
    from yomiflow.shared.source_lang import SourceLang


def _source_lang(args: argparse.Namespace) -> SourceLang | None:
    """``--source-lang``: None lets import detect it (reimport: keep the volume's)."""
    value = getattr(args, "source_lang", "auto")
    return None if value == "auto" else ("ja" if value == "ja" else "en")


def _label(v: VolumeRow) -> str:
    """ "S T2", or "S (archived)": an archived volume's ordinal is a placeholder (-id)."""
    return f"{v.series_name} (archived)" if v.archived_at else f"{v.series_name} T{v.ordinal}"


def _hint_bible_retranslate(volume_id: int, characters: Sequence[str]) -> None:
    if characters:
        print(
            "retranslate their scenes: yomiflow bible-retranslate "
            f"{volume_id} {' '.join(characters)}"
        )


def _chapter_ids(
    settings: Settings, volume_id: int, ordinals: list[int] | None
) -> list[int] | None:
    """``--chapters`` ordinals → chapter ids; None = every chapter, [] = one of them does not
    exist: a run without it must not report that all of it was done."""
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import open_db

    if not ordinals:
        return None
    with open_db(settings.db_path) as conn:
        by_ord = {c.ordinal: c.id for c in repo.list_chapters(conn, volume_id)}
    if missing := [n for n in ordinals if n not in by_ord]:
        message = (
            f"tập này không có chương {', '.join(map(str, missing))} (có {len(by_ord)} chương)"
        )
        _say_error(message)
        _OUT.fail("UsageError", message)
        return []
    return [by_ord[n] for n in ordinals]


def _stats_code(stats: RunStats) -> int:
    """ERROR when segments failed: an agent reading ok=true would take the job as finished."""
    if stats.segments_failed == 0:
        return ExitCode.OK
    message = f"{stats.segments_failed} đoạn bị lỗi; chạy lại đúng lệnh này để thử lại"
    _say_warning(message)
    _OUT.fail("SegmentsFailed", message)
    return ExitCode.ERROR


def _ask_secret(prompt: str) -> str:
    """Hidden prompt on a terminal; one line of stdin otherwise (pipes, password managers).

    Never from argv: ``/proc/<pid>/cmdline`` is world-readable.
    """
    if sys.stdin.isatty():
        import getpass

        return getpass.getpass(prompt).strip()
    return sys.stdin.readline().strip()
