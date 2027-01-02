"""bench/run_bench.py: each run is measured on the model it names."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest
from support.epub_builder import Chapter, build_epub
from support.paths import REPO_ROOT

from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings

pytestmark = pytest.mark.contract


def test_a_run_does_not_inherit_the_other_models_of_the_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = importlib.util.spec_from_file_location("run_bench", REPO_ROOT / "bench/run_bench.py")
    assert spec is not None and spec.loader is not None
    bench: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    monkeypatch.setattr(bench, "OUT", tmp_path)
    mine = Settings(translate_chain=(ModelChoice.parse("deepseek:deepseek-v4-pro"),))
    monkeypatch.setattr(bench.Settings, "load", classmethod(lambda _: mine))
    used: list[Settings] = []
    real = services.translator

    def translator(settings: Settings, volume_id: int) -> object:
        used.append(settings)
        return real(settings, volume_id)

    monkeypatch.setattr(bench.services, "translator", translator)
    book = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", "<p>Rain fell.</p>")])

    result = bench.run_config(book, [1], None, ModelChoice.parse("echo:echo"))

    assert result["translated"] == result["segments"] > 0
    assert (used[0].translate_chain, used[0].fallback) == ((), None)


def test_replay_matches_full_request_and_consumes_each_answer_once(tmp_path: Path) -> None:
    from support.paths import load_script

    from yomiflow.infra.llm.mock import MockProvider
    from yomiflow.infra.llm.types import LLMRequest, Message

    reference = load_script("bench/parity/reference.py")
    path = tmp_path / "private.jsonl"
    tape = reference.Tape(path, MockProvider(["first", "second", "retry"]))
    a = LLMRequest(model="m", messages=(Message(role="user", content="X"),))
    b = a.model_copy(update={"thinking": "low"})
    for request in (a, b, a):
        tape.complete(request)
    replay = reference.Tape(path)
    assert [replay.complete(r).text for r in (b, a, a)] == ["second", "first", "retry"]
    with pytest.raises(LookupError):
        replay.complete(a)
    with pytest.raises(FileExistsError):
        reference.Tape(path, MockProvider())


def test_nearest_rank_p95_and_even_median() -> None:
    from support.paths import load_script

    bench = load_script("bench/performance/measure.py")
    stats = bench.summary(list(range(20, 0, -1)))
    assert stats["p95"] == 19
    assert stats["median"] == 10.5


def test_benchmark_requires_isolation_before_any_run() -> None:
    from support.paths import load_script

    bench = load_script("bench/performance/measure.py")
    with pytest.raises(ValueError, match="data-dir"):
        bench.measure({"A": ["never-launched", "--data-dir", "{data}"], "B": ["missing"]}, 1)


def test_failed_freeze_can_retry_and_never_overwrites(tmp_path: Path) -> None:
    from support.paths import load_script

    from yomiflow.infra.store.db import connect

    reference = load_script("bench/parity/reference.py")
    connect(tmp_path / "yomiflow.db").close()
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="five consecutive"):
        reference.freeze(tmp_path, 1, out)
    assert not out.exists()
    out.mkdir()
    with pytest.raises(FileExistsError):
        reference.freeze(tmp_path, 1, out)


def test_freeze_covers_every_scene_and_only_keeps_validated_fields(tmp_path: Path) -> None:
    import json

    from support.epub_builder import SCENE_BREAK_BODY
    from support.paths import load_script

    from yomiflow.content.bible.model import Bible
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import open_db
    from yomiflow.usecases.library.importing import import_epub

    ref = load_script("bench/parity/reference.py")
    folder, books = tmp_path / "frozen", tmp_path / "separate"
    bible = Bible(series="Test")
    with open_db(tmp_path / "yomiflow.db") as db:
        for n in range(1, 6):
            book = build_epub(
                tmp_path / f"{n}.epub",
                [Chapter("c.xhtml", str(n), SCENE_BREAK_BODY + f"<p>{n}.</p>")],
            )
            import_epub(db, book, series="Test", volume=n, books_dir=books)
        repo.save_snapshot(
            db, series_id=1, digest=bible.digest(), data='{"series":"Test","extra":123}'
        )
        scenes = list(db.execute("SELECT id FROM scene ORDER BY id"))
        for index, (sid,) in enumerate(scenes):
            if index == len(scenes) - 1:
                with pytest.raises(ValueError, match="every scene"):
                    ref.freeze(tmp_path, 1, folder, books)
            repo.put_scene_turn(
                db,
                scene_id=sid,
                request="",
                response="",
                model="echo",
                snapshot_hash=bible.digest(),
            )
        ref.freeze(tmp_path, 1, folder, books)
        assert (folder / "5.json").read_text() == bible.canonical_json()
        for data, error in [
            ('{"series":"other"}', "digest mismatch"),
            ('{"series":{}}', "^invalid notebook$"),
        ]:
            db.execute("UPDATE bible_snapshot SET data=?", (data,))
            with pytest.raises(ValueError, match=error):
                ref.freeze(tmp_path, 1, tmp_path / "rejected", books)
    assert len(json.loads((folder / "manifest.json").read_text())["volumes"]) == 5


def test_native_prescan_resumes_a_split_chapter(tmp_path: Path) -> None:
    import os

    from support.paths import load_script

    from yomiflow.infra.store.db import open_db
    from yomiflow.usecases.library.importing import import_epub

    if "YF_REPLAY_TEST" not in os.environ:
        pytest.skip("requires cargo build --release --example replay")
    binary = REPO_ROOT / "target/release/examples" / ("replay.exe" if os.name == "nt" else "replay")
    body = "<p>「僕と先生」" + "そら" * 8000 + "</p><hr/><p>" + "あめ" * 8000 + "</p>"
    book = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", body)], language="ja")
    with open_db(tmp_path / "python.db") as db:
        import_epub(db, book, series="Test", volume=1, books_dir=tmp_path / "books")
    ref = load_script("bench/parity/reference.py")
    assert ref._compare_prescan(tmp_path, binary) == 4
    with open_db(tmp_path / "scan-rust.db") as db:
        # Cast + two raw parts + verified full chapter + reduce.
        assert db.execute("SELECT count(*) FROM prescan_result").fetchone()[0] == 5
        assert db.execute("SELECT status FROM volume").fetchone()[0] == "imported"


@pytest.mark.parametrize("scenario", ["locked", "batch", "ja", "resume", "empty", "rules"])
def test_native_history_matches_reference(tmp_path: Path, scenario: str) -> None:
    import os
    import sqlite3

    from support.paths import load_script

    from yomiflow.content.bible.model import Bible
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import open_db
    from yomiflow.usecases.library.importing import import_epub

    if "YF_REPLAY_TEST" not in os.environ:
        pytest.skip("requires cargo build --release --example replay")
    binary = REPO_ROOT / "target/release/examples" / ("replay.exe" if os.name == "nt" else "replay")
    ref = load_script("bench/parity/reference.py")
    body = "<p>Rain.</p><hr/><p>More rain.</p>"
    if scenario == "ja":
        body = "<p>" + "あ" * 25 + "</p><p>雨。</p>"
    if scenario == "batch":
        body = "<p>EN: First.</p>" + ("<p>" + "Rain. " * 310 + "</p>") * 12
    if scenario == "rules":
        body = "<p><i>Rain</i> &amp; sun.</p><p>Moon.</p>"
    book = build_epub(
        tmp_path / "b.epub",
        [Chapter("c.xhtml", "C", body)],
        language="ja" if scenario == "ja" else "en",
    )
    with open_db(tmp_path / "python.db") as db:
        import_epub(db, book, series="Test", volume=1, books_dir=tmp_path / "books")
        repo.save_bible_json(db, 1, Bible(series="Test").canonical_json())
        if scenario in {"locked", "resume", "empty"}:
            repo.set_human_translation(db, segment_id=1, text="Mưa.")
            if scenario in {"resume", "empty"}:
                repo.put_scene_turn(
                    db,
                    scene_id=1,
                    request="Old request.",
                    response="   " if scenario == "empty" else "[1] Old answer.",
                    model="live",
                    snapshot_hash="original",
                )
        elif scenario == "batch":
            # Exercise the output cap independently from the importer's scene cap.
            db.execute("UPDATE segment SET scene_id=1")
            db.execute("DELETE FROM scene WHERE id<>1")
        elif scenario == "rules":
            from yomiflow.engines.translate.rules import add_rule

            add_rule(db, series_id=1, pattern=r"(mưa) xanh", replacement=r"\1 nhẹ", is_regex=True)
            add_rule(db, series_id=None, pattern="rain", replacement="mưa xanh")
            add_rule(db, series_id=None, pattern="&", replacement="và")
            add_rule(db, series_id=None, pattern="t1", replacement="bad")
            add_rule(db, series_id=1, pattern="sun", replacement="sunset")
            add_rule(db, series_id=1, pattern="Moon", replacement="off", enabled=False)
    count = 13 if scenario == "batch" else 2
    assert ref._replay(tmp_path, binary, count) == (2 if scenario == "batch" else 1)
    if scenario in {"locked", "ja", "batch"}:
        assert ref._compare_prescan(tmp_path, binary) == 3
    ref._compare_qa(
        tmp_path, binary.parents[1] / ("yomiflow.exe" if os.name == "nt" else "yomiflow")
    )
    from yomiflow.infra.llm.mock import EchoProvider

    assert ref._compare_editor(tmp_path, binary, EchoProvider(lambda _: "OK"), mode="session") == 1
    assert ref._compare_editor(tmp_path, binary) == (2 if scenario == "batch" else 1)
    with sqlite3.connect(tmp_path / "yomiflow.db") as db:
        assert not db.execute("SELECT 1 FROM event WHERE kind LIKE 'refine.%'").fetchone()
    with sqlite3.connect(tmp_path / "rust.db") as db:
        if scenario == "rules":
            result, raw, cached = db.execute(
                "SELECT t.text,t.raw_text,c.text FROM translation t JOIN translation_cache c "
                "ON t.cache_key=c.cache_key WHERE t.segment_id=1"
            ).fetchone()
            assert result == "<t1>mưa nhẹ</t1> và sunset."
            assert raw == cached == "<t1>Rain</t1> &amp; sun."
        db.execute("DELETE FROM translation WHERE segment_id=2")
    with pytest.raises(ValueError, match="translation mismatch"):
        ref._compare(tmp_path, count)


def test_native_repair_preserves_valid_lines_and_ignores_extra_answers(tmp_path: Path) -> None:
    import os
    import subprocess

    from support.paths import load_script

    from yomiflow.content.bible.model import Bible
    from yomiflow.engines.translate.engine import Translator
    from yomiflow.infra.llm.mock import EchoProvider
    from yomiflow.infra.llm.runtime import LLMRunner
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import backup_db, open_db
    from yomiflow.usecases.library.importing import import_epub

    if "YF_REPLAY_TEST" not in os.environ:
        pytest.skip("requires cargo build --release --example replay")
    binary = REPO_ROOT / "target/release/examples" / ("replay.exe" if os.name == "nt" else "replay")
    ref = load_script("bench/parity/reference.py")
    path = tmp_path / "python.db"
    body = "<p>Rain.</p><p>A <i>red</i> sky.</p><p>Clouds.</p><p>Wind.</p><hr/>"
    body += "<p>“Snow!”</p><p>“Sun!”</p><p>“Fog!”</p><p>“Mist!”</p>"
    book = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", body)])
    with open_db(path) as db:
        import_epub(db, book, series="Test", volume=1, books_dir=tmp_path / "books")
        bible = Bible(series="Test", translator_notes=True)
        repo.save_bible_json(db, 1, bible.canonical_json())
        backup_db(db, tmp_path / "input.db")
    replies = iter(
        [
            "[1] Mưa. ⟦1#1|a>b⟧ ⟦tn|Mưa rào.⟧\n[2] Trời đỏ.\n[4] Đoạn này không cần dịch.",
            "[1] Sai.\n[2] Trời <t1>đỏ</t1>.\n[4] Gió.",
            "[3] Mây.",
            "[5] “Tuyết!”\n[6] “Nắng!”\n[7] “Sương!”\n[8] “Mù!”",
            "⟦5#1|a>b⟧\n⟦5#1|x>y⟧\n⟦6#1|b>a⟧\n⟦7#1|a>b⟧\n⟦8#1|b>a⟧",
        ]
    )
    tape = ref.Tape(tmp_path / "echo.jsonl", EchoProvider(lambda _: next(replies)))
    stats = Translator(
        path, runner=LLMRunner(tape), model="echo", concurrency=1, repair_rounds=2
    ).translate_volume(1)
    assert stats.segments_written == 8
    subprocess.run([binary, tmp_path, "2"], check=True)
    ref._compare(tmp_path, 8)
    for name in ("python.db", "rust.db"):
        with open_db(tmp_path / name) as db:
            repo.set_human_translation(db, segment_id=4, text="Tự sửa.")
    ref._compare_qa(
        tmp_path, binary.parents[1] / ("yomiflow.exe" if os.name == "nt" else "yomiflow")
    )
    answers = iter(
        [
            "[1] Mưa to. ⟦1#tn|Đừng ghi⟧\n[2] Trời đỏ.\n? [3] xem lại\n[4] Sai.",
            "[5] “Tuyết rơi!”\n? [6] nghi vấn",
        ]
    )
    session = iter(["[1] Mưa to.\n[2] Mất thẻ.\n[4] Bỏ qua.", "? [7] kiểm tra"])
    assert (
        ref._compare_editor(tmp_path, binary, EchoProvider(lambda _: next(session)), mode="session")
        == 2
    )
    assert ref._compare_editor(tmp_path, binary, EchoProvider(lambda _: next(answers))) == 2
    with open_db(tmp_path / "editor.db") as db:
        rows = repo.get_translations(db, [1, 2, 3, 4, 5])
        assert rows[1].text == "Mưa to." and "Mưa rào." in rows[1].notes
        assert rows[2].text == "Trời <t1>đỏ</t1>."
        assert rows[3].text == "Mây."
        assert rows[4].human_locked and rows[4].text == "Tự sửa."
        assert rows[5].text == "“Tuyết rơi!”" and "5#1|a>b" in rows[5].notes
        assert (
            db.execute(
                "SELECT count(*) FROM translation_attempt WHERE segment_id=2 AND valid=0 "
                "AND error LIKE 'refine:%'"
            ).fetchone()[0]
            == 1
        )


def test_helium_acp_prompts_and_checkpoints_match_through_cli(tmp_path: Path) -> None:
    import json
    import os
    import shlex
    import subprocess
    import sys

    from support.paths import load_script

    from yomiflow.engines.translate.engine import Translator
    from yomiflow.infra.llm.acp import ACPProvider
    from yomiflow.infra.llm.profiles import PRESETS
    from yomiflow.infra.llm.runtime import LLMRunner
    from yomiflow.infra.store.db import backup_db, open_db
    from yomiflow.usecases.library.importing import import_epub

    if "YF_REPLAY_TEST" not in os.environ or os.name != "posix":
        pytest.skip("requires the release CLI and isolated Unix PATH")
    ref = load_script("bench/parity/reference.py")
    body = "<p>Hello.</p><hr/><p>Clouds.</p><hr/><p>Rain.</p>"
    book = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", body)])
    path = tmp_path / "python.db"
    with open_db(path) as db:
        import_epub(db, book, series="Test", volume=1, books_dir=tmp_path / "books")
        backup_db(db, tmp_path / "yomiflow.db")
    fake = REPO_ROOT / "tests/support/fake_acp_agent.py"
    # Only the generated fixture is on PATH. No installed agent can be reached.
    env = {"PATH": str(tmp_path)}
    commands = {}
    for name in ("python", "rust"):
        marks = tmp_path / name
        marks.mkdir()
        commands[name] = [sys.executable, "-I", str(fake), "parity", str(marks), "--helium"]
    profile = PRESETS["agy"].model_copy(
        update={"binary": sys.executable, "args": commands["python"][1:]}
    )
    runner = LLMRunner(ACPProvider(profile, env=env, timeout=15))
    stats = Translator(
        path, runner=runner, model="gemini-helium-low", concurrency=1
    ).translate_volume(1)
    assert stats.segments_written == 3
    with os.fdopen(
        os.open(tmp_path / "agy", os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o700), "w"
    ) as out:
        out.write("#!/bin/sh\nexec " + shlex.join(commands["rust"]) + "\n")
    subprocess.run(
        [
            REPO_ROOT / "target/release/yomiflow",
            "--data-dir",
            tmp_path,
            "--json",
            "--model",
            "agy:gemini-helium-low",
            "--budget",
            "1",
            "translate",
            "1",
        ],
        check=True,
        timeout=30,
        env=env,
        cwd=tmp_path,
    )

    def prompts(name: str) -> list[tuple[str, str]]:
        lines = (tmp_path / name / "prompts.jsonl").read_text(encoding="utf8").splitlines()
        return [(session, prompt) for _, session, prompt in map(json.loads, lines)]

    expected = prompts("python")
    assert len(expected) == 4
    assert prompts("rust") == expected
    with open_db(tmp_path / "yomiflow.db") as db:
        backup_db(db, tmp_path / "rust.db")
    ref._compare(tmp_path, 3)


@pytest.mark.parametrize("mode", ["pronoun", "deviation", "refine", "flip", "ja"])
def test_rust_qa_cli_preserves_dismissals_and_matches_volume(tmp_path: Path, mode: str) -> None:
    import dataclasses
    import json
    import os
    import subprocess

    from yomiflow.content.bible.model import Anchor, Bible, Character, Edge, GlossaryEntry
    from yomiflow.engines.qa.checks import run_qa
    from yomiflow.engines.qa.volume_checks import text_key
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import backup_db, open_db
    from yomiflow.usecases.library.importing import import_epub

    if "YF_REPLAY_TEST" not in os.environ:
        pytest.skip("requires the release CLI")
    cli = REPO_ROOT / "target/release" / ("yomiflow.exe" if os.name == "nt" else "yomiflow")
    path = tmp_path / "ref.db"
    body = "".join(f"<p>“I will see you at the station {i}.”</p>" for i in range(8))
    book = build_epub(tmp_path / "input.epub", [Chapter("p.xhtml", "Sample", body)])
    bible = Bible(
        series="Test",
        translator_notes=True,
        characters=[
            Character(id="one", name="First", code="A", old_codes=["former"]),
            Character(id="two", name="Second", code="B"),
        ],
        edges=[]
        if mode == "flip"
        else [
            Edge(src="one", dst="two", self_term="tớ", other_term="cậu", status="confirmed"),
            Edge(
                src="one",
                dst="two",
                self_term="anh",
                other_term="em",
                anchor=Anchor(segment=6),
                status="confirmed",
            ),
        ],
        glossary=[GlossaryEntry(source="station", target="nhà ga", status="confirmed")],
    )
    with open_db(path) as db:
        import_epub(db, book, series="Test", volume=1, books_dir=tmp_path / "books")
        repo.save_bible_json(db, 1, bible.canonical_json())
        if mode == "ja":
            repo.replace_event(db, volume_id=1, kind="source.lang", payload={"lang": "ja"})
        for i in range(1, 7):
            text = "“Anh sẽ gặp em.”"
            if mode == "flip" and i % 2 == 0:
                text = "“Tớ gặp cậu.”"
            if mode == "refine":
                text = "“Tớ sẽ gặp cậu.”"
                db.execute(
                    "INSERT INTO translation_attempt(segment_id,text,origin,valid,error) "
                    "VALUES(?, '', 'llm',0,?)",
                    (i, "refine: QA kém hơn A→B: dùng “anh, em” nhưng bảng xưng hô là tớ/cậu"),
                )
            if mode == "ja":
                text = "“朝です。”" if i % 2 else "“Trời nắng 朝.”"
            mark = "|p=anh/em" if mode == "deviation" else ""
            notes = f"⟦{i}#1|former>B{mark}⟧ ⟦{i}#tn|Ví dụ.⟧"
            db.execute(
                "INSERT INTO translation(segment_id,text,origin,model,notes) "
                "VALUES(?,?,'llm','test',?)",
                (i, text, notes),
            )
        repo.add_event(
            db,
            volume_id=1,
            kind="refine.unresolved",
            payload={"reviewed": {"6": text_key(text)}, "doubts": {"6": "Giữ lại?"}},
        )
        repo.set_human_translation(db, segment_id=7, text="the the the the")
        repo.set_qa_rule(db, 1, "length", on=False)
        db.execute(
            "INSERT INTO translation_attempt(segment_id,text,origin,valid,error) "
            "VALUES(8,'','llm',0,'[8] missing')"
        )
        run_qa(db, 1)
        db.execute("UPDATE qa_issue SET resolved=1 WHERE segment_id IS NULL OR segment_id IN (1,8)")
        backup_db(db, tmp_path / "yomiflow.db")

    def snapshot(p: Path) -> list[tuple[Any, ...]]:
        with open_db(p) as db:
            assert (
                db.execute("SELECT count(*) FROM event WHERE kind='qa.checked'").fetchone()[0] == 1
            )
            return [
                tuple(r)
                for r in db.execute(
                    "SELECT segment_id,severity,code,message,resolved,fingerprint "
                    "FROM qa_issue ORDER BY id"
                )
            ]

    for step in range(2):
        if step:
            for f in (path, tmp_path / "yomiflow.db"):
                with open_db(f) as db:
                    db.execute(
                        "UPDATE translation SET text='“Anh sẽ gặp em ở đây.”' WHERE segment_id=1"
                    )
        with open_db(path) as db:
            expected = [dataclasses.asdict(i) for i in run_qa(db, 1)]
        codes = {x["code"] for x in expected}
        assert {
            "glossary_drift",
            "refine_unresolved",
            "translator_note_dup",
            "untranslated",
        } <= codes
        if not step:
            assert {
                "pronoun": "bible_suspect",
                "deviation": "bible_suspect",
                "refine": "bible_suspect",
                "flip": "pronoun_flip",
                "ja": "japanese",
            }[mode] in codes
        result = subprocess.run(
            [cli, "--data-dir", tmp_path, "--json", "qa", "1"],
            capture_output=True,
            check=True,
            env={**os.environ, "YOMIFLOW_BOOK_PYTHON": str(tmp_path / "missing")},
        )
        assert json.loads(result.stdout)["data"] == expected
        assert snapshot(path) == snapshot(tmp_path / "yomiflow.db")
