"""Model route: primary + ordered chain, switch at scene boundaries (ADR-0008)."""

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.state import FixMode, RouteEntry
from yomiflow.infra.llm.cli import QuotaExhaustedError
from yomiflow.infra.llm.errors import (
    AccountError,
    FatalProviderError,
    RateLimitError,
    RefusalError,
    SandboxViolationError,
    TransientError,
    http_error,
)
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.shared.errors import Cancelled
from yomiflow.usecases.config import ConfigError, ModelChoice, Settings

NO_SLEEP = RetryPolicy(sleep=lambda _: None)


def _entry(mock: MockProvider, model: str, family: str = "") -> RouteEntry:
    return RouteEntry(LLMRunner(mock, retry=NO_SLEEP), model, family)


def _failing_on(title: str, exc: Exception) -> Callable[[LLMRequest], str]:
    def responder(request: LLMRequest) -> str:
        if title in request.messages[1].content:
            raise exc
        return translator_responder(request)

    return responder


def _rows(conn: sqlite3.Connection, vol: int, chapter: int) -> list[repo.TranslationRow]:
    ch = repo.list_chapters(conn, vol)[chapter]
    segs = repo.list_segments(conn, chapter_id=ch.id)
    return list(repo.get_translations(conn, [s.id for s in segs]).values())


# ------------------------------------------------------------------ config
def test_translate_accepts_an_ordered_chain() -> None:
    s = Settings.from_config(
        {
            "models": {
                "translate": [
                    "deepseek:deepseek-flash",
                    "agy:gemini-4-neon-medium",
                    "gemini:gemini-3.8-flash",
                ]
            }
        }
    )
    assert s.translate == ModelChoice(provider="deepseek", model="deepseek-flash")
    assert [str(c) for c in s.translate_chain] == [
        "agy:gemini-4-neon-medium",
        "gemini:gemini-3.8-flash",
    ]
    assert s.fallback is not None  # the refusal-only key is untouched
    assert Settings.from_config({"models": {"translate": "deepseek:x"}}).translate_chain == ()


@pytest.mark.parametrize(
    "models",
    [
        {"translate": []},
        {"prescan_map": ["deepseek:a", "gemini:b"]},
        {"translate": ["deepseek:a", "nope:b"]},
    ],
)
def test_bad_chains_are_rejected(models: dict[str, object]) -> None:
    with pytest.raises(ConfigError):
        Settings.from_config({"models": models})


def test_all_on_drops_the_chain() -> None:
    s = Settings.from_config({"models": {"translate": ["deepseek:a", "gemini:b"]}})
    assert s.all_on("echo").translate_chain == ()


# ------------------------------------------------------------------ error typing
def test_account_errors_are_typed() -> None:
    assert isinstance(http_error("x", 401), AccountError)
    assert isinstance(http_error("x", 402), AccountError)
    assert isinstance(http_error("x", 403), AccountError)
    assert not isinstance(http_error("x", 404), AccountError)
    assert issubclass(QuotaExhaustedError, AccountError)
    assert not issubclass(SandboxViolationError, AccountError)


# ------------------------------------------------------------------ engine
def test_quota_switches_to_the_next_model_for_the_rest_of_the_job(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    quota = QuotaExhaustedError("hết hạn mức")
    primary = MockProvider(responder=_failing_on("Chapter Two", quota))
    backup = MockProvider(responder=translator_responder)
    t = Translator(
        db,
        runner=LLMRunner(primary, retry=NO_SLEEP),
        model="plan-model",
        chain=[_entry(backup, "api-model")],
        concurrency=1,
    )
    notices: list[tuple[str, str, list[str]]] = []
    t.on_switch = lambda reason, model, route: notices.append((reason, model, route))
    stats = t.translate_volume(vol)
    assert stats.segments_failed == 0 and stats.model_switches == 1
    assert notices == [("account_error", "mock:api-model", ["mock:plan-model", "mock:api-model"])]
    first, second = _rows(conn, vol, 0), _rows(conn, vol, 1)
    assert {(r.origin, r.model) for r in first} == {("llm", "plan-model")}
    assert {(r.origin, r.model, r.flag) for r in second} == {("fallback", "api-model", "fallback")}
    # after the switch the primary is not asked again
    assert sum("Chapter Two" in c.messages[1].content for c in primary.calls) == 1


def test_exhausted_chain_stops(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    quota = QuotaExhaustedError("hết hạn mức")
    primary = MockProvider(responder=_failing_on("Chapter", quota))
    backup = MockProvider(responder=_failing_on("Chapter", http_error("api", 402)))
    t = Translator(
        db,
        runner=LLMRunner(primary, retry=NO_SLEEP),
        model="m",
        chain=[_entry(backup, "b")],
        concurrency=1,
    )
    with pytest.raises(AccountError):
        t.translate_volume(vol)
    assert len(backup.calls) == 1


@pytest.mark.parametrize(
    "exc",
    [SandboxViolationError("ghi ngoài thư mục job"), FatalProviderError("HTTP 404", 404)],
)
def test_non_account_fatal_errors_never_switch(tmp_path: Path, exc: Exception) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    primary = MockProvider(responder=_failing_on("Chapter", exc))
    backup = MockProvider(responder=translator_responder)
    t = Translator(
        db,
        runner=LLMRunner(primary, retry=NO_SLEEP),
        model="m",
        chain=[_entry(backup, "b")],
        concurrency=1,
    )
    with pytest.raises(FatalProviderError):
        t.translate_volume(vol)
    assert backup.calls == []


def test_refusal_uses_a_chain_model_of_another_family_for_that_scene_only(
    tmp_path: Path,
) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    primary = MockProvider(responder=_failing_on("Chapter One", RefusalError("blocked")))
    same_family = MockProvider(responder=translator_responder)
    other = MockProvider(responder=translator_responder)
    t = Translator(
        db,
        runner=LLMRunner(primary, retry=NO_SLEEP),
        model="ds",
        family="deepseek",
        chain=[_entry(same_family, "ds-pro", "deepseek"), _entry(other, "gem", "gemini")],
        concurrency=1,
    )
    stats = t.translate_volume(vol)
    assert stats.segments_failed == 0 and stats.model_switches == 0
    assert same_family.calls == []  # the same vendor's filter would refuse it again
    assert {(r.model, r.flag) for r in _rows(conn, vol, 0)} == {("gem", "fallback")}
    assert {(r.model, r.flag) for r in _rows(conn, vol, 1)} == {("ds", None)}


@pytest.mark.parametrize("exc", [TransientError("HTTP 503"), RateLimitError("HTTP 429")])
def test_outage_uses_the_route_but_not_the_legacy_fallback(tmp_path: Path, exc: Exception) -> None:
    # Retries exhausted on the primary: a chain model the user listed may answer that scene;
    # the refusal-only `fallback` is never billed for an outage.
    db, conn, vol = fixture_volume(tmp_path)
    primary = MockProvider(responder=_failing_on("Chapter One", exc))
    other = MockProvider(responder=translator_responder)
    legacy = MockProvider(responder=translator_responder)
    t = Translator(
        db,
        runner=LLMRunner(primary, retry=NO_SLEEP),
        model="ds",
        family="deepseek",
        chain=[_entry(other, "gem", "gemini")],
        fallback=(LLMRunner(legacy, retry=NO_SLEEP), "legacy"),
        concurrency=1,
    )
    stats = t.translate_volume(vol)
    assert stats.segments_failed == 0 and stats.model_switches == 0
    assert legacy.calls == []
    assert {(r.model, r.flag) for r in _rows(conn, vol, 0)} == {("gem", "fallback")}
    assert {(r.model, r.flag) for r in _rows(conn, vol, 1)} == {("ds", None)}

    # The chain model down too: only that scene fails, still without the legacy fallback.
    db2, conn2, vol2 = fixture_volume(tmp_path / "b")
    other = MockProvider(responder=_failing_on("Chapter One", exc))
    t = Translator(
        db2,
        runner=LLMRunner(primary, retry=NO_SLEEP),
        model="ds",
        family="deepseek",
        chain=[_entry(other, "gem", "gemini")],
        fallback=(LLMRunner(legacy, retry=NO_SLEEP), "legacy"),
        concurrency=1,
    )
    stats = t.translate_volume(vol2)
    ch1, ch2 = repo.list_chapters(conn2, vol2)
    assert stats.segments_failed == len(repo.list_segments(conn2, chapter_id=ch1.id))
    assert legacy.calls == []
    assert len(_rows(conn2, vol2, 1)) == len(repo.list_segments(conn2, chapter_id=ch2.id))


def test_manual_switch_applies_from_the_next_scene(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    other = MockProvider(responder=translator_responder)
    holder: list[Translator] = []

    def first(request: LLMRequest) -> str:
        if not holder[0].pending_switch:
            holder[0].switch_route([_entry(other, "new-model")])
        return translator_responder(request)

    primary = MockProvider(responder=first)
    t = Translator(db, runner=LLMRunner(primary, retry=NO_SLEEP), model="old-model", concurrency=1)
    holder.append(t)
    stats = t.translate_volume(vol)
    assert stats.segments_failed == 0
    ch1 = repo.list_chapters(conn, vol)[0]
    scenes = repo.list_scenes(conn, ch1.id)
    assert len(scenes) > 1
    first_scene = repo.list_segments(conn, scene_id=scenes[0].id)
    trs = repo.get_translations(conn, [s.id for s in first_scene])
    assert {r.model for r in trs.values()} == {"old-model"}  # the running scene keeps its model
    later = [r for r in _rows(conn, vol, 1)]
    assert {(r.model, r.origin) for r in later} == {("new-model", "llm")}  # user's choice
    assert len(primary.calls) == 1
    # the new model sees the earlier scenes replayed in its session history
    assert any(len(c.messages) > 4 for c in other.calls)


def test_breaker_still_trips_after_a_switch(tmp_path: Path) -> None:
    from yomiflow.infra.llm.errors import RequestRejectedError

    db, _conn, vol = fixture_volume(tmp_path)
    calls = {"n": 0}

    def primary_then_broke(request: LLMRequest) -> str:
        calls["n"] += 1
        if calls["n"] > 1:  # one good scene, then the plan runs dry
            raise http_error("plan", 402)
        return translator_responder(request)

    primary = MockProvider(responder=primary_then_broke)
    rejecting = MockProvider(responder=_failing_on("Chapter", RequestRejectedError("400", 400)))
    legacy = MockProvider(responder=translator_responder)
    t = Translator(
        db,
        runner=LLMRunner(primary, retry=NO_SLEEP),
        model="m",
        chain=[_entry(rejecting, "wrong-name")],
        fallback=(LLMRunner(legacy, retry=NO_SLEEP), "g"),
        concurrency=1,
        session_cap=1,  # one scene per session: enough distinct sessions for the breaker
    )
    with pytest.raises(FatalProviderError, match="wrong-name từ chối mọi yêu cầu"):
        t.translate_volume(vol)


def test_account_error_with_only_the_legacy_fallback_stops(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    primary = MockProvider(responder=_failing_on("Chapter", http_error("api", 402)))
    legacy = MockProvider(responder=translator_responder)
    t = Translator(
        db,
        runner=LLMRunner(primary, retry=NO_SLEEP),
        model="m",
        fallback=(LLMRunner(legacy, retry=NO_SLEEP), "g"),
        concurrency=1,
    )
    with pytest.raises(AccountError):
        t.translate_volume(vol)
    assert legacy.calls == []  # running out of credit is no reason to pay someone else


def test_dead_chain_model_is_skipped_for_a_refused_scene(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    primary = MockProvider(responder=_failing_on("Chapter One", RefusalError("blocked")))
    dead = MockProvider(responder=_failing_on("Chapter", http_error("b", 402)))
    alive = MockProvider(responder=translator_responder)
    t = Translator(
        db,
        runner=LLMRunner(primary, retry=NO_SLEEP),
        model="m",
        chain=[_entry(dead, "dead"), _entry(alive, "alive")],
        concurrency=1,
    )
    stats = t.translate_volume(vol)
    assert stats.segments_failed == 0
    assert {r.model for r in _rows(conn, vol, 0)} == {"alive"}


def test_queued_switch_rescues_an_exhausted_route(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    holder: list[Translator] = []
    other = MockProvider(responder=translator_responder)

    def quota_after_queueing(request: LLMRequest) -> str:
        holder[0].switch_route([_entry(other, "new")])
        raise QuotaExhaustedError("hết hạn mức")

    t = Translator(
        db,
        runner=LLMRunner(MockProvider(responder=quota_after_queueing), retry=NO_SLEEP),
        model="m",
        concurrency=1,
    )
    holder.append(t)
    assert t.translate_volume(vol).segments_failed == 0
    assert {r.model for r in _rows(conn, vol, 0)} == {"new"}


def test_scene_fully_written_before_the_account_error_keeps_its_request(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)

    def short_then_quota(request: LLMRequest) -> str:
        if request.messages[-1].content.startswith("Viết lại"):
            raise QuotaExhaustedError("hết hạn mức")
        answer = translator_responder(request)
        return "\n".join(line.split("·")[0] + "·x" for line in answer.splitlines())

    backup = MockProvider(responder=translator_responder)
    t = Translator(
        db,
        runner=LLMRunner(MockProvider(responder=short_then_quota), retry=NO_SLEEP),
        model="m",
        chain=[_entry(backup, "b")],
        concurrency=1,
    )
    t.translate_volume(vol)
    ch1 = repo.list_chapters(conn, vol)[0]
    scenes = repo.list_scenes(conn, ch1.id)
    turn = repo.get_scene_turns(conn, [scenes[0].id])[scenes[0].id]
    assert "[" in turn.request  # the stored request still names the scene's lines


def test_rescuer_running_dry_in_repair_does_not_switch_the_job(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    primary = MockProvider(responder=_failing_on("Chapter One", RefusalError("blocked")))

    def broken_then_broke(request: LLMRequest) -> str:
        if request.messages[-1].content.startswith("Viết lại"):
            raise http_error("b", 402)
        return "[1] <t9>broken"  # forces a repair round

    rescuer = MockProvider(responder=broken_then_broke)
    last = MockProvider(responder=translator_responder)
    t = Translator(
        db,
        runner=LLMRunner(primary, retry=NO_SLEEP),
        model="m",
        chain=[_entry(rescuer, "b"), _entry(last, "c")],
        concurrency=1,
    )
    stats = t.translate_volume(vol)  # does not raise, does not switch
    assert stats.model_switches == 0
    # The next model is asked only for the lines still missing at the end, each on its own.
    assert last.calls
    assert all(c.messages[-1].content.startswith("# Vài đoạn còn thiếu") for c in last.calls)
    assert {r.model for r in _rows(conn, vol, 1)} == {"m"}


# ------------------------------------------------------------------ services wiring
def test_services_build_the_chain_and_skip_models_without_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.usecases import services

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # no ./.env
    settings = Settings(
        data_dir=tmp_path / "d",
        translate=ModelChoice.parse("echo:a"),
        translate_chain=(ModelChoice.parse("deepseek:b"), ModelChoice.parse("echo:c")),
        fallback=None,
    )
    settings.ensure_dirs()
    t = services.translator(settings, 1)
    assert [e.model for e in t._route] == ["a", "c"]
    free = settings.model_copy(
        update={"translate_chain": (ModelChoice.parse("openrouter:x/y:free"),)}
    )
    with pytest.raises(Exception, match="miễn phí"):
        services.translator(free, 1)


@pytest.mark.parametrize("step", ["translate", "redo"])
def test_a_stop_while_a_model_fails_keeps_the_next_one_from_being_asked(
    tmp_path: Path, step: str
) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    cancel = threading.Event()

    def broke(_request: LLMRequest) -> str:
        cancel.set()  # the reader presses Stop while the call is out
        raise AccountError("402", 402)

    first, backup = MockProvider(responder=broke), MockProvider(responder=translator_responder)
    if step == "redo":
        Translator(
            db, runner=LLMRunner(backup, retry=NO_SLEEP), model="m", concurrency=1
        ).translate_volume(vol)
        backup.calls.clear()
    runners = [LLMRunner(m, retry=NO_SLEEP, cancel=cancel) for m in (first, backup)]
    eng = Translator(
        db,
        runner=runners[0],
        model="a",
        chain=[RouteEntry(runners[1], "b")],
        concurrency=1,
        cancel=cancel,
    )
    line = repo.list_segments(conn, volume_id=vol)[0].id
    with pytest.raises(Cancelled):
        if step == "redo":
            eng.fix_lines(vol, {line: ["sai"]}, mode="redo")
        else:
            eng.translate_volume(vol)
    assert (len(first.calls), len(backup.calls)) == (1, 0)


@pytest.mark.parametrize(
    ("mode", "standalone"), [("pronoun", True), ("pronoun", False), ("redo", False)]
)
def test_fixing_lines_goes_on_with_the_next_model(
    tmp_path: Path, mode: FixMode, standalone: bool
) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    ok = LLMRunner(MockProvider(responder=translator_responder), retry=NO_SLEEP)
    Translator(db, runner=ok, model="m").translate_volume(vol)
    scenes = repo.list_scenes(conn, repo.list_chapters(conn, vol)[0].id)[:2]
    lines = [repo.list_segments(conn, scene_id=sc.id)[0] for sc in scenes]

    def broke(_request: LLMRequest) -> str:
        raise AccountError("402", 402)

    empty = MockProvider(responder=broke)

    def fixed(request: LLMRequest) -> str:
        ask = request.messages[-1].content
        line = next(s for s in lines if f"[{s.ordinal}]" in ask)
        old = repo.get_translations(conn, [line.id])[line.id].base_text
        return f"[{line.ordinal}] {old} lần hai"

    backup = MockProvider(responder=fixed)
    eng = Translator(
        db,
        runner=LLMRunner(empty, retry=NO_SLEEP),
        model="a",
        chain=[_entry(backup, "b")],
        concurrency=1,
    )
    wanted = {s.id: ["sai"] for s in lines}
    stats = eng.fix_lines(vol, wanted, mode=mode, standalone=standalone)
    assert (len(empty.calls), len(backup.calls)) == (1, 2)  # the job stays on the next model
    assert (stats.model_switches, stats.segments_written) == (1, 2)
    now = repo.get_translations(conn, list(wanted))
    assert all(t.text.endswith("lần hai") for t in now.values())
