"""bench/blind_pack.py: two finished volumes graded blind, and what the listed errors come to."""

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from support.epub_builder import Chapter, build_epub
from support.paths import REPO_ROOT

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub

pytestmark = pytest.mark.contract
ROOT = REPO_ROOT
LINES = "".join(
    f"<p>Rin did not open door {n}, and Tomo waited outside. Nobody came. It rained.</p>"
    for n in range(1, 25)
)


def _module() -> Any:
    spec = importlib.util.spec_from_file_location("blind_pack", ROOT / "bench/blind_pack.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["blind_pack"] = mod  # pydantic looks the annotations up there
    spec.loader.exec_module(mod)
    return mod


def _translated(tmp_path: Path, name: str, epub: Path) -> tuple[Path, int]:
    settings = Settings(data_dir=tmp_path / name).all_on("echo")
    settings.ensure_dirs()
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
    services.translate(settings, vid)
    return settings.data_dir, vid


@pytest.fixture
def packed(tmp_path: Path) -> tuple[Any, Path, list[dict[str, Any]]]:
    """Volumes A and B whose lines say whose they are; six passages, two of them controls."""
    bp = _module()
    body = [Chapter(f"c{n}.xhtml", f"Chapter {n}", LINES) for n in (1, 2)]
    epub = build_epub(tmp_path / "b.epub", body)
    sides = {name: _translated(tmp_path, name, epub) for name in ("a", "b")}
    for name, (data, vid) in sides.items():
        with open_db(data / "yomiflow.db") as conn, transaction(conn):
            for s in repo.list_segments(conn, volume_id=vid):
                text = f"Bản {name}{s.id}: Rin không mở cửa, còn cậu đứng đợi. Chẳng ai tới. Mưa."
                repo.set_human_translation(conn, segment_id=s.id, text=text)
    out = tmp_path / "blind"
    args = [f"--{name}={data}:{vid}" for name, (data, vid) in sides.items()]
    sizes = ["--passages", "4", "--controls", "2", "--lines", "8", "--parts", "1"]
    assert bp.main(["pack", *args, *sizes, "-o", str(out)]) == 0
    return bp, out, json.loads((out / "key.json").read_text(encoding="utf-8"))


def _shown(out: Path, judge: int, passage: int, line: int, side: str) -> str:
    """What a judge reads for that line, from the file handed to them."""
    text = (out / f"judge{judge}-part1.txt").read_text(encoding="utf-8")
    part = text.split(f"=== Đoạn {passage} ===")[1].split("=== Đoạn")[0]
    row = part.split(f"[{line}] S: ")[1].split("\n[")[0]
    return row.split(f"\n    {side}: ")[1].split("\n")[0]


def _judge(out: Path, judge: int, key: list[dict[str, Any]], errors: list[dict[str, Any]]) -> Path:
    path = out / f"answer{judge}.json"
    better = {str(p["number"]): "=" for p in key}
    path.write_text(json.dumps({"better": better, "errors": errors}), encoding="utf-8")
    return path


def _score(bp: Any, out: Path, answers: dict[int, Path], capsys: pytest.CaptureFixture[str]) -> Any:
    args = [x for j, path in answers.items() for x in ("--judge", str(j), str(path))]
    capsys.readouterr()
    assert bp.main(["score", "-o", str(out), *args]) == 0
    return json.loads(capsys.readouterr().out)


def _side_of(out: Path, judge: int, passage: int, whose: str) -> str:
    return next(s for s in "XY" if _shown(out, judge, passage, 1, s).startswith(f"Bản {whose}"))


def test_the_second_judge_sees_the_two_sides_the_other_way_round(packed: Any) -> None:
    _, out, key = packed
    for p in key:
        clean = next(n for n in range(1, 9) if n not in {x["line"] for x in p["plants"] or []})
        first, second = (_shown(out, j, p["number"], clean, "X") for j in (1, 2))
        assert {first[:5], second[:5]} == {"Bản a", "Bản b"}
    for file in out.glob("judge*.txt"):
        assert "planted" not in file.read_text(encoding="utf-8")


def test_points_go_to_the_side_that_made_the_error(
    packed: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    bp, out, key = packed
    real = [p for p in key if p["plants"] is None]
    one, two = real[0]["number"], real[1]["number"]
    answers = {}
    for judge in (1, 2):

        def error(number: int, whose: str, line: int, kind: str, severity: str) -> dict[str, Any]:
            side = _side_of(out, judge, number, whose)  # noqa: B023
            quote = _shown(out, judge, number, line, side)[:20]  # noqa: B023
            at = {"passage": number, "line": line, "side": side, "quote": quote}
            return at | {"kind": kind, "severity": severity}

        listed = [
            error(one, "a", 2, "meaning", "major"),  # 5
            error(two, "a", 3, "punctuation", "minor"),  # 0.1
            error(two, "b", 4, "style", "minor"),  # 1
            error(two, "b", 5, "untranslated", "major"),  # 25, and no more for one line
            error(two, "b", 5, "address", "major"),
        ]
        if judge == 2:  # the one judge counts one error more: points are the average of both
            listed.append(error(one, "a", 7, "address", "major"))
        listed.append(listed[0] | {"quote": "chữ không có trong dòng"})
        answers[judge] = _judge(out, judge, key, listed)
    got = _score(bp, out, answers, capsys)
    assert len(real) == 4
    # "Rin did not open door N, and Tomo waited outside. Nobody came. It rained." = 14 words.
    assert got["source_words"] == 4 * 8 * 14
    assert got["by_judge"]["1"] == {"A": round(5100 / 448, 2), "B": round(26000 / 448, 2)}
    assert got["points_per_1000_words"]["A"] == round((5100 + 10100) / 2 / 448, 2)
    assert got["misquoted"] == {"1": 1, "2": 1}
    assert got["heavy_lines_both_judges"] == {"A": 1, "B": 1, "any": 3}
    low, high = got["b_minus_a_95"]
    assert low < got["b_minus_a"] < high


def test_planted_errors_measure_the_judges_and_not_the_translations(
    packed: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    bp, out, key = packed
    controls = [p for p in key if p["plants"]]
    assert len(controls) == 2
    kinds = {"untranslated", "negation", "dropped", "address", "other line"}
    assert {x["what"] for x in controls[0]["plants"]} == kinds
    errors = []
    for p in controls:
        side = next(
            s
            for s in "XY"
            if _shown(out, 1, p["number"], p["plants"][0]["line"], s)
            == p[p["planted_in"].lower()][p["plants"][0]["line"] - 1]
        )
        for x in p["plants"]:
            if x["what"] != "negation":
                quote = _shown(out, 1, p["number"], x["line"], side)
                at = {"passage": p["number"], "line": x["line"], "side": side, "quote": quote}
                errors.append(at | {"kind": "meaning", "severity": "major"})
    got = _score(bp, out, {1: _judge(out, 1, key, errors)}, capsys)
    assert got["planted_found"] == {"1": "8/10"}
    assert got["planted_missed"] == {"negation": 2}
    assert got["points_per_1000_words"] == {"A": 0, "B": 0}


def test_an_answer_without_every_passage_is_refused(
    packed: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    bp, out, key = packed
    answer = _judge(out, 1, key[1:], [])
    assert bp.main(["score", "-o", str(out), "--judge", "1", str(answer)]) == 2
    assert f"[{key[0]['number']}]" in capsys.readouterr().err


def test_preferences_are_compared_with_a_fair_coin() -> None:
    bp = _module()
    assert bp.sign_test(5, 5) == 1.0
    assert bp.sign_test(1, 9) == pytest.approx(22 / 1024)  # 2 * (1 + 10) / 2**10
    assert bp.sign_test(0, 0) == 1.0
