"""A file that cannot be read as an EPUB."""

from __future__ import annotations


class EpubError(Exception):
    """The file is not a readable EPUB (bad zip, missing container/OPF, broken XML)."""
