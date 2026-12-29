"""Reference translation: align it, learn from it, pick style examples (ADR-0017)."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from pydantic import BaseModel

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import MAX_STYLE_EXAMPLES, StyleExample
from yomiflow.content.formats.errors import FormatError
from yomiflow.engines.align import learn as ref_learn
from yomiflow.engines.align.reader import read_reference
from yomiflow.engines.align.store import (
    MIN_ALIGNED_SHARE,
    ReferenceAlignment,
    ReferenceStats,
    build_alignment,
    delete_alignment,
    load_alignment,
    reference_path,
    save_alignment,
)
from yomiflow.infra.llm.errors import ProviderError
from yomiflow.infra.llm.price_cache import cached_prices_for
from yomiflow.infra.llm.pricing import estimate_cost, price_for
from yomiflow.infra.llm.profiles import vendor_of
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.infra.store.errors import StoreError
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import Settings
from yomiflow.usecases.estimate import uses_quota
from yomiflow.usecases.services.locks import _locked
from yomiflow.usecases.services.notebook import BibleConflictError, BibleSaved
from yomiflow.usecases.services.runners import (
    Progress,
    RetryNotice,
    _free_refused,
    _utcnow,
    make_runner,
    offpeak_gate,
    volume_budget,
)

# ADR-0017: a Vietnamese translation the user owns, read from their disk and aligned with the
# English volume; its excerpts reach a model only through ``learn_from_reference`` (paid, asked
# first) and the style examples the user keeps.


class ReferenceView(BaseModel):
    file_name: str
    added_at: str
    stats: ReferenceStats
    stale: bool  # the English volume changed since (reimport): add the file again
    learn_calls: int  # what learning would send: calls and tokens, priced when known
    learn_input_tokens: int
    learn_usd: float | None
    learn_quota: str | None = None  # the model, when it runs on a subscription: no price then
    learned_at: str | None  # the last learn run, if any
    examples: int  # style examples the series has now


def _reference_view(
    conn: sqlite3.Connection, settings: Settings, volume_id: int, alignment: ReferenceAlignment
) -> ReferenceView:
    vol = repo.get_volume(conn, volume_id)
    calls, tokens_in, tokens_out = ref_learn.estimate_tokens(ref_learn.learn_pairs(conn, alignment))
    choice = settings.prescan_map
    profile = settings.providers.get(choice.provider)
    extra, vendor = (profile.prices if profile else None), vendor_of(profile)
    fetched = cached_prices_for(settings.price_cache_file, choice.provider) or None
    on_plan = uses_quota(settings, choice)
    usd = (
        None
        if on_plan or price_for(choice.model, extra=extra, vendor=vendor, fetched=fetched) is None
        else estimate_cost(choice.model, tokens_in, tokens_out, extra, vendor, fetched=fetched)
    )
    learned = repo.event_since(
        conn, volume_id=vol.id, kind=REFERENCE_EVENT, resets=(repo.NOTEBOOK_RESET,)
    )
    return ReferenceView(
        file_name=alignment.file_name,
        added_at=alignment.added_at,
        stats=alignment.stats,
        stale=_stale(alignment, vol),
        learn_calls=calls,
        learn_input_tokens=tokens_in,
        learn_usd=usd,
        learn_quota=str(choice) if on_plan else None,
        learned_at=None if learned is None else learned.payload.get("at"),
        examples=len(load_bible(conn, vol.series_id).style_examples),
    )


REFERENCE_EVENT = "reference.learned"
REPLY_EVENT = "reference.reply"  # one batch's answer, until a run has heard them all


class ReferenceMismatchError(FormatError):
    """The file does not read as a translation of this volume."""


def add_reference(
    settings: Settings, volume_id: int, path: Path, *, name: str | None = None
) -> ReferenceView:
    """Read the user's Vietnamese translation of this volume and align it (no model, no cost).

    Replaces an earlier file of the same volume. Refuses a file that is not Vietnamese or does
    not line up with the volume (another volume of the series, another book).
    """
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
    chapters = read_reference(path, name=name)
    display_name = Path(name).name if name else path.name
    with open_db(settings.db_path) as conn:
        alignment = build_alignment(conn, volume_id, chapters, file_name=display_name)
        if alignment.stats.share < MIN_ALIGNED_SHARE:
            pct = round(alignment.stats.share * 100)
            raise coded(
                ReferenceMismatchError(
                    f"bản dịch chỉ khớp {pct}% đoạn của tập này: có phải bản dịch của tập khác?"
                ),
                "reference_mismatch",
                percent=pct,
            )
        save_alignment(settings.data_dir, alignment)
        return _reference_view(conn, settings, volume_id, alignment)


def _alignment(settings: Settings, volume_id: int) -> ReferenceAlignment:
    found = load_alignment(settings.data_dir, volume_id)
    if found is None:
        raise coded(
            StoreError(f"tập {volume_id} chưa có bản dịch tham khảo; thêm tệp trước"),
            "reference_missing",
        )
    return found


def _stale(alignment: ReferenceAlignment, vol: repo.VolumeRow) -> bool:
    # Its segment ids belong to the volume it was aligned with: a reimport makes a new volume
    # (the pairing follows it, see ``_carry_reference``) even when the book is the same.
    return alignment.volume_id != vol.id or alignment.volume_sha256 != vol.source_sha256


def _refuse_stale(alignment: ReferenceAlignment, vol: repo.VolumeRow) -> None:
    if _stale(alignment, vol):
        raise coded(
            StoreError("tập đã được nhập lại từ lúc thêm bản dịch; thêm lại tệp bản dịch"),
            "reference_stale",
        )


def _carry_reference(settings: Settings, old_id: int, new_id: int) -> None:
    """A reimport replaces the volume: move its pairing along, where it reads as stale (the
    panel asks for the file again) instead of staying behind as a copy nobody can see."""
    old, new = reference_path(settings.data_dir, old_id), reference_path(settings.data_dir, new_id)
    if old.is_file() and not new.exists():
        old.replace(new)


def reference_view(settings: Settings, volume_id: int) -> ReferenceView | None:
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)  # NotFoundError for an unknown id
        alignment = load_alignment(settings.data_dir, volume_id)
        if alignment is None:
            return None
        return _reference_view(conn, settings, volume_id, alignment)


def remove_reference(settings: Settings, volume_id: int) -> bool:
    """Delete the stored alignment (the user's copy of the text). The notebook keeps what was
    learnt, and the style examples stay until the user clears them."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        with transaction(conn):  # the answers of a stopped run quote that text
            repo.delete_events(conn, volume_id=volume_id, kind=REPLY_EVENT)
    return delete_alignment(settings.data_dir, volume_id)


class LearnResult(BaseModel):
    batches: int
    failed_batches: int
    dropped: int  # answers that did not match the text they quoted
    added: int
    updated: int
    confirmed: int
    proposals: int
    kept: list[str]  # where the translation differs from what you chose (nothing changed)
    dry_run: bool


@_locked
def learn_from_reference(
    settings: Settings,
    volume_id: int,
    *,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> LearnResult:
    """Paid: read names, terms and address words from the aligned pairs into the notebook as
    proposals (ADR-0017). Uses the Phase 1 map model, the volume budget and the volume lock."""
    if settings.prescan_map.model.endswith(":free"):
        raise _free_refused(ProviderError, settings.prescan_map, "bước học từ bản dịch tham khảo")
    # One event for the runner and the off-peak wait: Ctrl-C sets it.
    cancel = cancel or threading.Event()
    alignment = _alignment(settings, volume_id)
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        vol = repo.get_volume(conn, volume_id)
        _refuse_stale(alignment, vol)
        budget = volume_budget(conn, settings, volume_id)
        groups = ref_learn.batches(ref_learn.learn_pairs(conn, alignment))
        known = [c.name for c in load_bible(conn, vol.series_id).characters]
        stored = {
            str(e["key"]): ref_learn.LearnReply.model_validate(e["reply"])
            for e in repo.list_events(conn, volume_id=volume_id, kind=REPLY_EVENT)
        }

    def keep(key: str, reply: ref_learn.LearnReply) -> None:
        payload = {"key": key, "reply": reply.model_dump(by_alias=True)}
        with open_db(settings.db_path) as conn, transaction(conn):
            repo.add_event(conn, volume_id=volume_id, kind=REPLY_EVENT, payload=payload)

    notice = RetryNotice(progress)
    runner = make_runner(settings.prescan_map, settings, volume_id, budget, notice, cancel=cancel)
    dry = runner.provider.name == repo.DRY_RUN_MODEL
    report = notice.report if progress is not None else (lambda _f, _m: None)
    report(0.02, "bắt đầu")
    tally, failed = ref_learn.ask_batches(
        runner,
        settings.prescan_map.model,
        groups,
        known,
        concurrency=settings.concurrency,
        progress=report,
        cancel=cancel,
        before_call=offpeak_gate(settings, cancel) or (lambda _m: None),
        lang=vol.source_lang,
        stored=stored,
        keep=None if dry else keep,
    )
    merged = ref_learn.MergeReport()
    if not dry:  # a --dry-run reads nothing: it must not touch the notebook
        with open_db(settings.db_path) as conn, transaction(conn):
            bible = load_bible(conn, vol.series_id)
            merged = ref_learn.merge_learned(bible, tally, volume=vol.ordinal)
            save_bible(conn, vol.series_id, bible)
            repo.add_event(
                conn,
                volume_id=volume_id,
                kind=REFERENCE_EVENT,
                payload={
                    "at": _utcnow().isoformat(timespec="seconds"),
                    "version": ref_learn.learn_prompt(vol.source_lang)[1],
                    "batches": len(groups),
                    "failed_batches": failed,
                    **merged.model_dump(exclude={"kept"}),
                },
            )
            if not failed:
                repo.delete_events(conn, volume_id=volume_id, kind=REPLY_EVENT)
            if merged.added or merged.updated or merged.proposals:
                # New or changed suggestions need the same review as Phase 1's: an approved
                # volume goes back to waiting for approval before it is translated.
                repo.add_event(conn, volume_id=volume_id, kind="bible.review_needed", payload={})
    report(1.0, "xong")
    return LearnResult(
        batches=len(groups),
        failed_batches=failed,
        dropped=tally.dropped,
        added=merged.added,
        updated=merged.updated,
        confirmed=merged.confirmed,
        proposals=merged.proposals,
        kept=merged.kept,
        dry_run=dry,
    )


class ExamplesView(BaseModel):
    candidates: list[ref_learn.ExampleCandidate]  # best first; at most MAX_CANDIDATES
    chosen: list[StyleExample]  # what the series' translate prompt shows now
    revision: str  # the bible's digest: a change is refused if the bible moved on


MAX_CANDIDATES = 30


def style_examples(settings: Settings, volume_id: int) -> ExamplesView:
    alignment = _alignment(settings, volume_id)
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        _refuse_stale(alignment, vol)
        bible = load_bible(conn, vol.series_id)
        candidates = ref_learn.example_candidates(conn, alignment)
    top = candidates[:MAX_CANDIDATES]
    # Keep chosen examples from this volume's alignment in the list even past MAX_CANDIDATES,
    # so saving another tick never drops them silently.
    shown_keys = {(c.source, c.target) for c in top}
    chosen_keys = {(e.source, e.target) for e in bible.style_examples}
    extras = [
        c
        for c in candidates[MAX_CANDIDATES:]
        if (c.source, c.target) in chosen_keys and (c.source, c.target) not in shown_keys
    ]
    return ExamplesView(
        candidates=[*top, *extras],
        chosen=bible.style_examples,
        revision=bible.digest(),
    )


def set_style_examples(
    settings: Settings,
    volume_id: int,
    *,
    ids: list[str] | None,
    revision: str | None,
) -> BibleSaved:
    """Set the series' style examples: the candidates ``ids`` in that order, ``None`` = pick
    automatically, ``[]`` = none (the translate prompt is then exactly as without the feature).
    """
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        chosen: list[StyleExample] = []
        if ids is None or ids:
            alignment = _alignment(settings, volume_id)
            _refuse_stale(alignment, vol)
            candidates = ref_learn.example_candidates(conn, alignment)
            if ids is None:
                picked = ref_learn.auto_examples(candidates)
            else:
                by_id = {c.id: c for c in candidates}
                missing = [i for i in ids if i not in by_id]
                if missing:
                    raise coded(
                        ValueError(f"không có đoạn mẫu: {', '.join(missing)}"),
                        "example_unknown",
                        ids=", ".join(missing),
                    )
                if len(ids) > MAX_STYLE_EXAMPLES:
                    raise coded(
                        ValueError(f"chọn tối đa {MAX_STYLE_EXAMPLES} đoạn văn mẫu"),
                        "examples_too_many",
                        max=MAX_STYLE_EXAMPLES,
                    )
                picked = [by_id[i] for i in dict.fromkeys(ids)]
            chosen = ref_learn.as_examples(picked)
        with transaction(conn):
            bible = load_bible(conn, vol.series_id)
            if revision is not None and bible.digest() != revision:
                raise coded(
                    BibleConflictError("sổ tay đã đổi từ lúc bạn mở; tải lại rồi sửa tiếp"),
                    "bible_changed",
                )
            bible.style_examples = chosen
            save_bible(conn, vol.series_id, bible)
            saved = load_bible(conn, vol.series_id)
    # Examples change how every scene reads, not one character: nothing to list for redoing.
    return BibleSaved(revision=saved.digest(), changed_characters=[])
