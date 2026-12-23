"""Volume-level register drift checks for pairs without a bible edge (qa/volume_checks.py)."""

from __future__ import annotations

from yomiflow.content.bible.model import Bible, Character, Edge
from yomiflow.engines.qa.volume_checks import PRONOUN_FLIP_MAX_PER_PAIR, pronoun_flips
from yomiflow.infra.store import repo


def _seg(sid: int, ordinal: int) -> repo.SegmentRow:
    return repo.SegmentRow(
        id=sid,
        volume_id=1,
        chapter_id=1,
        scene_id=1,
        ordinal=ordinal,
        doc_path="c1.xhtml",
        doc_index=ordinal,
        kind="p",
        source_text="“Hi.”",
        plain_text="“Hi.”",
        source_hash=f"h-{sid}",
    )


def _tr(sid: int, text: str, notes: str, *, locked: bool = False) -> repo.TranslationRow:
    return repo.TranslationRow(
        segment_id=sid,
        text=text,
        origin="human" if locked else "llm",
        model="m",
        cache_key=None,
        notes=notes,
        flag=None,
        human_locked=locked,
        locked_at=None,
        updated_at="2026-01-01",
    )


def _speech(sid: int, count: int = 1) -> list[repo.UtteranceRow]:
    return [
        repo.UtteranceRow(segment_id=sid, idx=i + 1, kind="speech", text="x") for i in range(count)
    ]


def test_pronoun_flips_flags_register_switches_up_to_pair_cap() -> None:
    bible = Bible(
        series="S",
        characters=[
            Character(id="rin", code="rn", name="Rin"),
            Character(id="tomo", code="tm", name="Tomo"),
        ],
    )
    # Alternating between peer (cậu) and kinship (anh) registers across 6 lines = 5 flips,
    # capped at PRONOUN_FLIP_MAX_PER_PAIR (3).
    lines = [
        "“Cậu đi đâu thế?”",
        "“Anh đi đâu thế?”",
        "“Cậu quay lại à?”",
        "“Anh quay lại à?”",
        "“Cậu ngồi đi.”",
        "“Anh ngồi đi.”",
    ]
    segs = [_seg(i, i) for i in range(1, len(lines) + 1)]
    trs = {
        s.id: _tr(s.id, text, f"⟦{s.ordinal}#1|rn>tm⟧") for s, text in zip(segs, lines, strict=True)
    }
    utts = {s.id: _speech(s.id) for s in segs}

    issues = pronoun_flips(segs, trs, utts, bible, volume_ordinal=1, chapter_ordinal={1: 1})
    assert len(issues) == PRONOUN_FLIP_MAX_PER_PAIR
    assert all(i.code == "pronoun_flip" and i.segment_id is None for i in issues)
    assert "rn→tm" in issues[0].message


def test_pronoun_flips_skips_edged_pairs_locked_lines_deviations_and_mismatches() -> None:
    bible = Bible(
        series="S",
        characters=[
            Character(id="rin", code="rn", name="Rin"),
            Character(id="tomo", code="tm", name="Tomo"),
            Character(id="kazu", code="kz", name="Kazu"),
        ],
        edges=[Edge(src="rin", dst="tomo", self_term="tớ", other_term="cậu")],
    )
    segs = [_seg(i, i) for i in range(1, 6)]
    trs = {
        # Edged pair (rin->tomo) is ignored here (handled by per-segment pronoun check).
        1: _tr(1, "“Cậu đi.”", "⟦1#1|rn>tm⟧"),
        2: _tr(2, "“Anh đi.”", "⟦2#1|rn>tm⟧"),
        # Unedged pair (rin->kazu): line 3 establishes peer, line 4 is locked, line 5 has deviation.
        3: _tr(3, "“Cậu đi.”", "⟦3#1|rn>kz⟧"),
        4: _tr(4, "“Anh đi.”", "⟦4#1|rn>kz⟧", locked=True),
        5: _tr(5, "“Anh đi.”", "⟦5#1|rn>kz|p=em/anh⟧"),
    }
    utts = {s.id: _speech(s.id) for s in segs}
    assert pronoun_flips(segs, trs, utts, bible, volume_ordinal=1, chapter_ordinal={1: 1}) == []

    # Utterance count mismatch (2 expected, 1 quote) is skipped safely.
    utts_mismatch = {1: _speech(1, count=2), 2: _speech(2, count=1)}
    trs_mismatch = {
        1: _tr(1, "“Cậu đi.”", "⟦1#1|rn>kz⟧"),
        2: _tr(2, "“Anh đi.”", "⟦2#1|rn>kz⟧"),
    }
    assert pronoun_flips(segs[:2], trs_mismatch, utts_mismatch, bible, 1, {1: 1}) == []
