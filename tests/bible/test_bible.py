from yomiflow.content.bible.model import (
    Anchor,
    Bible,
    Character,
    Edge,
    GlossaryEntry,
    assign_codes,
    changed_characters,
    merge_bibles,
    render_edges,
)


def _bible() -> Bible:
    b = Bible(
        series="S",
        characters=[
            Character(id="ren", name="Ren", aliases=["Mori"]),
            Character(id="sora", name="Sora", aliases=["the princess"]),
        ],
        edges=[
            Edge(src="ren", dst="sora", self_term="tôi", other_term="cô"),
            Edge(
                src="ren",
                dst="sora",
                self_term="tao",
                other_term="mày",
                anchor=Anchor(volume=1, chapter=3, segment=10),
                trigger="fight",
            ),
        ],
    )
    assign_codes(b)
    return b


def test_codes_are_unique_and_short() -> None:
    b = _bible()
    codes = [c.code for c in b.characters]
    assert len(set(codes)) == 2 and all(2 <= len(c) <= 3 for c in codes)


def test_effective_edge_follows_anchor() -> None:
    b = _bible()
    assert b.effective_edge("ren", "sora", (1, 2, 50)).self_term == "tôi"  # type: ignore[union-attr]
    assert b.effective_edge("ren", "sora", (1, 3, 10)).self_term == "tao"  # type: ignore[union-attr]
    assert b.effective_edge("sora", "ren", (1, 3, 10)) is None
    edges = b.edges_for({"ren", "sora"}, (1, 3, 1), (1, 3, 40))
    assert [e.self_term for e in edges] == ["tôi", "tao"]
    assert "từ chương 3 đoạn 10: fight" in render_edges(b, edges)


def test_changing_only_call_name_queues_both_ends_for_retranslation() -> None:
    # render_edges puts "; gọi tên: …" in the prompt, so old scenes keep the old call name.
    old = _bible()
    new = old.model_copy(deep=True)
    new.edges[0].call_name = "Sora-sama"
    assert "gọi tên: Sora-sama" in render_edges(new, new.edges)
    assert changed_characters(old, new) == {"ren", "sora"}
    assert changed_characters(old, old.model_copy(deep=True)) == set()


def test_lookup_by_alias_and_presence() -> None:
    b = _bible()
    assert b.character("the princess") is b.characters[1]
    assert b.present_characters("Mori sighed. Sorarium.") == {"ren"}


def test_merge_keeps_pins_as_proposals_and_both_directions() -> None:
    old = _bible()
    old.edges[0].status = "pinned"
    old.glossary.append(GlossaryEntry(source="Guild", target="Hội", status="pinned"))
    new = Bible(
        series="S",
        characters=[
            Character(id="sora-2", name="Sora-sama", aliases=["Sora"]),
            Character(id="yuki", name="Yuki"),
        ],
        edges=[
            Edge(src="ren", dst="sora-2", self_term="ta", other_term="ngươi"),
            Edge(src="sora-2", dst="ren", self_term="tôi", other_term="cậu"),
        ],
        glossary=[GlossaryEntry(source="guild", target="Bang hội")],
    )
    merged = merge_bibles(old, new, volume=2)
    assert [c.name for c in merged.characters] == ["Ren", "Sora", "Yuki"]
    assert "Sora-sama" in merged.characters[1].aliases
    assert merged.edges[0].self_term == "tôi"  # pinned edge untouched
    assert [(p.src, p.dst, p.self_term) for p in merged.proposals] == [("ren", "sora", "ta")]
    assert any(e.pair() == ("sora", "ren") for e in merged.edges)
    assert merged.glossary[0].target == "Hội"
    assert old.edges[0].status == "pinned" and len(old.characters) == 2  # input not mutated


def test_digest_is_stable_and_sensitive() -> None:
    a, b = _bible(), _bible()
    assert a.digest() == b.digest()
    b.edges[0].other_term = "bà"
    assert a.digest() != b.digest()


def test_merge_does_not_match_new_character_by_code() -> None:
    old = Bible(series="S", characters=[Character(id="aiko", name="Aiko", status="confirmed")])
    assign_codes(old)
    assert old.characters[0].code == "ai"
    new = Bible(series="S", characters=[Character(id="ai", name="Ai")])
    merged = merge_bibles(old, new, volume=2)
    assert [c.name for c in merged.characters] == ["Aiko", "Ai"]
    assert merged.characters[0].aliases == []


def test_a_shared_nickname_does_not_merge_two_people() -> None:
    # Real Phase 1 run (2026-12-09): the cast listed "Nishin" — what the heroine calls the
    # narrator — among her own aliases too, and she was merged into him: the narrator became
    # female, she vanished from the bible.
    new = Bible(
        series="S",
        characters=[
            Character(id="nishi", name="Nishimura Haruto", aliases=["Nishin"], gender="male"),
            Character(
                id="hina",
                name="Shiraishi Hina",
                aliases=["Hina", "Nishin"],
                gender="female",
                ref_in_narration="cô ấy",
            ),
        ],
        edges=[Edge(src="hina", dst="nishi", self_term="tớ", other_term="cậu")],
    )
    merged = merge_bibles(Bible(series="S"), new, volume=1)
    by_id = {c.id: c for c in merged.characters}
    assert set(by_id) == {"nishi", "hina"}
    assert by_id["nishi"].gender == "male" and by_id["nishi"].ref_in_narration is None
    # The ambiguous nickname stays with the one listed first; a lookup cannot hit both.
    assert "Nishin" not in by_id["hina"].aliases
    assert merged.character("Nishin") is by_id["nishi"]
    assert [(e.src, e.dst) for e in merged.edges] == [("hina", "nishi")]


def test_a_full_name_still_merges_across_volumes() -> None:
    old = Bible(series="S", characters=[Character(id="nishi", name="Nishimura Haruto")])
    new = Bible(
        series="S",
        characters=[Character(id="n2", name="Nishimura", aliases=["Nishimura Haruto"])],
    )
    merged = merge_bibles(old, new, volume=2)
    assert [c.id for c in merged.characters] == ["nishi"]
    assert "Nishimura" in merged.characters[0].aliases


def test_renamed_duplicate_keeps_its_own_edges() -> None:
    old = Bible(series="S", characters=[Character(id="sato", name="Sato")])
    new = Bible(
        series="S",
        characters=[Character(id="sato", name="Satō"), Character(id="mia", name="Mia")],
        edges=[Edge(src="sato", dst="mia", self_term="tớ", other_term="cậu")],
    )
    merged = merge_bibles(old, new, volume=2)
    dup = next(c for c in merged.characters if c.name == "Satō")
    assert dup.id == "sato-2"
    assert [(e.src, e.dst) for e in merged.edges] == [("sato-2", "mia")]


def test_address_terms_reject_names() -> None:
    from yomiflow.content.bible.terms import is_address_term

    for ok in ("tôi", "cậu", "em", "Chị", "senpai", "anh/em", "cô nương", "hội trưởng"):
        assert is_address_term(ok), ok
    for bad in ("", "Aoyama-san", "Nishimura-kun", "Yui", "Prez", "tôi Mio"):
        assert not is_address_term(bad), bad


def test_render_glossary_includes_note_and_keeps_insertion_order() -> None:
    from yomiflow.content.bible.model import render_glossary

    b = Bible(
        series="S",
        glossary=[
            GlossaryEntry(
                source="Zebra Club",
                target="CLB Ngựa Vằn",
                status="confirmed",
                note="dùng nhất quán toàn tập",
            ),
            GlossaryEntry(source="Alpha", target="Alpha", status="confirmed"),  # skipped (same)
            GlossaryEntry(source="Academy", target="Học viện", status="confirmed"),
            GlossaryEntry(source="Prez", target="Hội trưởng", status="proposed", note="xưng hô"),
        ],
    )
    rendered = render_glossary(b)
    lines = rendered.splitlines()
    assert lines[0] == "- Zebra Club → CLB Ngựa Vằn (dùng nhất quán toàn tập)"
    assert lines[1] == "- Academy → Học viện"
    assert "- Prez → Hội trưởng (xưng hô)" in lines
    assert "Alpha" not in rendered
