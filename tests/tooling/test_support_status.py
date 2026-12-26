"""docs/SUPPORT.md: nothing is called official without a run for real, or after its code changed."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from support.paths import REPO_ROOT

pytestmark = pytest.mark.contract


def _load() -> ModuleType:
    path = REPO_ROOT / "scripts" / "support_status.py"
    spec = importlib.util.spec_from_file_location("support_status", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["support_status"] = mod
    spec.loader.exec_module(mod)
    return mod


status = _load()


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return done.stdout.strip()


def _commit(repo: Path, path: str, text: str) -> str:
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", path)
    return _git(repo, "rev-parse", "--short=10", "HEAD")


def _table(level: str, run: str, code: str = "`llm/deepseek.py` `llm/shared`") -> str:
    head = (
        "| Cách | Mức | Lần chạy thật | Kiểm | Mã nguồn | Giới hạn |\n|---|---|---|---|---|---|\n"
    )
    return head + f"| DeepSeek | {level} | {run} | `tests/t.py` | {code} | |\n"


def _problem(repo: Path, text: str) -> str | None:
    [row] = status.rows(text)
    found: str | None = status.problem(repo, row)
    return found


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    return tmp_path


def test_only_a_change_to_its_own_code_asks_for_a_new_run(repo: Path) -> None:
    sha = _commit(repo, "llm/deepseek.py", "1")
    text = _table("Chính thức", f"2027-01-31 · v0.5.0 · `{sha}` · Linux · dịch → xuất: được")
    assert _problem(repo, text) is None
    _commit(repo, "locales/vi.ts", "chữ khác")
    _commit(repo, "llm/gemini.py", "another provider")
    assert _problem(repo, text) is None
    _commit(repo, "llm/shared/http.py", "2")
    assert _problem(repo, text) == f"run it again, changed since {sha}: llm/shared/http.py"
    assert _problem(repo, text.replace("Chính thức", "Thử nghiệm")) is None


def test_a_new_version_number_alone_asks_for_no_new_run(repo: Path) -> None:
    lock = '[[package]]\nname = "tauri"\nversion = "{}"\nchecksum = "{}"\n'
    conf = '{{\n  "version": "{}",\n  "identifier": "x"\n}}\n'
    _commit(repo, "app/Cargo.lock", lock.format("2.1.0", "aa"))
    sha = _commit(repo, "app/tauri.conf.json", conf.format("0.5.0"))
    run = f"2027-01-31 · v0.5.0 · `{sha}`"
    text = _table("Chính thức", run, code="`app`")
    _commit(repo, "app/tauri.conf.json", conf.format("0.5.1"))
    assert _problem(repo, text) is None
    _commit(repo, "app/Cargo.lock", lock.format("2.2.0", "bb"))  # a dependency brings its checksum
    assert _problem(repo, text) == f"run it again, changed since {sha}: app/Cargo.lock"


@pytest.mark.parametrize("run", ["chưa ghi", "2027-01-31, bản mới nhất", "v0.5.0 · `1a2b3c4`"])
def test_official_needs_a_dated_run(repo: Path, run: str) -> None:
    assert "no dated run" in str(_problem(repo, _table("Chính thức", run)))


def test_a_run_on_a_commit_nobody_has_is_no_proof(repo: Path) -> None:
    _commit(repo, "a", "1")
    run = "2027-01-31 · v0.5.0 · `deadbeef00`"
    assert "cannot compare" in str(_problem(repo, _table("Chính thức", run)))
    assert "no code" in str(_problem(repo, _table("Chính thức", run, code="mọi thứ")))
    assert "unknown level" in str(_problem(repo, _table("Ổn", run)))


def test_the_page_names_real_tests_and_code() -> None:
    text = (REPO_ROOT / status.DOC).read_text(encoding="utf-8")
    table = status.rows(text)
    assert len(table) == len(re.findall(r"^\|.*\| (?:Chính thức|Thử nghiệm) \|", text, re.M)) > 10
    for row in table:
        assert row.level in (status.OFFICIAL, status.EXPERIMENTAL), row.name
        assert row.tests and row.paths, row.name
        for path in (*row.tests, *row.paths):
            assert (REPO_ROOT / path).exists(), f"{row.name}: {path}"
        # Not whether the code changed since: CI checks out one commit, without the history.
        assert row.level == status.EXPERIMENTAL or row.commit, row.name
