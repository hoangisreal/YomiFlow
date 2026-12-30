"""Benchmark: translate the same chapters with several model configs and compare.

Usage (real API calls cost money: the script refuses to run them without --yes):
    uv run python bench/run_bench.py data/golden/book-v1.epub --chapters 1 \
        --bible bench/bible-book.json \
        --config deepseek:deepseek-flash --config deepseek:deepseek-v4-pro \
        --config gemini:gemini-3.8-flash --yes
Dry run without keys: add --config echo:echo (and no --yes).

Outputs (gitignored, they contain book text): bench/out/report.md, bench/out/blind.html,
bench/out/<config>.json. Only the numeric table may be copied into docs/BENCHMARK.md.
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import random
import shutil
import sys
import time
from pathlib import Path

from yomiflow.content.bible.io import save_bible
from yomiflow.content.bible.model import Bible
from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.translate.engine import Translator
from yomiflow.infra.llm.keys import install_log_redaction
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.library.importing import import_epub

OUT = Path(__file__).parent / "out"


def run_config(
    epub: Path, chapters: list[int], bible: Bible | None, choice: ModelChoice
) -> dict[str, object]:
    name = f"{choice.provider}-{choice.model}".replace("/", "_")
    data = OUT / "state" / name
    shutil.rmtree(data, ignore_errors=True)
    # Base on config.toml so custom [providers] and their prices apply to the benchmark too, but
    # not its other models: a run that switched to one would be measured under the wrong name.
    settings = (
        Settings.load()
        .all_on(choice.provider, choice.model)
        .model_copy(update={"data_dir": data, "budget_usd": 1.0, "concurrency": 1})
    )
    settings.check_models()
    settings.ensure_dirs()
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="bench")
        vol = repo.get_volume(conn, vid)
        if bible is not None:
            save_bible(conn, vol.series_id, bible)
        chapter_ids = [c.id for c in repo.list_chapters(conn, vid) if c.ordinal in chapters]
    started = time.monotonic()
    translator: Translator = services.translator(settings, vid)
    stats = translator.translate_volume(vid, chapter_ids=chapter_ids)
    elapsed = time.monotonic() - started
    with open_db(settings.db_path) as conn:
        issues = run_qa(conn, vid)
        segs = [s for s in repo.list_segments(conn, volume_id=vid) if s.chapter_id in chapter_ids]
        trs = repo.get_translations(conn, [s.id for s in segs])
        cost = repo.volume_cost(conn, vid)
    src_chars = sum(len(s.plain_text) for s in segs)
    vi_chars = sum(len(t.text) for t in trs.values())
    result: dict[str, object] = {
        "config": f"{choice.provider}:{choice.model}",
        "segments": len(segs),
        "translated": len(trs),
        "failed": stats.segments_failed,
        "placeholder_issues": sum(1 for i in issues if i.code == "placeholder"),
        "pronoun_warnings": sum(1 for i in issues if i.code == "pronoun"),
        "length_ratio": round(vi_chars / src_chars, 3) if src_chars else 0,
        "input_tokens": cost.input_tokens,
        "output_tokens": cost.output_tokens,
        "token_expansion": round(cost.output_tokens / max(src_chars / 4, 1), 3),
        "cache_hit_ratio": round(cost.cache_hit_tokens / max(cost.input_tokens, 1), 3),
        "cost_usd": round(cost.cost_usd, 5),
        "seconds": round(elapsed, 1),
        "calls": cost.calls,
        "pairs": [[s.plain_text, trs[s.id].text if s.id in trs else ""] for s in segs],
    }
    (OUT / f"{name}.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return result


def write_report(results: list[dict[str, object]], seed: int) -> None:
    cols = [
        "config",
        "segments",
        "failed",
        "placeholder_issues",
        "pronoun_warnings",
        "length_ratio",
        "token_expansion",
        "cache_hit_ratio",
        "cost_usd",
        "seconds",
        "calls",
    ]
    lines = ["# Benchmark v0", "", "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    lines += ["| " + " | ".join(str(r[c]) for c in cols) + " |" for r in results]
    lines += [
        "",
        "Blind comparison: open blind.html, rank Best/Worst per paragraph; key in blind-key.json.",
    ]
    (OUT / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    rng = random.Random(seed)
    pairs = [r["pairs"] for r in results]
    n = min(len(p) for p in pairs)  # type: ignore[arg-type]
    picks = sorted(rng.sample(range(n), min(6, n)))
    key: dict[str, list[str]] = {}
    body = []
    for idx in picks:
        order = list(range(len(results)))
        rng.shuffle(order)
        key[str(idx)] = [str(results[o]["config"]) for o in order]
        src = pairs[0][idx][0]  # type: ignore[index]
        opts = "".join(
            f"<li><b>{chr(65 + k)}</b>. {html.escape(pairs[o][idx][1])}</li>"  # type: ignore[index]
            for k, o in enumerate(order)
        )
        body.append(
            f"<section><p class=src>{html.escape(src)}</p><ol>{opts}</ol>"
            "<p>Best: ___ Worst: ___</p></section>"
        )
    page = (
        "<!DOCTYPE html><meta charset=utf-8><title>Blind</title><style>body{max-width:800px;"
        "margin:2rem auto;font:16px/1.6 serif}.src{color:#555}ol{list-style:none;padding:0}"
        "section{border-bottom:1px solid #ccc;padding:1rem 0}</style>" + "".join(body)
    )
    (OUT / "blind.html").write_text(page, encoding="utf-8")
    (OUT / "blind-key.json").write_text(
        json.dumps(key, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("epub", type=Path)
    parser.add_argument("--chapters", type=int, nargs="+", default=[1])
    parser.add_argument(
        "--bible", type=Path, help="hand-written bible JSON (yomiflow.content.bible.model.Bible)"
    )
    parser.add_argument("--config", action="append", required=True, help="provider:model")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--yes", action="store_true", help="allow paid API calls")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    install_log_redaction()
    choices = [ModelChoice.parse(c) for c in args.config]
    if any(c.provider != "echo" for c in choices) and not args.yes:
        print(
            "refusing paid API calls without --yes (estimate first; budget cap is 1 USD per config)"
        )
        return 2
    bible = (
        Bible.model_validate_json(args.bible.read_text(encoding="utf-8")) if args.bible else None
    )
    OUT.mkdir(parents=True, exist_ok=True)
    results = [run_config(args.epub, args.chapters, bible, c) for c in choices]
    write_report(results, args.seed)
    print((OUT / "report.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
