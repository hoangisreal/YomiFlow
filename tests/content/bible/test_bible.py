import pytest

from yomiflow.content.bible.merge import NamedLines, merge_bibles
from yomiflow.content.bible.model import (
    Anchor,
    Bible,
    Character,
    Edge,
    GlossaryEntry,
    ScenePov,
    assign_codes,
    bible_problems,
    changed_characters,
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


def _cast(*names: str, **aliases: list[str]) -> Bible:
    ids = {name: name.lower() for name in names}
    bible = Bible(
        series="S",
        characters=[Character(id=ids[n], name=n, aliases=aliases.get(ids[n], [])) for n in names],
    )
    assign_codes(bible)
    return bible


def test_nobody_gets_a_code_that_is_the_name_of_another() -> None:
    codes = {c.id: c.code for c in _cast("Yuki", "Yu", "Aika", "Ai").characters}
    assert codes["yu"] == "yu" and codes["ai"] == "ai"  # their own names are fine
    assert codes["yuki"] not in {"yu", "ai"} and codes["aika"] not in {"yu", "ai"}


def test_in_an_older_notebook_a_name_is_told_from_the_same_code() -> None:
    # Codes are never changed once given: the notes stored with each line use them.
    bible = _cast("Yuki", "Yu", "Haru")
    bible.characters[0].code, bible.characters[1].code = "yu", "y1"
    found = {ref: c.id for ref in ("yu", "Yu", "y1", "HARU") if (c := bible.character(ref))}
    assert found == {"yu": "yuki", "Yu": "yu", "y1": "yu", "HARU": "haru"}
    assert bible.character("") is None
    edges = [
        Edge(src="yu", dst="haru", self_term="tao", other_term="mày"),
        Edge(src="yuki", dst="haru", self_term="em", other_term="anh"),
    ]
    haru = bible.characters[2].code
    assert render_edges(bible, edges).splitlines() == [
        f"- y1→{haru}: tao / mày",
        f"- yu→{haru}: em / anh",
    ]


def test_a_known_character_does_not_take_over_the_name_of_another() -> None:
    old = _cast("Rin", "Aoi", aoi=["Onee-san"])
    new = _cast("Rin", rin=["Onee-san", "Aoi", "Rin-chan"])
    merged = merge_bibles(old, new, volume=2)
    assert {c.id: c.aliases for c in merged.characters} == {
        "rin": ["Rin-chan"],
        "aoi": ["Onee-san"],
    }


def test_pairs_are_merged_in_story_order_whatever_order_the_model_used() -> None:
    def edge(terms: str, chapter: int | None) -> Edge:
        me, you = terms.split("/")
        at = None if chapter is None else Anchor(volume=1, chapter=chapter, segment=1)
        return Edge(src="rin", dst="tom", self_term=me, other_term=you, anchor=at)

    new = _cast("Rin", "Tom")
    # They fall out in chapter 10 and had grown close in chapter 5.
    new.edges = [edge("tớ/cậu", None), edge("tớ/cậu", 10), edge("em/anh", 5)]
    merged = merge_bibles(_cast("Rin", "Tom"), new, volume=1)
    said = {ch: merged.effective_edge("rin", "tom", (1, ch, 9)) for ch in (1, 7, 12)}
    assert {ch: e.self_term for ch, e in said.items() if e} == {1: "tớ", 7: "em", 12: "tớ"}


def test_two_names_of_one_person_make_no_pair() -> None:
    old = _cast("Haruto", haruto=["Mask"])
    new = _cast("Haruto", "Mask")
    new.edges = [Edge(src="haruto", dst="mask", self_term="tôi", other_term="ngươi")]
    assert merge_bibles(old, new, volume=1).edges == []


def test_a_partial_run_keeps_the_narrators_of_the_chapters_it_could_not_read() -> None:
    old, new = _cast("Rin", "Tom"), _cast("Rin", "Tom")
    old.pov = [ScenePov(volume=1, chapter=n, scene=0, character="rin") for n in (1, 2)]
    new.pov = [ScenePov(volume=1, chapter=1, scene=0, character="tom")]
    for replace, told in ((False, {1: "tom", 2: "rin"}), (True, {1: "tom"})):
        merged = merge_bibles(old, new, volume=1, replace=replace)
        assert {p.chapter: p.character for p in merged.pov} == told


def test_a_newcomer_brings_no_code_that_is_a_nickname_here() -> None:
    merged = merge_bibles(_cast("Aoi", aoi=["Yu"]), _cast("Yuki"), volume=2)
    assert {c.id: c.code for c in merged.characters}["yuki"] != "yu"


def test_a_partial_run_tried_again_suggests_a_pair_once() -> None:
    old, new = _cast("Rin", "Tom"), _cast("Rin", "Tom")
    old.edges = [Edge(src="rin", dst="tom", self_term="em", other_term="anh", status="pinned")]
    new.edges = [Edge(src="rin", dst="tom", self_term="tôi", other_term="cậu")]
    for _ in range(2):
        old = merge_bibles(old, new, volume=1, replace=False)
    assert [(p.self_term, p.other_term) for p in old.proposals] == [("tôi", "cậu")]


def _glossary(*terms: GlossaryEntry) -> Bible:
    return Bible(series="S", glossary=list(terms))


def _merged(old: Bible, new: Bible) -> list[GlossaryEntry]:
    return merge_bibles(old, new, volume=2).glossary


def test_merge_changes_a_proposed_word_only_for_the_same_name() -> None:
    council = GlossaryEntry(source="Student Council", target="Hội học sinh")
    renamed = GlossaryEntry(source="student council", target="Ban cán sự")
    assert _merged(_glossary(council), _glossary(renamed))[0].target == "Ban cán sự"
    linked = GlossaryEntry(source="Student Council", aliases=["生徒会"], target="Ban cán sự")
    [merged] = _merged(_glossary(council), _glossary(linked))
    assert (merged.names(), merged.target) == (["Student Council", "生徒会"], "Hội học sinh")
    # Found again by the other name alone, as a rerun without the link would.
    alone = GlossaryEntry(source="生徒会", target="Ban cán sự")
    [again] = _merged(_glossary(merged), _glossary(alone))
    assert (again.names(), again.target) == (["Student Council", "生徒会"], "Hội học sinh")


def _read(old: Bible, new: Bible, **lines: tuple[int, int]) -> Bible:
    """``new`` merged as volume 2; ``mori=(3, 4)``: in 3 translated lines and 4 of volume 2."""
    named = {
        name.replace("_", " "): NamedLines(_numbers(there), _numbers(here))
        for name, (there, here) in lines.items()
    }
    return merge_bibles(old, new, volume=2, lines=named)


def _numbers(n: int) -> frozenset[int]:
    return frozenset(range(n))


def test_the_words_of_translated_volumes_outlive_the_next_guess() -> None:
    old = _cast("Rin")
    old.characters[0].name_vi, old.characters[0].ref_in_narration = "Lâm", "chị ấy"
    old.glossary = [GlossaryEntry(source="Moon Gate", target="Cổng Trăng")]
    new = _cast("Rin")
    new.characters[0].name_vi, new.characters[0].ref_in_narration = "Rin-san", "chị"
    new.characters[0].narrator_self = "tớ"
    new.glossary = [GlossaryEntry(source="moon gate", target="Nguyệt Môn")]
    kept = _read(old, new, rin=(3, 90), moon_gate=(1, 5))
    rin = kept.characters[0]
    assert (rin.name_vi, rin.ref_in_narration, rin.narrator_self) == ("Lâm", "chị ấy", "tớ")
    assert kept.glossary[0].target == "Cổng Trăng"
    # In no translated line yet: the newest reading is as good as the last.
    free = _read(old, new, rin=(0, 90))
    assert (free.characters[0].name_vi, free.glossary[0].target) == ("Rin-san", "Nguyệt Môn")


@pytest.mark.parametrize(
    ("before", "here", "gender"),
    [(9, 3, "male"), (9, 9, "male"), (1, 12, "female"), (0, 1, "female")],
)
def test_who_is_named_in_more_lines_settles_a_gender(before: int, here: int, gender: str) -> None:
    old, new = _cast("Mori", "Tom"), _cast("Mori", "Tom")
    old.characters[0].gender, old.characters[0].ref_in_narration = "male", "cậu ta"
    new.characters[0].gender, new.characters[0].ref_in_narration = "female", "cô ấy"
    new.characters[0].aliases = ["Junior"]
    new.edges = [Edge(src="mori", dst="tom", self_term="em", other_term="anh")]
    mori = (merged := _read(old, new, mori=(before, here))).characters[0]
    assert mori.gender == gender
    took = gender == "female"  # all of the new reading, or nothing: it may be about a sister
    assert (mori.ref_in_narration, mori.aliases) == (
        ("cô ấy", ["Junior"]) if took else ("cậu ta", [])
    )
    assert len(merged.edges) == took


def _mori(gender: str, *aliases: str, terms: tuple[str, str] = ("em", "anh")) -> Bible:
    """Mori speaking to Tom, read as ``gender``."""
    bible = _cast("Mori", "Tom", mori=list(aliases))
    bible.characters[0].gender = gender  # type: ignore[assignment]
    bible.edges = [Edge(src="mori", dst="tom", self_term=terms[0], other_term=terms[1])]
    return bible


def test_a_misread_person_loses_the_words_of_that_gender_but_not_their_names() -> None:
    old, new = _mori("male", "Mo", terms=("tớ", "cậu")), _mori("female")
    old.characters[0].ref_in_narration = old.characters[0].narrator_self = "anh ấy"
    old.characters[0].name_vi = "Mộc"
    old.edges.append(
        Edge(src="tom", dst="mori", self_term="tao", other_term="mày", status="pinned")
    )
    merged = _read(old, new, mori=(1, 3))
    mori = merged.characters[0]
    assert (mori.gender, mori.ref_in_narration, mori.narrator_self) == ("female", "", "")
    assert (mori.name_vi, mori.aliases) == ("Mộc", ["Mo"])
    assert [(e.src, e.self_term) for e in merged.edges] == [("tom", "tao"), ("mori", "em")]


def test_nothing_is_thrown_away_before_a_line_is_translated() -> None:
    old = _mori("male", terms=("tớ", "cậu"))
    old.characters[0].narrator_self = "tớ"
    new = _cast("Mori")
    new.characters[0].gender = "female"
    merged = merge_bibles(old, new, volume=2)
    assert merged.characters[0].narrator_self == "tớ"
    assert merged.edges == old.edges


def test_the_series_own_narrator_does_not_undo_a_corrected_gender() -> None:
    old = _mori("male", terms=("tớ", "cậu"))
    new = _mori("female")
    # What Phase 1 adds for a chapter told by somebody the reading does not list.
    new.characters.append(old.characters[0].model_copy(update={"id": "mori_2"}))
    new.pov = [ScenePov(volume=2, chapter=1, scene=0, character="mori_2")]
    merged = _read(old, new, mori=(1, 3))
    assert [c.gender for c in merged.characters] == ["female", "unknown"]
    assert [e.self_term for e in merged.edges] == ["em"]
    assert [p.character for p in merged.pov] == ["mori"]


def test_a_rerun_that_is_left_out_keeps_the_earlier_reading() -> None:
    first = _mori("male", terms=("tớ", "cậu"))
    first.pov = [ScenePov(volume=2, chapter=1, scene=0, character="mori")]
    good = _read(_cast("Tom"), first, mori=(0, 3))
    again = _mori("female")
    again.pov = [ScenePov(volume=2, chapter=1, scene=0, character="mori")]
    kept = _read(good, again, mori=(9, 3))
    assert (kept.edges, kept.pov) == (good.edges, good.pov)
    assert [e.self_term for e in kept.edges] == ["tớ"]


def test_a_reviewed_gender_is_not_outvoted() -> None:
    old = _mori("male", terms=("tớ", "cậu"))
    old.characters[0].status = "confirmed"
    merged = _read(old, _mori("female", "Emi"), mori=(1, 9))
    assert (merged.characters[0].gender, merged.characters[0].aliases) == ("male", [])
    assert [e.self_term for e in merged.edges] == ["tớ"]


def test_a_gender_counts_each_line_once_under_all_names() -> None:
    def gender(old: Bible, new: Bible, **lines: tuple[set[int], set[int]]) -> str:
        named = {name: NamedLines(*held) for name, held in lines.items()}
        return merge_bibles(old, new, volume=2, lines=named).characters[0].gender

    # A nickname only the new volume uses counts for it, and a line with both names is one line.
    old, new = _mori("male"), _mori("female", "Mimi")
    assert gender(old, new, mori=({1, 2}, set()), mimi=(set(), {1, 2, 3})) == "female"
    assert gender(old, new, mori=({1, 2}, {1, 2}), mimi=(set(), {1, 2})) == "male"
    both = _mori("male", "Mo")
    assert gender(both, new, mori=({1, 2}, {1, 2, 3}), mo=({3, 4}, set())) == "male"
    # "Tom" is somebody else here, whatever the new reading says.
    wrong = _mori("female", "Tom")
    wrong.characters.pop()
    wrong.edges = []
    assert gender(old, wrong, mori=({1, 2}, {1}), tom=(set(), {4, 5, 6})) == "male"


def test_only_the_misread_one_of_two_readings_is_left_out() -> None:
    # Volume 2 has a sister Mori, and the brother under his full name.
    old = _cast("Mori", "Tom", mori=["Ken Mori"])
    old.characters[0].gender = "male"
    new = _cast("Mori", "Ken Mori", "Tom")
    sister, brother, _tom = new.characters
    sister.gender, brother.gender = "female", "male"
    new.edges = [
        Edge(src=sister.id, dst="tom", self_term="em", other_term="anh"),
        Edge(src=brother.id, dst="tom", self_term="tớ", other_term="cậu"),
    ]
    new.pov = [
        ScenePov(volume=2, chapter=1, scene=0, character=sister.id),
        ScenePov(volume=2, chapter=2, scene=0, character=brother.id),
    ]
    merged = _read(old, new, mori=(9, 2))
    assert [(e.src, e.self_term) for e in merged.edges] == [("mori", "tớ")]
    assert [(p.chapter, p.character) for p in merged.pov] == [(2, "mori")]


@pytest.mark.parametrize(("known", "read"), [("O'Lin", "O’Lin"), ("O’Lin", "O'Lin")])
def test_a_curled_apostrophe_is_not_another_name(known: str, read: str) -> None:
    old, new = _cast(known), _cast(read)
    old.glossary = [GlossaryEntry(source="Lord's Gate", target="Cổng Chúa")]
    new.glossary = [GlossaryEntry(source="Lord’s Gate", target="Cổng Vua")]
    merged = merge_bibles(old, new, volume=2)
    assert [c.names() for c in merged.characters] == [[known]]
    full = _cast("O'Lin Holt", **{"o'lin holt": [read]})
    assert len(merge_bibles(old, full, volume=2).characters) == 1
    assert [(g.names(), g.target) for g in merged.glossary] == [(["Lord's Gate"], "Cổng Vua")]


def test_a_link_keeps_the_word_translated_lines_use() -> None:
    mill = GlossaryEntry(source="Old Mill", target="Cối Xay Cũ")
    ja = GlossaryEntry(source="古い風車", target="Cối xay gió cổ")
    linked = GlossaryEntry(source="Old Mill", aliases=["古い風車"], target="Cối Xay")
    old, new = _glossary(mill, ja), _glossary(linked)
    [one] = _read(old, new, 古い風車=(4, 0)).glossary
    assert (one.names(), one.target) == (["Old Mill", "古い風車"], "Cối xay gió cổ")
    # Both words are in translated volumes: neither may change under its lines.
    assert _read(old, new, 古い風車=(4, 0), old_mill=(2, 0)).glossary == [mill, ja]


def test_a_link_folds_in_the_guess_made_before_it() -> None:
    council = GlossaryEntry(source="Student Council", target="Hội học sinh")
    guess = GlossaryEntry(source="生徒会", target="Ban cán sự")
    linked = GlossaryEntry(source="Student Council", aliases=["生徒会"], target="Hội học sinh")
    [one] = _merged(_glossary(council, guess), _glossary(linked))
    assert (one.names(), one.target) == (["Student Council", "生徒会"], "Hội học sinh")
    chosen = guess.model_copy(update={"status": "confirmed"})
    assert _merged(_glossary(council, chosen), _glossary(linked)) == [council, chosen]


def test_a_name_of_two_terms_is_a_fault() -> None:
    council = GlossaryEntry(source="Student Council", aliases=["生徒会"], target="Hội học sinh")
    other = GlossaryEntry(source="生徒会", target="Ban cán sự")
    assert bible_problems(_glossary(council)) == []
    assert bible_problems(_glossary(council, other)) == ["tên '生徒会' thuộc hai thuật ngữ"]
