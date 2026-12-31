"""Model route of a running job: what translates now, and switching it."""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Iterator
from pathlib import Path

from pydantic import BaseModel

from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.state import RouteEntry
from yomiflow.infra.llm.base import model_family
from yomiflow.infra.llm.cli import QuotaExhaustedError
from yomiflow.infra.llm.errors import (
    ConnectionLostError,
    LocalServerDownError,
    MissingAPIKeyError,
    NetworkDownError,
    ProviderError,
    RateLimitError,
)
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import StoreError
from yomiflow.shared.errors import code_of, coded
from yomiflow.usecases.config import ModelChoice, Settings, effort_for, spare_effort
from yomiflow.usecases.services.runners import _free_refused, make_runner

logger = logging.getLogger(__name__)


# ADR-0008: the user changes models without stopping the job; it applies at the next scene.
ROUTE_EVENT = "route"
_live_lock = threading.Lock()
_switched: set[int] = set()
_live: dict[int, Translator] = {}  # volume id → translator of the running job (one per volume)


class RouteError(Exception):
    """No translating job to switch, or a model that cannot be used."""


class RouteView(BaseModel):
    running: bool  # a translate-like job of this volume runs in this process
    models: list[str]  # the running route, else the configured one
    active: str | None  # model translating now (None when no job runs)
    pending: list[str] | None  # switch queued for the next scene


def _record_switch(
    db_path: Path, volume_id: int, reason: str, model: str, route: list[str]
) -> None:
    with open_db(db_path) as conn:
        repo.add_event(
            conn,
            volume_id=volume_id,
            kind=ROUTE_EVENT,
            payload={"reason": reason, "model": model, "route": route},
        )


@contextlib.contextmanager
def _live_route(volume_id: int, eng: Translator) -> Iterator[Translator]:
    with _live_lock:
        _live[volume_id] = eng
    try:
        try:
            yield eng
        finally:
            with _live_lock:
                switched = volume_id in _switched
                if _live.get(volume_id) is eng:
                    del _live[volume_id]
                _switched.discard(volume_id)
    except (ConnectionLostError, NetworkDownError, RateLimitError, QuotaExhaustedError) as exc:
        # A new worker would silently bill the configured model instead of the user's choice.
        if not switched:
            raise
        raise coded(
            StoreError("Đã ngắt sau khi đổi model. Kiểm tra model rồi tiếp tục từ điểm đã lưu."),
            "route_resume",
        ) from exc


def route_view(settings: Settings, volume_id: int) -> RouteView:
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)  # NotFoundError for an unknown id
    with _live_lock:
        eng = _live.get(volume_id)
    if eng is None:
        configured = [settings.translate, *settings.translate_chain]
        return RouteView(
            running=False, models=[str(c) for c in configured], active=None, pending=None
        )
    state = eng.route_state()
    return RouteView(
        running=True, models=state.models, active=state.models[state.active], pending=state.pending
    )


def switch_route(settings: Settings, volume_id: int, specs: list[str]) -> RouteView:
    """Queue ``specs`` (``provider:model``, first = primary) for the running job's next scene.

    The new runners spend from the job's own Budget: a fresh one from the DB would let the two
    together pass the volume cap. Raises RouteError when nothing translates this volume now.
    """
    from yomiflow.usecases.config import ConfigError

    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)  # NotFoundError for an unknown id
    with _live_lock:
        eng = _live.get(volume_id)
    if eng is None:
        raise coded(
            RouteError("tập này không có job dịch đang chạy; đổi model trong cài đặt"),
            "route_no_job",
        )
    if not specs:
        raise coded(ValueError("tuyến cần ít nhất một model"), "route_empty")
    budget = eng.route_state().budget
    entries: list[RouteEntry] = []
    for n, spec in enumerate(specs):
        try:
            choice = ModelChoice.parse(spec)
        except ConfigError as err:
            raise ValueError(str(err)) from None
        # Bad input is 422 (ValueError); 409 (RouteError) stays for states the user fixes
        # elsewhere: no running job, a key not configured yet.
        if choice.model.endswith(":free"):
            raise _free_refused(ValueError, choice, "bước dịch")
        try:
            # The job's retry notice, so retries on the new route show in its progress too.
            runner = make_runner(
                choice,
                settings,
                volume_id,
                budget,
                eng.retry_notice,
                cancel=eng.cancel,
                thinking=spare_effort(settings, choice) if n else effort_for(settings, "translate"),
            )
        except (MissingAPIKeyError, LocalServerDownError) as err:
            # Keeps the cause's code ("api_key_missing", "ai_not_running") for the app.
            found = code_of(err)
            conflict = RouteError(f"{choice}: {err}")
            raise (coded(conflict, found[0], **found[1]) if found else conflict) from None
        except ProviderError as err:  # unknown provider or a broken profile
            raise ValueError(f"{choice}: {err}") from None
        family = model_family(choice.provider, choice.model, settings.providers)
        entries.append(RouteEntry(runner, choice.model, family))
    eng.switch_route(entries)
    with _live_lock:
        ended = _live.get(volume_id) is not eng
        if not ended:
            _switched.add(volume_id)
    if ended:
        # The job finished between the lookup and the queueing: nothing will apply it.
        raise coded(RouteError("job vừa kết thúc trước khi đổi được model"), "route_job_ended")
    logger.info("route switch queued for volume %d: %s", volume_id, specs)
    return route_view(settings, volume_id)
