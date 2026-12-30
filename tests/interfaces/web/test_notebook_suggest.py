"""Changes to the notebook a model proposes: through the app's job and routes, and the CLI."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Bible, Character, Edge, GlossaryEntry
from yomiflow.engines.prescan import suggest
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.interfaces import cli
from yomiflow.interfaces.cli.output import ExitCode
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings, StepEffort
from yomiflow.usecases.library.importing import import_epub

LINE = "The lantern vanished behind the hill."


@pytest.fixture
def app(tmp_path: Path) -> Iterator[tuple[TestClient, Settings, int]]:
    settings = Settings(data_dir=tmp_path)
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "One", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
        bible = Bible(
            series="S",
            characters=[
                Character(id="rin", name="Rin", evidence=["QUOTE one"]),
                Character(id="tom", name="Tom"),
            ],
            edges=[
                Edge(
                    src="rin",
                    dst="tom",
                    self_term="tớ",
                    other_term="cậu",
                    trigger="QUOTE two",
                    source_volume=1,
                )
            ],
            glossary=[GlossaryEntry(source=LINE, target=LINE, category="keep")],
        )
        with transaction(conn):
            save_bible(conn, repo.get_volume(conn, vid).series_id, bible)
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        yield client, settings, vid


def _model(monkeypatch: pytest.MonkeyPatch, *replies: dict[str, Any]) -> MockProvider:
    mock = MockProvider([json.dumps(r, ensure_ascii=False) for r in replies])
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    monkeypatch.setattr(services.runners, "make_provider", lambda *_a, **_k: mock)
    return mock


def _ask(client: TestClient, vid: int, request: str) -> dict[str, Any]:
    body = {"kind": "notebook-suggest", "request": request}
    started = client.post(f"/api/v1/volumes/{vid}/jobs", json=body)
    assert started.status_code == 200, started.text
    return _finished(client, started.json()["job_id"])


def _finished(client: TestClient, job: int) -> dict[str, Any]:
    for _ in range(400):
        row: dict[str, Any] = client.get(f"/api/v1/jobs/{job}").json()
        if row["status"] not in ("queued", "running"):
            return row
        time.sleep(0.02)
    raise AssertionError("the job did not finish")


EM_ANH = {"kind": "pair", "op": "edit", "key": "rin>tom@0.0.0", "self_term": "em"}
TERM = {"kind": "term", "op": "add", "source": "Moon Gate", "target": "Cổng Trăng"}


def test_a_proposal_waits_until_it_is_ticked(
    app: tuple[TestClient, Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings, vid = app
    url = f"/api/v1/volumes/{vid}/bible"
    before = client.get(url).json()
    assert client.get(f"{url}/proposal").json()["proposal"] is None
    pair = EM_ANH | {"other_term": "anh"}
    mock = _model(monkeypatch, {"answer": "Rin gọi Tom là anh.", "changes": [pair, TERM]})
    row = _ask(client, vid, "  Rin gọi Tom là anh  ")
    assert (row["status"], row["outcome"], row["outcome_data"]) == (
        "done",
        "notebook_suggest",
        {"entries": 2},
    )
    # What the model saw: the request and the notebook, nothing of the book.
    (call,) = mock.calls
    sent = "\n".join(m.content for m in call.messages)
    assert "Rin gọi Tom là anh" in sent and "rin>tom@0.0.0" in sent
    assert "QUOTE" not in sent and LINE not in sent

    assert client.get(url).json() == before  # nothing is saved yet
    seen = client.get(f"{url}/proposal").json()
    assert seen["revision"] == before["revision"]
    assert (seen["proposal"]["request"], seen["proposal"]["answer"]) == (
        "Rin gọi Tom là anh",
        "Rin gọi Tom là anh.",
    )
    first, second = seen["proposal"]["entries"]
    assert [(f["mine"], f["theirs"]) for f in first["fields"]] == [("tớ", "em"), ("cậu", "anh")]
    body = {"changes": second["changes"], "revision": seen["revision"]}
    assert client.post(f"{url}/changes", json=body).status_code == 200
    now = client.get(url).json()["bible"]
    assert now["glossary"][-1]["target"] == "Cổng Trăng"
    assert now["edges"] == before["bible"]["edges"]
    # Only what was not taken is left, and an old page cannot save it over the change.
    left = client.get(f"{url}/proposal").json()
    assert [e["label"] for e in left["proposal"]["entries"]] == ["Rin → Tom"]
    body = {"changes": first["changes"], "revision": seen["revision"]}
    assert client.post(f"{url}/changes", json=body).status_code == 409
    assert client.delete(f"{url}/proposal/another").json()["proposal"] is not None
    seen_id = left["proposal"]["id"]
    assert client.delete(f"{url}/proposal/{seen_id}").json()["proposal"] is None
    assert client.get(f"{url}/proposal").json()["proposal"] is None
    # It is a cost of its own in the monitor.
    costs = client.get(f"/api/v1/volumes/{vid}/step-costs").json()
    assert [(c["step"], c["calls"]) for c in costs] == [("suggest", 1)]


def test_a_mistake_is_sent_back_once_and_costs_only_its_own_entry(
    app: tuple[TestClient, Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings, vid = app
    nobody = {"kind": "person", "op": "edit", "key": "Bob", "notes": "x"}
    wrong = {"answer": "", "changes": [nobody, TERM]}
    mock = _model(monkeypatch, wrong, wrong)
    assert _ask(client, vid, "ghi chú cho Bob")["status"] == "done"
    assert len(mock.calls) == 2 and "Bob" in mock.calls[1].messages[-1].content
    entries = client.get(f"/api/v1/volumes/{vid}/bible/proposal").json()["proposal"]["entries"]
    assert [(e["label"], e["code"]) for e in entries] == [
        ("Bob", "proposal_entry_missing"),
        ("Moon Gate", ""),
    ]


def test_a_failed_answer_leaves_the_proposal_before_it(
    app: tuple[TestClient, Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, vid = app
    _model(monkeypatch, {"answer": "", "changes": [TERM]})
    _ask(client, vid, "một")
    _model(monkeypatch, {"changes": "none"}, {"changes": "none"})
    row = _ask(client, vid, "hai")
    assert (row["status"], row["outcome_data"]["error_code"]) == ("failed", "llm_bad_json")
    kept = services.proposal_view(settings, vid).proposal
    assert kept is not None and kept.request == "một"


@pytest.mark.parametrize(
    ("model", "quota", "priced"),
    [
        ("deepseek:deepseek-flash", False, True),
        ("agy:gemini-3.8-flash", True, False),  # a plan, though that name has a price
        ("openrouter:some/model", False, False),
        ("ollama:deepseek-flash", False, False),  # on this computer, whatever its name
    ],
)
def test_what_asking_costs_is_known_before_it_is_asked(
    app: tuple[TestClient, Settings, int], model: str, quota: bool, priced: bool
) -> None:
    _client, settings, vid = app
    choice = settings.model_copy(update={"prescan_reduce": ModelChoice.parse(model)})
    view = services.proposal_view(choice, vid)
    assert (view.model, view.quota, bool(view.usd)) == (model, quota, priced)
    assert (view.usd is None) == model.startswith("openrouter")
    if priced:  # reasoning is paid for too
        thinking = choice.model_copy(update={"effort": StepEffort(prescan_reduce="high")})
        assert (services.proposal_view(thinking, vid).usd or 0) > 2 * (view.usd or 0)


@pytest.mark.parametrize("request_", ["", "   "])
def test_an_empty_request_starts_no_job(
    app: tuple[TestClient, Settings, int], request_: str
) -> None:
    client, _settings, vid = app
    body = {"kind": "notebook-suggest", "request": request_}
    assert client.post(f"/api/v1/volumes/{vid}/jobs", json=body).status_code in (400, 422)
    too_long = {"kind": "notebook-suggest", "request": "x" * (suggest.MAX_REQUEST + 1)}
    assert client.post(f"/api/v1/volumes/{vid}/jobs", json=too_long).status_code == 422


def test_the_command_line_shows_first_and_saves_only_when_told(
    app: tuple[TestClient, Settings, int],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client, settings, vid = app
    data = ["--data-dir", str(settings.data_dir)]
    ask = ["bible-suggest", str(vid), "thêm Moon Gate"]
    # Paid: a script has to say how much it may spend.
    assert cli.main([*data, *ask]) == ExitCode.USAGE
    capsys.readouterr()

    def terms() -> list[str]:
        with open_db(settings.db_path) as conn:
            bible = load_bible(conn, repo.get_volume(conn, vid).series_id)
        return [g.source for g in bible.glossary]

    reply = {"answer": "Thêm một thuật ngữ.", "changes": [TERM]}
    _model(monkeypatch, reply)
    assert cli.main([*data, "--budget", "1", *ask]) == 0
    out = capsys.readouterr().out
    assert "Thêm một thuật ngữ." in out and "— → Cổng Trăng" in out and "--apply" in out
    assert terms() == [LINE]
    # Without a request it is the answer paid for, shown again: nothing is asked, nothing spent.
    asked = _model(monkeypatch)
    assert cli.main([*data, "bible-suggest", str(vid)]) == 0
    assert "— → Cổng Trăng" in capsys.readouterr().out and terms() == [LINE]
    # Saved by its id only: another window may have asked something else since.
    kept = services.proposal_view(settings, vid).proposal
    assert kept is not None and f"--proposal {kept.id[:8]}" in out
    apply = [*data, "bible-suggest", str(vid), "--apply"]
    assert cli.main(apply) == ExitCode.USAGE
    for other in ("0" * 8, "", kept.id[:2]):
        assert cli.main([*apply, "--proposal", other]) != 0
    assert terms() == [LINE]
    assert cli.main([*data, "--dry-run", *apply[2:], "--proposal", kept.id[:8]]) == 0
    assert terms() == [LINE]
    assert cli.main([*apply, "--proposal", kept.id[:8]]) == 0
    assert terms() == [LINE, "Moon Gate"] and asked.calls == []
    drop = [{"kind": "term", "op": "delete", "key": "Moon Gate"}]
    now = services.proposal_view(settings, vid).revision
    url = f"/api/v1/volumes/{vid}/bible/changes"
    assert client.post(url, json={"changes": drop, "revision": now}).status_code == 200
    # A trial without a model neither saves its sample nor costs the answer paid for.
    monkeypatch.undo()
    capsys.readouterr()
    assert cli.main([*data, "--dry-run", *ask, "--apply"]) == 0
    assert terms() == [LINE] and "--proposal" not in capsys.readouterr().out
    kept = services.proposal_view(settings, vid).proposal
    assert kept is not None and not kept.dry_run
    # What would go is not saved unseen: it waits in the app.
    no_tom = {"kind": "person", "op": "delete", "key": "tom"}
    _model(monkeypatch, {"answer": "", "changes": [TERM, no_tom]})
    capsys.readouterr()
    assert cli.main([*data, "--budget", "1", *ask, "--apply"]) == 0
    assert "không tự xóa 1 mục" in capsys.readouterr().out
    assert terms() == [LINE, "Moon Gate"]
    left = services.proposal_view(settings, vid).proposal
    assert left is not None and [(e.label, e.state) for e in left.entries] == [("Tom", "deleted")]


NOBODY = {"kind": "person", "op": "edit", "key": "Bob", "notes": "x"}


@pytest.mark.parametrize(
    "replies",
    [
        ["not JSON", json.dumps({"answer": "", "changes": [TERM, NOBODY]})],
        [json.dumps({"answer": "", "changes": [TERM, NOBODY]}), "not JSON"],
        [json.dumps({"answer": "", "changes": [TERM, TERM | {"note": 5}]})] * 2,
    ],
    ids=["mended to a mixed one", "mixed and not mended", "one malformed"],
)
def test_what_can_be_used_of_a_paid_answer_is_kept(
    app: tuple[TestClient, Settings, int], monkeypatch: pytest.MonkeyPatch, replies: list[str]
) -> None:
    client, settings, vid = app
    mock = MockProvider(replies)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    monkeypatch.setattr(services.runners, "make_provider", lambda *_a, **_k: mock)
    assert _ask(client, vid, "thêm Moon Gate")["status"] == "done"
    assert len(mock.calls) == 2
    proposal = services.proposal_view(settings, vid).proposal
    assert proposal is not None
    assert [e.label for e in proposal.entries if e.changes] == ["Moon Gate"]
    assert proposal.malformed == (replies[0] == replies[1])


def test_another_object_is_no_answer(
    app: tuple[TestClient, Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, vid = app
    _model(monkeypatch, {"answer": "", "changes": [TERM]})
    _ask(client, vid, "một")
    _model(monkeypatch, {"error": "busy"}, {})
    assert _ask(client, vid, "hai")["status"] == "failed"
    kept = services.proposal_view(settings, vid).proposal
    assert kept is not None and kept.request == "một"


def test_asking_again_names_no_phrase_that_was_left_out(
    app: tuple[TestClient, Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, vid = app
    with open_db(settings.db_path) as conn, transaction(conn):
        series = repo.get_volume(conn, vid).series_id
        bible = load_bible(conn, series)
        bible.glossary[0].aliases = ["Luna"]
        save_bible(conn, series, bible)
    taken = TERM | {"aliases": ["Luna"]}
    mock = _model(monkeypatch, *[{"answer": "", "changes": [taken]}] * 2)
    _ask(client, vid, "thêm Moon Gate")
    assert len(mock.calls) == 2
    assert "change_name_taken" in mock.calls[1].messages[-1].content
    assert not any(LINE in m.content for c in mock.calls for m in c.messages)


def test_stop_asks_no_second_time_and_keeps_the_answer(
    app: tuple[TestClient, Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    _client, settings, vid = app
    stop = threading.Event()

    def stopped_meanwhile(_request: LLMRequest) -> str:
        stop.set()
        return json.dumps({"answer": "", "changes": [TERM, NOBODY]})

    mock = MockProvider(responder=stopped_meanwhile)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    monkeypatch.setattr(services.runners, "make_provider", lambda *_a, **_k: mock)
    seen = services.suggest_changes(settings, vid, "thêm Moon Gate", cancel=stop)
    assert len(mock.calls) == 1 and seen.proposal is not None
    assert [bool(e.changes) for e in seen.proposal.entries] == [False, True]


def test_a_proposal_is_for_the_notebook_it_was_asked_about(
    app: tuple[TestClient, Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    _client, settings, vid = app
    _model(monkeypatch, {"answer": "", "changes": [TERM]})
    services.suggest_changes(settings, vid, "thêm Moon Gate")
    with open_db(settings.db_path) as conn, transaction(conn):
        home = repo.get_volume(conn, vid).series_id
        other = conn.execute("INSERT INTO series (name) VALUES ('T') RETURNING id").fetchone()
        conn.execute("UPDATE volume SET series_id = ? WHERE id = ?", (other[0], vid))
    assert services.proposal_view(settings, vid).proposal is None
    with open_db(settings.db_path) as conn, transaction(conn):
        conn.execute("UPDATE volume SET series_id = ? WHERE id = ?", (home, vid))
    assert services.proposal_view(settings, vid).proposal is not None
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.add_event(conn, volume_id=vid, kind=repo.NOTEBOOK_RESET, payload={})
    assert services.proposal_view(settings, vid).proposal is None


def test_the_proposal_of_an_unknown_volume_is_not_found(
    app: tuple[TestClient, Settings, int],
) -> None:
    client = app[0]
    assert client.get("/api/v1/volumes/999/bible/proposal").status_code == 404
    assert client.delete("/api/v1/volumes/999/bible/proposal/x").status_code == 404


def test_the_command_line_never_writes_over_an_edit_made_while_the_model_answered(
    app: tuple[TestClient, Settings, int],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client, settings, vid = app
    url = f"/api/v1/volumes/{vid}/bible"

    def words() -> tuple[str, str]:
        edge = client.get(url).json()["bible"]["edges"][0]
        return edge["self_term"], edge["other_term"]

    def answer(_request: LLMRequest) -> str:
        mine = EM_ANH | {"self_term": "mình", "other_term": "bạn"}
        body = {"changes": [mine], "revision": client.get(url).json()["revision"]}
        assert client.post(f"{url}/changes", json=body).status_code == 200
        return json.dumps({"answer": "", "changes": [EM_ANH | {"other_term": "anh"}]})

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    mock = MockProvider(responder=answer)
    monkeypatch.setattr(services.runners, "make_provider", lambda *_a, **_k: mock)
    command = ["--data-dir", str(settings.data_dir), "--budget", "1", "bible-suggest", str(vid)]
    assert cli.main([*command, "Rin gọi Tom là anh", "--apply"]) == ExitCode.ERROR
    assert words() == ("mình", "bạn")
    # The answer was paid for: it waits, and does not go in by itself later either.
    assert "Sổ tay" in capsys.readouterr().err
    kept = services.proposal_view(settings, vid).proposal
    assert kept is not None
    assert cli.main([*command, "--apply", "--proposal", kept.id]) == ExitCode.ERROR
    assert words() == ("mình", "bạn")


def test_without_a_request_or_an_answer_there_is_nothing_to_show(
    app: tuple[TestClient, Settings, int], capsys: pytest.CaptureFixture[str]
) -> None:
    _client, settings, vid = app
    command = ["--data-dir", str(settings.data_dir), "bible-suggest", str(vid)]
    assert cli.main(command) == ExitCode.ERROR
    assert "đề xuất" in capsys.readouterr().err


def test_a_model_other_than_the_one_agreed_to_is_not_asked(
    app: tuple[TestClient, Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader said yes to one on this computer; Settings names a paid one by now."""
    client, _settings, vid = app
    mock = _model(monkeypatch, {"answer": "", "changes": [TERM]})
    shown = client.get(f"/api/v1/volumes/{vid}/bible/proposal").json()["model"]
    body = {"kind": "notebook-suggest", "request": "thêm Moon Gate", "model": "ollama:qwen"}
    refused = client.post(f"/api/v1/volumes/{vid}/jobs", json=body)
    assert (refused.status_code, refused.json()["code"]) == (409, "suggest_model_changed")
    assert mock.calls == []
    assert client.post(f"/api/v1/volumes/{vid}/jobs", json=body | {"model": shown}).is_success


def test_an_answer_for_another_volume_number_is_not_saved_unseen(
    app: tuple[TestClient, Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The words would start at another volume than the one the reader was shown."""
    _client, settings, vid = app
    _model(monkeypatch, {"answer": "", "changes": [EM_ANH | {"other_term": "anh"}]})
    seen = services.suggest_changes(settings, vid, "Rin gọi Tom là anh").proposal
    assert seen is not None
    with open_db(settings.db_path) as conn, transaction(conn):
        conn.execute("UPDATE volume SET ordinal = 3 WHERE id = ?", (vid,))
    command = ["--data-dir", str(settings.data_dir), "bible-suggest", str(vid)]
    assert cli.main([*command, "--apply", "--proposal", seen.id]) == ExitCode.ERROR
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, repo.get_volume(conn, vid).series_id)
    assert [e.self_term for e in bible.edges] == ["tớ"]


def test_the_model_agreed_to_is_the_one_asked_whatever_settings_say_by_then(
    app: tuple[TestClient, Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Settings change between the check and the job: the job looks again."""
    client, settings, vid = app
    mock = _model(monkeypatch, {"answer": "", "changes": [TERM]})
    monkeypatch.setattr(services, "require_model", lambda *_a: None)
    body = {"kind": "notebook-suggest", "request": "thêm Moon Gate", "model": "ollama:qwen"}
    started = client.post(f"/api/v1/volumes/{vid}/jobs", json=body).json()
    row = _finished(client, started["job_id"])
    assert (row["status"], row["outcome_data"]["error_code"]) == ("failed", "suggest_model_changed")
    assert mock.calls == [] and services.proposal_view(settings, vid).proposal is None
