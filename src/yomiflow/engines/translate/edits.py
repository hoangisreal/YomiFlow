"""What a corrected line must pass before it replaces the one in the book."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from yomiflow.content.bible.model import Bible
from yomiflow.engines.lines import check_line
from yomiflow.engines.qa import line_checks
from yomiflow.engines.translate import rules
from yomiflow.engines.translate.parse import (
    SHORT,
    length_problem,
    plain_len,
    polish,
    refine_problem,
)
from yomiflow.infra.store import repo

SHORT_EDIT_RATIO = 0.85


def as_long_as_before(old: str, new: str) -> bool:
    """A line that looks short for its source is often just terse and was accepted that way: a
    correction may be as short, but not lose much of the text it replaces."""
    return plain_len(new) >= SHORT_EDIT_RATIO * plain_len(old)


def edit_problem(
    seg: repo.SegmentRow,
    old: repo.TranslationRow,
    text: str,
    *,
    replace: Sequence[rules.CompiledRule],
    notes: Iterable[str],
    utterances: list[repo.UtteranceRow],
    bible: Bible,
    volume_ordinal: int,
    chapters: dict[int, int],
    allowed: set[str],
    lang: str,
) -> str | None:
    """Why the correction ``text`` may not replace ``old``, or None: its placeholders break, it
    lost text, or it adds a QA warning ``old`` did not have (a lost quote, a pronoun slip).

    The model saw ``base_text`` (before the rules), so its answer is compared with that. QA is
    judged on what would be stored, after the rules ``replace``: the draft's text is after them
    too (a rule fixing "Senpai" must not make every edit "worse"), once with each of ``notes``.
    """
    problem = check_line(seg.source_text, text) or refine_problem(
        old.base_text, text, source_text=seg.source_text, lang=lang
    )
    if problem is None:
        problem = length_problem(seg.source_text, text, lang=lang)
        if problem == SHORT and as_long_as_before(old.base_text, text):
            problem = None
    if problem is not None:
        return problem
    new = repo.nfc(polish(seg.source_text, text))
    ruled, _used = rules.apply_rules(seg.source_text, new, replace)
    worse: dict[str, None] = {}
    for said in dict.fromkeys(notes):
        found = line_checks.regressions(
            seg,
            old,
            ruled,
            said,
            utterances,
            bible,
            volume_ordinal,
            chapters,
            allowed,
            lang=lang,
        )
        worse |= dict.fromkeys(found)
    return "QA kém hơn bản nháp: " + "; ".join(worse) if worse else None
