"""Models that take over lines the translate model refuses or fails on: a plan names them before
the run, so "it runs on this machine" is never said of a book that may leave it."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub
from support.pipeline import make_runner
from support.yf_helpers import translator_responder

from yomiflow.infra.llm.errors import RefusalError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.profiles import ModelPrice, ProviderProfile
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces import cli
from yomiflow.usecases import planning, services
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.library.importing import import_epub
from yomiflow.usecases.services import translation

LOCAL = "ollama:qwen3:8b"
GEMINI = "gemini:gemini-3.8-flash"
REVIEWER = "deepseek:deepseek-v4-pro"


@pytest.fixture(autouse=True)
def _keys_and_a_running_ollama(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)  # no ./.env
    for name in ("DEEPSEEK_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, "test-key")
    monkeypatch.setattr("yomiflow.infra.llm.connections.listening", lambda *_a: True)


def _settings(tmp_path: Path, **stages: str | tuple[str, ...] | None) -> Settings:
    """Every stage on the local model, but for ``stages``."""
    provider, _, model = LOCAL.partition(":")
    update = {
        k: tuple(ModelChoice.parse(x) for x in v)
        if isinstance(v, tuple)
        else ModelChoice.parse(v)
        if v
        else None
        for k, v in stages.items()
    }
    settings = Settings(data_dir=tmp_path / "d").all_on(provider, model)
    settings.ensure_dirs()
    return settings.model_copy(update=update)


def _book(settings: Settings, tmp_path: Path) -> int:
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        return import_epub(conn, epub, books_dir=settings.books_dir, series="S")


CASES: list[tuple[dict[str, str | tuple[str, ...] | None], list[str]]] = [
    ({}, []),
    ({"fallback": GEMINI}, [GEMINI]),
    ({"review": REVIEWER}, [REVIEWER]),
    ({"prescan_reduce": REVIEWER}, [REVIEWER]),  # the review model when none is set
    ({"translate_chain": (REVIEWER,), "fallback": GEMINI}, [REVIEWER, GEMINI]),
    ({"translate_chain": (REVIEWER,), "review": REVIEWER}, [REVIEWER]),
    # A fallback of the translate model's own family would refuse as well: it is dropped.
    ({"translate": "deepseek:deepseek-flash", "fallback": REVIEWER}, [LOCAL]),
    ({"translate": "echo:echo", "fallback": GEMINI, "review": REVIEWER}, []),  # a dry run
    ({"review": "codex-cli:gpt-5.5:free"}, []),
]


@pytest.mark.parametrize(("stages", "spares"), CASES)
def test_the_spare_models_are_those_the_translator_gets(
    tmp_path: Path, stages: dict[str, str | tuple[str, ...] | None], spares: list[str]
) -> None:
    settings = _settings(tmp_path, **stages)
    assert [str(c) for c in services.spare_models(settings)] == spares
    if settings.translate.provider == "echo":
        return  # it never refuses a line, whatever else is set
    eng = services.translator(settings, _book(settings, tmp_path))
    given = [e.label for e in eng._route[1:]]
    if eng.fallback is not None:
        given.append(f"{eng.fallback[0].provider.name}:{eng.fallback[1]}")
    given += [e.label for e in eng.rescuers]
    main = str(settings.translate)
    assert list(dict.fromkeys(x for x in given if x != main)) == spares


def test_a_local_plan_names_the_cloud_models_that_may_get_lines(tmp_path: Path) -> None:
    settings = _settings(tmp_path, fallback=GEMINI, review=REVIEWER)
    vid = _book(settings, tmp_path)
    plan = planning.plan(settings, vid)
    assert not plan.local and plan.spares == [GEMINI, REVIEWER]
    assert (plan.low_usd, plan.high_usd) == (0, 0) and plan.unpriced == []  # not in the estimate
    # In automatic mode the review model runs anyway: it is in the price, not a spare.
    assert planning.plan(settings, vid, mode="auto").spares == [GEMINI]
    with open_db(settings.db_path) as conn:
        series = conn.execute("SELECT id FROM series").fetchone()[0]
    queue = planning.queue_plan(settings, series)
    assert not queue.local and queue.spares == [GEMINI, REVIEWER]
    assert planning.queue_plan(settings, series, mode="auto").spares == [GEMINI]


def test_the_translate_step_alone_names_a_model_the_whole_run_already_prices(
    tmp_path: Path,
) -> None:
    # A trial and "Translate" on its own never review: there the review model is a spare again.
    settings = _settings(tmp_path, fallback=GEMINI, review=REVIEWER)
    plan = planning.plan(settings, _book(settings, tmp_path), mode="auto")
    assert plan.spares == [GEMINI] and plan.translate_spares == [GEMINI, REVIEWER]


def test_a_queue_that_reads_nothing_ahead_names_the_reading_model_as_a_spare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path, prescan_reduce=REVIEWER)
    vid = _book(settings, tmp_path)
    with open_db(settings.db_path) as conn:
        series = conn.execute("SELECT id FROM series").fetchone()[0]
    # Still to read ahead: the model runs anyway and is in the price.
    assert planning.queue_plan(settings, series).spares == []
    monkeypatch.setattr(planning, "_needs_prescan", lambda *_a: False)
    queue = planning.queue_plan(settings, series)
    assert queue.spares == [REVIEWER] == planning.plan(settings, vid).spares
    assert not queue.local


def test_a_spare_model_that_cannot_start_here_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The default fallback is Gemini: without its key the run is as local as it looks.
    monkeypatch.delenv("GEMINI_API_KEY")
    settings = _settings(tmp_path, fallback=GEMINI)
    plan = planning.plan(settings, _book(settings, tmp_path))
    assert plan.local and plan.ready and plan.spares == []


def test_a_spare_on_this_machine_is_no_news(tmp_path: Path) -> None:
    settings = _settings(tmp_path, translate_chain=("lmstudio:gemma",))
    plan = planning.plan(settings, _book(settings, tmp_path))
    assert plan.local and plan.spares == []


def _refuses(_request: LLMRequest) -> str:
    raise RefusalError("no")


def _skips_line_two(request: LLMRequest) -> str:
    reply = translator_responder(request)
    return "\n".join(x for x in reply.splitlines() if not x.startswith("[2] "))


@pytest.mark.parametrize(("local", "called"), [(_refuses, "gemini"), (_skips_line_two, "deepseek")])
def test_only_named_models_are_called_when_the_local_one_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, local: object, called: str
) -> None:
    fakes = {
        "ollama": MockProvider(responder=local),  # type: ignore[arg-type]
        "gemini": MockProvider(responder=translator_responder),
        "deepseek": MockProvider(responder=translator_responder),
    }
    monkeypatch.setattr(
        translation, "make_runner", lambda choice, *_a, **_k: make_runner(fakes[choice.provider])
    )
    settings = _settings(tmp_path, fallback=GEMINI, review=REVIEWER)
    vid = _book(settings, tmp_path)
    plan = planning.plan(settings, vid)
    services.translate(settings, vid)
    asked = {name for name, fake in fakes.items() if fake.calls}
    assert called in asked
    assert asked <= {"ollama", *(s.partition(":")[0] for s in plan.spares)}


def test_the_command_line_counts_and_names_them_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = _settings(tmp_path, review=REVIEWER)
    for command in ("translate", "run", "queue", "retranslate-scene"):
        assert cli.spending._spends(settings, command), command
    # These ask one model for given lines; what fails there is left to the reader.
    for command in ("fix-pronouns", "retranslate-lines"):
        assert not cli.spending._spends(settings, command), command
    vid = _book(settings, tmp_path)

    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr("sys.stdin", Terminal("n\n"))
    monkeypatch.setattr("sys.stderr.isatty", lambda: True)
    args = cli.build_parser().parse_args(["translate", str(vid)])
    assert not cli.spending._confirm_spend(args, settings)
    question = capsys.readouterr().err
    assert REVIEWER in question and "0.000 USD" in question


def test_a_terminal_is_not_asked_about_a_spare_model_without_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    settings = _settings(tmp_path, review=REVIEWER)
    vid = _book(settings, tmp_path)
    monkeypatch.setattr(cli.spending, "_can_ask", lambda: True)
    monkeypatch.setattr("sys.stdin", io.StringIO("n\n"))
    args = cli.build_parser().parse_args(["translate", str(vid)])
    assert cli.spending._confirm_spend(args, settings)
    assert capsys.readouterr() == ("", "")
    # Before the secret store is open nobody knows who has a key: a script is still stopped.
    assert cli.spending._will_spend(args, settings)


def test_reading_again_before_translating_counts_the_reading_models(tmp_path: Path) -> None:
    settings = _settings(tmp_path, prescan_map="deepseek:deepseek-flash")
    vid = str(_book(settings, tmp_path))
    parse = cli.build_parser().parse_args
    for how, paid in (("keep", False), ("reread", True)):
        args = parse(["translate", vid, "--start-over", how])
        assert cli.spending._will_spend(args, settings) is paid, how
    assert not cli.spending._will_spend(parse(["translate", vid]), settings)


CLOUD = "ollama:gpt-oss:120b-cloud"


@pytest.mark.parametrize("model", [CLOUD, "ollama:gemma4:cloud"])
def test_a_cloud_model_of_ollama_is_not_on_this_machine(tmp_path: Path, model: str) -> None:
    settings = _settings(tmp_path, translate=model)
    vid = _book(settings, tmp_path)
    plan = planning.plan(settings, vid)
    assert not plan.local and plan.unpriced == [model]
    assert cli.spending._spends(settings, "translate")
    beside = planning.plan(_settings(tmp_path, translate_chain=(model,)), vid)
    assert not beside.local and beside.spares == [model]


def test_a_local_model_that_is_only_called_cloud_stays_local(tmp_path: Path) -> None:
    settings = _settings(tmp_path).all_on("lmstudio", "fiction-cloud")
    assert planning.plan(settings, _book(settings, tmp_path)).local
    assert not cli.spending._spends(settings, "run")


def test_a_priced_model_behind_a_gateway_on_this_machine_is_not_free(tmp_path: Path) -> None:
    prices = {"m": ModelPrice(input=2, output=8), "own": ModelPrice(input=0, output=0)}
    gateway = ProviderProfile(
        name="gw", base_url="http://127.0.0.1:4000/v1", requires_key=False, prices=prices
    )
    base = _settings(tmp_path)
    settings = base.model_copy(update={"providers": base.providers | {"gw": gateway}})
    paid = settings.all_on("gw", "m")
    vid = _book(settings, tmp_path)
    plan = planning.plan(paid, vid)
    assert not plan.local and plan.low_usd and plan.high_usd
    assert cli.spending._spends(paid, "translate")
    assert planning.plan(settings.all_on("gw", "own"), vid).local


@pytest.mark.parametrize(("model", "paid"), [("deepseek-flash", True), ("my-own-model", False)])
def test_a_server_elsewhere_that_takes_no_key_can_still_cost_money(
    tmp_path: Path, model: str, paid: bool
) -> None:
    # Without a known price it may as well be the reader's other computer.
    profile = ProviderProfile(name="gw", base_url="https://gw.example/v1", requires_key=False)
    base = _settings(tmp_path, prescan_map=f"gw:{model}")
    settings = base.model_copy(update={"providers": {**base.providers, "gw": profile}})
    assert cli.spending._spends(settings, "prescan") is paid


def test_a_script_that_tries_a_model_is_stopped_for_that_model(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    for model, paid in ((CLOUD, True), (GEMINI, True), (LOCAL, False)):
        args = cli.build_parser().parse_args(["probe", "--model", model])
        assert cli.spending._will_spend(args, settings) is paid, model


def test_the_terminal_does_not_promise_the_cap_over_a_spare_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = _settings(tmp_path, fallback="openrouter:x/y", translate="deepseek:deepseek-flash")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(cli.spending, "_can_ask", lambda: True)
    monkeypatch.setattr("sys.stdin", io.StringIO("n\n"))
    args = cli.build_parser().parse_args(["translate", str(_book(settings, tmp_path))])
    assert not cli.spending._confirm_spend(args, settings)
    out = capsys.readouterr()
    assert "không dừng được model chưa rõ giá" in out.out + out.err
