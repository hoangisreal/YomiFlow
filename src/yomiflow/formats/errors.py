"""Typed errors of the format layer; the CLI maps them to exit code 7 (bad input format)."""

from __future__ import annotations


class FormatError(Exception):
    """The input file cannot be turned into an EPUB."""


class EncodingError(FormatError):
    """The text's encoding cannot be told with confidence; pass an explicit encoding."""


class UnsupportedFormatError(FormatError):
    """A format YomiFlow does not read (or needs Calibre for, and Calibre is missing)."""


class DrmError(FormatError):
    """The book is DRM-protected; YomiFlow does not remove DRM."""
