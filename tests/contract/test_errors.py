"""Stable error codes (ADR-0011): API bodies, failed jobs, and the app's translations."""

import ast
import re
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub
from support.paths import REPO_ROOT

from yomiflow.content.formats.errors import FormatError
from yomiflow.infra.store import db
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces.web.app import create_app
from yomiflow.interfaces.web.jobs.manager import JobManager, Outcome, Progress
from yomiflow.shared.errors import code_of, coded
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub

pytestmark = pytest.mark.contract
ROOT = REPO_ROOT
LOCALES = ROOT / "desktop" / "app" / "src" / "locales"


def test_coded_keeps_the_message_and_follows_the_cause() -> None:
    err = coded(FormatError("tệp văn bản trống"), "text_empty")
    assert str(err) == "tệp văn bản trống"
    assert code_of(err) == ("text_empty", {})
    try:
        try:
            raise coded(ValueError("x"), "preset_empty", name="a")
        except ValueError as inner:
            raise RuntimeError("wrapped") from inner
    except RuntimeError as outer:
        assert code_of(outer) == ("preset_empty", {"name": "a"})
    assert code_of(ValueError("plain")) is None


def test_reserved_param_names_are_refused() -> None:
    with pytest.raises(ValueError, match="reserved"):
        coded(ValueError("x"), "c", detail="y")


@pytest.fixture
def vol(tmp_path: Path) -> tuple[TestClient, Settings, int]:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Fixture")
    return TestClient(base_url="http://localhost", app=create_app(settings)), settings, vid


def test_api_errors_carry_code_and_params(vol: tuple[TestClient, Settings, int]) -> None:
    client, _settings, _vid = vol
    missing = client.get("/api/v1/volumes/9999")
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"
    assert missing.json()["detail"].startswith("không tìm thấy")
    pdf = client.post(
        "/api/v1/volumes/import",
        files={"file": ("book.pdf", b"%PDF-1.7 not really", "application/pdf")},
        data={"series": "S"},
    )
    assert pdf.status_code == 422
    assert pdf.json()["code"] == "format_pdf"
    assert "PDF" in pdf.json()["detail"]  # the Vietnamese text stays for older clients


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (PermissionError(13, "Permission denied"), 409, "file_locked"),  # open in a reader
        (OSError(28, "No space left on device"), 507, "disk_full_now"),
    ],
)
def test_an_export_that_cannot_be_written_says_what_to_do(
    vol: tuple[TestClient, Settings, int],
    monkeypatch: pytest.MonkeyPatch,
    error: OSError,
    status: int,
    code: str,
) -> None:
    client, _settings, vid = vol

    def refuse(src: Path, dst: Path) -> None:
        raise type(error)(error.errno, error.strerror, str(src), None, str(dst))

    monkeypatch.setattr("yomiflow.content.epub.book.os.replace", refuse)
    reply = client.post(f"/api/v1/volumes/{vid}/export")
    assert (reply.status_code, reply.json()["code"]) == (status, code)
    if code == "file_locked":  # the book, not the temporary file beside it
        assert reply.json()["params"]["path"].endswith(".epub")


def test_a_hand_edit_on_a_full_disk_says_so(
    vol: tuple[TestClient, Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings, vid = vol
    line = client.get(f"/api/v1/volumes/{vid}/segments").json()[0]["segment"]
    open_one = db.connect

    def tight(path: Path | str) -> sqlite3.Connection:
        conn = open_one(path)
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
        conn.execute(f"PRAGMA max_page_count = {pages}")
        return conn

    monkeypatch.setattr(db, "connect", tight)
    text = line["source_text"] + " x" * 200_000
    reply = client.put(f"/api/v1/segments/{line['id']}", json={"text": text})
    assert (reply.status_code, reply.json()["code"]) == (507, "disk_full_now")


def test_uncoded_http_errors_keep_fastapis_body(vol: tuple[TestClient, Settings, int]) -> None:
    client, _settings, _vid = vol
    reply = client.get("/api/v1/no-such-route")
    assert reply.status_code == 404
    assert "code" not in reply.json()


def test_a_failed_job_stores_the_error_code(vol: tuple[TestClient, Settings, int]) -> None:
    client, settings, vid = vol

    def boom(_progress: Progress, _cancel: threading.Event) -> Outcome:
        raise coded(FormatError("Calibre không tạo ra tệp EPUB"), "calibre_no_output")

    job_id = JobManager(settings.db_path).start(vid, "translate", boom)
    for _ in range(200):
        row = client.get(f"/api/v1/jobs/{job_id}").json()
        if row["status"] != "running":
            break
        time.sleep(0.02)
    assert (row["status"], row["outcome"]) == ("failed", "error")
    assert row["outcome_data"]["error_code"] == "calibre_no_output"
    assert "Calibre" in row["outcome_data"]["detail"]


def _codes_in_source() -> dict[str, str]:
    """Every literal code passed to ``coded(err, "code")`` or ``http_error(..., "code")``."""
    found: dict[str, str] = {}
    for path in (ROOT / "src" / "yomiflow").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                if any(n.endswith("_CODES") for n in names):  # e.g. services._NOT_READY_CODES
                    for v in node.value.values:
                        if isinstance(v, ast.Constant) and isinstance(v.value, str):
                            found[v.value] = f"{path.relative_to(ROOT)}:{node.lineno}"
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            arg: ast.expr | None = None
            if node.func.id == "coded" and len(node.args) >= 2:
                arg = node.args[1]
            elif node.func.id == "http_error" and len(node.args) >= 4:
                arg = node.args[3]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found[arg.value] = f"{path.relative_to(ROOT)}:{node.lineno}"
    return found


def _error_keys(block: str) -> set[str]:
    start = block.index("\n  errors: {")
    end = block.index("\n  },", start)
    return set(re.findall(r"^    ([a-z0-9_]+):", block[start:end], re.MULTILINE))


def test_every_error_code_is_translated_in_both_languages() -> None:
    codes = _codes_in_source()
    assert len(codes) > 50 and "job_running" in codes  # the scan still sees both helpers
    for lang in ("vi", "en"):
        keys = _error_keys((LOCALES / f"{lang}.ts").read_text(encoding="utf-8"))
        missing = {code: where for code, where in codes.items() if code not in keys}
        assert not missing, f"{lang}: errors.<code> missing for {missing}"
