"""Secrets never reach a job row or a line's history, and base_url cannot carry one (release
audit): every error text goes through keys.redact()."""

import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.engines.translate.engine import Translator
from yomiflow.infra.llm import keys
from yomiflow.infra.llm.errors import LLMError, ProviderError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.profiles import ProviderProfile
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.interfaces.web.jobs.manager import JobManager, Outcome, Progress
from yomiflow.usecases.library.importing import import_epub

SECRET = "sk-test-0123456789abcdef"


@pytest.fixture(autouse=True)
def _known_secret() -> Iterator[None]:
    keys.register_secret(SECRET)
    yield
    keys.reset_for_tests()


def _volume(tmp_path: Path) -> int:
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    conn = connect(tmp_path / "s.db")
    vid = import_epub(conn, epub, books_dir=tmp_path / "books", series="S")
    conn.close()
    return vid


@pytest.mark.parametrize("error", [RuntimeError, LLMError])
def test_a_failed_job_stores_no_secret(tmp_path: Path, error: type[Exception]) -> None:
    vid = _volume(tmp_path)

    def boom(_progress: Progress, _cancel: threading.Event) -> Outcome:
        raise error(f"the vendor said: bad key {SECRET}")

    job_id = JobManager(tmp_path / "s.db").start(vid, "translate", boom)
    conn = connect(tmp_path / "s.db")
    for _ in range(200):
        job = repo.get_job(conn, job_id)
        if job.status != "running":
            break
        time.sleep(0.02)
    assert job.status == "failed"
    assert SECRET not in job.message and SECRET not in str(job.outcome_data)
    assert "***" in job.message


def test_a_failed_line_keeps_no_secret_in_its_history(tmp_path: Path) -> None:
    vid = _volume(tmp_path)

    def refuse(_request: LLMRequest) -> str:
        raise ProviderError(f"rejected for key {SECRET}", 400)

    runner = LLMRunner(MockProvider(responder=refuse), retry=RetryPolicy(sleep=lambda _: None))
    stats = Translator(tmp_path / "s.db", runner=runner, model="m").translate_volume(vid)
    assert stats.segments_failed > 0
    conn = connect(tmp_path / "s.db")
    errors = [r[0] for r in conn.execute("SELECT error FROM translation_attempt WHERE valid = 0")]
    assert errors and all(SECRET not in (e or "") for e in errors)


def test_a_failed_chapter_map_stores_no_secret(tmp_path: Path) -> None:
    # Review: Phase 1 kept the vendor's error text as is in the prescan.done event.
    from yomiflow.engines.prescan.phase1 import run_prescan
    from yomiflow.engines.translate.dryrun import echo_reply

    epub = build_epub(
        tmp_path / "b.epub",
        [Chapter("a.xhtml", "One", SCENE_BREAK_BODY), Chapter("b.xhtml", "Two", SCENE_BREAK_BODY)],
    )
    conn = connect(tmp_path / "s.db")
    vid = import_epub(conn, epub, books_dir=tmp_path / "books", series="S")
    conn.close()

    def reply(request: LLMRequest) -> str:
        system = request.messages[0].content
        if system.startswith("TASK: map") and "Chapter 1:" in request.messages[-1].content:
            raise ProviderError(f"rejected for key {SECRET}", 400)
        return echo_reply(request)

    runner = LLMRunner(MockProvider(responder=reply), retry=RetryPolicy(sleep=lambda _: None))
    run_prescan(
        tmp_path / "s.db",
        vid,
        map_runner=runner,
        map_model="m",
        reduce_runner=runner,
        reduce_model="m",
        concurrency=1,
    )
    conn = connect(tmp_path / "s.db")
    done = repo.latest_event(conn, volume_id=vid, kind="prescan.done")
    failures = repo.latest_event(conn, volume_id=vid, kind="prescan.map_failed")
    assert done is not None and done["map_failed"] == [1]
    assert failures is not None and SECRET not in str(failures)


def test_a_url_without_scheme_is_not_echoed() -> None:
    # Review: "user:pass@host" parses as scheme "user"; the scheme error repeated the input.
    with pytest.raises(ValidationError) as err:
        ProviderProfile(name="x", kind="openai", base_url="user:hunter2pass@api.example.com/v1")
    assert all("hunter2pass" not in e["msg"] for e in err.value.errors())


@pytest.mark.parametrize(
    "url",
    [
        f"https://user:{SECRET}@llm.example.com/v1",
        "https://token@llm.example.com/v1",
        f"https://llm.example.com/v1?key={SECRET}",
        "https://llm.example.com/v1#frag",
    ],
)
def test_base_url_carries_no_credentials(url: str) -> None:
    with pytest.raises(ValidationError) as err:
        ProviderProfile(name="x", kind="openai", base_url=url)
    assert SECRET not in str(err.value)
    ProviderProfile(name="x", kind="openai", base_url="https://llm.example.com/v1")
