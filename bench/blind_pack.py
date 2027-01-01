"""Blind grading of two finished translations (ARCHITECTURE §6, no model calls).

    uv run python bench/blind_pack.py pack --a DATA_DIR:VID --b DATA_DIR:VID \
        [--passages 20] [--lines 20] [--controls 4] [--parts 2] [--seed 7] [-o bench/out/blind]
    uv run python bench/blind_pack.py series --a DIR:1 DIR:2 DIR:3 DIR:4 DIR:5 \
        --b B:1 B:2 B:3 B:4 B:5 -o bench/out/series [--evidence bench/out/frozen]
    uv run python bench/blind_pack.py score -o bench/out/blind \
        --judge 1 judge1-part1.json judge1-part2.json --judge 2 judge2-part1.json …

``pack`` draws passages of consecutive lines spread over the volume and writes the files
``judge<N>-part<M>.txt`` for two independent judges. Both translations are shown as X and Y in a
random order, turned round for the second judge. A judge only lists errors, each with its kind, its
severity and the exact words; this script counts the points, so nobody hands out a mark by feeling.
``key.json`` says who is who: keep it away from the judges. In a few control passages errors are
planted in one of the two. They do not count for the score: they show how much the judges see.

``series`` treats 1 and 2 as reversed presentation orders, not independent judges.
Run twice with the same seed in separate output folders to compare plain and evidence modes.

``score`` drops an error whose quoted words are not in that line, turns the rest into points per
1000 source words (lower is better; weights below) and gives the difference between A and B with
a 95% interval over the passages. Outputs hold book text: they stay in the gitignored
``bench/out/``.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from itertools import groupby
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from yomiflow.content.bible.model import Bible
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db

OUT = Path(__file__).parent / "out" / "blind"
JUDGES = (1, 2)
RESAMPLES = 10_000
Side = Literal["A", "B"]
SIDES: tuple[Side, Side] = ("A", "B")
# The MQM weights of Freitag et al. 2021 (doi:10.1162/tacl_a_00437), table 4. They leave out
# "critical" because judges cannot tell it from "major" reliably, and one line costs at most 25.
WEIGHTS = {"major": 5.0, "minor": 1.0}
UNTRANSLATED = LINE_MAX = 25.0
PUNCTUATION = 0.1
KINDS = (
    "untranslated",
    "meaning",
    "omission",
    "address",
    "term",
    "style",
    "language",
    "punctuation",
)

RUBRIC = """\
Bạn là giám khảo dịch truyện sang tiếng Việt. Mỗi đoạn trích có nguyên văn (S) và hai bản dịch X, Y
của cùng các dòng. Bạn không biết ai dịch; tên X/Y đổi ngẫu nhiên giữa các đoạn. KHÔNG cho điểm: chỉ
liệt kê LỖI.

Loại lỗi (kind), chọn một:
- meaning: sai nghĩa, sai người nói hay người làm, mất ý đùa hoặc mỉa mà câu dựa vào
- untranslated: cả dòng chưa dịch hoặc không đọc được
- omission: bỏ sót ý, thêm ý không có
- address: xưng hô sai quan hệ hoặc đổi giữa chừng không có lý do
- term: tên riêng, thuật ngữ dịch sai hoặc không thống nhất trong đoạn
- style: đúng nghĩa nhưng là văn dịch máy, lệch giọng nhân vật
- language: sai chính tả, ngữ pháp tiếng Việt
- punctuation: dấu câu, dấu ngoặc, khoảng trắng

Mức (severity):
- major: lỗi thật: người đọc hiểu sai câu, hoặc xưng hô làm sai quan hệ giữa hai người
- minor: gợn khi đọc, nghĩa vẫn đúng

Quy tắc:
1. Đọc hết đoạn trích trước khi chấm; xét mỗi dòng trong ngữ cảnh.
2. "quote" phải chép ĐÚNG NGUYÊN VĂN từ dòng đó của bản đó. Trích sai thì lỗi bị loại.
   Dòng bị bỏ sót ý thì trích chữ đứng cạnh chỗ thiếu.
3. Lỗi có ở cả X và Y thì ghi cả hai, cùng mức. Một chỗ sai chỉ ghi một lỗi, mức nặng nhất.
4. Cách dịch khác nhau mà đều đúng thì không phải lỗi. Đừng tìm lỗi cho đủ số, cũng đừng bỏ qua lỗi.
5. "better" cho từng đoạn: bản bạn muốn đọc hơn, "X", "Y" hoặc "=".

Trả lời đúng một JSON, không kèm chữ nào khác:
{"better": {"1": "X", "2": "="},
 "errors": [{"passage": 1, "line": 3, "side": "X", "kind": "address", "severity": "major",
             "quote": "chữ trong bản dịch", "why": "lý do ngắn"}]}
"""


class PackError(ValueError):
    """Only include aggregate diagnostics, never book or judge input."""


class Error(BaseModel):
    passage: int
    line: int
    side: Literal["X", "Y"]
    kind: Literal[
        "untranslated", "meaning", "omission", "address", "term", "style", "language", "punctuation"
    ]
    severity: Literal["major", "minor"]
    quote: str
    why: str = ""

    @property
    def points(self) -> float:
        if self.kind == "untranslated":
            return UNTRANSLATED
        if self.kind == "punctuation" and self.severity == "minor":
            return PUNCTUATION
        return WEIGHTS[self.severity]


class Answer(BaseModel):
    better: dict[str, Literal["X", "Y", "="]]
    errors: list[Error]


class Plant(BaseModel):
    line: int
    what: str


class Passage(BaseModel):
    number: int
    part: int
    volume: int | None = None
    quarter: int | None = None
    evidence: list[str] | None = None
    first: Side  # which side judge 1 sees as X; judge 2 sees it as Y
    source: list[str]
    a: list[str]
    b: list[str]
    plants: list[Plant] | None = None  # a control passage, with these errors in ``planted_in``
    planted_in: Side = "A"

    def side(self, judge: int, shown: str) -> Side:
        x: Side = self.first if judge == 1 else ("B" if self.first == "A" else "A")
        if shown == "X":
            return x
        return "B" if x == "A" else "A"

    def lines(self, side: Side) -> list[str]:
        return self.a if side == "A" else self.b

    @property
    def words(self) -> int:
        # Japanese has no spaces: its characters are counted instead.
        return sum(len(re.findall(r"[\u3040-\u30ff\u4e00-\u9fff]|[\w'’]+", x)) for x in self.source)


def _side(spec: str) -> tuple[Path, int]:
    data_dir, _, vid = spec.rpartition(":")
    if not data_dir or not vid.isdigit():
        raise argparse.ArgumentTypeError(f"expected DATA_DIR:VOLUME_ID, got {spec!r}")
    return Path(data_dir), int(vid)


def _plain(text: str) -> str:
    return re.sub(r"</?t\d+/?>", "", text).strip()


def _texts(data_dir: Path, vid: int) -> dict[tuple[int, int], tuple[str, str, str]]:
    """(chapter, line) → (hash, source, translation or ""), in reading order."""
    with open_db(data_dir / "yomiflow.db") as conn:
        chapters = {c.id: c.ordinal for c in repo.list_chapters(conn, vid)}
        segs = repo.list_segments(conn, volume_id=vid)
        trs = repo.get_translations(conn, [s.id for s in segs])
    return {
        (chapters[s.chapter_id], s.ordinal): (
            s.source_hash,
            _plain(s.plain_text),
            _plain(trs[s.id].text) if s.id in trs else "",
        )
        for s in segs
    }


def plant(source: list[str], lines: list[str], rng: random.Random) -> tuple[list[str], list[Plant]]:
    """A copy with one error of each kind that the passage has room for, on lines of their own."""
    out, plants, free = list(lines), list[Plant](), list(range(len(lines)))
    rng.shuffle(free)

    def put(what: str, change: dict[int, str]) -> None:
        for i in free:
            new = change.get(i, lines[i])
            if new != lines[i]:
                out[i] = new
                plants.append(Plant(line=i + 1, what=what))
                free.remove(i)
                return

    n = len(lines)
    longer = [i for i in range(n) if len(lines[i].split()) >= 8]
    sentences = {i: re.split(r"(?<=[.!?…])\s+", lines[i]) for i in longer}
    put("untranslated", {i: source[i] for i in longer})
    negation = re.compile(r"\b(?:không|chẳng|chưa) (?=\w)")
    put("negation", {i: negation.sub("", lines[i], count=1) for i in longer})
    put("dropped", {i: " ".join(s[:-1]) for i, s in sentences.items() if len(s) > 2})
    put("address", {i: re.sub(r"\b(?:cậu|anh|em|bạn)\b", "mày", lines[i]) for i in longer})
    put("other line", {i: lines[longer[k - 1]] for k, i in enumerate(longer) if len(longer) > 3})
    return out, plants


def _draw(
    blocks: list[list[tuple[int, int]]], count: int, rng: random.Random
) -> list[list[tuple[int, int]]]:
    """``count`` blocks spread over the book: one at random from each equal stretch of it."""
    if len(blocks) <= count:
        return blocks
    cuts = [round(i * len(blocks) / count) for i in range(count + 1)]
    return [blocks[rng.randrange(cuts[i], cuts[i + 1])] for i in range(count)]


def pack(
    a: tuple[Path, int],
    b: tuple[Path, int],
    *,
    passages: int,
    lines: int,
    controls: int,
    parts: int,
    seed: int,
    out: Path,
) -> int:
    left, right = _texts(*a), _texts(*b)
    if [v[0] for v in left.values()] != [v[0] for v in right.values()]:
        print("the two volumes are not the same book", file=sys.stderr)
        return 2
    rng = random.Random(seed)
    # A line one side did not translate is an error of that side; one that neither has is nobody's.
    keys = [k for k in left if left[k][2] or right[k][2]]
    blocks: list[list[tuple[int, int]]] = []
    for chapter in dict.fromkeys(k[0] for k in keys):
        own = [k for k in keys if k[0] == chapter]
        blocks += [own[i : i + lines] for i in range(0, len(own) - lines // 2, lines)]
    if not blocks:
        print("no chapter is long enough for a passage; lower --lines", file=sys.stderr)
        return 2
    picked = _draw(blocks, passages + controls, rng)
    control = set(rng.sample(range(len(picked)), min(controls, len(picked) // 2)))
    drawn: list[Passage] = []
    for i, block in enumerate(picked):
        source = [left[k][1] for k in block]
        one = [left[k][2] or "(chưa dịch)" for k in block]
        two = [right[k][2] or "(chưa dịch)" for k in block]
        plants, planted_in = None, rng.choice(SIDES)
        if i in control and planted_in == "A":
            one, plants = plant(source, one, rng)
        elif i in control:
            two, plants = plant(source, two, rng)
        drawn.append(
            Passage(
                number=i + 1,
                part=i * parts // len(picked) + 1,
                first=rng.choice(SIDES),
                source=source,
                a=one,
                b=two,
                plants=plants,
                planted_in=planted_in,
            )
        )
    out.mkdir(parents=True, exist_ok=True)
    _write_pack(out, drawn, parts)
    real = [p for p in drawn if p.plants is None]
    print(
        f"{len(real)} passages, {sum(len(p.source) for p in real)} of {len(keys)} lines, "
        f"{sum(p.words for p in real)} source words; "
        f"{len(drawn) - len(real)} control passages with "
        f"{sum(len(p.plants or []) for p in drawn)} planted errors → {out}"
    )
    return 0


def _write_pack(out: Path, drawn: list[Passage], parts: int) -> None:
    for judge in JUDGES:
        for part in range(1, parts + 1):
            body = [RUBRIC]
            for p in (p for p in drawn if p.part == part):
                body.append(f"\n=== Đoạn {p.number} ===")
                if p.evidence is not None:
                    body.append("Xưng hô đã xác nhận theo dòng, không suy rộng ra ngoài phạm vi:")
                    body.extend(p.evidence or ["Không có cặp đã xác nhận trong đoạn này."])
                x, y = p.lines(p.side(judge, "X")), p.lines(p.side(judge, "Y"))
                for n, row in enumerate(zip(p.source, x, y, strict=True), start=1):
                    body.append(f"[{n}] S: {row[0]}\n    X: {row[1]}\n    Y: {row[2]}")
            (out / f"judge{judge}-part{part}.txt").write_text("\n".join(body), encoding="utf-8")
    key = [p.model_dump() for p in drawn]
    (out / "key.json").write_text(json.dumps(key, ensure_ascii=False, indent=1), encoding="utf-8")


type SeriesLine = tuple[int, int, str, str, str]


def evidence(bible: Bible, volume: int, rows: list[SeriesLine]) -> list[str]:
    """Show reviewed pairs only, named as in the excerpt, not future aliases or triggers."""
    text = " ".join(r[3] for r in rows)
    present = bible.present_characters(text)
    names = {c.id: c.name for c in bible.characters if c.id in present and c.name in text}
    pairs = sorted({e.pair() for e in bible.edges if e.src in names and e.dst in names})
    result = []
    for src, dst in pairs:

        def terms(row: SeriesLine, src: str = src, dst: str = dst) -> str:
            edge = bible.effective_edge(src, dst, (volume, row[0], row[1]))
            if not edge or edge.status == "proposed" or (edge.source_volume or 0) > volume:
                return ""
            return f"{names[src]} → {names[dst]}: {edge.self_term} / {edge.other_term}"

        first = 1
        for rule, group in groupby(rows, terms):
            end = first + len(list(group)) - 1
            if rule:
                result.append(f"{first}-{end}: {rule}")
            first = end + 1
    return result


def _series_lines(side: tuple[Path, int], number: int, digest: str | None) -> list[SeriesLine]:
    folder, vid = side
    uri = (folder / "yomiflow.db").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        rows = db.execute(
            "SELECT c.ordinal,s.ordinal,s.source_hash,s.plain_text,t.text,t.model,t.flag "
            "FROM segment s JOIN volume v ON v.id=s.volume_id JOIN chapter c ON s.chapter_id=c.id "
            "LEFT JOIN translation t ON s.id=t.segment_id "
            "WHERE v.id=?1 AND v.ordinal=?2 AND v.archived_at IS NULL "
            "AND (?3 IS NULL OR v.source_sha256=?3) ORDER BY c.ordinal,s.ordinal",
            (vid, number, digest),
        ).fetchall()
    if not rows or any(
        not text or not _plain(text) or model == "echo" or flag in {"stale", "restart"}
        for _, _, _, _, text, model, flag in rows
    ):
        raise PackError("expected a finished non-echo volume in series order")
    return [(c, n, digest, _plain(src), _plain(text)) for c, n, digest, src, text, _, _ in rows]


def series(
    a: list[tuple[Path, int]],
    b: list[tuple[Path, int]],
    out: Path,
    seed: int,
    frozen: Path | None = None,
) -> int:
    """Five aligned volumes. Ten scored blocks and one control in every quarter."""
    if out.exists() or len(a) != 5 or len(b) != 5:
        raise PackError("expected new output folder and five volume pairs")
    # Sampling must not depend on either translation, including planted error availability.
    draw = random.Random(seed)
    rng = random.Random(seed + 1)
    drawn: list[Passage] = []
    manifest = json.loads((frozen / "manifest.json").read_bytes())["volumes"] if frozen else []
    if frozen and len(manifest) != 5:
        raise PackError("expected five frozen inputs")
    for volume, (left, right) in enumerate(zip(a, b, strict=True), 1):
        if (left[0] / "yomiflow.db").samefile(right[0] / "yomiflow.db"):
            raise PackError("separate databases required")
        notebook = None
        digest = None
        if frozen:
            entry = manifest[volume - 1]
            notebook = Bible.model_validate_json((frozen / f"{volume}.json").read_bytes())
            if entry["ordinal"] != volume or entry["notebook"] != notebook.digest():
                raise PackError("notebook mismatch")
            digest = entry["sha256"]
        x, y = _series_lines(left, volume, digest), _series_lines(right, volume, digest)
        if [r[:4] for r in x] != [r[:4] for r in y]:
            raise PackError("different sources")
        for q in range(4):
            start, end = q * len(x) // 4, (q + 1) * len(x) // 4
            blocks = [list(range(i, i + 20)) for i in range(start, end - 19, 20)]
            if len(blocks) < 11:
                raise PackError("insufficient passages for a quarter")
            chosen = draw.sample(blocks, 11)
            for index, block in enumerate(chosen):
                source = [x[i][3] for i in block]
                one, two = [x[i][4] for i in block], [y[i][4] for i in block]
                planted = rng.choice(SIDES)
                plants = None
                if index == 0:
                    if planted == "A":
                        one, plants = plant(source, one, rng)
                    else:
                        two, plants = plant(source, two, rng)
                    if not plants:
                        raise PackError("control has no error")
                drawn.append(
                    Passage(
                        number=0,
                        part=0,
                        volume=volume,
                        quarter=q + 1,
                        evidence=evidence(notebook, volume, [x[i] for i in block])
                        if notebook
                        else None,
                        first=rng.choice(SIDES),
                        source=source,
                        a=one,
                        b=two,
                        plants=plants,
                        planted_in=planted,
                    )
                )
    rng.shuffle(drawn)
    for i, p in enumerate(drawn):
        p.number = i + 1
        p.part = i // 5 + 1
    out.mkdir(mode=0o700, parents=True)
    _write_pack(out, drawn, drawn[-1].part)
    return 0


class Judged(BaseModel):
    """One judge's answer, put back to A and B."""

    errors: list[tuple[Side, Error]] = []
    better: dict[int, str] = {}
    misquoted: int = 0

    def heavy(self, numbers: set[int]) -> set[tuple[int, Side, int]]:
        return {
            (e.passage, side, e.line)
            for side, e in self.errors
            if e.passage in numbers and e.severity == "major"
        }


def read_judge(judge: int, files: list[Path], key: dict[int, Passage]) -> Judged:
    judged = Judged()
    for path in files:
        answer = Answer.model_validate_json(path.read_text(encoding="utf-8"))
        for number, shown in answer.better.items():
            p = key[int(number)]
            if p.volume is not None and p.number in judged.better:
                raise PackError("repeated passage")
            judged.better[p.number] = shown if shown == "=" else p.side(judge, shown)
        for e in answer.errors:
            passage = key.get(e.passage)
            side = passage.side(judge, e.side) if passage else "A"
            lines = passage.lines(side) if passage else []
            quote = " ".join(e.quote.split())
            line = " ".join(lines[e.line - 1].split()) if 1 <= e.line <= len(lines) else ""
            if quote and quote in line:
                judged.errors.append((side, e))
            else:
                judged.misquoted += 1
    missing = set(key) - set(judged.better)
    if missing:
        raise PackError(f"judge {judge} gave no answer for passages {sorted(missing)}")
    return judged


def interval(
    rows: list[tuple[float, float, int]], seed: int = 7, *, volumes: list[int] | None = None
) -> tuple[float, float]:
    """95% bootstrap interval of the difference B - A per 1000 words, drawing whole passages."""
    rng = random.Random(seed)
    strata: dict[int, list[tuple[float, float, int]]] = defaultdict(list)
    for n, row in zip(volumes if volumes is not None else [1] * len(rows), rows, strict=True):
        strata[n].append(row)
    got = []
    for _ in range(RESAMPLES):
        draw = [r for group in strata.values() for r in rng.choices(group, k=len(group))]
        got.append(1000 * sum(r[1] - r[0] for r in draw) / sum(r[2] for r in draw))
    got.sort()
    return got[int(RESAMPLES * 0.025)], got[int(RESAMPLES * 0.975) - 1]


def sign_test(a: int, b: int) -> float:
    """How often a fair coin gives a split at least this uneven (two-sided)."""
    n = a + b
    tail = sum(math.comb(n, k) for k in range(min(a, b) + 1)) / 2**n if n else 1.0
    return min(1.0, 2 * tail)


def score(out: Path, files: dict[int, list[Path]]) -> dict[str, object]:
    raw = json.loads((out / "key.json").read_text(encoding="utf-8"))
    key = {p.number: p for p in (Passage.model_validate(r) for r in raw)}
    real = [p for p in key.values() if p.plants is None]
    series_run = any(p.volume is not None for p in key.values())
    if series_run:
        stats = (path.stat() for paths in files.values() for path in paths)
        identities = [(meta.st_dev, meta.st_ino) for meta in stats]
        if len(identities) != len(set(identities)):
            raise PackError("each presentation order needs its own answers")
        strata = Counter((p.volume, p.quarter) for p in real)
        expected = {(n, q) for n in range(1, 6) for q in range(1, 5)}
        controls = Counter((p.volume, p.quarter) for p in key.values() if p.plants)
        if (
            set(files) != set(JUDGES)
            or len(key) != len(raw)
            or len(key) != 220
            or strata != {k: 10 for k in expected}
            or controls != {k: 1 for k in expected}
            or len({p.evidence is not None for p in key.values()}) != 1
            or any(
                not (len(p.source) == len(p.a) == len(p.b) == 20) or not p.words
                for p in key.values()
            )
        ):
            raise PackError("incomplete series or missing order")
    judged = {j: read_judge(j, paths, key) for j, paths in files.items()}
    numbers = {p.number for p in real}
    words = sum(p.words for p in real)
    by_line: dict[tuple[int, int, Side, int], float] = defaultdict(float)
    for j, one in judged.items():
        for side, e in one.errors:
            by_line[j, e.passage, side, e.line] += e.points
    points: dict[tuple[int, int, Side], float] = defaultdict(float)
    for (j, number, side, _), got in by_line.items():
        points[j, number, side] += min(got, LINE_MAX)

    def rate(judges: list[int], side: Side) -> float:
        total = sum(points[j, p.number, side] for j in judges for p in real)
        return round(1000 * total / len(judges) / words, 2)

    everyone = list(judged)
    rows = [
        (
            sum(points[j, p.number, "A"] for j in everyone) / len(everyone),
            sum(points[j, p.number, "B"] for j in everyone) / len(everyone),
            p.words,
        )
        for p in real
    ]
    volumes = [p.volume or 0 for p in real]
    low, high = interval(rows, volumes=volumes)
    counts: dict[Side, Counter[str]] = {
        side: Counter(
            name
            for one in judged.values()
            for s, e in one.errors
            if s == side and e.passage in numbers
            for name in (e.severity, e.kind)
        )
        for side in SIDES
    }
    votes = Counter(one.better[n] for one in judged.values() for n in numbers)
    result: dict[str, object] = {
        "passages": len(real),
        "source_words": words,
        "points_per_1000_words": {s: rate(everyone, s) for s in SIDES},
        "by_judge": {j: {s: rate([j], s) for s in SIDES} for j in everyone},
        "b_minus_a": round(rate(everyone, "B") - rate(everyone, "A"), 2),
        "b_minus_a_95": (round(low, 2), round(high, 2)),
        "errors": {
            side: {name: counts[side][name] for name in (*WEIGHTS, *KINDS)} for side in SIDES
        },
        "better": {s: votes[s] for s in ("A", "B", "=")},
        "better_p": round(sign_test(votes["A"], votes["B"]), 3),
        "misquoted": {j: one.misquoted for j, one in judged.items()},
    }
    # The judges themselves: which of the planted errors did they mark, at that line and side?
    planted = [(p, x) for p in key.values() for x in p.plants or []]
    marked = {j: {(e.passage, s, e.line) for s, e in one.errors} for j, one in judged.items()}
    missed = [
        (j, x.what)
        for j in everyone
        for p, x in planted
        if (p.number, p.planted_in, x.line) not in marked[j]
    ]
    result["planted_found"] = {
        j: f"{len(planted) - sum(m[0] == j for m in missed)}/{len(planted)}" for j in everyone
    }
    result["planted_missed"] = dict(Counter(what for _, what in missed))
    if len(judged) > 1:
        heavy = [one.heavy(numbers) for one in judged.values()]
        both, any_of = set.intersection(*heavy), set.union(*heavy)
        result["heavy_lines_both_judges"] = {s: sum(at[1] == s for at in both) for s in SIDES} | {
            "any": len(any_of)
        }
    if series_run:
        # The two directions are repeated measures on the same text. Never
        # double the sample size or compute a sign-test p-value on pooled votes.
        del result["better_p"]
        result["by_order"] = result.pop("by_judge")
        result["major_lines_by_order"] = result.pop("heavy_lines_both_judges")
        result["better_by_order"] = {
            j: dict(Counter(one.better[n] for n in numbers)) for j, one in judged.items()
        }
        del result["better"]
        result["b_minus_a_95"] = (low, high)
        result["upper_below_margin"] = high < 0.5
        result["mode"] = "evidence" if real[0].evidence is not None else "plain"
        result["passages_with_evidence"] = sum(bool(p.evidence) for p in real)
        result["b_minus_a"] = 1000 * sum(b - a for a, b, _ in rows) / words

        def group(selected: list[tuple[float, float, int]]) -> dict[str, float]:
            words = sum(w for _, _, w in selected)
            return {
                "passages": len(selected),
                "source_words": words,
                "b_minus_a": 1000 * sum(b - a for a, b, _ in selected) / words,
            }

        pairs = list(zip(real, rows, strict=True))
        result["by_volume"] = {
            n: group([row for p, row in pairs if p.volume == n]) for n in range(1, 6)
        }
        result["by_quarter"] = {
            q: group([row for p, row in pairs if p.quarter == q]) for q in range(1, 5)
        }
        result["by_volume_quarter"] = {
            n: {
                q: group([row for p, row in pairs if p.volume == n and p.quarter == q])
                for q in range(1, 5)
            }
            for n in range(1, 6)
        }
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pack")
    p.add_argument("--a", type=_side, required=True)
    p.add_argument("--b", type=_side, required=True)
    p.add_argument("--passages", type=int, default=20)
    p.add_argument("--lines", type=int, default=20, help="lines in a passage")
    p.add_argument("--controls", type=int, default=4, help="passages that test the judges")
    p.add_argument("--parts", type=int, default=2, help="files per judge")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("-o", "--out", type=Path, default=OUT)
    multi = sub.add_parser("series")
    multi.add_argument("--a", type=_side, nargs=5, required=True)
    multi.add_argument("--b", type=_side, nargs=5, required=True)
    multi.add_argument("--seed", type=int, default=7)
    multi.add_argument("--evidence", type=Path, metavar="FROZEN")
    multi.add_argument("-o", "--out", type=Path, required=True)
    s = sub.add_parser("score")
    s.add_argument("-o", "--out", type=Path, default=OUT)
    s.add_argument("--judge", nargs="+", action="append", required=True, metavar=("N", "FILE"))
    args = parser.parse_args(argv)
    if args.cmd == "pack":
        return pack(
            args.a,
            args.b,
            passages=args.passages,
            lines=args.lines,
            controls=args.controls,
            parts=args.parts,
            seed=args.seed,
            out=args.out,
        )
    try:
        if args.cmd == "series":
            return series(args.a, args.b, args.out, args.seed, args.evidence)
        files = {int(n): [Path(f) for f in paths] for n, *paths in args.judge}
        if len(files) != len(args.judge):
            raise PackError("duplicate order")
        result = score(args.out, files)
    except PackError as exc:
        print(f"cannot process {args.cmd}: {exc}", file=sys.stderr)
        return 2
    except (ValidationError, ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        print(f"cannot process {args.cmd}: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
