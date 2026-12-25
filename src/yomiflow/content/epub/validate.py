"""Checks of a written EPUB, before the user gets it."""

from __future__ import annotations

import os
import re
import zipfile
from pathlib import Path
from typing import NamedTuple

from lxml import etree

from yomiflow.content.epub.archive import read_entry
from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.errors import EpubError
from yomiflow.content.epub.markup import numeric_entities, parser, text_of

_LEAKED_TAG = re.compile(r"<\s*/?\s*t\d+\s*/?\s*>")


class Fault(NamedTuple):
    place: str  # the document, or the part of the archive
    text: str  # changes with every rewrite of the document: it has line and column numbers


class EpubIssues(NamedTuple):
    structure: list[Fault]  # a reading app may refuse the book, or a chapter of it
    leaks: list[str]  # YomiFlow's own tags in the visible text: the book opens all the same


def validate_epub(path: str | os.PathLike[str]) -> list[str]:
    structure, leaks = check_epub(path)
    return [*(f.text for f in structure), *leaks]


def check_epub(path: str | os.PathLike[str]) -> EpubIssues:
    """Post-build structural validation of a written EPUB archive (Trucheman pattern).

    Runs without external tools: checks OCF ``mimetype`` placement/compression, path safety,
    container/OPF parsing, strict XML well-formedness of every spine document, and that no
    YomiFlow placeholder tag (``<tN>``) leaked into visible text.
    """
    target = Path(path)
    issues, leaks = EpubIssues([], [])
    try:
        with zipfile.ZipFile(target) as zf:
            infos = zf.infolist()
            if not infos:
                return EpubIssues([Fault("zip", "archive is empty")], [])
            first = infos[0]
            if first.filename != "mimetype":
                text = f"first zip entry is {first.filename!r}, expected 'mimetype'"
                issues.append(Fault("mimetype", text))
            elif first.compress_type != zipfile.ZIP_STORED:
                issues.append(Fault("mimetype", "mimetype entry must be stored uncompressed"))
            elif first.file_size != len(b"application/epub+zip") or (
                read_entry(zf, first) != b"application/epub+zip"
            ):
                text = "mimetype entry content is not 'application/epub+zip'"
                issues.append(Fault("mimetype", text))
            for info in infos:
                parts = info.filename.split("/")
                if info.filename.startswith("/") or ".." in parts:
                    text = f"unsafe zip entry path: {info.filename!r}"
                    issues.append(Fault(info.filename, text))
    except (zipfile.BadZipFile, OSError) as exc:
        return EpubIssues([Fault("zip", f"cannot open zip: {exc}")], [])

    try:
        book = EpubBook.open(target)
    except EpubError as exc:
        issues.append(Fault("container", f"invalid EPUB container/OPF: {exc}"))
        return EpubIssues(issues, leaks)

    spine = book.spine_documents()
    if not spine:
        issues.append(Fault("spine", "OPF spine has no readable XHTML documents"))
    for item in spine:
        try:
            # Strict parse without recovery: ``parse_xml`` silently repairs broken XHTML.
            root = etree.fromstring(numeric_entities(book.read_bytes(item.path)), parser())
        except (EpubError, etree.XMLSyntaxError) as exc:
            issues.append(Fault(item.path, f"broken XML in {item.path}: {exc}"))
            continue
        if m := _LEAKED_TAG.search(text_of(root)):
            leaks.append(f"leaked placeholder {m.group(0)!r} in {item.path}")
    return EpubIssues(issues, leaks)
