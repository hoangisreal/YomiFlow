"""Phase 1 prescan: cast/map/reduce, checkpoints, relation rules, honorific cues and anchors."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from support.pipeline import make_runner as _runner
from support.pipeline import make_translator as _translator
from support.pipeline import run_mock_prescan as _prescan
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.merge import merge_bibles
from yomiflow.content.bible.model import (
    Bible,
    Character,
    assign_codes,
    free_id,
    slugify,
)
from yomiflow.engines.prescan import prompts
from yomiflow.engines.prescan.phase1 import run_prescan
from yomiflow.infra.llm.errors import AccountError, BudgetExceededError, FatalProviderError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo


def test_prescan_builds_bible_and_checkpoints(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    bible = run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
    )
    assert {c.name for c in bible.characters} == {"Rin", "Tomo"}
    rin = bible.character("Rin")
    assert rin is not None and rin.code
    assert bible.effective_edge("rin", "tomo", (1, 1, 1)).other_term == "cậu"  # type: ignore[union-attr]
    assert repo.get_volume(conn, vol).status == "prescanned"
    calls = len(mock.calls)  # cast + 2 maps + reduce
    assert calls == 4
    run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
    )
    assert len(mock.calls) == calls + 1  # cast and maps came from checkpoints; only reduce reran


def test_prescan_again_keeps_a_translated_volume_translated(tmp_path: Path) -> None:
    # Test report 2026-12-15: a second prescan put a [translated] volume back to [prescanned].
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    kw: dict[str, Any] = dict(
        map_runner=_runner(mock), map_model="m", reduce_runner=_runner(mock), reduce_model="r"
    )
    run_prescan(db, vol, **kw)
    _translator(db, mock).translate_volume(vol)
    assert repo.get_volume(conn, vol).status == "translated"
    run_prescan(db, vol, **kw)
    assert repo.get_volume(conn, vol).status == "translated"


def test_map_facts_accept_common_key_spellings() -> None:
    from yomiflow.engines.prescan.prompts import MAP_SYSTEM
    from yomiflow.engines.prescan.schema import ChapterFacts

    facts = ChapterFacts.model_validate(
        {
            "interactions": [{"from": "Rin", "to": "Tomo", "segment": 3, "tone": "casual"}],
            "changes": [{"from": "Rin", "to": "Tomo", "segment": 9, "event": "first names"}],
            "facts": [{"name": "Rin", "text": "first-year student"}],
        }
    )
    assert (facts.interactions[0].speaker, facts.interactions[0].addressee) == ("Rin", "Tomo")
    assert (facts.changes[0].a, facts.facts[0].fact) == ("Rin", "first-year student")
    assert '"speaker"' in MAP_SYSTEM and '"addressee"' in MAP_SYSTEM  # the template names keys


def test_truncated_map_is_split_in_halves() -> None:
    from yomiflow.engines.prescan.chapter_map import map_text
    from yomiflow.infra.llm.errors import TruncatedError

    def responder(request: LLMRequest) -> str:
        user = request.messages[-1].content
        if "(part" not in user:
            raise TruncatedError("cut")
        name = "Rin" if "(part 1)" in user else "Tomo"
        return json.dumps({"present": [name, "Kazu"], "terms": [{"term": name + " town"}]})

    text = "\n".join(f"[{i}] line {i}" for i in range(1, 9))
    facts = map_text(LLMRunner(MockProvider(responder=responder)), "m", "cast", "Ch 1", text)
    assert facts.present == ["Rin", "Kazu", "Tomo"]
    assert [t.term for t in facts.terms] == ["Rin town", "Tomo town"]


def test_a_map_cut_by_reasoning_gets_more_room_instead_of_half_the_chapter() -> None:
    from yomiflow.engines.prescan.chapter_map import OutputRoom, map_text
    from yomiflow.infra.llm.errors import TruncatedError
    from yomiflow.infra.llm.types import Usage

    asked: list[tuple[int | None, bool]] = []

    def responder(request: LLMRequest) -> str:
        cap = request.max_output_tokens or 0
        asked.append((cap, "(part" in request.messages[-1].content))
        if cap <= 8_000:
            raise TruncatedError("cut", Usage(output_tokens=8_000, reasoning_tokens=7_700))
        return json.dumps({"present": ["Rin"]})

    text = "\n".join(f"[{i}] line {i}" for i in range(1, 9))
    runner, room = LLMRunner(MockProvider(responder=responder)), OutputRoom()
    for chapter in ("Ch 1", "Ch 2"):  # the second starts with what the first needed
        assert map_text(runner, "m", "cast", chapter, text, room=room).present == ["Rin"]
    assert asked == [(8_000, False), (32_000, False), (32_000, False)]


def test_reduce_tolerates_null_fields_and_drops_empty_edges() -> None:
    from yomiflow.engines.prescan.schema import Reduced

    reduced = Reduced.model_validate(
        {
            "characters": [{"name": "Rin", "name_vi": None, "aliases": None}],
            "edges": [
                {"src": "Rin", "dst": "Tomo", "self_term": "tớ", "other_term": None},
                {"src": "Rin", "dst": "Tomo", "self_term": "tớ", "other_term": "cậu"},
            ],
        }
    )
    assert reduced.edges[0].other_term == ""
    assert reduced.characters[0].aliases == []


def test_reduce_edges_with_names_are_fixed_or_dropped() -> None:
    from yomiflow.content.bible.model import render_edges
    from yomiflow.engines.prescan.edges import fix_edges
    from yomiflow.engines.prescan.reduce import reduced_to_bible
    from yomiflow.engines.prescan.schema import Reduced

    reduced = Reduced.model_validate(
        {
            "characters": [
                {"name": "Rin", "gender": "female", "descriptor": "first-year"},
                {"name": "Tomo", "gender": "male", "descriptor": "third-year"},
            ],
            "edges": [
                {"src": "Rin", "dst": "Tomo", "self_term": "tôi", "other_term": "Tomo-senpai"},
                {"src": "Tomo", "dst": "Rin", "self_term": "tôi", "other_term": "Rin-chan"},
                {"src": "Rin", "dst": "Tomo", "self_term": "em", "other_term": "anh"},  # repeat
                {
                    "src": "Tomo",
                    "dst": "Rin",
                    "self_term": "anh",
                    "other_term": "em",
                    "call_name": "Rin",
                    "chapter": 2,
                    "segment": 5,
                },
            ],
        }
    )
    fix = json.dumps(
        {
            "edges": [
                {
                    "src": "Rin",
                    "dst": "Tomo",
                    "self_term": "em",
                    "other_term": "anh",
                    "call_name": "Tomo-senpai",
                    "chapter": None,
                    "segment": None,
                }
            ]
        }
    )
    mock = MockProvider([fix])
    fixed = fix_edges(LLMRunner(mock), "m", reduced)
    assert "Rin-chan" in mock.calls[0].messages[-1].content  # only the bad edges are sent
    assert 'Rin", "self_term": "anh"' not in mock.calls[0].messages[-1].content
    bible = reduced_to_bible(fixed, series="S", volume=1)
    terms = [(e.self_term, e.other_term, e.call_name) for e in bible.edges]
    # Fixed edge kept with its name moved to call_name; the unfixed one is dropped.
    assert terms == [("em", "anh", "Tomo-senpai"), ("anh", "em", "Rin")]
    assert "gọi tên: Tomo-senpai" in render_edges(bible, bible.edges)


def _narrating(request: LLMRequest) -> str:
    """translator_responder, but chapter maps name Tomo as the first-person narrator."""
    reply = translator_responder(request)
    if request.messages[0].content.startswith("TASK: map"):
        data = json.loads(reply)
        data["narrator"] = "Tomo"
        return json.dumps(data)
    return reply


def test_prescan_stores_chapter_narrators_and_keeps_reviewed_ones(tmp_path: Path) -> None:
    # The narrator per chapter from the map was only text for reduce; it must reach the bible.
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=_narrating)
    kw = {"map_model": "m", "reduce_model": "r"}
    bible = run_prescan(db, vol, map_runner=_runner(mock), reduce_runner=_runner(mock), **kw)  # type: ignore[arg-type]
    assert bible.narrator_at(1, 1) == "tomo" and bible.narrator_at(1, 2) == "tomo"
    assert all(p.status == "proposed" and p.scene == 0 for p in bible.pov)
    # a reviewed narrator survives a Phase 1 rerun; proposed ones are replaced, not duplicated
    bible.pov[0] = bible.pov[0].model_copy(update={"character": "rin", "status": "confirmed"})
    save_bible(conn, 1, bible)
    again = run_prescan(db, vol, map_runner=_runner(mock), reduce_runner=_runner(mock), **kw)  # type: ignore[arg-type]
    assert again.narrator_at(1, 1) == "rin" and again.narrator_at(1, 2) == "tomo"
    assert len(again.pov) == 2


def test_one_failing_chapter_map_does_not_block_reduce(tmp_path: Path) -> None:
    # One map error used to propagate through pool.map and fail Phase 1 for the whole volume.
    from yomiflow.infra.llm.errors import ProviderError

    db, conn, vol = fixture_volume(tmp_path)
    broken = {"on": True}

    def responder(request: LLMRequest) -> str:
        if (
            broken["on"]
            and request.messages[0].content.startswith("TASK: map")
            and "Chapter Two" in request.messages[-1].content
        ):
            raise ProviderError("odd", 418)
        return translator_responder(request)

    mock = MockProvider(responder=responder)
    bible = _prescan(db, vol, mock)
    assert {c.name for c in bible.characters} == {"Rin", "Tomo"}
    assert repo.latest_event(conn, volume_id=vol, kind="prescan.map_failed") is not None
    # the next run only redoes the missing chapter's map
    broken["on"] = False
    before = len(mock.calls)
    _prescan(db, vol, mock)
    maps = [c for c in mock.calls[before:] if c.messages[0].content.startswith("TASK: map")]
    assert len(maps) == 1


def test_checkpoints_are_tied_to_prompt_version_and_model(tmp_path: Path) -> None:
    # A changed prompt or model used to reuse old map results.
    db, _conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    n = len(mock.calls)
    _prescan(db, vol, mock)
    assert len(mock.calls) == n + 1  # same version and model: only reduce reruns
    _prescan(db, vol, mock, map_model="other")
    assert len(mock.calls) == n + 1 + n  # other map model: cast and maps rerun too


def test_reduce_asks_for_relation_facts_and_leaves_the_words_to_the_rules() -> None:
    # 2026-12-09: two prompt rounds (p1-v6, red-v2) could not make the model pick tôi/ông for a
    # bickering couple; red-v3 asks for facts only and xungho.toml turns them into words.
    from yomiflow.content.bible.xungho import AGES, BONDS, TONES

    system = prompts.REDUCE_SYSTEM
    assert system.startswith("TASK: reduce")
    assert '"relation"' in system
    for value in (*BONDS, *AGES, *TONES):
        assert value in system, value
    # The word conventions live in the rule table now, not in the prompt.
    assert "tôi/ông" not in system and "mặc định tớ/cậu" not in system
    check = system.split("Bước 4")[1]
    assert "-san" in check and "same" in check and "lovers" in check
    # An early prompt used the benchmark book's narrator as its example; spelled split so the
    # name itself does not ship in the tests.
    assert "nuku" + "mizu" not in system.casefold()
    # The edge-fix fallback still chooses words itself.
    assert "mặc định tớ/cậu" in prompts.EDGE_FIX_SYSTEM


def test_map_tones_can_say_what_reduce_needs() -> None:
    # Real red-v3 runs got bond/age right but tone "unknown" for bickering pairs: the map's
    # tone labels had no "teasing", so reduce never saw evidence of it (p1-v7).

    assert prompts.MAP_SYSTEM.startswith("TASK: map")
    shape = prompts.MAP_SYSTEM.split('"tone": "')[1].split('"')[0].split("|")
    assert {"teasing", "cold", "polite"} <= set(shape)
    assert "bicker" in prompts.MAP_SYSTEM
    assert prompts.PROMPT_VERSION == "p1-v7"


def _relation_reduced() -> dict[str, object]:
    return {
        "characters": [
            {"name": "Aoi", "gender": "female"},
            {"name": "Haru", "gender": "male"},
            {"name": "Rin", "gender": "female"},
            {"name": "Ken", "gender": "male"},
        ],
        "edges": [
            # rule wins over the model's habit
            {
                "src": "Aoi",
                "dst": "Haru",
                "self_term": "tôi",
                "other_term": "cậu",
                "relation": {"bond": "classmate", "age": "same", "tone": "warm"},
            },
            # a rule fixes terms the model got wrong (a name) or left empty
            {
                "src": "Haru",
                "dst": "Aoi",
                "self_term": "tôi",
                "other_term": "Aoi-chan",
                "relation": {"bond": "childhood_friend", "age": "same", "tone": "teasing"},
            },
            {
                "src": "Aoi",
                "dst": "Rin",
                "self_term": "",
                "other_term": "",
                "relation": {"bond": "senior_junior", "age": "younger", "tone": "polite"},
            },
            # no rule for a boss: the model's suggestion stays
            {
                "src": "Rin",
                "dst": "Haru",
                "self_term": "chị",
                "other_term": "em",
                "relation": {"bond": "work", "age": "older", "tone": "polite"},
            },
            # archaic register: the rule table has nothing for it yet
            {
                "src": "Ken",
                "dst": "Haru",
                "self_term": "ta",
                "other_term": "ngươi",
                "relation": {"bond": "stranger", "age": "same", "tone": "cold"},
            },
            # no facts at all (an old-style reply)
            {"src": "Haru", "dst": "Rin", "self_term": "em", "other_term": "chị"},
            # values outside the lists do not reject the paid reply
            {
                "src": "Haru",
                "dst": "Ken",
                "self_term": "tớ",
                "other_term": "cậu",
                "relation": {"bond": "bestie", "age": " Same ", "tone": None},
            },
        ],
    }


def test_reduce_relation_is_turned_into_terms_by_the_rule_table() -> None:
    from yomiflow.content.bible.xungho import Relation
    from yomiflow.engines.prescan.reduce import reduced_to_bible
    from yomiflow.engines.prescan.schema import Reduced

    bible = reduced_to_bible(Reduced.model_validate(_relation_reduced()), series="S", volume=1)
    got = {(e.src, e.dst): (e.self_term, e.other_term, e.terms_from) for e in bible.edges}
    assert got == {
        ("aoi", "haru"): ("tớ", "cậu", "rule:classmates"),
        ("haru", "aoi"): ("tôi", "bà", "rule:childhood_bicker_f"),
        ("aoi", "rin"): ("em", "chị", "rule:junior_to_f"),
        ("rin", "haru"): ("chị", "em", "llm"),
        ("ken", "haru"): ("ta", "ngươi", "llm"),
        ("haru", "rin"): ("em", "chị", "llm"),
        ("haru", "ken"): ("tớ", "cậu", "llm"),
    }
    by_pair = {e.pair(): e for e in bible.edges}
    assert by_pair[("aoi", "haru")].relation == Relation(bond="classmate", age="same", tone="warm")
    assert by_pair[("haru", "ken")].relation == Relation(age="same")  # unknown values dropped
    assert by_pair[("haru", "rin")].relation is None
    assert by_pair[("haru", "aoi")].call_name == "Aoi-chan"  # the name moves where names go


def test_reduce_keeps_the_models_pair_and_follows_the_address_style() -> None:
    from yomiflow.engines.prescan.reduce import reduced_to_bible
    from yomiflow.engines.prescan.schema import Reduced

    reduced = Reduced.model_validate(_relation_reduced())
    modern = {e.pair(): e for e in reduced_to_bible(reduced, series="S", volume=1).edges}
    # The rule's words win, but what the model said is kept for a later style switch.
    assert modern[("aoi", "haru")].suggested == ("tôi", "cậu")
    assert modern[("aoi", "rin")].suggested is None  # the model left the words to the rule
    assert modern[("rin", "haru")].suggested is None  # the model's words are the edge's
    classic = reduced_to_bible(reduced, series="S", volume=1, style="classic")
    assert classic.address_style == "classic"
    by_pair = {e.pair(): e for e in classic.edges}
    assert by_pair[("aoi", "haru")].terms_from == "rule:classic_peer_to_m"
    # No classic rule and no words: fix_edges (given the style) must ask; here it is dropped.
    assert ("aoi", "rin") not in by_pair


def test_reduce_uses_the_rules_it_is_given() -> None:
    from yomiflow.content.bible.xungho import Rule
    from yomiflow.engines.prescan.reduce import reduced_to_bible
    from yomiflow.engines.prescan.schema import Reduced

    mine = Rule(id="classmates", label="x", bond=["classmate"], terms=("mình", "cậu"))
    bible = reduced_to_bible(
        Reduced.model_validate(_relation_reduced()), series="S", volume=1, rules=[mine]
    )
    aoi = next(e for e in bible.edges if e.pair() == ("aoi", "haru"))
    assert (aoi.self_term, aoi.other_term, aoi.terms_from) == ("mình", "cậu", "rule:classmates")


def test_edges_no_rule_decides_are_repaired_not_dropped() -> None:
    # Review of red-v3: the prompt allows empty terms, but a pair no rule covers (a colleague,
    # a gendered rule with an unknown gender) then vanished from the bible without a word.
    from yomiflow.engines.prescan.edges import fix_edges
    from yomiflow.engines.prescan.reduce import reduced_to_bible
    from yomiflow.engines.prescan.schema import Reduced

    reduced = Reduced.model_validate(
        {
            "characters": [{"name": "Rin", "gender": "female"}, {"name": "Mo"}],
            "edges": [
                {"src": "Rin", "dst": "Mo", "relation": {"bond": "work", "age": "older"}},
                {"src": "Mo", "dst": "Rin", "relation": {"bond": "senior_junior", "age": "older"}},
            ],
        }
    )
    fix = json.dumps(
        {
            "edges": [
                {"src": "Rin", "dst": "Mo", "self_term": "chị", "other_term": "cậu"},
                {"src": "Mo", "dst": "Rin", "self_term": "tôi", "other_term": "chị"},
            ]
        }
    )
    mock = MockProvider([fix])
    bible = reduced_to_bible(fix_edges(LLMRunner(mock), "m", reduced), series="S", volume=1)
    assert len(mock.calls) == 1
    got = {e.pair(): (e.self_term, e.other_term, e.terms_from) for e in bible.edges}
    assert got == {("rin", "mo"): ("chị", "cậu", "llm"), ("mo", "rin"): ("tôi", "chị", "llm")}
    assert all(e.relation is not None for e in bible.edges)
    # A model that reasons spends the same room on thinking: cut off, the pairs would be lost.
    roomy = MockProvider([fix])
    fix_edges(LLMRunner(roomy, thinking="medium"), "m", reduced)
    assert (roomy.calls[0].max_output_tokens or 0) > (mock.calls[0].max_output_tokens or 0) + 10_000


def test_reduce_prompt_asks_for_master_servant_and_standing() -> None:

    assert prompts.REDUCE_SYSTEM.startswith("TASK: reduce")
    assert "master_servant" in prompts.REDUCE_SYSTEM
    assert "vai vế" in prompts.REDUCE_SYSTEM.casefold()
    assert prompts.REDUCE_VERSION == "red-v4"  # the version pin lives here since red-v4


def _senpai_bible(
    rel_ab: dict[str, str], rel_ba: dict[str, str], call_ab: str
) -> dict[tuple[str, str], tuple[str, str, Any]]:
    from yomiflow.engines.prescan.reduce import reduced_to_bible
    from yomiflow.engines.prescan.schema import Reduced

    reduced = Reduced.model_validate(
        {
            "characters": [
                {"name": "Tanaka", "gender": "male"},
                {"name": "Mori", "gender": "female"},
            ],
            # The model's own words are only a fallback for pairs no rule covers.
            "edges": [
                {
                    "src": "Tanaka",
                    "dst": "Mori",
                    "relation": rel_ab,
                    "call_name": call_ab,
                    "self_term": "tôi",
                    "other_term": "cô",
                },
                {
                    "src": "Mori",
                    "dst": "Tanaka",
                    "relation": rel_ba,
                    "call_name": "Tanaka-kun",
                    "self_term": "tôi",
                    "other_term": "cậu",
                },
            ],
        }
    )
    bible = reduced_to_bible(reduced, series="S", volume=1)
    return {(e.src, e.dst): (e.self_term, e.other_term, e.relation) for e in bible.edges}


@pytest.mark.parametrize("call", ["Mori-senpai", "Senpai", "Mori-sempai", "senpai"])
def test_senpai_in_the_call_name_decides_who_is_older(call: str) -> None:
    # Measured 2026-12-12: one flash reduce gave this pair friend/same (→ tớ/cậu) although he
    # calls her "Mori-senpai"; the editor then proposed chị/em 30 times and QA refused them.
    same = {"bond": "friend", "age": "same", "tone": "unknown"}
    got = _senpai_bible(same, same, call)
    assert got[("tanaka", "mori")][:2] == ("em", "chị")
    assert got[("mori", "tanaka")][:2] == ("chị", "em")
    rel = got[("tanaka", "mori")][2]
    assert rel is not None and (rel.bond, rel.age) == ("friend", "younger")


def test_senpai_turns_a_classmate_bond_into_senior_junior() -> None:
    cls = {"bond": "classmate", "age": "same", "tone": "polite"}
    got = _senpai_bible(cls, cls, "Mori-senpai")
    rel_ab, rel_ba = got[("tanaka", "mori")][2], got[("mori", "tanaka")][2]
    assert rel_ab is not None and (rel_ab.bond, rel_ab.age) == ("senior_junior", "younger")
    assert rel_ba is not None and (rel_ba.bond, rel_ba.age) == ("senior_junior", "older")


@pytest.mark.parametrize(
    ("rel", "age"),
    [
        ({"bond": "sibling", "age": "same", "tone": "warm"}, "same"),  # not a school honorific
        ({"bond": "teacher", "age": "same", "tone": "polite"}, "same"),
        ({"bond": "lovers", "age": "same", "tone": "warm"}, "younger"),  # still lovers
    ],
)
def test_senpai_keeps_family_teacher_and_lover_bonds(rel: dict[str, str], age: str) -> None:
    got = _senpai_bible(rel, rel, "Senpai")
    r = got[("tanaka", "mori")][2]
    assert r is not None and (r.bond, r.age) == (rel["bond"], age)


def _cue_bible(
    rel: dict[str, str], call: str, genders: tuple[str, str] = ("female", "male")
) -> dict[tuple[str, str], Any]:
    """A (first gender) calls B ``call``; both directions start from ``rel``."""
    from yomiflow.engines.prescan.reduce import reduced_to_bible
    from yomiflow.engines.prescan.schema import Reduced

    reduced = Reduced.model_validate(
        {
            "characters": [
                {"name": "Aoi", "gender": genders[0]},
                {"name": "Haru", "gender": genders[1]},
            ],
            "edges": [
                {
                    "src": "Aoi",
                    "dst": "Haru",
                    "relation": rel,
                    "call_name": call,
                    "self_term": "tôi",
                    "other_term": "anh",
                },
                {
                    "src": "Haru",
                    "dst": "Aoi",
                    "relation": rel,
                    "call_name": "Aoi",
                    "self_term": "tôi",
                    "other_term": "cô",
                },
            ],
        }
    )
    return {e.pair(): e for e in reduced_to_bible(reduced, series="S", volume=1).edges}


def test_a_family_honorific_makes_the_speaker_younger_but_keeps_the_bond() -> None:
    # "Onii-sama" ends in -sama but is family: never master_servant.
    calls = [(c, "male", "anh") for c in ("Onii-sama", "Onii-chan", "Aniki", "Big Brother")]
    for call, gender, upper in [*calls, ("Kaede-nee", "female", "chị")]:
        sibling = {"bond": "sibling", "age": "same", "tone": "warm"}
        got = _cue_bible(sibling, call, ("female", gender))
        ab, ba = got[("aoi", "haru")], got[("haru", "aoi")]
        assert (ab.relation.bond, ab.relation.age) == ("sibling", "younger"), call
        assert (ab.self_term, ab.other_term) == ("em", upper), call
        assert (ba.self_term, ba.other_term) == (upper, "em"), call


@pytest.mark.parametrize(
    ("call", "genders", "terms"),
    [
        ("Onii-san", ("male", "female"), ("anh", "em")),
        ("Haru-nii", ("male", "female"), ("anh", "em")),
        ("お兄ちゃん", ("male", "female"), ("anh", "em")),
        ("Onee-san", ("female", "male"), ("chị", "em")),
        ("Big Sis", ("female", "male"), ("chị", "em")),
        ("お姉さん", ("female", "male"), ("chị", "em")),
    ],
)
def test_a_family_word_of_the_other_gender_is_what_the_speaker_calls_themself(
    call: str, genders: tuple[str, str], terms: tuple[str, str]
) -> None:
    # Measured 2026-12-31: a teenager says "Onii-san" of himself to a five-year-old girl. The model
    # had read the pair right, and the cue turned it round: the child became the older one.
    older = {"bond": "friend", "age": "older", "tone": "warm"}
    ab = _cue_bible(older, call, genders)[("aoi", "haru")]
    assert (ab.relation.age, ab.self_term, ab.other_term) == ("older", *terms)
    assert ab.doubt == ""


def test_a_family_word_counts_while_the_listeners_gender_is_unknown() -> None:
    older = {"bond": "friend", "age": "older", "tone": "warm"}
    ab = _cue_bible(older, "Onii-san", ("male", "unknown"))[("aoi", "haru")]
    assert ab.relation.age == "younger"
    assert "Onii-san" in ab.doubt


def test_a_title_turns_a_stranger_into_master_and_servant() -> None:
    for call in ("My lord", "Your Highness", "Ojou-sama", "Goshujin-sama", "Young Master"):
        got = _cue_bible({"bond": "stranger", "age": "unknown", "tone": "polite"}, call)
        ab, ba = got[("aoi", "haru")], got[("haru", "aoi")]
        assert (ab.relation.bond, ab.relation.age) == ("master_servant", "younger"), call
        assert (ab.self_term, ab.other_term) == ("tôi", "ngài"), call
        assert ba.relation.age == "older", call


def test_a_title_between_friends_is_left_to_the_model() -> None:
    # Friends calling each other "milady" in jest: the bond the model saw stays.
    got = _cue_bible({"bond": "friend", "age": "same", "tone": "teasing"}, "Milady")
    assert got[("aoi", "haru")].relation.bond == "friend"
    assert got[("aoi", "haru")].doubt == ""


def test_plain_sama_is_not_a_cue() -> None:
    # A shop clerk's "Tanaka-sama" to a customer says nothing about masters.
    got = _cue_bible({"bond": "stranger", "age": "younger", "tone": "polite"}, "Tanaka-sama")
    assert got[("aoi", "haru")].relation.bond == "stranger"


def test_sensei_makes_the_speaker_younger() -> None:
    got = _cue_bible({"bond": "teacher", "age": "same", "tone": "polite"}, "Haru-sensei")
    assert (got[("aoi", "haru")].self_term, got[("aoi", "haru")].other_term) == ("em", "thầy")


def test_overriding_the_model_leaves_a_reason_to_review() -> None:
    same = {"bond": "friend", "age": "same", "tone": "unknown"}
    got = _cue_bible(same, "Haru-senpai")
    for pair in (("aoi", "haru"), ("haru", "aoi")):
        assert "Haru-senpai" in got[pair].doubt, pair
    # When the model already agreed there is nothing to doubt.
    agreed = _cue_bible({"bond": "senior_junior", "age": "younger", "tone": "polite"}, "Senpai")
    assert agreed[("aoi", "haru")].doubt == ""


def test_a_name_that_merely_contains_senpai_is_not_an_honorific() -> None:
    same = {"bond": "friend", "age": "same", "tone": "unknown"}
    got = _senpai_bible(same, same, "Senpaiko")
    assert got[("tanaka", "mori")][:2] == ("tớ", "cậu")


def test_an_anchored_call_name_change_inherits_the_pairs_relation() -> None:
    # "relation nếu đổi theo": a later edge that only changes the name has no facts and no words.
    from yomiflow.engines.prescan.reduce import reduced_to_bible
    from yomiflow.engines.prescan.schema import Reduced

    rel = {"bond": "classmate", "age": "same", "tone": "warm"}
    reduced = Reduced.model_validate(
        {
            "characters": [{"name": "Aoi", "gender": "female"}, {"name": "Haru", "gender": "male"}],
            "edges": [
                {"src": "Aoi", "dst": "Haru", "relation": rel, "call_name": "Sato-kun"},
                {"src": "Aoi", "dst": "Haru", "call_name": "Haru", "chapter": 4, "segment": 2},
            ],
        }
    )
    bible = reduced_to_bible(reduced, series="S", volume=1)
    names = [(e.call_name, e.self_term, e.other_term, e.anchor_key()) for e in bible.edges]
    assert names == [("Sato-kun", "tớ", "cậu", (0, 0, 0)), ("Haru", "tớ", "cậu", (1, 4, 2))]


@pytest.mark.parametrize(
    ("raw", "bond"),
    [
        ("classmate", "classmate"),  # a bare string: the bond
        ({"bond": ["classmate"], "age": 1}, "classmate"),  # a list, a number
        (["classmate"], None),  # nothing usable: no relation
        (None, None),
    ],
)
def test_odd_relation_shapes_do_not_reject_the_reply(raw: object, bond: str | None) -> None:
    from yomiflow.engines.prescan.schema import ReducedEdge

    edge = ReducedEdge.model_validate({"src": "A", "dst": "B", "relation": raw})
    assert (edge.relation.relation().bond if edge.relation else None) == bond


def test_fix_edges_skips_edges_a_rule_will_decide() -> None:
    # Paying to repair a name in other_term is wasted when the rule replaces the terms anyway.
    from yomiflow.engines.prescan.edges import fix_edges
    from yomiflow.engines.prescan.schema import Reduced

    reduced = Reduced.model_validate(_relation_reduced())
    mock = MockProvider([])
    assert fix_edges(LLMRunner(mock), "m", reduced) == reduced
    assert mock.calls == []


def test_a_broken_user_rule_file_stops_phase1_before_any_call(tmp_path: Path) -> None:
    from support.epub_builder import Chapter, build_epub

    from yomiflow.content.bible.xungho import RulesError
    from yomiflow.infra.store.db import connect
    from yomiflow.shared.paths import config_dir
    from yomiflow.usecases import services
    from yomiflow.usecases.config import Settings
    from yomiflow.usecases.library.importing import import_epub

    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    conn = connect(settings.db_path)
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", "<p>Hi.</p>")], title="B")
    vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S", volume=1)
    config_dir().mkdir(parents=True, exist_ok=True)
    (config_dir() / "xungho.toml").write_text("not toml [", encoding="utf-8")
    with pytest.raises(RulesError):
        services.prescan(settings, vid)
    assert conn.execute("SELECT COUNT(*) FROM llm_call").fetchone()[0] == 0


def test_reduce_version_is_recorded_but_does_not_drop_map_checkpoints(tmp_path: Path) -> None:

    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    n = len(mock.calls)
    done = repo.latest_event(conn, volume_id=vol, kind="prescan.done")
    assert done is not None and done["reduce_version"] == prompts.REDUCE_VERSION
    _prescan(db, vol, mock)
    assert len(mock.calls) == n + 1  # only reduce reruns: its version is not a checkpoint key


def test_rerunning_phase1_replaces_this_volumes_proposals(tmp_path: Path) -> None:
    # A rerun used to stack edges with different anchors instead of replacing them.
    db, conn, vol = fixture_volume(tmp_path)
    runs = {"n": 0}

    def responder(request: LLMRequest) -> str:
        reply = translator_responder(request)
        if request.messages[0].content.startswith("TASK: reduce"):
            runs["n"] += 1
            data = json.loads(reply)
            data["edges"][0]["chapter"] = runs["n"]  # a different anchor every run
            data["edges"][0]["segment"] = 2
            return json.dumps(data)
        return reply

    mock = MockProvider(responder=responder)
    first = _prescan(db, vol, mock)
    second = _prescan(db, vol, mock)
    assert len(second.edges) == len(first.edges)
    assert sorted(e.anchor_key() for e in second.edges) != sorted(
        e.anchor_key() for e in first.edges
    )
    # a reviewed edge from an earlier run stays
    bible = load_bible(conn, 1)
    bible.edges[0].status = "confirmed"
    reviewed = bible.edges[0].anchor_key()
    save_bible(conn, 1, bible)
    third = _prescan(db, vol, mock)
    assert reviewed in {e.anchor_key() for e in third.edges}


def test_address_changes_across_chapters_become_anchor_hints() -> None:
    # The map already records how each pair addresses each other per chapter.
    from yomiflow.engines.prescan.cues import address_shifts
    from yomiflow.engines.prescan.reduce import aggregate
    from yomiflow.engines.prescan.schema import CastList, ChapterFacts, Interaction

    def said(seg: int, address: str) -> Interaction:
        return Interaction(speaker="Rin", addressee="Tomo", segment=seg, address=address)

    maps = {
        1: ChapterFacts(interactions=[said(3, "Tomo-san"), said(9, "Tomo-san")]),
        2: ChapterFacts(interactions=[said(5, "Tomo"), said(7, "Tomo")]),
        3: ChapterFacts(interactions=[said(2, "Tomo")]),
        4: ChapterFacts(interactions=[said(4, "Tomo-kun")]),  # a one-off: no lasting shift
        5: ChapterFacts(interactions=[said(1, "Tomo")]),
    }
    shifts = address_shifts(maps)
    assert shifts == ['ch2#5: Rin → Tomo gọi "Tomo" (trước: "Tomo-san")']
    digest = aggregate(CastList(), maps)
    assert "# Detected address changes" in digest and shifts[0] in digest


def test_failed_map_is_reported_and_does_not_shrink_the_bible(tmp_path: Path) -> None:
    from yomiflow.infra.llm.errors import ProviderError

    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    before = _prescan(db, vol, mock)

    # a rerun under a new map model where chapter two's map fails
    def responder(request: LLMRequest) -> str:
        if (
            request.messages[0].content.startswith("TASK: map")
            and "Chapter Two" in request.messages[-1].content
        ):
            raise ProviderError("odd", 418)
        return translator_responder(request)

    after = _prescan(db, vol, MockProvider(responder=responder), map_model="other")
    done = repo.latest_event(conn, volume_id=vol, kind="prescan.done")
    assert done is not None and done["map_failed"] == [2]
    assert len(after.edges) >= len(before.edges)  # the partial run replaced nothing


def test_account_errors_during_map_stop_phase1(tmp_path: Path) -> None:
    from yomiflow.infra.llm.errors import FatalProviderError, ProviderError

    db, _conn, vol = fixture_volume(tmp_path)

    def fatal(request: LLMRequest) -> str:
        if request.messages[0].content.startswith("TASK: map"):
            raise FatalProviderError("402", 402)
        return translator_responder(request)

    with pytest.raises(FatalProviderError):
        _prescan(db, vol, MockProvider(responder=fatal))

    def broken(request: LLMRequest) -> str:
        if request.messages[0].content.startswith("TASK: map"):
            raise ProviderError("odd", 418)
        return translator_responder(request)

    # Every chapter failed: the first chapter's own error, so the app keeps its kind and code.
    with pytest.raises(ProviderError, match="odd") as raised:
        _prescan(db, vol, MockProvider(responder=broken), map_model="x")
    assert raised.value.status == 418


def test_a_rerun_keeps_the_words_a_person_wrote(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    bible = load_bible(conn, 1)
    mine = bible.edges[0]  # from an imported notebook: theirs, not marked as reviewed
    mine.self_term, mine.other_term, mine.terms_from = "em", "anh", "user"
    save_bible(conn, 1, bible)
    again = _prescan(db, vol, mock)
    [kept] = [e for e in again.edges if (e.src, e.dst) == (mine.src, mine.dst)]
    assert (kept.self_term, kept.other_term, kept.terms_from) == ("em", "anh", "user")
    assert [(p.src, p.dst) for p in again.proposals] == [(mine.src, mine.dst)]


def test_a_rerun_that_ends_early_never_leaves_a_new_notebook_approved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    repo.approve_bible(conn, vol)
    bible = load_bible(conn, 1)
    bible.edges.clear()  # so that the rerun has something to write
    save_bible(conn, 1, bible)
    before = load_bible(conn, 1)
    add_event = repo.add_event

    def dies(conn: Any, *, kind: str, **kw: Any) -> None:
        if kind == "prescan.done":
            raise KeyboardInterrupt
        add_event(conn, kind=kind, **kw)

    monkeypatch.setattr(repo, "add_event", dies)
    with pytest.raises(KeyboardInterrupt):
        _prescan(db, vol, mock)
    assert repo.bible_approved(conn, vol) and load_bible(conn, 1) == before
    monkeypatch.setattr(repo, "add_event", add_event)
    assert _prescan(db, vol, mock).edges and not repo.bible_approved(conn, vol)


def test_rerun_keeps_one_proposal_against_a_reviewed_edge(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    terms = {"self": "tớ"}

    def responder(request: LLMRequest) -> str:
        reply = translator_responder(request)
        if request.messages[0].content.startswith("TASK: reduce"):
            data = json.loads(reply)
            data["edges"][0]["self_term"] = terms["self"]
            return json.dumps(data)
        return reply

    mock = MockProvider(responder=responder)
    _prescan(db, vol, mock)
    bible = load_bible(conn, 1)
    bible.edges[0].status = "confirmed"
    save_bible(conn, 1, bible)
    terms["self"] = "mình"
    _prescan(db, vol, mock)
    terms["self"] = "tôi"
    third = _prescan(db, vol, mock)
    assert len(third.proposals) == 1 and third.proposals[0].self_term == "tôi"


def test_merge_bibles_never_reissues_a_merged_code() -> None:
    from yomiflow.content.bible.merge import merge_bibles
    from yomiflow.content.bible.model import Character

    series = Bible(
        series="S", characters=[Character(id="haruto", code="ha", name="Haruto", old_codes=["yu"])]
    )
    fresh = Bible(series="S", characters=[Character(id="yuki", code="yu", name="Yuki")])
    merged = merge_bibles(series, fresh, volume=2)
    yuki = merged.by_id("yuki")
    assert yuki is not None and yuki.code not in {"yu", "ha"}
    assert merged.character("yu") is merged.by_id("haruto")


def test_address_shifts_compare_the_name_called_not_the_commentary() -> None:
    # Real map data (benchmark book): `address` is prose with tone, e.g. "calls him 'Sensei', dry".
    # Comparing whole strings flagged 19 shifts, most of them only a change of tone.
    from yomiflow.engines.prescan.cues import address_shifts
    from yomiflow.engines.prescan.schema import ChapterFacts, Interaction

    def said(seg: int, address: str) -> Interaction:
        return Interaction(speaker="Hina", addressee="Nishi", segment=seg, address=address)

    maps = {
        1: ChapterFacts(interactions=[said(4, "calls him 'Nishimura', polite")]),
        2: ChapterFacts(interactions=[said(2, "calls him 'Nishimura', casual, uses 'boku'")]),
        3: ChapterFacts(interactions=[said(6, "calls him 'Nishin', casual")]),
        4: ChapterFacts(interactions=[said(1, "calls him 'Nishin'")]),
        5: ChapterFacts(interactions=[said(3, "calls him nothing, scolding")]),
        6: ChapterFacts(interactions=[said(5, "calls him 'Nishin', flirty")]),
    }
    shifts = address_shifts(maps)
    assert shifts == ['ch3#6: Hina → Nishi gọi "Nishin" (trước: "Nishimura")']


def test_call_name_change_with_same_pronouns_keeps_its_anchor() -> None:
    # Measured on the benchmark book: Hina says "Nishimura" then "Nishin" with the same tôi/cậu. The
    # merge treated the later edge as a duplicate and every anchor was lost (0 of 16).
    from yomiflow.content.bible.merge import merge_bibles
    from yomiflow.content.bible.model import Anchor, Character, Edge

    def bible(*edges: Edge) -> Bible:
        chars = [Character(id="le", name="Hina"), Character(id="nu", name="Nishi")]
        return Bible(series="S", characters=chars, edges=list(edges))

    base = Edge(src="le", dst="nu", self_term="tôi", other_term="cậu", call_name="Nishimura")
    shift = base.model_copy(update={"call_name": "Nishin", "anchor": Anchor(chapter=5, segment=77)})
    same = shift.model_copy(update={"anchor": Anchor(chapter=7, segment=3)})  # still "Nishin"
    merged = merge_bibles(Bible(series="S"), bible(base, shift, same), volume=1)
    assert [(e.call_name, e.anchor_key()) for e in merged.edges] == [
        ("Nishimura", (0, 0, 0)),
        ("Nishin", (1, 5, 77)),
    ]
    again = merge_bibles(merged, bible(base, shift, same), volume=1)  # a rerun adds nothing
    assert len(again.edges) == 2


def test_verify_chapter_facts_drops_hallucinated_quotes() -> None:
    from yomiflow.engines.prescan.chapter_map import verify_chapter_facts
    from yomiflow.engines.prescan.schema import ChapterFacts, Interaction

    text = (
        "[1] “I can’t believe you’re late again, Tomo-kun! Please hurry up right now!” Rin shouted."
    )
    facts = ChapterFacts(
        interactions=[
            Interaction(
                speaker="Rin",
                addressee="Tomo",
                segment=1,
                quote="I can't believe you're late again, Tomo-kun!",
                address="Tomo-kun",
            ),
            Interaction(
                speaker="Rin",
                addressee="Tomo",
                segment=1,
                quote="...you're late again, Tomo-kun!",
                address="Tomo-kun-lead",
            ),
            Interaction(
                speaker="Rin",
                addressee="Tomo",
                segment=1,
                quote="I can't believe... hurry up right now!",
                address="Tomo-kun-mid",
            ),
            Interaction(
                speaker="Rin",
                addressee="Tomo",
                segment=1,
                quote="You are totally making this up out of thin air.",
                address="Senpai",
            ),
            Interaction(
                speaker="Tomo",
                addressee="Rin",
                segment=1,
                quote="Sorry!",  # short quote kept
                address="Rin",
            ),
        ]
    )
    verified = verify_chapter_facts(facts, text)
    assert [it.address for it in verified.interactions] == [
        "Tomo-kun",
        "Tomo-kun-lead",
        "Tomo-kun-mid",
        "Rin",
    ]


def test_sample_takes_head_middle_and_tail_when_truncated() -> None:
    from yomiflow.engines.prescan.chapter_map import sample_text

    chapter = "HEAD" + ("a" * 1000) + "MIDDLE" + ("b" * 1000) + "TAIL"
    sampled = sample_text([chapter], 1000)
    assert "HEAD" in sampled
    assert "MIDDLE" in sampled
    assert "TAIL" in sampled
    assert "[…]" in sampled


def test_checkpoint_reduce_reuses_reply_and_invalidates_on_model_change(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r1",
        checkpoint_reduce=True,
    )
    calls = len(mock.calls)
    # Same inputs + same reduce model -> reduce comes from checkpoint (0 new calls).
    run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r1",
        checkpoint_reduce=True,
    )
    assert len(mock.calls) == calls
    # Different reduce model -> checkpoint misses and reduce runs again.
    run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r2",
        checkpoint_reduce=True,
    )
    assert len(mock.calls) == calls + 1


def test_prescan_warms_prefix_cache_before_parallel_map(tmp_path: Path) -> None:
    import threading
    import time

    db, _conn, vol = fixture_volume(tmp_path)
    lock = threading.Lock()
    events: list[str] = []

    def responder(request: LLMRequest) -> str:
        sys_text = request.messages[0].content
        if sys_text.startswith("TASK: map"):
            tag = "ch1" if "# Chapter 1" in request.messages[-1].content else "other"
            with lock:
                events.append(f"start:{tag}")
            if tag == "ch1":
                time.sleep(0.05)
            with lock:
                events.append(f"end:{tag}")
        return translator_responder(request)

    mock = MockProvider(responder=responder)
    run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
        concurrency=4,
    )
    assert events.index("end:ch1") < events.index("start:other")


def test_compact_reduce_uses_compact_system_and_version(tmp_path: Path) -> None:

    db, conn, vol = fixture_volume(tmp_path)
    seen_sys: list[str] = []

    def responder(request: LLMRequest) -> str:
        sys_text = request.messages[0].content
        if sys_text.startswith("TASK: reduce"):
            seen_sys.append(sys_text)
        return translator_responder(request)

    mock = MockProvider(responder=responder)
    run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
        compact_reduce=True,
    )
    assert seen_sys == [prompts.REDUCE_SYSTEM_COMPACT]
    assert "name_vi" in seen_sys[0] and '"id"' not in seen_sys[0]
    assert "Hepburn" in prompts.REDUCE_SYSTEM_COMPACT_JA
    done = repo.latest_event(conn, volume_id=vol, kind="prescan.done")
    assert done is not None and done["reduce_version"] == prompts.REDUCE_VERSION_COMPACT


def _with_reduce_reply(reply: dict[str, object]) -> Callable[[LLMRequest], str]:
    def responder(request: LLMRequest) -> str:
        if request.messages[0].content.startswith("TASK: reduce"):
            return json.dumps(reply)
        return translator_responder(request)

    return responder


def _checkpointed(db: Path, vol: int, mock: MockProvider) -> Bible:
    return run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
        checkpoint_reduce=True,
    )


@pytest.mark.parametrize(
    "reply",
    [
        {},
        {"error": "busy"},
        {"bible": {"characters": [{"name": "Rin"}]}},
        {"characters": [{"name": " "}]},
    ],
)
def test_an_empty_reduce_is_refused_and_a_rerun_repairs_it(
    tmp_path: Path, reply: dict[str, object]
) -> None:
    # Every field of the reply has a default, so these passed as a finished notebook without
    # characters, were checkpointed, and the whole volume was translated with it.
    from yomiflow.infra.llm.jsonout import BadJSONError
    from yomiflow.shared.errors import code_of

    db, conn, vol = fixture_volume(tmp_path)
    broken = MockProvider(responder=_with_reduce_reply(reply))
    with pytest.raises(BadJSONError) as err:
        _checkpointed(db, vol, broken)
    assert code_of(err.value) == ("notebook_unusable", {"model": "r"})
    reduces = [c for c in broken.calls if c.messages[0].content.startswith("TASK: reduce")]
    assert len(reduces) == 2  # asked once more, told what was missing
    assert "characters" in reduces[1].messages[-1].content
    assert not repo.phase1_done(conn, vol)
    healthy = MockProvider(responder=translator_responder)
    assert {c.name for c in _checkpointed(db, vol, healthy).characters} == {"Rin", "Tomo"}
    assert len(healthy.calls) == 1  # cast and maps were kept; only the reduce is paid again


def test_a_stored_empty_reduce_is_not_reused(tmp_path: Path) -> None:
    # Checkpoints written before the check existed must not keep the notebook empty for ever.
    db, conn, vol = fixture_volume(tmp_path)
    _checkpointed(db, vol, MockProvider(responder=translator_responder))
    changed = conn.execute(
        "UPDATE prescan_result SET data = ? WHERE stage LIKE 'reduce@%'",
        ('{"characters": [], "edges": [], "glossary": []}',),
    ).rowcount
    assert changed == 1
    mock = MockProvider(responder=translator_responder)
    _checkpointed(db, vol, mock)
    assert len(mock.calls) == 1


def test_a_book_without_named_characters_still_gets_a_notebook(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)

    def responder(request: LLMRequest) -> str:
        system = request.messages[0].content
        if system.startswith("TASK: cast"):
            return json.dumps({"narrator": None, "characters": []})
        if system.startswith("TASK: map"):
            return json.dumps({"present": [], "interactions": []})
        return json.dumps(
            {"characters": [], "edges": [], "glossary": [{"source": "Guild", "target": "Hội"}]}
        )

    mock = MockProvider(responder=responder)
    bible = _checkpointed(db, vol, mock)
    assert bible.characters == [] and [g.source for g in bible.glossary] == ["Guild"]
    assert repo.phase1_done(conn, vol)
    calls = len(mock.calls)
    _checkpointed(db, vol, mock)
    assert len(mock.calls) == calls  # and its empty character list is a valid checkpoint


@pytest.mark.parametrize(
    ("names", "reply", "accepted"),
    [
        (["Narrator"], {"characters": [], "edges": [], "glossary": []}, True),
        (["Narrator"], {}, False),  # the key is missing: not an answer
        (["Narrator"], {"characters": [], "edges": [{"src": "A", "dst": "B"}]}, False),
        (["Rin", "Tomo", "Aoi"], {"characters": [], "edges": [], "glossary": []}, False),
    ],
)
def test_a_tiny_cast_may_reduce_to_no_characters_when_the_model_insists(
    tmp_path: Path, names: list[str], reply: dict[str, object], accepted: bool
) -> None:
    # A short story told by an unnamed narrator could never finish Phase 1.
    from yomiflow.infra.llm.jsonout import BadJSONError

    db, conn, vol = fixture_volume(tmp_path)
    reduces: list[int] = []

    def responder(request: LLMRequest) -> str:
        system = request.messages[0].content
        if system.startswith("TASK: cast"):
            return json.dumps({"narrator": None, "characters": [{"name": n} for n in names]})
        if system.startswith("TASK: map"):
            return json.dumps({"present": [], "interactions": []})
        reduces.append(1)
        return json.dumps(reply)

    mock = MockProvider(responder=responder)
    if accepted:
        assert _checkpointed(db, vol, mock).characters == []
    else:
        with pytest.raises(BadJSONError):
            _checkpointed(db, vol, mock)
    assert len(reduces) == 2  # asked once more either way
    assert repo.phase1_done(conn, vol) is accepted


NO_RULE = {
    "characters": [{"name": "Rin", "gender": "female"}, {"name": "Tomo", "gender": "male"}],
    # No rule says how colleagues of one age talk, and the model left the words out.
    "edges": [
        {"src": "Rin", "dst": "Tomo", "relation": {"bond": "work", "age": "same", "tone": "polite"}}
    ],
}


@pytest.mark.parametrize(
    "error",
    [BudgetExceededError("hết ngân sách"), FatalProviderError("401"), AccountError("quota")],
)
def test_a_pair_is_not_lost_when_nobody_could_be_asked_about_it(
    tmp_path: Path, error: Exception
) -> None:
    """The step said it was done, and the pair was missing from the notebook for good."""
    db, _conn, vol = fixture_volume(tmp_path)
    asked: list[str] = []
    failing = [error]

    def answer(request: LLMRequest) -> str:
        task = request.messages[0].content.splitlines()[0]
        asked.append(task)
        if task == "TASK: reduce":
            return json.dumps(NO_RULE)
        if task == "TASK: fix edges":
            if failing:
                raise failing.pop()
            return json.dumps(
                {"edges": [{"src": "Rin", "dst": "Tomo", "self_term": "tôi", "other_term": "anh"}]}
            )
        return translator_responder(request)

    waits: list[str] = []
    mock = MockProvider(responder=answer)
    kw: dict[str, Any] = dict(
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
        checkpoint_reduce=True,
        before_call=waits.append,
    )
    with pytest.raises(type(error)):
        run_prescan(db, vol, **kw)
    assert len(waits) == len(asked)  # off-peak hours and Stop count for this call too

    asked.clear()
    bible = run_prescan(db, vol, **kw)
    assert [(e.src, e.self_term, e.other_term) for e in bible.edges] == [("rin", "tôi", "anh")]
    assert asked == ["TASK: fix edges"]  # everything before it was kept
    asked.clear()
    run_prescan(db, vol, **kw)
    assert asked == []


def test_names_in_kanji_stay_different_people(tmp_path: Path) -> None:
    from yomiflow.engines.prescan.reduce import reduced_to_bible
    from yomiflow.engines.prescan.schema import Reduced

    friends = {"bond": "friend", "age": "same", "tone": "rough"}
    reduced = Reduced.model_validate(
        {
            "characters": [{"name": n, "gender": "male"} for n in ("佐藤", "水城", "高橋")],
            "edges": [{"src": "佐藤", "dst": "高橋", "relation": friends}],
        }
    )
    fresh = reduced_to_bible(reduced, series="S", volume=1)
    for bible in (fresh, merge_bibles(Bible(series="S"), fresh, volume=1)):
        names = {c.id: c.name for c in bible.characters}
        assert len(names) == 3
        assert [(names[e.src], names[e.dst]) for e in bible.edges] == [("佐藤", "高橋")]


def test_the_narrator_is_who_has_the_name_not_who_has_it_as_a_code(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    series = repo.get_volume(conn, vol).series_id
    people = [("Yuki", "yu"), ("Yu", "y1")]
    known = [Character(id=n.lower(), name=n, code=code) for n, code in people]
    save_bible(conn, series, Bible(series="S", characters=known))
    conn.commit()

    def answer(request: LLMRequest) -> str:
        task = request.messages[0].content.splitlines()[0]
        if task == "TASK: map":
            return json.dumps({"present": ["Yu"], "narrator": "yu"})
        return json.dumps({"characters": [{"name": n, "gender": "female"} for n, _ in people]})

    bible = _prescan(db, vol, MockProvider(responder=answer))
    assert {p.character for p in bible.pov} == {"yu"}


@pytest.mark.parametrize(
    ("known", "reduced", "narrator"),
    [
        # Volume 2 has somebody new whose name in kanji comes to the same id.
        (["佐藤"], [{"name": "水城"}], "佐藤"),
        # The model takes Aoi for a nickname of Rin; the series knows both.
        (["Rin", "Aoi"], [{"name": "Rin", "aliases": ["Aoi"]}], "Aoi"),
    ],
)
def test_a_narrator_only_the_series_knows_is_not_taken_for_somebody_else(
    tmp_path: Path, known: list[str], reduced: list[dict[str, Any]], narrator: str
) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    series = repo.get_volume(conn, vol).series_id
    before = Bible(series="S")
    for name in known:
        before.characters.append(Character(id=free_id(before, slugify(name)), name=name))
    assign_codes(before)
    save_bible(conn, series, before)
    conn.commit()

    def answer(request: LLMRequest) -> str:
        task = request.messages[0].content.splitlines()[0]
        if task == "TASK: map":
            return json.dumps({"present": [narrator], "narrator": narrator})
        return json.dumps({"characters": reduced})

    bible = _prescan(db, vol, MockProvider(responder=answer))
    names = {c.id: c.name for c in bible.characters}
    assert {names[p.character] for p in bible.pov} == {narrator}
    assert sorted(names.values()) == sorted({*known, *(r["name"] for r in reduced)})


def test_resumable_prescan_waits_even_after_one_good_map(tmp_path: Path) -> None:
    from yomiflow.infra.llm.errors import ConnectionLostError
    from yomiflow.infra.llm.runtime import StopSignal

    db, conn, vol = fixture_volume(tmp_path)
    cancel = StopSignal()
    cancel.resumable = True

    def responder(request: LLMRequest) -> str:
        if (
            request.messages[0].content.startswith("TASK: map")
            and "Chapter Two" in request.messages[-1].content
        ):
            raise ConnectionLostError("offline")
        return translator_responder(request)

    runner = _runner(MockProvider(responder=responder))
    with pytest.raises(ConnectionLostError):
        run_prescan(
            db,
            vol,
            map_runner=runner,
            map_model="m",
            reduce_runner=runner,
            reduce_model="r",
            cancel=cancel,
            concurrency=1,
        )
    assert repo.latest_event(conn, volume_id=vol, kind="prescan.done") is None
    resumed = MockProvider(responder=translator_responder)
    _prescan(db, vol, resumed)
    maps = [r for r in resumed.calls if r.messages[0].content.startswith("TASK: map")]
    assert len(maps) == 1 and "Chapter Two" in maps[0].messages[-1].content
