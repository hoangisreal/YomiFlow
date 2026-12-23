"""A redacted log file in the data dir, and a page listing LLM calls."""

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from yomiflow.infra.llm.keys import register_secret
from yomiflow.interfaces import cli


@pytest.fixture(autouse=True)
def _clean_file_handlers() -> Iterator[None]:
    yield
    root = logging.getLogger()
    for h in [h for h in root.handlers if isinstance(h, logging.FileHandler)]:
        root.removeHandler(h)
        h.close()


def test_runs_write_a_log_file_with_keys_redacted(tmp_path: Path) -> None:
    data = tmp_path / "d"
    assert cli.main(["--data-dir", str(data), "list"]) == 0
    log = data / "logs" / "yomiflow.log"
    assert log.exists()
    secret = "sk-test-0123456789abcdef"
    register_secret(secret)
    logging.getLogger("yomiflow.test").warning("calling with key %s on volume 7", secret)
    for h in logging.getLogger().handlers:
        h.flush()
    text = log.read_text()
    assert "on volume 7" in text and secret not in text and "***" in text
    cli.main(["--data-dir", str(data), "list"])  # a second run adds no duplicate handler
    logging.getLogger("yomiflow.test").warning("once")
    for h in logging.getLogger().handlers:
        h.flush()
    assert log.read_text().count("once") == 1
