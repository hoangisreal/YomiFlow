"""Offline v0.7.0 oracle. Private exchanges and source data belong under bench/out."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import threading
from collections import defaultdict, deque
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from yomiflow.content.bible.model import Bible
from yomiflow.engines.align.aligner import align_chapters, align_paragraphs
from yomiflow.engines.prescan.chapter_map import (
    chapter_scenes,
    merge_facts,
    sample_text,
    split_for_map,
    verify_chapter_facts,
)
from yomiflow.engines.prescan.cues import address_shifts, japanese_address_cues
from yomiflow.engines.prescan.phase1 import run_prescan
from yomiflow.engines.prescan.prompts import prompts_for
from yomiflow.engines.prescan.reduce import aggregate
from yomiflow.engines.prescan.schema import CastList, ChapterFacts, Interaction
from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.translate.answers import merge_notes
from yomiflow.engines.translate.budget import estimate_output_tokens, estimate_source_tokens
from yomiflow.engines.translate.dryrun import echo_reply
from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.parse import parse_output, parse_unresolved, refine_problem
from yomiflow.engines.translate.prompt import (
    REFINE_PROMPT_VERSION,
    chapter_message,
    prompt_version,
    refine_scene_request,
    refine_system_prompt,
    repair_request,
    scene_request,
    system_prompt,
    version_for,
)
from yomiflow.infra.llm.base import Provider
from yomiflow.infra.llm.mock import EchoProvider, MockProvider
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest, LLMResult
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import backup_db, open_db
from yomiflow.infra.store.repo import cache_key
from yomiflow.interfaces.cli.parser import build_parser
from yomiflow.interfaces.web.app import create_app
from yomiflow.shared.source_lang import detect, strip_ruby
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub

MODEL = "agy:gemini-helium-low"


class Tape:
    """One private tape per provider/run. Concurrent chapters can interleave differently."""

    def __init__(self, path: Path, provider: Provider | None = None) -> None:
        self.provider = provider
        self.lock = threading.Lock()
        self.path = path
        self.replies: dict[str, deque[LLMResult]] = defaultdict(deque)
        if provider is not None:
            self.name = provider.name
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        else:
            self.name = "replay"
            with path.open(encoding="utf8") as stream:
                for line in stream:
                    row = json.loads(line)
                    self.replies[row["request"]].append(LLMResult.model_validate(row["response"]))

    def complete(self, request: LLMRequest) -> LLMResult:
        if request.image is not None:
            raise ValueError("text replay only")
        key = hashlib.sha256(request.model_dump_json().encode()).hexdigest()
        if self.provider is None:
            with self.lock:
                if not self.replies.get(key):
                    raise LookupError("unrecorded or exhausted request")
                return self.replies[key].popleft()
        result = self.provider.complete(request)
        with self.lock, self.path.open("a", encoding="utf8") as out:
            print(json.dumps({"request": key, "response": result.model_dump()}), file=out)
        return result


def inventory() -> dict[str, list[str]]:
    def commands(parser: argparse.ArgumentParser, prefix: str) -> list[str]:
        items = []
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, sub in action.choices.items():
                    items.append(prefix + name)
                    items.extend(commands(sub, prefix + name + " "))
        return items

    with tempfile.TemporaryDirectory() as root:
        paths = create_app(Settings(data_dir=Path(root))).openapi()["paths"]
    return {
        "cli": sorted(commands(build_parser(), "")),
        "api": sorted(
            f"{method.upper()} {path}"
            for path, methods in paths.items()
            for method in methods
            if method != "parameters"
        ),
    }


def freeze(folder: Path, series: int, out: Path, books_dir: Path | None = None) -> None:
    """Select only source inputs. Never clone translations, settings, or provider credentials."""
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        raise FileExistsError(out)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        stage = Path(temp) / "inputs"
        stage.mkdir(mode=0o700)
        _inputs(folder, series, stage, books_dir)
        stage.rename(out)


def _inputs(folder: Path, series: int, out: Path, books_dir: Path | None = None) -> None:
    manifest: dict[str, Any] = {
        "baseline": "a6d13fb",
        "hybrid": "10c22d7",
        "model": MODEL,
        "fallback": None,
        "budget_usd": 1,
        "volumes": [],
    }
    with closing(
        sqlite3.connect((folder / "yomiflow.db").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.execute("BEGIN")
        books = db.execute(
            "SELECT id,ordinal,source_path,source_sha256 FROM volume "
            "WHERE series_id=? AND archived_at IS NULL AND ordinal BETWEEN 1 AND 5 "
            "ORDER BY ordinal",
            (series,),
        ).fetchall()
        if [b[1] for b in books] != [1, 2, 3, 4, 5]:
            raise ValueError("expected five consecutive volumes")
        for vid, ordinal, path, digest in books:
            library = books_dir or (folder / "books")
            source = (library / Path(path).name).resolve()
            if source.parent != library.resolve() or source.suffix.lower() != ".epub":
                raise ValueError("not a library EPUB")
            content = source.read_bytes()
            if hashlib.sha256(content).hexdigest() != digest:
                raise ValueError("library source changed")
            (out / f"{ordinal}.epub").write_bytes(content)
            scenes, segments = db.execute(
                "SELECT count(distinct scene_id),count(*) FROM segment WHERE volume_id=?", (vid,)
            ).fetchone()
            snapshots = db.execute(
                "SELECT DISTINCT b.hash,b.data FROM chapter c "
                "JOIN scene s ON s.chapter_id=c.id LEFT JOIN scene_turn t ON t.scene_id=s.id "
                "LEFT JOIN bible_snapshot b ON b.hash=t.snapshot_hash AND b.series_id=? "
                "WHERE c.volume_id=?",
                (series, vid),
            ).fetchall()
            if len(snapshots) != 1 or not snapshots[0][0]:
                raise ValueError("expected one notebook covering every scene")
            notebook, data = snapshots[0]
            checked = _checked_bible(data, notebook)
            (out / f"{ordinal}.json").write_text(checked.canonical_json(), encoding="utf8")
            manifest["volumes"].append(
                dict(
                    ordinal=ordinal,
                    sha256=digest,
                    scenes=scenes,
                    segments=segments,
                    notebook=notebook,
                )
            )
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf8")


def _checked_bible(data: str | bytes, digest: str) -> Bible:
    try:
        notebook = Bible.model_validate_json(data)
    except ValueError:
        raise ValueError("invalid notebook") from None
    if notebook.digest() != digest:
        raise ValueError("notebook digest mismatch")
    return notebook


def _compare(folder: Path, count: int, rust: str = "rust") -> None:
    with closing(sqlite3.connect(":memory:", uri=True)) as db:
        for schema in ("python", "rust"):
            name = (
                rust if schema == "rust" else "session-reference" if rust == "session" else schema
            )
            path = (folder / f"{name}.db").resolve()
            db.execute(f"ATTACH DATABASE ? AS {schema}", (path.as_uri() + "?mode=ro",))
        tables = {
            "translation": "segment_id,text,cache_key,notes,model,origin,human_locked,raw_text",
            "translation_cache": "cache_key,text,notes,model",
            "scene_turn": "scene_id,request,response,snapshot_hash,model",
            "bible_snapshot": "hash,series_id,data",
            "volume": "id,status",
        }
        for a, b in (("python", "rust"), ("rust", "python")):
            rows = db.execute(f"SELECT count(*) FROM {a}.translation").fetchone()[0]
            if rows != count:
                raise ValueError("translation mismatch")
            for table, fields in tables.items():
                mismatch = db.execute(
                    f"SELECT {fields} FROM {a}.{table} EXCEPT "
                    f"SELECT {fields} FROM {b}.{table} LIMIT 1"
                ).fetchone()
                if mismatch:
                    raise ValueError(f"{table} mismatch")


def _replay(folder: Path, binary: Path, count: int) -> int:
    """Start with a fresh single-volume database, never a translated library."""
    path = folder / "python.db"
    with open_db(path) as db:
        backup_db(db, folder / "input.db")
    tape = Tape(folder / "echo.jsonl", EchoProvider(echo_reply))
    engine = Translator(path, runner=LLMRunner(tape), model="echo", concurrency=1, repair_rounds=0)
    stats = engine.translate_volume(1)
    if stats.segments_failed:
        raise ValueError("reference failed")
    subprocess.run([binary, folder, "0"], check=True, timeout=300, capture_output=True)
    _compare(folder, count)
    with tape.path.open(encoding="utf8") as stream:
        return sum(1 for _ in stream)


def _compare_prescan(folder: Path, binary: Path) -> int:
    """Replay one isolated book without bringing in any previous volume's notebook."""
    path = folder / "scan-python.db"
    with open_db(folder / "python.db") as db:
        backup_db(db, path)
    with open_db(path) as db:
        repo.save_bible_json(db, 1, Bible(series="Test").canonical_json())
        backup_db(db, folder / "scan-input.db")

    def respond(request: LLMRequest) -> str:
        task = request.messages[0].content.splitlines()[0]
        if task == "TASK: cast":
            return '{"characters":[{"name":"A","aliases":"C"},{"name":"B"}]}'
        if task == "TASK: map":
            return json.dumps(
                dict(
                    present=["A", "B"],
                    narrator="A",
                    interactions=[
                        dict(src="A", listener="B", segment=1, address="captain"),
                        dict(
                            src="A",
                            dst="B",
                            segment=2,
                            quote="an invented line of dialogue not in the source",
                        ),
                    ],
                    terms=[dict(term="signal")],
                )
            )
        if task != "TASK: reduce":
            raise ValueError("unexpected prescan step")
        return json.dumps(
            dict(
                characters=[dict(name="A"), dict(name="B")],
                glossary=[dict(source="signal", target="tín hiệu")],
            )
        )

    provider = MockProvider(responder=respond)
    tape = Tape(folder / "scan.jsonl", provider)
    runner = LLMRunner(tape)
    run_prescan(
        path,
        1,
        map_runner=runner,
        map_model="echo",
        reduce_runner=runner,
        reduce_model="echo",
        concurrency=1,
        checkpoint_reduce=True,
    )
    subprocess.run([binary, folder, "prescan"], check=True, timeout=300, capture_output=True)

    def checkpoints(source: Path) -> list[tuple[str, int, Any]]:
        with open_db(source) as db:
            return [
                (stage, ch, json.loads(data))
                for stage, ch, data in db.execute(
                    "SELECT stage,chapter_id,data FROM prescan_result ORDER BY stage,chapter_id"
                )
            ]

    if checkpoints(path) != checkpoints(folder / "scan-rust.db"):
        raise ValueError("prescan checkpoint mismatch")
    return len(provider.calls)


def _compare_qa(folder: Path, cli: Path) -> int:
    columns = "segment_id,severity,code,message,resolved,fingerprint"
    sql = f"SELECT {columns} FROM qa_issue ORDER BY id"
    with open_db(folder / "python.db") as db:
        run_qa(db, 1)
        expected = [tuple(r) for r in db.execute(sql)]
    with open_db(folder / "rust.db") as db:
        backup_db(db, folder / "yomiflow.db")
    # CLI output includes quoted book text; compare privately, never log it.
    subprocess.run(
        [cli, "--json", "--data-dir", folder, "qa", "1"],
        timeout=300,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    with open_db(folder / "yomiflow.db") as db:
        actual = [tuple(r) for r in db.execute(sql)]
    if expected != actual:
        raise ValueError(f"QA mismatch: Python {len(expected)}, Rust {len(actual)}")
    return len(expected)


def _compare_editor(
    folder: Path,
    binary: Path,
    provider: Provider | None = None,
    mode: Literal["editor", "session"] = "editor",
) -> int:
    tape = Tape(folder / f"{mode}.jsonl", provider or EchoProvider(echo_reply))
    path = folder / "python.db"
    # Run the two modes from identical snapshots, never from each other's edits.
    if mode == "session":
        with open_db(path) as db:
            backup_db(db, folder / "session-reference.db")
        path = folder / "session-reference.db"
    engine = Translator(path, runner=LLMRunner(tape), model="echo", concurrency=1)
    first = engine.refine_volume(1, mode=mode).model_dump()
    size = tape.path.stat().st_size
    second = (
        Translator(path, runner=LLMRunner(tape), model="echo", concurrency=1)
        .refine_volume(1, mode=mode)
        .model_dump()
    )
    if tape.path.stat().st_size != size:
        raise ValueError("reference editor repeated a completed scene")
    result = subprocess.run([binary, folder, mode], check=True, timeout=300, capture_output=True)
    if json.loads(result.stdout) != [first, second]:
        raise ValueError("editor statistics mismatch")

    def events(db_path: Path) -> list[tuple[str, Any]]:
        with open_db(db_path) as db:
            return [
                (kind, json.loads(payload))
                for kind, payload in db.execute(
                    "SELECT kind,payload FROM event WHERE kind IN "
                    "('refine.scene','refine.unresolved') ORDER BY id"
                )
            ]

    if events(path) != events(folder / f"{mode}.db"):
        raise ValueError("editor checkpoint mismatch")
    with open_db(path) as db:
        count = db.execute("SELECT count(*) FROM translation").fetchone()[0]
    _compare(folder, count, mode)
    with tape.path.open(encoding="utf8") as stream:
        return sum(1 for _ in stream)


def replay(source: Path, binary: Path) -> list[dict[str, int]]:
    volumes = json.loads((source / "manifest.json").read_bytes())["volumes"]
    if [v["ordinal"] for v in volumes] != [1, 2, 3, 4, 5]:
        raise ValueError("expected five consecutive volumes")
    results = []
    for volume in volumes:
        n = volume["ordinal"]
        notebook = _checked_bible((source / f"{n}.json").read_bytes(), volume["notebook"])
        with tempfile.TemporaryDirectory(dir=source.parent) as temp:
            folder = Path(temp)
            book = folder / "input.epub"
            book.write_bytes((source / f"{n}.epub").read_bytes())
            if hashlib.sha256(book.read_bytes()).hexdigest() != volume["sha256"]:
                raise ValueError("input changed")
            with open_db(folder / "python.db") as db:
                import_epub(db, book, series="Test", volume=n, books_dir=folder / "books")
                scenes, segments = db.execute(
                    "SELECT count(distinct scene_id),count(*) FROM segment"
                ).fetchone()
                if not scenes or (scenes, segments) != (volume["scenes"], volume["segments"]):
                    raise ValueError("segmentation changed")
                repo.save_bible_json(db, 1, notebook.canonical_json())
                scan = dict(
                    lang=repo.get_volume(db, 1).source_lang,
                    model=MODEL,
                    people=[],
                    quotes=[],
                    prescan=[
                        [ch.ordinal, ch.title, chapter_scenes(db, ch.id)]
                        for ch in repo.list_chapters(db, 1)
                    ],
                )
            parity = binary.with_name("parity" + binary.suffix)
            planned = json.loads(
                subprocess.check_output([parity], input=(json.dumps(scan) + "\n").encode())
            )
            if planned != _scan_oracle(scan):
                raise ValueError("prescan request mismatch")
            calls = _replay(folder, binary, segments)
            scan_calls = _compare_prescan(folder, binary)
            cli = binary.parents[1] / ("yomiflow.exe" if os.name == "nt" else "yomiflow")
            qa = _compare_qa(folder, cli)
            session = _compare_editor(folder, binary, EchoProvider(lambda _: "OK"), mode="session")
            editor = _compare_editor(folder, binary)
            results.append(
                dict(
                    volume=n,
                    map_parts=sum(len(entry[1]) for entry in planned["maps"]),
                    scan_calls=scan_calls,
                    scenes=scenes,
                    segments=segments,
                    calls=calls,
                    qa=qa,
                    editor=editor,
                    session=session,
                )
            )
    return results


def _scan_oracle(row: dict[str, Any]) -> dict[str, Any]:
    ja = row["lang"] == "ja"
    p = prompts_for(ja=ja)
    suffix = f"@{p.version}@{row['model']}"
    people = row["people"]
    known = [f"- {c['name']} (aka {', '.join(c['aliases']) or '-'})" for c in people]
    cast = "\n".join(f"{line}: {c['descriptor']}" for line, c in zip(known, people, strict=True))
    facts = ChapterFacts(
        interactions=[Interaction(speaker="a", addressee="b", quote=q) for q in row["quotes"]]
    )

    def digest(s: str) -> str:
        return hashlib.sha256(s.encode()).hexdigest()

    texts, maps = [], []
    for ordinal, title, scenes in row["prescan"]:
        units = split_for_map(scenes, p.map_max_chars)
        count = len(units)
        stage = "map" + suffix + (f"@{count}parts" if count > 1 else "")
        parts = []
        for i, unit in enumerate(units, 1):
            key = stage + ("#" + digest(unit)[:16] if count > 1 else "")
            heading = f"Chapter {ordinal}: {title}" + (f" (part {i}/{count})" if count > 1 else "")
            parts.append([key, digest(f"# Cast\n{cast}\n\n# {heading}\n{unit}")])
        text = "\n".join(units)
        verified = verify_chapter_facts(facts, text, ja=ja)
        maps.append([stage, parts, [item.quote for item in verified.interactions]])
        texts.append(text)
    sample = sample_text(texts, p.cast_max_chars)
    if ja and known:
        sample = "# Known characters\n" + "\n".join(known) + "\n\n# Text\n" + sample
    return dict(
        cast=["cast" + suffix, digest(sample)],
        maps=maps,
        systems=[digest(p.cast_system), digest(p.map_system)],
    )


def oracle(row: dict[str, Any]) -> dict[str, Any]:
    if "chapters" in row:
        maps = {
            n: merge_facts([ChapterFacts.model_validate(p) for p in parts])
            for n, parts in row["chapters"]
        }
        lines = {(c, i): text for c, i, text in row["lines"]}
        cast = CastList.model_validate(row["cast"])
        cues = japanese_address_cues(maps, lines)
        reductions = []
        for ja in (False, True):
            for compact in (False, True):
                prompts = prompts_for(ja=ja, compact_reduce=compact)
                version = prompts.reduce_version
                user = aggregate(cast, maps, ja_cues=cues if ja else [])
                key = hashlib.sha256(f"{version}\x1fecho\x1f{user}".encode()).hexdigest()[:16]
                reductions.append(
                    [
                        f"reduce@{version}@echo@{key}",
                        hashlib.sha256(prompts.reduce_system.encode()).hexdigest(),
                        hashlib.sha256(user.encode()).hexdigest(),
                    ]
                )
        return dict(
            maps={str(n): m.model_dump() for n, m in maps.items()},
            shifts=address_shifts(maps),
            cues=cues,
            reduce=reductions,
        )
    if "prescan" in row:
        return _scan_oracle(row)
    if "target" in row:

        def chapters(side: str) -> list[tuple[str, list[str]]]:
            return [
                (f"Chapter {c['number']}" if c["number"] else "", c["paragraphs"])
                for c in row[side]
            ]

        left, right = chapters("source"), chapters("target")
        pairs = align_chapters(left, right, lang=row["lang"])
        beads = align_paragraphs(left[0][1], right[0][1], row["ratio"], lang=row["lang"])
        return dict(
            pairs=[[p.en, p.vi] for p in pairs],
            beads=[dict(en=list(b.en), vi=list(b.vi), score=b.score) for b in beads],
        )
    text, lang = row["text"], row["lang"]
    book = Bible.model_validate(row["notebook"])
    compact = row["compact"]
    system = system_prompt(book, lang, compact_tags=compact)
    chapter = chapter_message(
        title="## Test\n Scene",
        part=2,
        parts=2,
        source_lines=[(9, text), (10, "…")],
        scene_starts=frozenset({10}),
        bible=book,
        edges=[],
        narrators=[],
        narrator=book.characters[0],
        previous=[(8, "Sky", "Trời")],
        lang=lang,
    )
    context = hashlib.sha256((system + "\x1e" + chapter).encode()).hexdigest()[:24]
    if row["dynamic"]:
        context = hashlib.sha256((context + "\x1e" + row["dynamic"]).encode()).hexdigest()[:24]
    return dict(
        editor=hashlib.sha256(refine_system_prompt(book, lang).encode()).hexdigest(),
        editor_version=version_for(REFINE_PROMPT_VERSION, lang),
        editing=refine_scene_request(
            title="## Test",
            scene_no=row["scene"],
            bible=book,
            edges=[],
            narrator=book.characters[0] if compact else None,
            lang=lang,
            items=[(9, text, "Trời", "⟦9#1|A>B⟧"), (10, "…", "…", "")],
            qa_hints={10: ["tag", "name"], 8: [], 9: ["quote"]} if row["notes"] else None,
        ),
        doubts={str(k): v for k, v in parse_unresolved(row["reply"]).items()},
        merged={
            str(n): merge_notes(f"⟦{n}#1|A>B⟧ ⟦{n}#2|C>D⟧ ⟦{n}#tn|cũ⟧", v)
            for n, v in parse_output(row["reply"]).items()
        },
        problems=[
            refine_problem("x" * 40, new, source_text=text, lang=lang)
            for new in ["ỔN!!", "x" * 21, "x" * 22, "x" * 6]
        ],
        parsed={str(n): [v.text, v.notes_text()] for n, v in parse_output(row["reply"]).items()},
        system=hashlib.sha256(system.encode()).hexdigest(),
        chapter=chapter,
        repeated=context + "#1",
        prompt_version=version_for(prompt_version(book, compact_tags=compact), lang),
        source=estimate_source_tokens(text, lang),
        output=estimate_output_tokens(text, row["notes"], lang),
        detected=detect(lang, text),
        bare=strip_ruby(text),
        cache=cache_key(
            source_text=text,
            prompt_version=row["version"],
            model=row["model"],
            context_hash=row["context"],
        ),
        request=scene_request(
            row["scene"], row["ids"], row["utterances"], row["pairs"], row["dynamic"]
        ),
        repair=repair_request({int(k): v for k, v in row["errors"].items()}),
    )


def _align_cases() -> list[dict[str, Any]]:
    rng = random.Random(17)
    items: list[dict[str, Any]] = [
        dict(
            lang="en",
            ratio=None,
            source=[dict(number=1, paragraphs=["a" * 10] * 4)],
            target=[dict(number=1, paragraphs=["b" * 22] * 3)],
        )
    ]
    for lang in ("en", "ja"):
        for n, m in (
            (0, 0),
            (1, 0),
            (0, 1),
            (1, 2),
            (2, 1),
            (3, 3),
            (9, 7),
            (24, 46),
            (60, 30),
            (120, 120),
        ):
            source = [
                f"Near Blue {100 + i}. " + "rain " * rng.randrange(1, 15)
                if lang == "en"
                else f"｜灯《あかり》{100 + i}" + "ともる。" * rng.randrange(1, 5)
                for i in range(n)
            ]
            target = [f"Bên Blue {100 + i}. " + "mưa " * rng.randrange(1, 20) for i in range(m)]
            for ratio in (None, 1.25):
                items.append(
                    dict(
                        lang=lang,
                        ratio=ratio,
                        source=[
                            dict(number=1, paragraphs=source),
                            dict(number=2, paragraphs=["Sun."] * 10),
                            dict(number=3, paragraphs=["Rain."] * 40),
                        ],
                        target=[
                            dict(number=1, paragraphs=target),
                            dict(number=None, paragraphs=["Ghi chú."]),
                            dict(number=3, paragraphs=["Mưa."] * 40),
                        ],
                    )
                )
    return items


def _scan_cases() -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in (
        dict(speaker="A", addressee="B", segment=1.0),
        dict(speaker="A", addressee="B", segment="1.0"),
        {"from": "X", "speaker": "A", "to": "B", "segment": 1},
        dict(speaker="A", addressee="B", segment=1),
    ):
        result.append(
            dict(
                cast={},
                chapters=[[i, [dict(interactions=[item])]] for i in (2, 1)],
                lines=[[2, 1, "僕"], [1, 1, "俺"]],
            )
        )
    result.append(dict(cast={}, chapters=[[1, [dict(narrator="A\u200bB")]]], lines=[]))
    for names in [
        ["Old", "joke", "OLD", "calls her ‘New’, softly", "new", "Final"],
        ["one", "two", "three", "four words no call", "plain, tone", "three"],
        [str(i) for i in range(44) for _ in range(2)],
        [],
    ]:
        result.append(
            dict(
                cast=dict(characters=[dict(name="A", aliases="Z", gender=None), dict(name="B")]),
                chapters=[
                    [
                        i,
                        [
                            dict(
                                present="A",
                                narrator="",
                                interactions=[
                                    dict(
                                        src="A", listener="B", segment="1", address=name, tone=None
                                    ),
                                    dict(source="A", target="B", segment=1, address="tie"),
                                ],
                                changes=[dict(character_a="A", character_b="B", segment=None)],
                            ),
                            dict(
                                present=["B", "A"],
                                narrator="B's" if i % 2 else "A",
                                facts=[dict(who="A", detail=str(i))],
                                terms=[dict(term="X", context=str(i) + "天" * 81)],
                                interactions=[dict(speaker="B", dst="A", segment=2, address=None)],
                            ),
                        ],
                    ]
                    for i, name in enumerate(names, 1)
                ],
                lines=[
                    [1, 1, "私「俺と｜星《ほし》さん、先輩、お兄様、ミドリ先生、キミちゃん」僕"],
                    [1, 2, "「僕と僕とわたし」「オレは私とあたし」"],
                    [2, 2, "俺は先輩とアオ先輩、先生。"],
                ],
            )
        )
    for lang, limit in (("en", 120_000), ("ja", 30_000)):
        for offset in (-1, 0, 1):
            result.append(
                dict(
                    lang=lang,
                    model="echo",
                    people=[
                        dict(name="A", aliases=["B", "C"], descriptor="pilot"),
                        dict(name="D", aliases=[], descriptor=""),
                    ]
                    if offset
                    else [],
                    prescan=[
                        [3, "", []],
                        [4, "Test", [["  "]]],
                        [
                            5,
                            "✨",
                            [
                                ["[1] Straße — a small lamp", "[2] waves at twilight"],
                                ["[3] ｜月《つき》の光が静かな海の上に降り注いでいた。"],
                            ],
                        ],
                        [6, "Part", [["天" * (limit - 5 + offset), "abc"], ["xyz", "end"]]],
                        [7, "Long", [["a" * (limit + 1), "b"]]],
                    ],
                    quotes=[
                        "x" * 15,
                        "y" * 16,
                        "STRASSE - a SMALL lamp",
                        "A small lamp…at twilight",
                        "a small lamp...invented",
                        "short...short...abc",
                        "「月の光が静かな海の上に降り注いでいた。」",
                    ],
                )
            )
        # Exactly half the length is sampled. Distinct edges expose wrong slice indices.
        sizes = [338, 1198, 1200, 1202]
        sizes.append(6 * limit - sum(sizes))
        result.append(
            dict(
                lang=lang,
                model=MODEL,
                people=[],
                quotes=[],
                prescan=[
                    [
                        n,
                        "",
                        [["先" + "abc月✨" * ((size - 2) // 5) + "z" * ((size - 2) % 5) + "尾"]],
                    ]
                    for n, size in enumerate(sizes, 1)
                ],
            )
        )
    return result


def _translation_cases() -> list[dict[str, Any]]:
    return [
        dict(
            notebook=dict(
                series="Test",
                translator_notes=notes,
                characters=[
                    dict(
                        id="a",
                        code="A",
                        name="Blue",
                        name_vi="Lam",
                        aliases=["Sky"],
                        narrator_self="tôi",
                        ref_in_narration="cô",
                        descriptor="pilot",
                    )
                ],
                glossary=[
                    dict(source="beacon", target="đèn", note=" at sea "),
                    dict(source="gate", target="cổng", status="confirmed"),
                    dict(source="X", target="x"),
                ],
                style_notes="  test  ",
                style_examples=[dict(source="One  line", target="Một dòng")] if examples else [],
            ),
            reply=[
                "[1] Trời.\n“Chào!” ⟦1#2 | a > b | p = angry⟧\n[2] Mưa.",
                "[3] <t1>một\nhai</t1>\n# remark\n[3] Hai.\n[1] EN: One.",
                "[2] Câu ⟦tn| hai\n dòng ⟧\n[3] ba ⟦3#tn|dài <t1>hơn</t1>⟧",
                "[4] Bốn ⟦tn: hỏng\n“không in”\n[5] Năm. ⟦5#1|a>b",
                "[6] Sáu\n“Chào”\n[7] Bảy\n? [7] uncertain\n• **？ [7]**: later\n"
                "`? [6] reason`\n? [8]\n⟦6#tn|sáu⟧\r? [9] check\u2028? [10] why",
            ][i],
            compact=compact,
            text=text,
            lang=lang,
            notes=i,
            version="p2-v5",
            model="echo",
            context=str(i),
            scene=i + 1,
            ids=[9, 10],
            utterances=["9#1"] if i else [],
            pairs="a→b: tôi / bạn" if i else "",
            dynamic="context" if i == 2 else "",
            errors={"10": "tag", "9": "missing"},
        )
        for i, (text, lang) in enumerate(
            [
                ("", "en"),
                ("A's rain. a\u0301", "en"),
                ("｜灯《あかり》が消えた。", "ja"),
                ("《broken", "ja"),
                ("✨" * 13, "en"),
            ]
        )
        for notes in (True, False)
        for compact in (True, False)
        for examples in (True, False)
    ]


def cases() -> list[dict[str, Any]]:
    return _translation_cases() + _align_cases() + _scan_cases()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "mode", choices=["inventory", "freeze", "replay", "cases", "oracle", "diff"]
    )
    parser.add_argument("--folder", type=Path, required="freeze" in sys.argv)
    parser.add_argument("--series", type=int, required="freeze" in sys.argv)
    parser.add_argument("--books-dir", type=Path)
    args = parser.parse_args()
    frozen = Path(__file__).resolve().parents[1] / "out" / "frozen"
    match args.mode:
        case "inventory":
            print(json.dumps(inventory(), indent=2))
        case "freeze":
            freeze(
                args.folder,
                args.series,
                frozen,
                args.books_dir,
            )
        case "replay":
            binary = (
                frozen.parents[2]
                / "target/release/examples"
                / ("replay.exe" if os.name == "nt" else "replay")
            )
            print(json.dumps(replay(frozen, binary)))
        case "cases":
            for case in cases():
                print(json.dumps(case))
        case "oracle":
            for line in sys.stdin:
                print(json.dumps(oracle(json.loads(line))))
        case "diff":
            failures = 0
            for number, (case, line) in enumerate(zip(cases(), sys.stdin, strict=True), 1):
                expected, actual = oracle(case), json.loads(line)
                if actual != expected:
                    failures += 1
                    print(
                        number,
                        [
                            k
                            for k in expected.keys() | actual.keys()
                            if expected.get(k) != actual.get(k)
                        ],
                    )
            print(f"{failures} differences in {len(cases())} cases")
            sys.exit(bool(failures))
