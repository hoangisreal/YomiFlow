"""Scene-context experiment. Use only an independent SQLite backup under bench/out/.

Linux: PYO3_PYTHON="$PWD/.venv/bin/python" PYO3_BUILD_EXTENSION_MODULE=1 cargo build \
    --manifest-path bench/context/Cargo.toml --locked --release
uv run python bench/context_bench.py --data-dir bench/out/pilot [--engine A|B|C|C2]
C2 filters prior lines by the current cast (offline only).
Default: check parity, no model. --pilot --budget 1 spends subscription quota (not USD).
--report scores saved trials offline. Keep this backup exclusive to a single pilot.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import itertools
import json
import random
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from statistics import median
from time import perf_counter_ns, process_time_ns
from types import ModuleType
from typing import Any

import blind_pack as blind

from yomiflow.content.bible.match import one_apostrophe
from yomiflow.content.bible.model import (
    Bible,
    Edge,
    NounBank,
    render_character_list,
    render_dynamic_context,
    render_edges,
    render_glossary_list,
    split_noun_bank,
)
from yomiflow.engines.lines import check_line
from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.parse import parse_output
from yomiflow.engines.translate.window import who_is_there
from yomiflow.infra.llm.errors import RefusalError, TruncatedError
from yomiflow.infra.llm.jsonout import BadJSONError, ask_json
from yomiflow.infra.llm.runtime import LLMRunner, call_place
from yomiflow.infra.llm.types import LLMRequest, Message
from yomiflow.infra.store import repo
from yomiflow.shared.source_lang import JA_SCRIPT, strip_ruby
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.services.locks import volume_lock
from yomiflow.usecases.services.runners import make_runner, volume_budget

type Position = tuple[int, int, int]


@dataclass
class Scene:
    volume: repo.VolumeRow
    chapter: repo.ChapterRow
    scene: repo.SceneRow
    lines: list[repo.SegmentRow]
    quarter: int
    text: str

    @property
    def start(self) -> Position:
        return self.volume.ordinal, self.chapter.ordinal, self.lines[0].ordinal

    @property
    def end(self) -> Position:
        return self.volume.ordinal, self.chapter.ordinal, self.lines[-1].ordinal


@dataclass
class Context:
    present: set[str]
    edges: list[Edge]
    dynamic: str
    memory: str = ""


def corpus(db: sqlite3.Connection) -> list[tuple[Bible, list[Scene]]]:
    """Use the frozen notebook of each volume, never the final notebook or translated text."""
    volumes = repo.list_volumes(db)
    if (
        len({v.series_id for v in volumes}) != 1
        or [v.ordinal for v in volumes] != [1, 2, 3, 4, 5]
        or any(v.source_lang != "en" for v in volumes)
    ):
        raise ValueError("Expected one English series, volumes 1-5")
    books = []
    for v in volumes:
        rows = db.execute(
            """SELECT DISTINCT b.data FROM chapter c JOIN scene s ON s.chapter_id=c.id
            LEFT JOIN scene_turn t ON t.scene_id=s.id
            LEFT JOIN bible_snapshot b ON b.hash=t.snapshot_hash AND b.series_id=?
            WHERE c.volume_id=?""",
            (v.series_id, v.id),
        ).fetchall()
        if len(rows) != 1 or rows[0][0] is None:
            raise ValueError("Need one complete frozen snapshot per volume")
        bible = Bible.model_validate_json(rows[0][0])
        scenes = [
            (ch, sc) for ch in repo.list_chapters(db, v.id) for sc in repo.list_scenes(db, ch.id)
        ]
        items = []
        for i, (ch, sc) in enumerate(scenes):
            segs = repo.list_segments(db, scene_id=sc.id)
            if not segs:
                raise ValueError("Empty scene")
            items.append(
                Scene(
                    v, ch, sc, segs, 1 + 4 * i // len(scenes), " ".join(s.plain_text for s in segs)
                )
            )
        if len(items) < 6 or any(a.end >= b.start for a, b in itertools.pairwise(items)):
            raise ValueError("Incomplete or unordered volume")
        books.append((bible, items))
    return books


def baseline(bible: Bible, bank: NounBank, item: Scene) -> Context:
    ids = who_is_there(bible, item.start[:2], item.lines)
    edges = bible.edges_for(ids, item.start, item.end)
    return Context(ids, edges, render_dynamic_context(bank, item.text))


type Books = list[tuple[Bible, list[Scene]]]


@cache
def native() -> ModuleType:
    path = Path(__file__).parent / "context/target/release/libyf_context.so"
    spec = importlib.util.spec_from_file_location("yf_context", path)
    if not spec or not spec.loader:
        raise ImportError(str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def index_for(bible: Bible, bank: NounBank) -> Any:
    def names(values: list[str]) -> list[tuple[str, bool]]:
        return [(one_apostrophe(s.lower()), bool(JA_SCRIPT.search(s))) for s in values]

    return native().Index(
        [(c.id, names(c.names())) for c in bible.characters],
        [names(g.names()) for g in bank.dynamic_glossary],
        [(e.pair(), e.anchor_key()) for e in bible.edges],
    )


def lookup(index: Any, bible: Bible, bank: NounBank, item: Scene) -> Context:
    low = one_apostrophe(item.text.lower())
    narrator = bible.narrator_at(*item.start[:2])
    if narrator and not bible.by_id(narrator):
        narrator = None
    ids, edges, terms = index.lookup(low, strip_ruby(low), narrator, item.start, item.end)
    chars = [c for c in bank.dynamic_characters if c.id in ids]
    parts = []
    if chars:
        parts.append("Nhân vật phụ xuất hiện:\n" + render_character_list(chars))
    if terms:
        parts.append(
            "Thuật ngữ xuất hiện:\n"
            + render_glossary_list([bank.dynamic_glossary[i] for i in terms])
        )
    if narrator:
        ids.add(narrator)
    return Context(ids, [bible.edges[i] for i in edges], "\n".join(parts))


def recall(memory: Any, item: Scene, index: Any, present: set[str]) -> list[tuple[Position, str]]:
    hits: list[tuple[Position, str]] = (
        memory.scoped(item.start, item.text, index, present)
        if index is not None
        else memory.recall(item.start, item.text)
    )
    return hits


def render_memory(hits: list[tuple[Position, str]]) -> str:
    if not hits:
        return ""
    return (
        "Dẫn chứng trước đây (chỉ tham khảo, không dịch; ưu tiên xưng hô hiện tại):\n"
        + "\n".join(f"Tập {v}, chương {c}, đoạn {n}: {text}" for (v, c, n), text in hits)
    )


def run(books: Books, engine: str, *, verify: bool = False) -> tuple[list[Context], int, list[int]]:
    start = perf_counter_ns()
    memory = native().Memory() if engine in ("C", "C2") else None
    build = perf_counter_ns() - start
    times = []
    results = []
    for bible, items in books:
        t = perf_counter_ns()
        bank = split_noun_bank(bible)
        index = index_for(bible, bank) if engine != "A" else None
        build += perf_counter_ns() - t
        for item in items:
            t = perf_counter_ns()
            context = (
                baseline(bible, bank, item) if index is None else lookup(index, bible, bank, item)
            )
            if verify and context != baseline(bible, bank, item):
                raise ValueError(f"Context mismatch: {item.start}")
            if memory is not None:
                hits = recall(memory, item, index if engine == "C2" else None, context.present)
                context.memory = render_memory(hits)
                if verify and engine == "C2":
                    for pos, text in hits:
                        names = bible.present_characters(text)
                        if pos >= item.start or not names or not names <= context.present:
                            raise ValueError(f"Invalid scene evidence: {pos} for {item.start}")
            times.append(perf_counter_ns() - t)
            if memory is not None:
                t = perf_counter_ns()
                memory.remember(
                    [((*item.start[:2], line.ordinal), line.plain_text) for line in item.lines]
                )
                build += perf_counter_ns() - t
            results.append(context)
    return results, build, times


def measure(books: Books, engine: str, rounds: int) -> None:
    times: list[list[int]] = [[] for _ in range(4)]
    run(books, engine)
    for _ in range(rounds):
        wall = perf_counter_ns()
        cpu = process_time_ns()
        results, build, queries = run(books, engine)
        times[0].append(perf_counter_ns() - wall)
        times[1].append(process_time_ns() - cpu)
        times[2].append(build)
        times[3].extend(queries)
    for key, values in zip(("wall", "cpu", "build", "lookup"), times, strict=True):
        print(
            key,
            len(values),
            median(values) / 1e6,
            sorted(values)[(95 * len(values) - 1) // 100] / 1e6,
        )
    if sys.platform == "linux":
        import resource

        print("rss", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    print("memory", sum(bool(r.memory) for r in results))


MODEL = ModelChoice.parse("agy:gemini-helium-low")
VERSION = "context-v1"


def sample(items: list[Scene]) -> list[Scene]:
    """One complete scene near the centre of each sixth; avoid fragments and huge replies."""
    result = []
    for k in range(6):
        start, end = k * len(items) // 6, (k + 1) * len(items) // 6
        candidates = [
            i
            for i in range(start, end)
            if 8 <= len(items[i].lines) <= 60 and 800 <= len(items[i].text) <= 6400
        ]
        if not candidates:
            raise ValueError("No eligible scene in stratum")
        result.append(items[min(candidates, key=lambda i: abs(2 * i - start - end + 1))])
    return result


def request(db: sqlite3.Connection, bible: Bible, item: Scene, ctx: Context) -> LLMRequest:
    """One fresh session per arm, no future scenes, output cache, repairs or fallback."""
    narrator = bible.narrator_at(*item.start[:2])
    chapter = prompt.chapter_message(
        title=item.chapter.title,
        part=1,
        parts=1,
        source_lines=[(s.ordinal, s.source_text) for s in item.lines],
        bible=bible,
        edges=ctx.edges,
        narrators=[
            f"{c.code} xưng “{c.narrator_self}”"
            for c in bible.characters
            if c.narrator_self and c.id in ctx.present
        ],
        narrator=bible.by_id(narrator) if narrator else None,
    )
    numbers = {s.id: s.ordinal for s in item.lines}
    utterances = [
        f"{numbers[u.segment_id]}#{u.idx}" + ("(nghĩ)" if u.kind == "thought" else "")
        for u in repo.list_utterances(db, list(numbers))
    ]
    task = prompt.scene_request(
        item.scene.ordinal,
        list(numbers.values()),
        utterances,
        render_edges(bible, ctx.edges) if ctx.edges and len(ctx.present) >= 2 else "",
        "\n".join(filter(None, (ctx.dynamic, ctx.memory))),
    )
    return LLMRequest(
        model=MODEL.model,
        messages=(
            Message(
                role="system", content=prompt.system_prompt(bible, noun_bank=split_noun_bank(bible))
            ),
            Message(role="user", content=chapter),
            Message(role="assistant", content=prompt.ACK),
            Message(role="user", content=task),
        ),
    )


def translate(runner: LLMRunner, req: LLMRequest, item: Scene, arm: str) -> list[str]:
    result = runner.complete(req, purpose=f"{VERSION}.{arm}")
    lines = parse_output(result.text)
    if set(lines) != {s.ordinal for s in item.lines} or any(
        check_line(s.source_text, lines[s.ordinal].text) for s in item.lines
    ):
        print(
            "Rejected",
            len(lines),
            "expected",
            len(item.lines),
            "missing",
            sum(s.ordinal not in lines for s in item.lines),
            flush=True,
        )
        return []
    return [
        (lines[s.ordinal].text + " " + lines[s.ordinal].notes_text()).strip() for s in item.lines
    ]


def judge(runner: LLMRunner, p: blind.Passage, order: int, reference: str) -> blind.Answer:
    def check(answer: blind.Answer) -> None:
        if set(answer.better) != {str(p.number)} or any(
            e.passage != p.number for e in answer.errors
        ):
            raise ValueError("Incorrect passage id")

    lines = [
        f"{i}. S: {s}\nX: {x}\nY: {y}"
        for i, (s, x, y) in enumerate(
            zip(p.source, p.lines(p.side(order, "X")), p.lines(p.side(order, "Y")), strict=True), 1
        )
    ]
    return ask_json(
        runner,
        model=MODEL.model,
        system=blind.RUBRIC + "\nKiểm tra cả người nói/nghe, vai theo thời điểm, giọng kể, "
        "sự kiện trước đây và thông tin tương lai. Mã ⟦…⟧ là chú thích, không phải lời văn. "
        "Không suy diễn nếu thiếu bằng chứng. Không dùng công cụ.",
        user=f"Đoạn trích {p.number}. Tham khảo:\n{reference}\n" + "\n".join(lines),
        schema=blind.Answer,
        check=check,
        purpose=f"{VERSION}.judge",
        repairs=0,
    )


@dataclass
class Pair:
    item: Scene
    first: blind.Side
    requests: dict[str, LLMRequest]
    reference: str


def pairs(db: sqlite3.Connection, books: Books) -> list[Pair]:
    run(books, "B", verify=True)
    contexts, _, _ = run(books, "C", verify=True)
    by_id = {
        item.scene.id: ctx
        for item, ctx in zip((s for _, items in books for s in items), contexts, strict=True)
    }
    rng = random.Random(701)
    plan = []
    for bible, items in books:
        for item in sample(items):
            ctx = by_id[item.scene.id]
            a = baseline(bible, split_noun_bank(bible), item)
            first: blind.Side = rng.choice(["A", "B"])
            requests = {
                arm: request(db, bible, item, a if arm == "A" else ctx)
                for arm in rng.sample(["A", "C"], 2)
            }
            # Identical evidence for both judge orders; no translation command or arm names.
            narrator = bible.narrator_at(*item.start[:2])
            who = bible.by_id(narrator) if narrator else None
            reference = "\n".join(
                filter(
                    None,
                    (
                        f"Người kể: {who.code} ({who.name})" if who else "",
                        render_edges(bible, ctx.edges),
                        ctx.dynamic,
                        ctx.memory,
                    ),
                )
            )
            plan.append(Pair(item, first, requests, reference))
    return plan


def bind_plan(data: Path, plan: list[Pair]) -> None:
    """Pin blind assignments and exact input fingerprints before permitting a resume."""
    key = {}
    for pair in plan:
        inputs = [pair.reference, *(r.model_dump_json() for r in pair.requests.values())]
        key[str(pair.item.scene.id)] = [
            pair.first,
            list(pair.requests),
            hashlib.sha256(json.dumps(inputs).encode()).hexdigest(),
        ]
    path = data / f"{VERSION}-plan.json"
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != key:
            raise ValueError("Changed pilot inputs: use a fresh backup")
    else:
        if any(data.glob(f"{VERSION}-*.json")):
            raise ValueError("Unidentified cached results")
        with path.open("x", encoding="utf-8") as f:
            json.dump(key, f)


def one_pair(data: Path, runner: LLMRunner, pair: Pair) -> str:
    item = pair.item
    number = item.scene.id
    answers = {}
    for arm, req in pair.requests.items():
        path = data / f"{VERSION}-{number}-{arm}.json"
        if not path.exists():
            for attempt in range(int(path.with_suffix(".invalid").exists()), 2):
                try:
                    answer = translate(runner, req, item, arm)
                except (RefusalError, TruncatedError) as exc:
                    print(number, arm, type(exc).__name__, flush=True)
                    answer = []
                    break
                if answer:
                    break
                print(number, arm, "invalid", attempt + 1, flush=True)
                path.with_suffix(".invalid").touch()
            path.write_text(json.dumps(answer), encoding="utf-8")
        answers[arm] = json.loads(path.read_text(encoding="utf-8"))
    if not all(answers.values()):
        return "invalid pair"
    p = blind.Passage(
        number=number,
        part=item.quarter,
        first=pair.first,
        source=[s.source_text for s in item.lines],
        a=answers["A"],
        b=answers["C"],
    )
    for order in (1, 2):
        path = data / f"{VERSION}-{number}-judge{order}.json"
        if not path.exists():
            try:
                verdict = judge(runner, p, order, pair.reference)
            except (RefusalError, TruncatedError, BadJSONError) as exc:
                print(number, "judge", type(exc).__name__, flush=True)
                return "incomplete grading"
            path.write_text(verdict.model_dump_json(), encoding="utf-8")
    return "done"


def pilot(db: sqlite3.Connection, plan: list[Pair], data: Path, budget: float) -> None:
    bind_plan(data, plan)
    settings = Settings(data_dir=data, budget_usd=budget)
    settings.ensure_dirs()
    for vid, group in itertools.groupby(plan, key=lambda p: p.item.volume.id):
        with volume_lock(settings, vid):
            other = db.execute(
                "SELECT coalesce(sum(cost_usd),0) FROM llm_call WHERE volume_id!=?", (vid,)
            ).fetchone()[0]
            cap = volume_budget(
                db, settings.model_copy(update={"budget_usd": max(0, budget - other)}), vid
            )
            runner = make_runner(MODEL, settings, vid, cap, cancel=None)
            for pair in group:
                item = pair.item
                with call_place(item.chapter.id, item.scene.id):
                    status = one_pair(data, runner, pair)
                print(item.volume.ordinal, item.quarter, item.scene.id, status, flush=True)


def report(db: sqlite3.Connection, data: Path, plan: list[Pair]) -> None:
    """Only aggregate complete, twice-graded pairs. In blind_pack, B means the challenger C."""
    key: dict[int, blind.Passage] = {}
    files: dict[int, list[Path]] = {1: [], 2: []}
    volumes = {}
    for pair in plan:
        item = pair.item
        number = item.scene.id
        base = f"{VERSION}-{number}-"
        paths = [data / f"{base}{suffix}.json" for suffix in ("A", "C", "judge1", "judge2")]
        if not all(p.is_file() for p in paths):
            continue
        a, c = (json.loads(p.read_text(encoding="utf-8")) for p in paths[:2])
        if not a or not c:
            continue
        volumes[number] = item.volume.ordinal
        key[number] = blind.Passage(
            number=number,
            part=item.quarter,
            first=pair.first,
            source=[s.plain_text for s in item.lines],
            a=a,
            b=c,
        )
        files[1].append(paths[2])
        files[2].append(paths[3])
    print("complete", len(key), "of", len(plan))
    if not key:
        return
    scores: dict[tuple[int, str], float] = defaultdict(float)
    kinds: Counter[tuple[str, str]] = Counter()
    for order, paths in files.items():
        judged = blind.read_judge(order, paths, key)
        print("misquoted", order, judged.misquoted)
        lines: dict[tuple[int, str, int], float] = defaultdict(float)
        for side, error in judged.errors:
            arm = "A" if side == "A" else "C"
            lines[error.passage, arm, error.line] += error.points
            kinds[arm, error.kind] += 1
        for (number, arm, _), points in lines.items():
            scores[number, arm] += min(points, blind.LINE_MAX) / 2
    print("errors", sorted(kinds.items()))
    for volume in [0, 1, 2, 3, 4, 5]:
        for quarter in [0, 1, 2, 3, 4]:
            rows = [
                (scores[n, "A"], scores[n, "C"], p.words)
                for n, p in key.items()
                if (not volume or volumes[n] == volume) and (not quarter or p.part == quarter)
            ]
            if rows:
                words = sum(r[2] for r in rows)
                rates = [round(1000 * sum(r[i] for r in rows) / words, 2) for i in (0, 1)]
                print(volume, quarter, len(rows), words, *rates)
                if not volume and not quarter:
                    print("C-A 95%", blind.interval(rows))
    for row in db.execute(
        """SELECT purpose,count(*),sum(input_tokens),sum(output_tokens),
        sum(cache_hit_tokens),sum(attempts-1),sum(latency_ms),sum(cost_usd),
        sum(error_code IS NOT NULL) FROM llm_call WHERE purpose LIKE ? GROUP BY purpose""",
        (VERSION + ".%",),
    ):
        print(*row)


def private_copy(data: Path) -> bool:
    root = Path(__file__).resolve().parent / "out"
    path = data / "yomiflow.db"
    return (
        not root.is_symlink()
        and data.is_relative_to(root)
        and path.is_file()
        and all(
            not p.is_symlink() and p.stat().st_nlink == 1
            for p in [path, *data.glob(f"{VERSION}-*")]
        )
    )


def windows(db: sqlite3.Connection, books: Books) -> None:
    """Exercise both production translators on disposable snapshots. No external provider."""
    from tempfile import TemporaryDirectory

    from yomiflow.content.bible.io import save_bible
    from yomiflow.engines.translate.dryrun import echo_reply
    from yomiflow.engines.translate.engine import Translator
    from yomiflow.infra.llm.mock import MockProvider
    from yomiflow.infra.store.db import open_db

    for enabled in (False, True):
        counts: Counter[str] = Counter()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "windows.db"
            with closing(sqlite3.connect(path)) as dst:
                db.backup(dst)
            for bible, scenes in books:
                v = scenes[0].volume
                ids = [s.id for sc in scenes for s in sc.lines]
                with open_db(path) as conn:
                    save_bible(conn, v.series_id, bible)
                    repo.clear_machine_translations(conn, segment_ids=ids)
                mock = MockProvider(responder=echo_reply)
                translator = Translator(
                    path,
                    runner=LLMRunner(mock),
                    model="offline-windows",
                    concurrency=2,
                    core_v2=enabled,
                )
                stats = translator.translate_volume(v.id)
                counts.update(stats.model_dump())
                for req in mock.calls:
                    counts["calls"] += 1
                    counts["input_chars"] += sum(len(m.content) for m in req.messages)
                    counts["primary"] += int(req.messages[-1].content.startswith("Cảnh "))
                if (
                    stats.segments_failed
                    or stats.segments_written + stats.segments_locked + stats.segments_cached
                    != len(ids)
                ):
                    raise ValueError("Incomplete offline run")
        print("core-v2" if enabled else "baseline", dict(+counts), flush=True)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument(
        "--engine", choices=["A", "B", "C", "C2", "windows", "verify"], default="verify"
    )
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--pilot", action="store_true")
    actions.add_argument("--report", action="store_true")
    parser.add_argument("--budget", type=float)
    args = parser.parse_args(argv)
    data = args.data_dir.resolve()
    path = data / "yomiflow.db"
    if args.report and (args.engine != "verify" or not (data / f"{VERSION}-plan.json").is_file()):
        parser.error("report requires a saved pilot plan and verification")
    if args.pilot and (
        not private_copy(data)
        or args.budget is None
        or not 0 < args.budget <= 1
        or args.engine != "verify"
    ):
        parser.error("pilot needs a backup under bench/out, verification and --budget (0,1]")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, autocommit=True)) as db:
        db.row_factory = sqlite3.Row
        books = corpus(db)
        print([len(items) for _, items in books], flush=True)
        if args.engine == "windows":
            windows(db, books)
        elif args.engine == "verify":
            plan = pairs(db, books)
            print("parity", sum(len(items) for _, items in books), "pairs", len(plan), flush=True)
            if not args.pilot and not args.report:
                filtered, _, _ = run(books, "C2", verify=True)
                print("C2 scenes with prior evidence", sum(bool(c.memory) for c in filtered))
            if args.pilot:
                pilot(db, plan, data, args.budget)
            if args.report:
                bind_plan(data, plan)
                report(db, data, plan)
        else:
            measure(books, args.engine, 20)


if __name__ == "__main__":
    main()
