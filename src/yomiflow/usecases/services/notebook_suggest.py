"""Ask a model to write or change the notebook; the reader ticks what is saved (ADR-0014)."""

from __future__ import annotations

import sqlite3
import threading
import uuid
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
from yomiflow.usecases.estimate import call_price, costs_no_money, reasoning_cost, uses_quota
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
    id: str
    request: str
    answer: str  # what the model says about it, in the reader's language
    at: str
    model: str
    malformed: int = 0  # changes the model wrote in a form nobody can read; left out
    dry_run: bool  # no model was asked: the entries are a sample
    # Of the notebook the model was shown; "" once the volume has another number, which would make
    # the words start somewhere else than it was told.
    revision: str = ""
    entries: list[SharedEntry]  # against the notebook as it is now; empty: all of it is there


class ProposalView(BaseModel):
    revision: str  # of the notebook the entries were compared with
    proposal: Proposal | None
    model: str  # the one that would be asked
    quota: bool  # it runs on a subscription
    usd: float | None  # about one call; 0 on a subscription or this computer, None: unknown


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
    kept = kept or _kept(conn, volume_id)
    proposal = None
    # Moved to another series, the volume has another notebook, which nobody asked about.
    if kept is not None and kept["series_id"] == vol.series_id:
        changes = _CHANGES.validate_python(kept["changes"])
        proposal = Proposal(
            id=kept["id"],
            request=kept["request"],
            answer=kept["answer"],
            at=kept["at"],
            model=kept["model"],
            malformed=kept["malformed"],
            dry_run=kept["dry_run"],
            revision=kept.get("revision", "") if kept.get("volume") == vol.ordinal else "",
            entries=proposed_entries(
                bible,
                changes,
                volume=vol.ordinal,
                rules=address_rules(),
                people=kept["people"],
            ),
        )
    return ProposalView(
        revision=bible.digest(),
        proposal=proposal,
        model=str(choice),
        quota=uses_quota(settings, choice),
        usd=_price(settings, suggest.estimate_tokens(bible, vol.ordinal)),
    )


def _price(settings: Settings, tokens: tuple[int, int]) -> float | None:
    choice = settings.prescan_reduce
    if costs_no_money(settings, choice):
        return 0.0
    call = call_price(settings, choice, *tokens)
    level = effort_for(settings, "prescan_reduce")
    thought = reasoning_cost(settings, choice, "prescan_reduce", level, tokens[0])
    return None if call is None or thought is None else call + thought


def _kept(conn: sqlite3.Connection, volume_id: int) -> dict[str, Any] | None:
    row = repo.event_since(
        conn, volume_id=volume_id, kind=SUGGESTED_EVENT, resets=(repo.NOTEBOOK_RESET,)
    )
    return None if row is None else row.payload


def require_model(settings: Settings, model: str) -> None:
    """Refuse when the settings name another one by now: the reader agreed to what this costs."""
    if model != str(settings.prescan_reduce):
        raise coded(
            StoreError(f"model viết sổ tay đã đổi thành {settings.prescan_reduce}; hãy hỏi lại"),
            "suggest_model_changed",
            model=str(settings.prescan_reduce),
        )


@_locked
def suggest_changes(
    settings: Settings,
    volume_id: int,
    request: str,
    *,
    model: str | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> ProposalView:
    """Paid: one call of the model that writes the notebook. Nothing of the answer is saved in the
    notebook; it waits as a proposal, in place of the one before it. ``model``: the one the reader
    agreed to pay, refused when it is another one by now."""
    request = request.strip()
    if not request or len(request) > suggest.MAX_REQUEST:
        raise coded(
            StoreError(f"lời dặn cần có chữ và dài tối đa {suggest.MAX_REQUEST} ký tự"),
            "suggest_request",
            max=suggest.MAX_REQUEST,
        )
    if model is not None:
        require_model(settings, model)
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
        runner, choice.model, bible, request, volume=vol.ordinal, rules=rules, cancel=cancel
    )
    payload = {
        "id": uuid.uuid4().hex,
        "series_id": vol.series_id,
        "volume": vol.ordinal,
        "revision": bible.digest(),
        "people": {c.id: c.name for c in bible.characters},
        "request": request,
        "answer": reply.answer.strip(),
        "at": _utcnow().isoformat(timespec="seconds"),
        "model": str(choice),
        "malformed": reply.malformed,
        "dry_run": runner.provider.name == repo.DRY_RUN_MODEL,
        "version": suggest.SUGGEST_VERSION,
        "changes": _CHANGES.dump_python(reply.changes, mode="json"),
    }
    with open_db(settings.db_path) as conn:
        with transaction(conn):
            before = _kept(conn, volume_id)
            # A trial without a model does not cost the reader an answer they paid for.
            if before is None or before["dry_run"] or not payload["dry_run"]:
                repo.replace_event(conn, volume_id=volume_id, kind=SUGGESTED_EVENT, payload=payload)
        return _view(conn, settings, volume_id, payload)


def dismiss_proposal(settings: Settings, volume_id: int, proposal_id: str) -> ProposalView:
    """Only the one the reader saw: a newer answer, paid for in another window, stays."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        with transaction(conn):
            kept = _kept(conn, volume_id)
            if kept is not None and kept["id"] == proposal_id:
                repo.delete_events(conn, volume_id=volume_id, kind=SUGGESTED_EVENT)
        return _view(conn, settings, volume_id)
