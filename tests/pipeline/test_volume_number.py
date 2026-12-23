"""Volume numbers: 1..9999, a coded error on a taken one, a guess from the title or file name."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.infra.store.errors import StoreError
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.app import create_app
from yomiflow.shared.errors import code_of
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import guess_volume_number, import_epub


def _epub(tmp_path: Path, name: str, title: str = "Fixture Book") -> Path:
    return build_epub(tmp_path / name, [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)], title=title)


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("Lantern Days Vol. 3", 3),
        ("Lantern Days - Volume 03 [Yen Press]", 3),
        ("lantern_days_v12", 12),
        ("Tập 4 - Thua cuộc", 4),
        ("Series #7", 7),
        ("The Book of Days", None),
        ("Year 2026 Stories", None),
        ("Vol. 0", None),
    ],
)
def test_guess_volume_number(text: str, number: int | None) -> None:
    assert guess_volume_number(text) == number


def test_import_takes_the_number_from_the_title_or_file_name(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    a = import_epub(conn, _epub(tmp_path, "a.epub", "Fixture Vol. 3"), books_dir=tmp_path / "b")
    assert repo.get_volume(conn, a).ordinal == 3
    b = import_epub(
        conn,
        build_epub(tmp_path / "Fixture v05.epub", [Chapter("c.xhtml", "C", "<p>Other.</p>")]),
        books_dir=tmp_path / "b",
        series="Fixture",
    )
    assert repo.get_volume(conn, b).ordinal == 5
    # A guess that is taken falls back to the next free number, never an error.
    c = import_epub(
        conn,
        build_epub(
            tmp_path / "c.epub", [Chapter("c.xhtml", "C", "<p>Third.</p>")], title="Fixture Vol. 3"
        ),
        books_dir=tmp_path / "b",
    )
    assert repo.get_volume(conn, c).ordinal == 6


def test_a_taken_or_impossible_number_is_a_coded_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    conn = connect(tmp_path / "s.db")
    import_epub(conn, _epub(tmp_path, "a.epub"), books_dir=tmp_path / "b", series="S", volume=2)
    other = build_epub(tmp_path / "o.epub", [Chapter("c.xhtml", "C", "<p>Other.</p>")])
    with pytest.raises(StoreError) as err:
        import_epub(conn, other, books_dir=tmp_path / "b", series="S", volume=2)
    assert code_of(err.value) == ("volume_taken", {"volume": 2, "series": "S"})
    with pytest.raises(ValueError) as bad:
        import_epub(conn, other, books_dir=tmp_path / "b", series="S", volume=10_000)
    assert code_of(bad.value) == ("volume_out_of_range", {"volume": 10_000, "max": 9999})
    data = ["--data-dir", str(tmp_path / "d")]
    with pytest.raises(SystemExit):
        cli.main([*data, "import", str(other), "--volume", "0"])
    capsys.readouterr()


def test_api_volume_number_limits(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    client = TestClient(base_url="http://localhost", app=create_app(settings))

    def post(path: Path, volume: str) -> tuple[int, dict[str, object]]:
        r = client.post(
            "/api/v1/volumes/import",
            files={"file": ("b.epub", path.read_bytes(), "application/epub+zip")},
            data={"series": "S", "volume": volume},
        )
        return r.status_code, r.json()

    assert post(_epub(tmp_path, "a.epub"), "1200")[0] == 201  # up to 9999
    status, body = post(
        build_epub(tmp_path / "o.epub", [Chapter("c.xhtml", "C", "<p>O.</p>")]), "1200"
    )
    assert status == 409 and body["code"] == "volume_taken"
    assert post(_epub(tmp_path, "x.epub", "X"), "10000")[0] == 422
