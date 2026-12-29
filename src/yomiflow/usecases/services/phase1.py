"""Phase 1: read a volume, build the series notebook, approve it."""

from __future__ import annotations

import threading

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Bible, confirm_volume_edges
from yomiflow.engines.prescan.phase1 import run_prescan
from yomiflow.infra.llm.errors import ProviderError
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.usecases.config import Settings, effort_for
from yomiflow.usecases.services.address import address_rules
from yomiflow.usecases.services.locks import _locked
from yomiflow.usecases.services.runners import (
    Progress,
    RetryNotice,
    _free_refused,
    make_runner,
    offpeak_gate,
    volume_budget,
)


@_locked
def prescan(
    settings: Settings,
    volume_id: int,
    *,
    compact_reduce: bool = False,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> Bible:
    # One event for the runners and the off-peak wait: Ctrl-C sets it.
    cancel = cancel or threading.Event()
    for choice in (settings.prescan_map, settings.prescan_reduce):
        if choice.model.endswith(":free"):
            raise _free_refused(ProviderError, choice, "bước đọc trước")
    # A broken user rule file must stop the run before anything is paid for.
    rules = address_rules()
    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
    notice = RetryNotice(progress)
    return run_prescan(
        settings.db_path,
        volume_id,
        map_runner=make_runner(
            settings.prescan_map,
            settings,
            volume_id,
            budget,
            notice,
            cancel=cancel,
            thinking=effort_for(settings, "prescan_map"),
        ),
        map_model=settings.prescan_map.model,
        reduce_runner=make_runner(
            settings.prescan_reduce,
            settings,
            volume_id,
            budget,
            notice,
            cancel=cancel,
            thinking=effort_for(settings, "prescan_reduce"),
        ),
        reduce_model=settings.prescan_reduce.model,
        concurrency=settings.concurrency,
        progress=notice.report if progress is not None else None,
        cancel=cancel,
        before_call=offpeak_gate(settings, cancel),
        rules=rules,
        checkpoint_reduce=True,
        compact_reduce=compact_reduce,
    )


def approve_bible(settings: Settings, volume_id: int, *, confirm_edges: bool = True) -> bool:
    """Mark the bible of a volume as reviewed (the queue will not translate before this).

    A real review also confirms the volume's proposed pronoun edges, so a later volume can
    only propose changing them; the unattended queue (``--auto-approve``) passes False.
    """
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        vol = repo.get_volume(conn, volume_id)
        if confirm_edges:
            with transaction(conn):
                bible = load_bible(conn, vol.series_id)
                if confirm_volume_edges(bible, vol.ordinal):
                    save_bible(conn, vol.series_id, bible)
        return repo.approve_bible(conn, volume_id)


def prescan_map_failures(settings: Settings, volume_id: int) -> list[int]:
    """Chapters whose map failed in the latest Phase 1 run (a rerun retries only those)."""
    with open_db(settings.db_path) as conn:
        done = repo.latest_event(conn, volume_id=volume_id, kind="prescan.done")
    return [int(c) for c in (done or {}).get("map_failed", [])]
