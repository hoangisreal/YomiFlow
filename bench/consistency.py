"""Does a translation keep who calls whom what, and its names, from the first page to the last?

    uv run python bench/consistency.py DATA_DIR:VID [DATA_DIR:VID …] [--against DATA_DIR:VID]

Reads finished volumes and calls no model. For each volume, and for each quarter of it:

- ``address``: of the spoken lines whose speaker and listener the notebook knows, how many have
  no detected violation. This does not establish correctness or even the presence of a pronoun.
  Intentional exceptions (anger, a joke) are counted apart;
- ``terms``: of the lines whose source holds a term of the notebook, how many hold its translation.

A share that falls from quarter to quarter, or from volume to volume, is lost context. With
``--against`` the last figures compare two notebooks, for example of a volume translated alone and
the same volume translated after the ones before it: how many pairs that speak in both volumes use
the same words, and how many shared terms have the same translation.

Speaker and listener are model annotations, not ground truth. With --sample N the shuffled
[segment id, speech number] list includes every alert and up to N other examples per stratum.
Only numbers are printed, no book text or per-item verdicts.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from yomiflow.content.bible.io import load_bible
from yomiflow.content.bible.model import Bible
from yomiflow.engines.qa.leftovers import plain
from yomiflow.engines.qa.line_checks import (
    active_glossary,
    address_check,
    called_words,
    spoken,
    unambiguous_notes,
    who_to_whom,
)
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db

QUARTERS = 4
Volume = tuple[Path, int]


@dataclass
class Share:
    kept: int = 0
    total: int = 0

    def add(self, kept: bool) -> None:
        self.kept += kept
        self.total += 1

    @property
    def percent(self) -> float | None:
        return round(100 * self.kept / self.total, 1) if self.total else None


@dataclass
class Report:
    volume: int
    lines: int
    translated: int
    on_purpose: int = 0
    speech: int = 0
    evidence: Counter[str] = field(default_factory=Counter)
    strata: dict[tuple[int, int], str] = field(default_factory=dict)
    address: list[Share] = field(default_factory=lambda: [Share() for _ in range(QUARTERS)])
    terms: list[Share] = field(default_factory=lambda: [Share() for _ in range(QUARTERS)])
    pairs: dict[tuple[str, str], str] = field(default_factory=dict)  # names → "tôi/cậu"
    glossary: dict[str, str] = field(default_factory=dict)  # terms met in the volume


def measure(conn: sqlite3.Connection, volume_id: int) -> Report:
    volume = repo.get_volume(conn, volume_id)
    bible: Bible = load_bible(conn, volume.series_id)
    chapters = {c.id: c.ordinal for c in repo.list_chapters(conn, volume_id)}
    segs = repo.list_segments(conn, volume_id=volume_id)
    ids = [s.id for s in segs]
    translations = repo.get_translations(conn, ids)
    speech: dict[int, list[str]] = {}
    for u in repo.list_utterances(conn, ids):
        if u.kind == "speech":
            speech.setdefault(u.segment_id, []).append(u.text)
    # The translator is given unconfirmed terms too, and nobody confirms any in automatic mode.
    terms = [g.model_copy(update={"status": "confirmed"}) for g in bible.glossary]
    glossary = active_glossary(bible.model_copy(update={"glossary": terms}))
    names = {c.id: c.name for c in bible.characters}
    report = Report(volume.ordinal, len(segs), len(translations))
    report.speech = sum(map(len, speech.values()))
    report.strata = {
        (sid, index): "unscored"
        for sid, lines in speech.items()
        for index in range(1, len(lines) + 1)
    }
    words: dict[tuple[str, str], Counter[str]] = {}
    for i, seg in enumerate(segs):
        if (tr := translations.get(seg.id)) is None:
            continue
        quarter = i * QUARTERS // len(segs)
        vi = plain(tr.text)
        for source, target in glossary.hits(seg.plain_text):
            report.terms[quarter].add(target.lower() in vi.lower())
            report.glossary[source.lower()] = target.lower()
        quotes, originals = spoken(vi), speech.get(seg.id, [])
        if not tr.notes or len(quotes) != len(originals):
            continue  # which quote is whose is unknown
        at = (volume.ordinal, chapters[seg.chapter_id], seg.ordinal)
        for note in unambiguous_notes(tr.notes):
            sides = who_to_whom(bible, note.speaker, note.addressee)
            if sides is None or not 1 <= note.utterance <= len(quotes):
                continue
            speaker, listener = sides
            if (edge := bible.effective_edge(speaker.id, listener, at)) is None:
                continue
            original = originals[note.utterance - 1] if volume.source_lang != "ja" else None
            also = called_words(bible, speaker.id, listener, at, original or "")
            said = quotes[note.utterance - 1]
            wrong, exception, swapped = address_check(said, edge, original, also, note.deviation)
            if exception:
                report.strata[seg.id, note.utterance] = "intentional"
                report.on_purpose += 1
                continue
            flagged = bool(wrong or swapped)
            report.address[quarter].add(not flagged)
            hits = sum(
                bool(re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", said, re.I))
                for term in (edge.self_term, edge.other_term)
                if term
            )
            group = "flagged" if flagged else ("neither", "one", "both")[hits]
            report.strata[seg.id, note.utterance] = group
            report.evidence[group] += 1
            pair = (speaker.name, names.get(listener, listener))
            words.setdefault(pair, Counter())[f"{edge.self_term}/{edge.other_term}".lower()] += 1
    report.pairs = {pair: used.most_common(1)[0][0] for pair, used in words.items()}
    return report


def whole(quarters: list[Share]) -> Share:
    return Share(sum(q.kept for q in quarters), sum(q.total for q in quarters))


def figures(report: Report, sample: int = 0) -> dict[str, object]:
    out: dict[str, object] = {
        "volume": report.volume,
        "lines": report.lines,
        "translated": report.translated,
    }
    for name, quarters in (("address", report.address), ("terms", report.terms)):
        all_of = whole(quarters)
        out[name] = {
            "percent": all_of.percent,
            "lines": all_of.total,
            "by_quarter": [q.percent for q in quarters],
        }
    out["evidence"] = {
        "speech": report.speech,
        "unscored": report.speech - report.on_purpose - whole(report.address).total,
        **{key: report.evidence[key] for key in ("flagged", "both", "one", "neither")},
    }
    out["on_purpose"] = report.on_purpose
    if sample:
        rng = random.Random(report.volume)
        selected = []
        for group in sorted(set(report.strata.values())):
            rows = sorted(key for key, kind in report.strata.items() if kind == group)
            selected.extend(
                rows if group == "flagged" else rng.sample(rows, min(sample, len(rows)))
            )
        rng.shuffle(selected)
        out["sample"] = selected
    return out


def compare(one: Report, other: Report) -> dict[str, object]:
    pairs = one.pairs.keys() & other.pairs.keys()
    terms = one.glossary.keys() & other.glossary.keys()
    return {
        "volumes": [one.volume, other.volume],
        "shared_pairs": len(pairs),
        "same_address": sum(one.pairs[p] == other.pairs[p] for p in pairs),
        "shared_terms": len(terms),
        "same_translation": sum(one.glossary[t] == other.glossary[t] for t in terms),
    }


def _volume(spec: str) -> Volume:
    data_dir, _, vid = spec.rpartition(":")
    if not data_dir or not vid.isdigit():
        raise argparse.ArgumentTypeError(f"expected DATA_DIR:VOLUME_ID, got {spec!r}")
    return Path(data_dir), int(vid)


def _read(spec: Volume) -> Report:
    with open_db(spec[0] / "yomiflow.db") as conn:
        return measure(conn, spec[1])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("volumes", type=_volume, nargs="+", metavar="DATA_DIR:VID")
    parser.add_argument("--against", type=_volume, help="compare the notebooks with this volume's")
    parser.add_argument("--sample", type=int, default=0, help="blind sample per stratum and volume")
    args = parser.parse_args(argv)
    if args.sample < 0:
        parser.error("--sample must be nonnegative")
    reports = [_read(v) for v in args.volumes]
    out: dict[str, object] = {"volumes": [figures(r, args.sample) for r in reports]}
    if args.against:
        other = _read(args.against)
        out["against"] = figures(other)
        out["compared"] = [compare(r, other) for r in reports]
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
