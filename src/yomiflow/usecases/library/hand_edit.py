"""Checks on a line a person typed, before it is stored."""

from __future__ import annotations

from yomiflow.content.segment.placeholder import (
    PlaceholderError,
    skeleton_from_text,
)
from yomiflow.shared.errors import coded


class HandEditError(ValueError):
    """A hand edit that could not be printed: empty, or its placeholder tags are broken."""


def check_hand_edit(source_text: str, translated: str) -> None:
    """Refuse a hand edit the export could not apply, naming the tags to put right."""
    from yomiflow.content.segment.placeholder import validate

    if not translated.strip():
        raise coded(HandEditError("bản dịch trống"), "translation_empty")
    try:
        validate(skeleton_from_text(source_text), translated)
    except PlaceholderError as exc:
        tags = ", ".join(exc.tags)
        if exc.only_missing:
            raise coded(
                HandEditError(f"thiếu thẻ {tags}: chép lại từ câu gốc vào đúng chỗ"),
                "tags_missing",
                tags=tags,
            ) from exc
        raise coded(
            HandEditError(
                f"thẻ {tags} chưa đúng: mỗi thẻ của câu gốc phải có đúng một lần, viết và lồng"
                " nhau như câu gốc"
            ),
            "tags_wrong",
            tags=tags,
        ) from exc


def preview_apply(source_text: str, translated: str) -> str | None:
    """What :func:`check_hand_edit` would refuse, or None when the edit is valid."""
    try:
        check_hand_edit(source_text, translated)
    except HandEditError as exc:
        return str(exc)
    return None
