"""Shared term sets: CSV files (``source,target,note``) in ``<data>/termsets/``.

A set is reused across series (school words, honorific-free titles, a fandom's place names).
Importing only *adds* entries the series does not have yet: the notebook's own choices win, so
importing twice or importing an older set never undoes a review (ADR-0014).
CSV rather than xlsx so no new dependency; spreadsheets open and save it as is.
"""

from __future__ import annotations

import csv
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from yomiflow.content.bible.model import KEEP_CATEGORY, Bible, GlossaryEntry
from yomiflow.shared.errors import coded

DIR_NAME = "termsets"
FIELDS = ("source", "target", "note")
# A fourth column when a term has names in another language, joined by this.
ALIASES, NAME_SEP = "aliases", " | "
# And one more when a phrase stays as it is in the source, which no other category tells.
CATEGORY = "category"
MAX_BYTES = 2_000_000  # a term list, not a book: refuse anything bigger before parsing
_NAME = re.compile(r"[\w][\w .-]{0,63}")
_FORMULA_START = frozenset("=+-@")
# Device names Windows maps to hardware whatever the extension ("NUL.csv" writes nothing).
_WINDOWS_DEVICES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"{p}{n}" for p in ("COM", "LPT") for n in [*"123456789", "¹", "²", "³"]}
)


class TermsetError(ValueError):
    """Bad set name, missing file or malformed CSV; the message is shown to the user."""


@dataclass(frozen=True)
class TermsetInfo:
    name: str
    entries: int


@dataclass(frozen=True)
class MergeResult:
    added: list[str]  # sources added to the glossary
    skipped: list[str]  # already in the glossary (kept as the notebook has them)


def termset_dir(data_dir: Path) -> Path:
    return data_dir / DIR_NAME


def valid_name(name: str) -> bool:
    """A file stem safe on every OS: plain words (no separators, no leading/trailing dot) and
    not a Windows device name. Shared by term sets and style presets."""
    return (
        bool(_NAME.fullmatch(name))
        and not name.endswith(".")
        and name.split(".")[0].strip().upper() not in _WINDOWS_DEVICES
    )


def termset_path(data_dir: Path, name: str) -> Path:
    """``<data>/termsets/<name>.csv``; names are plain words so a path cannot escape the dir."""
    name = name.removesuffix(".csv").strip()
    if not valid_name(name):
        raise coded(
            TermsetError(f"tên bộ thuật ngữ không hợp lệ: {name!r} (chữ, số, cách, - _ .)"),
            "termset_bad_name",
            name=name,
        )
    return termset_dir(data_dir) / f"{name}.csv"


def _nfc(text: str) -> str:
    text = unicodedata.normalize("NFC", text.strip())
    # Undo the export guard below: "'=x" was written for a spreadsheet, the term is "=x".
    return text[1:] if text[:1] == "'" and text[1:2] in _FORMULA_START else text


def _cell(text: str) -> str:
    """Spreadsheets run a cell starting with = + - @ as a formula: export it quoted."""
    return "'" + text if text[:1] in _FORMULA_START else text


def read_termset(path: Path) -> list[GlossaryEntry]:
    if not path.is_file():
        raise coded(
            TermsetError(f"không có bộ thuật ngữ {path.stem!r}"), "termset_missing", name=path.stem
        )
    if path.stat().st_size > MAX_BYTES:
        raise coded(
            TermsetError(f"{path.name} quá lớn (> {MAX_BYTES // 1_000_000} MB)"),
            "termset_too_large",
            file=path.name,
            mb=MAX_BYTES // 1_000_000,
        )
    out: list[GlossaryEntry] = []
    seen: set[str] = set()
    line = 0
    try:
        # utf-8-sig: Excel writes a BOM in front of the header.
        with path.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            header = [h.strip().lower() for h in reader.fieldnames or []]
            if "source" not in header or "target" not in header:
                raise coded(
                    TermsetError(
                        f"{path.name}: dòng đầu phải có cột source,target (note tùy chọn)"
                    ),
                    "termset_bad_header",
                    file=path.name,
                )
            reader.fieldnames = header
            for row in reader:
                line = reader.line_num
                source = _nfc(row.get("source") or "")
                if not source or source.casefold() in seen:
                    continue
                seen.add(source.casefold())
                kept = (row.get(CATEGORY) or "").strip() == KEEP_CATEGORY
                out.append(
                    GlossaryEntry(
                        source=source,
                        target=_nfc(row.get("target") or ""),
                        note=_nfc(row.get("note") or ""),
                        aliases=[
                            name
                            for part in (row.get(ALIASES) or "").split(NAME_SEP)
                            if (name := _nfc(part)) and name.casefold() != source.casefold()
                        ],
                        category=KEEP_CATEGORY if kept else "term",
                        status="confirmed",  # the user wrote it: QA holds translations to it
                    )
                )
    except UnicodeDecodeError:
        raise coded(
            TermsetError(f"{path.name} không phải UTF-8: trong Excel chọn lưu “CSV UTF-8”"),
            "termset_not_utf8",
            file=path.name,
        ) from None
    except csv.Error as err:
        raise coded(
            TermsetError(f"{path.name}: CSV hỏng ở dòng {line + 1}: {err}"),
            "termset_bad_csv",
            file=path.name,
            line=line + 1,
            reason=str(err),
        ) from None
    return out


def write_termset(path: Path, entries: list[GlossaryEntry]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        named = any(e.aliases for e in entries)
        kept = any(e.category == KEEP_CATEGORY for e in entries)
        writer.writerow([*FIELDS, *([ALIASES] if named else []), *([CATEGORY] if kept else [])])
        for e in entries:
            cells = [e.source, e.target, e.note, *([NAME_SEP.join(e.aliases)] if named else [])]
            if kept:
                cells.append(KEEP_CATEGORY if e.category == KEEP_CATEGORY else "")
            writer.writerow([_cell(c) for c in cells])
    tmp.replace(path)  # a crash mid-write leaves the old set, not half a file


def list_termsets(data_dir: Path) -> list[TermsetInfo]:
    out: list[TermsetInfo] = []
    folder = termset_dir(data_dir)
    if not folder.is_dir():
        return out
    for path in sorted(folder.glob("*.csv")):
        try:
            out.append(TermsetInfo(path.stem, len(read_termset(path))))
        except TermsetError:
            out.append(TermsetInfo(path.stem, -1))  # listed so the user sees it is broken
    return out


def merge_terms(bible: Bible, entries: list[GlossaryEntry]) -> MergeResult:
    """Append entries the glossary has under none of their names; never overwrite."""
    have = {n.strip().casefold() for g in bible.glossary for n in g.names()}
    added: list[str] = []
    skipped: list[str] = []
    for e in entries:
        names = {n.casefold() for n in e.names()}
        if names & have:
            skipped.append(e.source)
            continue
        have |= names
        bible.glossary.append(e.model_copy())
        added.append(e.source)
    return MergeResult(added, skipped)
