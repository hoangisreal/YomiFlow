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


def test_series_draw_and_paired_interval(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bp = _module()
    out = tmp_path / "pack"
    args = ["series", "-o", str(out)]
    books = [
        build_epub(
            tmp_path / f"{n}.epub",
            [Chapter("c.xhtml", "C", "".join(f"<p>Rain {n}{i:03}.</p>" for i in range(880)))],
        )
        for n in range(1, 6)
    ]
    for side in ("a", "b"):
        folder = tmp_path / side
        folder.mkdir()
        args.append(f"--{side}")
        with open_db(folder / "yomiflow.db") as db, transaction(db):
            for n, book in enumerate(books, 1):
                vid = import_epub(db, book, books_dir=folder / "books", series="S", volume=n)
                args.append(f"{folder}:{vid}")
                for s in repo.list_segments(db, volume_id=vid):
                    repo.set_human_translation(
                        db, segment_id=s.id, text=f"Bản {side} {s.id} hôm nay trời không có mưa."
                    )
    assert bp.main(args) == 0
    key = json.loads((out / "key.json").read_bytes())
    assert len(key) == 220
    real = [p for p in key if p["plants"] is None]
    assert len(real) == 200
    assert len({line for p in key for line in p["source"]}) == 4400
    for p in key:
        assert len(p["source"]) == 20
        assert all(
            int(line[5]) == p["volume"] and int(line[6:9]) // 220 + 1 == p["quarter"]
            for line in p["source"]
        )
    for n in range(1, 6):
        for q in range(1, 5):
            assert sum(p["volume"] == n and p["quarter"] == q for p in real) == 10
    assert bp.main(args) == 2  # never overwrite a private pack
    answers = {}
    for order in (1, 2):
        errors = []
        for p in key:
            if p["volume"] == 1 or p["plants"]:
                x_is_b = (p["first"] == "B") == (order == 1)
                errors.append(
                    dict(
                        passage=p["number"],
                        line=1,
                        side="X" if x_is_b else "Y",
                        quote=p["b"][0],
                        kind="style",
                        severity="minor",
                    )
                )
        answers[order] = _judge(out, order, key, errors)
    assert bp.main(["score", "-o", str(out), "--judge", "1", str(answers[1])]) == 2
    got = _score(bp, out, answers, capsys)
    # 40 points / 8,000 source words. Paired order reversal is not a second sample.
    assert got["passages"] == 200 and got["source_words"] == 8000
    assert got["b_minus_a_95"] == [5, 5]
    assert got["by_volume"]["1"]["b_minus_a"] == 25
    assert got["by_volume"]["2"]["b_minus_a"] == 0
    assert got["by_quarter"]["3"]["b_minus_a"] == 5
    assert "better_p" not in got
    assert got["planted_found"]["1"] != "0/0"
    assert got["mode"] == "plain"
    duplicate = ["score", "-o", str(out), "--judge", "1", str(answers[1])]
    assert bp.main([*duplicate, "--judge", "2", str(answers[1])]) == 2
    assert (
        bp.main([*duplicate, "--judge", "1", str(answers[2]), "--judge", "2", str(answers[1])]) == 2
    )

    import hashlib

    from yomiflow.content.bible.model import Bible

    frozen = tmp_path / "frozen"
    frozen.mkdir()
    entries = []
    for n, book in enumerate(books, 1):
        notebook = Bible(series="S")
        (frozen / f"{n}.json").write_text(notebook.canonical_json(), encoding="utf8")
        entries.append(
            dict(
                ordinal=n,
                sha256=hashlib.sha256(book.read_bytes()).hexdigest(),
                notebook=notebook.digest(),
            )
        )
    (frozen / "manifest.json").write_text(json.dumps({"volumes": entries}), encoding="utf8")
    extra = tmp_path / "context"
    assert bp.main(["series", "-o", str(extra), "--evidence", str(frozen), *args[3:]]) == 0
    annotated = json.loads((extra / "key.json").read_bytes())
    assert [p["source"] for p in annotated] == [p["source"] for p in key]
    assert all(p["evidence"] == [] for p in annotated)
    with open_db(tmp_path / "a" / "yomiflow.db") as db:
        repo.set_human_translation(db, segment_id=1, text="<t1></t1>")
    with pytest.raises(ValueError, match="finished"):
        bp._series_lines((tmp_path / "a", 1), 1, None)


def test_evidence_is_scoped_to_the_lines_it_applies_to() -> None:
    from yomiflow.content.bible.model import Anchor, Bible, Character, Edge

    bp = _module()
    old = Edge(src="a", dst="b", self_term="tôi", other_term="cậu", status="confirmed")
    bible = Bible(
        series="Test",
        characters=[Character(id="a", name="Sun"), Character(id="b", name="Rain")],
        edges=[
            old,
            old.model_copy(update={"anchor": Anchor(segment=11), "other_term": "anh"}),
            old.model_copy(update={"anchor": Anchor(segment=21), "other_term": "future"}),
        ],
    )
    rows = [(1, n, "hash", "Sun and Rain", "text") for n in range(1, 21)]
    assert bp.evidence(bible, 1, rows) == [
        "1-10: Sun → Rain: tôi / cậu",
        "11-20: Sun → Rain: tôi / anh",
    ]
