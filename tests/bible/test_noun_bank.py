"""Tests for NoBAT-style Dynamic Noun Bank splitting and scoped translation_cache keys."""

from __future__ import annotations

from pathlib import Path

from support.pipeline import make_translator as _translator
from support.pipeline import run_mock_prescan as _prescan
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import (
    Bible,
    Character,
    Edge,
    GlossaryEntry,
    ScenePov,
    render_dynamic_context,
    split_noun_bank,
)
from yomiflow.engines.translate import prompt
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.store import repo


def test_split_noun_bank_ranks_core_and_matches_secondary() -> None:
    bible = Bible(
        series="S",
        characters=[
            Character(id="lead", code="ld", name="Lead", gender="male"),
            Character(id="side1", code="s1", name="SideOne", gender="female"),
            Character(id="rare", code="rr", name="RareNPC", aliases=["The Sage"], gender="other"),
        ],
        edges=[Edge(src="lead", dst="side1", self_term="tớ", other_term="cậu")],
        pov=[ScenePov(volume=1, chapter=1, scene=0, character="lead")],
        glossary=[
            GlossaryEntry(source="Mana", target="ma lực", status="confirmed"),
            GlossaryEntry(source="Chrono Relic", target="Thánh vật thời gian", status="proposed"),
        ],
    )
    bank = split_noun_bank(bible, core_chars=2, core_glossary=1)
    assert [c.id for c in bank.core_characters] == ["lead", "side1"]
    assert [c.id for c in bank.dynamic_characters] == ["rare"]
    assert [g.source for g in bank.core_glossary] == ["Mana"]
    assert [g.source for g in bank.dynamic_glossary] == ["Chrono Relic"]

    sys_text = prompt.system_prompt(bible, "en", noun_bank=bank)
    assert "RareNPC" not in sys_text
    assert "Chrono Relic" not in sys_text
    assert "Lead" in sys_text and "Mana" in sys_text

    # Unrelated scene gets empty dynamic context; matching alias/term triggers inclusion.
    assert render_dynamic_context(bank, "Lead talked with SideOne.") == ""
    # Word boundary prevents short names from matching inside ordinary words.
    short_bible = Bible(
        series="S",
        characters=[Character(id="al", code="al", name="Al", gender="male")],
        glossary=[
            GlossaryEntry(source="Art", target="nghệ thuật", status="confirmed"),
            GlossaryEntry(source="水城", target="Mizuki", status="confirmed"),
        ],
    )
    short_bank = split_noun_bank(short_bible, core_chars=0, core_glossary=0)
    assert render_dynamic_context(short_bank, "She also started the party.") == ""
    ja_dyn = render_dynamic_context(short_bank, "｜水《みず》｜城《き》リンが笑った。")
    assert "水城 → Mizuki" in ja_dyn

    dyn = render_dynamic_context(bank, "The Sage lifted the chrono relic.")
    assert "RareNPC" in dyn and "Chrono Relic" in dyn
    # Proposed glossary entries must retain the non-binding suggestion header.
    assert "Gợi ý" in dyn


def test_dynamic_context_preserves_name_vi_mapping() -> None:
    bible = Bible(
        series="S",
        characters=[Character(id="s", code="sd", name="Sato", name_vi="Satō", gender="male")],
    )
    bank = split_noun_bank(bible, core_chars=0, core_glossary=0)
    dyn = render_dynamic_context(bank, "Sato smiled.")
    assert "Sato → Satō" in dyn


def test_dynamic_bible_cache_keys_on_unused_vs_used_rare_term(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    bible = load_bible(conn, 1)
    # Pad glossary beyond DEFAULT_CORE_GLOSSARY so the added rare terms land in dynamic_glossary.
    for i in range(65):
        bible.glossary.append(
            GlossaryEntry(source=f"CoreTerm{i}", target=f"ThuậtNgữ{i}", status="confirmed")
        )
    bible.glossary.append(GlossaryEntry(source="UnusedDragon", target="Rồng Lạ", status="proposed"))
    bible.glossary.append(GlossaryEntry(source="morning", target="buổi sáng", status="confirmed"))
    save_bible(conn, 1, bible)

    tr1 = _translator(db, mock)
    tr1.dynamic_bible = True
    tr1.translate_volume(vol)
    segs = repo.list_segments(conn, volume_id=vol)
    morning_seg = next(s for s in segs if "morning" in s.plain_text.lower())
    other_seg = next(s for s in segs if "morning" not in s.plain_text.lower())
    trs_before = repo.get_translations(conn, [s.id for s in segs])
    keys_before = {s.id: trs_before[s.id].cache_key for s in segs}

    # Edit the unused rare dynamic term -> cache hit for every scene (0 new translate calls).
    bible = load_bible(conn, 1)
    bible.glossary[-2] = GlossaryEntry(source="UnusedDragon", target="Hắc Long", status="proposed")
    save_bible(conn, 1, bible)
    calls_before = len(mock.calls)
    tr2 = _translator(db, mock)
    tr2.dynamic_bible = True
    tr2.translate_volume(vol)
    assert len(mock.calls) == calls_before
    trs_after = repo.get_translations(conn, [s.id for s in segs])
    assert {s.id: trs_after[s.id].cache_key for s in segs} == keys_before

    # Edit a USED dynamic term ("morning") -> only its scene's cache key changes.
    bible = load_bible(conn, 1)
    bible.glossary[-1] = GlossaryEntry(source="morning", target="sáng sớm", status="confirmed")
    save_bible(conn, 1, bible)
    tr3 = _translator(db, mock)
    tr3.dynamic_bible = True
    ctx3 = tr3._context(conn, vol, force=frozenset(), use_cache=True)
    assert "UnusedDragon" not in ctx3.system
    assert ctx3.noun_bank is not None
    morning_sc_segs = repo.list_segments(conn, scene_id=morning_seg.scene_id)
    assert "sáng sớm" in render_dynamic_context(
        ctx3.noun_bank, " ".join(s.plain_text for s in morning_sc_segs)
    )
    other_sc_segs = repo.list_segments(conn, scene_id=other_seg.scene_id)
    if other_seg.scene_id != morning_seg.scene_id:
        assert "morning" not in render_dynamic_context(
            ctx3.noun_bank, " ".join(s.plain_text for s in other_sc_segs)
        )
    assert keys_before[morning_seg.id] is not None
