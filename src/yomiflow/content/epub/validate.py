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


class EpubIssues(NamedTuple):
    structure: list[str]  # a reading app may refuse the book, or a chapter of it
    leaks: list[str]  # YomiFlow's own tags in the visible text: the book opens all the same


def validate_epub(path: str | os.PathLike[str]) -> list[str]:
    structure, leaks = check_epub(path)
    return [*structure, *leaks]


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
                return EpubIssues(["archive is empty"], [])
            first = infos[0]
            if first.filename != "mimetype":
                issues.append(f"first zip entry is {first.filename!r}, expected 'mimetype'")
            elif first.compress_type != zipfile.ZIP_STORED:
                issues.append("mimetype entry must be stored uncompressed")
            elif first.file_size != len(b"application/epub+zip") or (
                read_entry(zf, first) != b"application/epub+zip"
            ):
                issues.append("mimetype entry content is not 'application/epub+zip'")
            for info in infos:
                parts = info.filename.split("/")
                if info.filename.startswith("/") or ".." in parts:
                    issues.append(f"unsafe zip entry path: {info.filename!r}")
    except (zipfile.BadZipFile, OSError) as exc:
        return EpubIssues([f"cannot open zip: {exc}"], [])

    try:
        book = EpubBook.open(target)
    except EpubError as exc:
        issues.append(f"invalid EPUB container/OPF: {exc}")
        return EpubIssues(issues, leaks)

    spine = book.spine_documents()
    if not spine:
        issues.append("OPF spine has no readable XHTML documents")
    for item in spine:
        try:
            # Strict parse without recovery: ``parse_xml`` silently repairs broken XHTML.
            root = etree.fromstring(numeric_entities(book.read_bytes(item.path)), parser())
        except (EpubError, etree.XMLSyntaxError) as exc:
            issues.append(f"broken XML in {item.path}: {exc}")
            continue
        if m := _LEAKED_TAG.search(text_of(root)):
            leaks.append(f"leaked placeholder {m.group(0)!r} in {item.path}")
    return EpubIssues(issues, leaks)
