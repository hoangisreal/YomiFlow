"""Ask a model to write or change the notebook; the reader ticks what is saved (ADR-0014)."""

from __future__ import annotations

import sqlite3
import threading
from typing import Any

from pydantic import BaseModel, TypeAdapter

from yomiflow.content.bible.changes import NotebookChange
from yomiflow.content.bible.io import load_bible
from yomiflow.content.bible.proposal import proposed_entries
from yomiflow.content.bible.share import SharedEntry
from yomiflow.engines.prescan import suggest
from yomiflow.infra.llm.errors import ProviderError
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.infra.store.errors import StoreError
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import Settings, effort_for
from yomiflow.usecases.estimate import call_price, uses_quota
from yomiflow.usecases.services.address import address_rules
from yomiflow.usecases.services.locks import _locked
from yomiflow.usecases.services.runners import (
    Progress,
    RetryNotice,
    _free_refused,
    _utcnow,
    make_runner,
    offpeak_gate,
    volume_budget,
)

SUGGESTED_EVENT = "notebook.suggested"
MAX_REQUEST = suggest.MAX_REQUEST
_CHANGES: TypeAdapter[list[NotebookChange]] = TypeAdapter(list[NotebookChange])


class Proposal(BaseModel):
    request: str
    answer: str  # what the model says about it, in the reader's language
    at: str
    model: str
    dry_run: bool  # no model was asked: the entries are a sample
    entries: list[SharedEntry]  # against the notebook as it is now; empty: all of it is there


class ProposalView(BaseModel):
    revision: str  # of the notebook the entries were compared with
    proposal: Proposal | None
    model: str  # the one that would be asked
    quota: bool  # it runs on a subscription: no price then
    usd: float | None  # what asking once would cost; None without ``quota``: price unknown


def proposal_view(settings: Settings, volume_id: int) -> ProposalView:
    with open_db(settings.db_path) as conn:
        return _view(conn, settings, volume_id)


def _view(
    conn: sqlite3.Connection,
    settings: Settings,
    volume_id: int,
    kept: dict[str, Any] | None = None,
) -> ProposalView:
    vol = repo.get_volume(conn, volume_id)
    bible = load_bible(conn, vol.series_id)
    choice = settings.prescan_reduce
    quota = uses_quota(settings, choice)
    tokens = suggest.estimate_tokens(bible, vol.ordinal)
    kept = kept or repo.latest_event(conn, volume_id=volume_id, kind=SUGGESTED_EVENT)
    proposal = None
    if kept is not None:
        changes = _CHANGES.validate_python(kept["changes"])
        proposal = Proposal(
            request=kept["request"],
            answer=kept["answer"],
            at=kept["at"],
            model=kept["model"],
            dry_run=kept["dry_run"],
            entries=proposed_entries(bible, changes, volume=vol.ordinal, rules=address_rules()),
        )
    return ProposalView(
        revision=bible.digest(),
        proposal=proposal,
        model=str(choice),
        quota=quota,
        usd=None if quota else call_price(settings, choice, *tokens),
    )


@_locked
def suggest_changes(
    settings: Settings,
    volume_id: int,
    request: str,
    *,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> ProposalView:
    """Paid: one call of the model that writes the notebook. Nothing of the answer is saved in the
    notebook; it waits as a proposal, in place of the one before it."""
    request = request.strip()
    if not request or len(request) > suggest.MAX_REQUEST:
        raise coded(
            StoreError(f"lời dặn cần có chữ và dài tối đa {suggest.MAX_REQUEST} ký tự"),
            "suggest_request",
            max=suggest.MAX_REQUEST,
        )
    choice = settings.prescan_reduce
    if choice.model.endswith(":free"):
        raise _free_refused(ProviderError, choice, "việc sửa sổ tay")
    cancel = cancel or threading.Event()
    rules = address_rules()
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        vol = repo.get_volume(conn, volume_id)
        bible = load_bible(conn, vol.series_id)
        budget = volume_budget(conn, settings, volume_id)
    notice = RetryNotice(progress)
    if progress is not None:
        notice.report(0.05, "bắt đầu")
    if (wait := offpeak_gate(settings, cancel)) is not None:
        wait(choice.model)
    runner = make_runner(
        choice,
        settings,
        volume_id,
        budget,
        notice,
        cancel=cancel,
        thinking=effort_for(settings, "prescan_reduce"),
    )
    reply = suggest.ask_changes(
        runner, choice.model, bible, request, volume=vol.ordinal, rules=rules
    )
    payload = {
        "request": request,
        "answer": reply.answer.strip(),
        "at": _utcnow().isoformat(timespec="seconds"),
        "model": str(choice),
        "dry_run": runner.provider.name == repo.DRY_RUN_MODEL,
        "version": suggest.SUGGEST_VERSION,
        "changes": _CHANGES.dump_python(reply.changes, mode="json"),
    }
    with open_db(settings.db_path) as conn:
        with transaction(conn):
            before = repo.latest_event(conn, volume_id=volume_id, kind=SUGGESTED_EVENT)
            # A trial without a model does not cost the reader an answer they paid for.
            if before is None or before["dry_run"] or not payload["dry_run"]:
                repo.replace_event(conn, volume_id=volume_id, kind=SUGGESTED_EVENT, payload=payload)
        return _view(conn, settings, volume_id, payload)


def dismiss_proposal(settings: Settings, volume_id: int) -> ProposalView:
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        with transaction(conn):
            repo.delete_events(conn, volume_id=volume_id, kind=SUGGESTED_EVENT)
        return _view(conn, settings, volume_id)
