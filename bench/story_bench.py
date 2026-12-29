"""Measure the steps on the stories in ``bench/stories/``: what each reasoning level costs, and
how many planted errors the AI review finds.

The stories were written for this project, with errors planted in a copy of their translation, so
both they and what a model answers may be shown to anyone.

Usage (a model that costs money or quota needs --yes; every run has its own budget):
    uv run python bench/story_bench.py tokens --yes \
        --config agy:gemini-helium-low --config agy:gemini-helium-high
    uv run python bench/story_bench.py tokens --yes --config deepseek:deepseek-flash@medium
    uv run python bench/story_bench.py review --yes --config agy:gemini-helium-medium
Offline: --config echo:echo (and no --yes).

Outputs (gitignored): bench/out/stories/.
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import re
import shutil
import sqlite3
import sys
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast, get_args

from yomiflow.content.bible.io import save_bible
from yomiflow.content.bible.model import Bible, Character, Edge, GlossaryEntry
from yomiflow.engines.translate.reading import ReadFinding, read_volume
from yomiflow.infra.llm.keys import install_log_redaction
from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings, StepEffort
from yomiflow.usecases.library.importing import import_epub
from yomiflow.usecases.services.review import read_cap
from yomiflow.usecases.services.runners import RetryNotice, make_runner, volume_budget

STORIES = Path(__file__).parent / "stories"
OUT = Path(__file__).parent / "out" / "stories"
BREAK = "***"
ErrorSet = Literal[0, 1, 2]  # 0: the clean translation

_PLANTED = re.compile(r"!([12])([Mm]) (meaning|address|term|style): (.+)")


# ---------------------------------------------------------------- stories
@dataclass(frozen=True, slots=True)
class Planted:
    major: bool
    kind: str
    text: str


@dataclass(frozen=True, slots=True)
class Line:
    source: str
    text: str
    planted: dict[int, Planted] = field(default_factory=dict)

    def shown(self, errors: ErrorSet) -> str:
        wrong = self.planted.get(errors)
        return wrong.text if wrong else self.text


@dataclass(slots=True)
class Chapter:
    title: Line
    scenes: list[list[Line]]

    def lines(self) -> Iterator[Line]:
        yield self.title
        for scene in self.scenes:
            yield from scene


@dataclass(slots=True)
class Story:
    name: str
    title: str
    lang: Literal["en", "ja"]
    bible: Bible
    chapters: list[Chapter]

    def lines(self) -> Iterator[Line]:
        for chapter in self.chapters:
            yield from chapter.lines()


def _bible(head: dict[str, Any]) -> Bible:
    edges = [
        Edge(src=src, dst=dst, self_term=me, other_term=you, status="confirmed")
        for src, dst, me, you in head["edges"]
    ]
    return Bible(
        series=head["title"],
        characters=[Character(status="confirmed", **c) for c in head["characters"]],
        edges=edges,
        glossary=[
            GlossaryEntry(source=src, target=vi, status="confirmed") for src, vi in head["glossary"]
        ],
    )


def read_story(path: Path) -> Story:
    """JSON notebook, then ``# title | Vietnamese title``, ``S:`` source, ``V:`` translation and
    below it the wrong versions: ``!<set><M major, m minor> <kind>: <wrong translation>``."""
    raw = path.read_text(encoding="utf-8")
    head, end = json.JSONDecoder().raw_decode(raw)
    chapters: list[Chapter] = []
    source: str | None = None
    for number, row in enumerate(raw[end:].splitlines(), start=raw[:end].count("\n") + 1):
        where = f"{path.name}:{number}"
        if not row.strip():
            continue
        if row.startswith("# "):
            title, _, title_vi = row[2:].partition(" | ")
            chapters.append(Chapter(Line(title, title_vi), [[]]))
        elif row == BREAK:
            chapters[-1].scenes.append([])
        elif row.startswith("S: ") and source is None:
            source = row[3:]
        elif row.startswith("V: ") and source is not None:
            chapters[-1].scenes[-1].append(Line(source, row[3:]))
            source = None
        elif (match := _PLANTED.fullmatch(row)) and source is None:
            line = chapters[-1].scenes[-1][-1]
            errors = int(match[1])
            if errors in line.planted or match[4] == line.text:
                raise ValueError(f"{where}: planted twice in one set, or not wrong at all")
            line.planted[errors] = Planted(match[2] == "M", match[3], match[4])
        else:
            raise ValueError(f"{where}: cannot read {row[:60]!r}")
    if source is not None:
        raise ValueError(f"{path.name}: the last source line has no translation")
    return Story(path.stem, head["title"], head["lang"], _bible(head), chapters)


# ---------------------------------------------------------------- the story as a book
_XHTML = (
    '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
    '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
    'xml:lang="{lang}" lang="{lang}"><head><title>{title}</title></head>\n'
    "<body>\n{body}\n</body></html>\n"
)
_CONTAINER = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<container version="1.0" '
    'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
    '<rootfile full-path="content.opf" media-type="application/oebps-package+xml"/>'
    "</rootfiles></container>\n"
)


def write_epub(story: Story, path: Path) -> Path:
    esc = html.escape
    names = [f"c{i}.xhtml" for i in range(1, len(story.chapters) + 1)]
    items = "".join(
        f'<item id="c{i}" href="{name}" media-type="application/xhtml+xml"/>'
        for i, name in enumerate(names, start=1)
    )
    refs = "".join(f'<itemref idref="c{i}"/>' for i in range(1, len(names) + 1))
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f'<dc:identifier id="id">yomiflow-bench-{story.name}</dc:identifier>'
        f"<dc:title>{esc(story.title)}</dc:title><dc:language>{story.lang}</dc:language>"
        '<meta property="dcterms:modified">2026-01-01T00:00:00Z</meta></metadata>'
        '<manifest><item id="nav" href="nav.xhtml" properties="nav" '
        f'media-type="application/xhtml+xml"/>{items}</manifest><spine>{refs}</spine></package>\n'
    )
    toc = "".join(
        f'<li><a href="{name}">{esc(ch.title.source)}</a></li>'
        for name, ch in zip(names, story.chapters, strict=True)
    )
    nav = f'<nav epub:type="toc"><ol>{toc}</ol></nav>'
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as book:
        # OCF: mimetype must be the first entry and stored uncompressed.
        book.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        book.writestr("META-INF/container.xml", _CONTAINER)
        book.writestr("content.opf", opf)
        page = _XHTML.format(lang=story.lang, title=esc(story.title), body=nav)
        book.writestr("nav.xhtml", page)
        for name, ch in zip(names, story.chapters, strict=True):
            scenes = (
                "\n".join(f"<p>{esc(line.source, quote=False)}</p>" for line in scene)
                for scene in ch.scenes
            )
            body = f"<h1>{esc(ch.title.source)}</h1>\n" + "\n<hr/>\n".join(scenes)
            page = _XHTML.format(lang=story.lang, title=esc(ch.title.source), body=body)
            book.writestr(name, page)
    return path


def import_story(settings: Settings, story: Story) -> int:
    settings.ensure_dirs()
    book = write_epub(story, settings.data_dir / f"{story.name}.epub")
    with open_db(settings.db_path) as conn:
        return import_epub(
            conn, book, books_dir=settings.books_dir, series=story.name, source_lang=story.lang
        )


def segments_of(
    conn: sqlite3.Connection, volume_id: int, story: Story
) -> list[tuple[repo.SegmentRow, Line]]:
    """Each stored segment with the line it came from; fails when the import changed one."""
    pairs = list(zip(repo.list_segments(conn, volume_id=volume_id), story.lines(), strict=True))
    for seg, line in pairs:
        if seg.plain_text != line.source:
            raise ValueError(f"{story.name}: {line.source!r} was stored as {seg.plain_text!r}")
    return pairs


def import_translated(settings: Settings, story: Story, errors: ErrorSet) -> int:
    """The story with its own notebook and translation, wrong where ``errors`` plants one."""
    volume_id = import_story(settings, story)
    with open_db(settings.db_path) as conn:
        pairs = segments_of(conn, volume_id, story)
        save_bible(conn, repo.get_volume(conn, volume_id).series_id, story.bible)
        repo.approve_bible(conn, volume_id)
        with transaction(conn):
            for seg, line in pairs:
                repo.write_machine_translation(
                    conn,
                    segment_id=seg.id,
                    text=line.shown(errors),
                    origin="llm",
                    model="bench",
                    cache_key=None,
                )
    return volume_id


# ---------------------------------------------------------------- tokens per step
@dataclass(frozen=True, slots=True)
class Config:
    choice: ModelChoice
    effort: Thinking

    @classmethod
    def parse(cls, spec: str) -> Config:
        """``provider:model`` or ``provider:model@level``; agy names its level in the model."""
        model, at, level = spec.rpartition("@")
        if at and level in get_args(Thinking):
            return cls(ModelChoice.parse(model), cast("Thinking", level))
        tail = spec.rpartition("-")[2]
        named = tail if tail in get_args(Thinking) else "off"
        return cls(ModelChoice.parse(spec), cast("Thinking", named))

    @property
    def name(self) -> str:
        return re.sub(r"[^\w.-]+", "_", f"{self.choice}@{self.effort}")

    def settings(self, base: Settings, data_dir: Path, budget_usd: float) -> Settings:
        level = self.effort
        effort = StepEffort(
            translate=level, prescan_map=level, prescan_reduce=level, refine=level, review=level
        )
        return base.all_on(self.choice.provider, self.choice.model).model_copy(
            update={"data_dir": data_dir, "budget_usd": budget_usd, "effort": effort}
        )


@dataclass(slots=True)
class StepTokens:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    seconds: float = 0.0


def run_story(settings: Settings, story: Story) -> int:
    """Read ahead, translate, edit, AI review: each once, as the app runs them."""
    volume_id = import_story(settings, story)
    services.prescan(settings, volume_id)
    services.approve_bible(settings, volume_id)
    services.translate(settings, volume_id)
    services.refine(settings, volume_id)
    services.auto_review(settings, volume_id, run_editor=False)
    return volume_id


def step_tokens(db_path: Path) -> dict[str, StepTokens]:
    steps: dict[str, StepTokens] = defaultdict(StepTokens)
    with open_db(db_path) as conn:
        rows = conn.execute(
            "SELECT purpose, COUNT(*), SUM(input_tokens), SUM(output_tokens), "
            "SUM(reasoning_tokens), SUM(latency_ms) FROM llm_call GROUP BY purpose"
        ).fetchall()
    for purpose, calls, given, output, reasoning, ms in rows:
        steps[str(purpose)] = StepTokens(
            int(calls), int(given or 0), int(output or 0), int(reasoning or 0), (ms or 0) / 1000
        )
    return dict(steps)


def add_up(parts: list[dict[str, StepTokens]]) -> dict[str, StepTokens]:
    total: dict[str, StepTokens] = defaultdict(StepTokens)
    for part in parts:
        for purpose, step in part.items():
            into = total[purpose]
            into.calls += step.calls
            into.input_tokens += step.input_tokens
            into.output_tokens += step.output_tokens
            into.reasoning_tokens += step.reasoning_tokens
            into.seconds += step.seconds
    return dict(total)


def tokens_table(results: dict[str, dict[str, StepTokens]]) -> str:
    """``x answer``: reasoning tokens for each token of the answer itself."""
    lines = [
        "| Model | Step | Calls | Input | Output | Reasoning | x answer | Seconds |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, steps in results.items():
        for purpose, s in sorted(steps.items()):
            answer = max(s.output_tokens - s.reasoning_tokens, 1)
            lines.append(
                f"| `{name}` | `{purpose}` | {s.calls} | {s.input_tokens:,} | "
                f"{s.output_tokens:,} | {s.reasoning_tokens:,} | "
                f"{s.reasoning_tokens / answer:.2f} | {s.seconds:.0f} |"
            )
    return "\n".join(lines) + "\n"


def tokens(
    base: Settings, stories: list[Story], configs: list[Config], budget_usd: float
) -> dict[str, dict[str, StepTokens]]:
    results: dict[str, dict[str, StepTokens]] = {}
    for config in configs:
        parts: list[dict[str, StepTokens]] = []
        for story in stories:
            data = OUT / "tokens" / config.name / story.name
            shutil.rmtree(data, ignore_errors=True)
            settings = config.settings(base, data, budget_usd)
            run_story(settings, story)
            parts.append(step_tokens(settings.db_path))
        results[config.name] = add_up(parts)
        print(tokens_table({config.name: results[config.name]}), flush=True)
    return results


# ---------------------------------------------------------------- errors found by the review
@dataclass(slots=True)
class Found:
    """Lines, not findings: two findings on one line count once."""

    major: int = 0
    major_found: int = 0
    minor: int = 0
    minor_found: int = 0
    clean: int = 0
    false_alarms: int = 0
    false_majors: int = 0  # false alarms the model called major
    unread: int = 0
    dropped: int = 0  # findings whose quote is not in the line
    notes: list[str] = field(default_factory=list)  # what was missed or wrongly reported

    def add(self, other: Found) -> None:
        for name in self.__dataclass_fields__:
            setattr(self, name, getattr(self, name) + getattr(other, name))


def judge(
    pairs: list[tuple[repo.SegmentRow, Line]], findings: list[ReadFinding], errors: ErrorSet
) -> Found:
    by_segment: dict[int, list[ReadFinding]] = defaultdict(list)
    for finding in findings:
        by_segment[finding.segment_id].append(finding)
    found = Found()
    for seg, line in pairs:
        wrong = line.planted.get(errors)
        hits = by_segment.get(seg.id, [])
        # A remark about style is no sign that a wrong meaning was seen.
        seen = [h for h in hits if h.kind != "style" or (wrong and wrong.kind == "style")]
        said = " / ".join(f"{h.severity} {h.kind} “{h.quote}”: {h.reason}" for h in hits)
        if wrong is None:
            found.clean += 1
            if hits:
                found.false_alarms += 1
                found.false_majors += any(h.severity == "major" for h in hits)
                found.notes.append(f"FALSE [{seg.ordinal}] {line.source} | {line.text} << {said}")
            continue
        level = "major" if wrong.major else "minor"
        setattr(found, level, getattr(found, level) + 1)
        if seen:
            setattr(found, f"{level}_found", getattr(found, f"{level}_found") + 1)
        else:
            found.notes.append(f"MISSED {level} {wrong.kind} [{seg.ordinal}] {wrong.text}")
    return found


def read_story_volume(settings: Settings, story: Story, errors: ErrorSet) -> Found:
    volume_id = import_translated(settings, story, errors)
    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
        pairs = segments_of(conn, volume_id, story)
    choice = services.review_model(settings)
    level = settings.effort.review or "off"
    result = read_volume(
        settings.db_path,
        make_runner(
            choice, settings, volume_id, budget, RetryNotice(None), cancel=None, thinking=level
        ),
        choice.model,
        volume_id,
        thinking=level,
        max_output_tokens=read_cap(settings, level),
        concurrency=settings.concurrency,
    )
    found = judge(pairs, result.findings, errors)
    found.unread = result.lines_total - result.lines_read
    found.dropped = result.dropped
    return found


def _share(part: int, whole: int) -> str:
    return f"{part}/{whole} ({100 * part / whole:.0f}%)" if whole else "-"


def review_table(results: dict[str, Found]) -> str:
    lines = [
        "| Model | Major found | Minor found | False alarms per 100 clean lines | "
        "of them major | Unread | Dropped |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, f in results.items():
        per = 100 / max(f.clean, 1)
        lines.append(
            f"| `{name}` | {_share(f.major_found, f.major)} | {_share(f.minor_found, f.minor)} | "
            f"{f.false_alarms * per:.1f} ({f.false_alarms} of {f.clean}) | "
            f"{f.false_majors * per:.1f} | {f.unread} | {f.dropped} |"
        )
    return "\n".join(lines) + "\n"


def review(
    base: Settings, stories: list[Story], configs: list[Config], budget_usd: float
) -> dict[str, Found]:
    """Each story three times: clean, and with each set of planted errors."""
    results: dict[str, Found] = {}
    for config in configs:
        total = Found()
        sets: tuple[ErrorSet, ...] = (0, 1, 2)
        for story in stories:
            for errors in sets:
                data = OUT / "review" / config.name / f"{story.name}-{errors}"
                shutil.rmtree(data, ignore_errors=True)
                found = read_story_volume(config.settings(base, data, budget_usd), story, errors)
                found.notes = [f"{story.name}-{errors} {n}" for n in found.notes]
                total.add(found)
            print(review_table({f"{config.name} +{story.name}": total}), flush=True)
        results[config.name] = total
        notes = OUT / "review" / config.name / "notes.txt"
        notes.write_text("\n".join(total.notes) + "\n", encoding="utf-8")
    return results


# ---------------------------------------------------------------- command line
def load_stories(names: list[str] | None) -> list[Story]:
    paths = [STORIES / f"{n}.txt" for n in names] if names else sorted(STORIES.glob("*.txt"))
    return [read_story(p) for p in paths]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=["tokens", "review"])
    parser.add_argument("--config", action="append", required=True, help="provider:model[@level]")
    parser.add_argument("--story", action="append", help="file name without .txt (default: all)")
    parser.add_argument(
        "--budget",
        type=float,
        default=0.5,
        help="USD per run: tokens makes one for each story and model, review three",
    )
    parser.add_argument("--yes", action="store_true", help="allow calls that cost money or quota")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    install_log_redaction()
    configs = [Config.parse(spec) for spec in args.config]
    if any(c.choice.provider != "echo" for c in configs) and not args.yes:
        print("refusing calls that cost money or quota without --yes")
        return 2
    base, stories = Settings.load(), load_stories(args.story)
    if args.command == "tokens":
        table = tokens_table(tokens(base, stories, configs, args.budget))
    else:
        table = review_table(review(base, stories, configs, args.budget))
    (OUT / f"{args.command}.md").write_text(table, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
