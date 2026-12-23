"""Blind A/B pack from two finished translations of the same book (ARCHITECTURE §6, no new calls).

    uv run python bench/blind_pack.py pack --a DATA_DIR:VID --b DATA_DIR:VID [--chapter N]
        [--limit 30] [--seed 7] [-o bench/out/blind]
    uv run python bench/blind_pack.py score -o bench/out/blind grader1.json grader2.json

``pack`` pairs segments by source hash, keeps only paragraphs whose Vietnamese differs, and
shows each as X/Y in a random order. It writes ``blind.html`` (for people), ``blind.txt`` (for
grader subagents: answer ``{"1": "X" | "Y" | "=", ...}``) and ``key.json`` (which side is A;
keep it away from graders). ``score`` maps the verdicts back to A/B and tallies them per grader.
Outputs hold book text: keep them in the gitignored ``bench/out/``.
"""

from __future__ import annotations

import argparse
import html
import json
import random
import sys
from pathlib import Path

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db

OUT = Path(__file__).parent / "out" / "blind"


def _side(spec: str) -> tuple[Path, int]:
    data_dir, _, vid = spec.rpartition(":")
    if not data_dir or not vid.isdigit():
        raise argparse.ArgumentTypeError(f"expected DATA_DIR:VOLUME_ID, got {spec!r}")
    return Path(data_dir), int(vid)


def _texts(data_dir: Path, vid: int, chapter: int | None) -> dict[str, tuple[str, str]]:
    """source_hash → (English, Vietnamese) in reading order; untranslated segments skipped."""
    with open_db(data_dir / "yomiflow.db") as conn:
        chapters = {c.id: c.ordinal for c in repo.list_chapters(conn, vid)}
        segs = [
            s
            for s in repo.list_segments(conn, volume_id=vid)
            if chapter is None or chapters.get(s.chapter_id) == chapter
        ]
        trs = repo.get_translations(conn, [s.id for s in segs])
    return {s.source_hash: (s.plain_text, trs[s.id].text) for s in segs if s.id in trs}


def pack(
    a: tuple[Path, int],
    b: tuple[Path, int],
    *,
    chapter: int | None,
    limit: int,
    seed: int,
    out: Path,
) -> int:
    left, right = _texts(*a, chapter), _texts(*b, chapter)
    differing = [h for h in left if h in right and left[h][1].strip() != right[h][1].strip()]
    rng = random.Random(seed)
    picks = (
        differing
        if len(differing) <= limit
        else sorted(rng.sample(differing, limit), key=differing.index)
    )
    key: dict[str, str] = {}  # item → which of X/Y is A
    html_items: list[str] = []
    text_items: list[str] = []
    for n, h in enumerate(picks, start=1):
        a_first = rng.random() < 0.5
        x, y = (left[h][1], right[h][1]) if a_first else (right[h][1], left[h][1])
        key[str(n)] = "X" if a_first else "Y"
        src = left[h][0]
        html_items.append(
            f"<section><h2>{n}</h2><p class=src>{html.escape(src)}</p>"
            f"<p><b>X</b> {html.escape(x)}</p><p><b>Y</b> {html.escape(y)}</p></section>"
        )
        text_items.append(f"## {n}\nEN: {src}\nX: {x}\nY: {y}\n")
    out.mkdir(parents=True, exist_ok=True)
    (out / "blind.html").write_text(
        "<!DOCTYPE html><meta charset=utf-8><title>Blind A/B</title><style>body{max-width:820px;"
        "margin:2rem auto;font:16px/1.6 serif}.src{color:#555}section{border-bottom:1px solid "
        "#ccc;padding:.5rem 0}</style>" + "".join(html_items),
        encoding="utf-8",
    )
    (out / "blind.txt").write_text(
        "Mỗi mục: một câu tiếng Anh và hai bản dịch X, Y. Chọn bản tự nhiên, đúng nghĩa, đúng "
        'xưng hô hơn; \'=\' nếu ngang nhau. Trả lời JSON {"1": "X", ...}.\n\n'
        + "\n".join(text_items),
        encoding="utf-8",
    )
    (out / "key.json").write_text(json.dumps(key, indent=1), encoding="utf-8")
    print(
        f"{len(picks)} differing paragraphs of {len(differing)} (shared: "
        f"{sum(1 for h in left if h in right)}) → {out}"
    )
    return 0


def tally(key: dict[str, str], verdicts: dict[str, str]) -> dict[str, int]:
    """Votes for A, B and ties; unknown items or answers are counted as 'invalid'."""
    counts = {"A": 0, "B": 0, "=": 0, "invalid": 0}
    for item, answer in verdicts.items():
        side = key.get(item)
        answer = answer.strip().upper()
        if side is None or answer not in {"X", "Y", "="}:
            counts["invalid"] += 1
        elif answer == "=":
            counts["="] += 1
        else:
            counts["A" if answer == side else "B"] += 1
    return counts


def score(out: Path, graders: list[Path]) -> int:
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    for path in graders:
        counts = tally(key, json.loads(path.read_text(encoding="utf-8")))
        print(
            f"{path.name}: A {counts['A']} · B {counts['B']} · = {counts['=']}"
            f" · invalid {counts['invalid']}"
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pack")
    p.add_argument("--a", type=_side, required=True)
    p.add_argument("--b", type=_side, required=True)
    p.add_argument("--chapter", type=int, help="chapter ordinal (default: whole volume)")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("-o", "--out", type=Path, default=OUT)
    s = sub.add_parser("score")
    s.add_argument("-o", "--out", type=Path, default=OUT)
    s.add_argument("graders", type=Path, nargs="+")
    args = parser.parse_args(argv)
    if args.cmd == "pack":
        return pack(
            args.a, args.b, chapter=args.chapter, limit=args.limit, seed=args.seed, out=args.out
        )
    return score(args.out, args.graders)


if __name__ == "__main__":
    sys.exit(main())
