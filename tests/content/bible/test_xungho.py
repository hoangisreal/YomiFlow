"""Address-term rules: relation attributes → Vietnamese pronoun pair (ADR-0004)."""

from pathlib import Path

import pytest

from yomiflow.content.bible import xungho
from yomiflow.content.bible.model import Bible, Character, Edge, derive_terms
from yomiflow.content.bible.terms import is_address_term
from yomiflow.content.bible.xungho import Relation, RulesError, load_rules, resolve

M, F = "male", "female"

# Pairs checked against a human Vietnamese translation of a school light novel (2026-12-09); the
# characters are renamed so no cast list from the book ships with the code:
# (who → who, relation, A's gender, B's gender) → (A's self term, A's term for B).
HUMAN_PAIRS = [
    ("Aoyama → Nishimura", Relation(bond="classmate", age="same", tone="warm"), F, M, "tớ", "cậu"),
    (
        "Nishimura → Aoyama",
        Relation(bond="classmate", age="same", tone="polite"),
        M,
        F,
        "tớ",
        "cậu",
    ),
    (
        "Shiraishi → Nishimura",
        Relation(bond="friend", age="same", tone="teasing"),
        F,
        M,
        "tớ",
        "cậu",
    ),
    (
        "Kohinata → Nishimura",
        Relation(bond="classmate", age="same", tone="polite"),
        F,
        M,
        "tớ",
        "cậu",
    ),
    (
        "Aoyama → Hasegawa",
        Relation(bond="childhood_friend", age="same", tone="teasing"),
        F,
        M,
        "tôi",
        "ông",
    ),
    (
        "Hasegawa → Aoyama",
        Relation(bond="childhood_friend", age="same", tone="teasing"),
        M,
        F,
        "tôi",
        "bà",
    ),
    ("Kirishima → Takeda", Relation(bond="lovers", age="same", tone="teasing"), F, M, "tôi", "ông"),
    ("Takeda → Kirishima", Relation(bond="lovers", age="same", tone="teasing"), M, F, "tôi", "bà"),
    ("Kirishima → Nishimura", Relation(bond="senior_junior", age="older"), F, M, "chị", "em"),
    ("Nishimura → Kirishima", Relation(bond="senior_junior", age="younger"), M, F, "em", "chị"),
    ("Takeda → Nishimura", Relation(bond="senior_junior", age="older"), M, M, "anh", "em"),
    ("Kohinata → Takeda", Relation(bond="senior_junior", age="younger"), F, M, "em", "anh"),
    ("Yui → Nishimura", Relation(bond="sibling", age="younger"), F, M, "em", "anh"),
    ("Nishimura → Yui", Relation(bond="sibling", age="older"), M, F, "anh", "em"),
    ("Natsume → Nishimura", Relation(bond="teacher", age="older"), F, M, "cô", "em"),
    ("Nishimura → Natsume", Relation(bond="teacher", age="younger"), M, F, "em", "cô"),
]


@pytest.mark.parametrize(("who", "rel", "a", "b", "self_term", "other_term"), HUMAN_PAIRS)
def test_default_rules_match_the_human_translation(
    who: str, rel: Relation, a: str, b: str, self_term: str, other_term: str
) -> None:
    got = resolve(rel, a_gender=a, b_gender=b, rules=load_rules())
    assert got is not None, who
    assert (got.self_term, got.other_term) == (self_term, other_term), who


def test_every_default_rule_is_valid_and_labelled() -> None:
    rules = load_rules()
    assert len({r.id for r in rules}) == len(rules)
    for r in rules:
        assert is_address_term(r.self_term) and is_address_term(r.other_term), r.id
        assert r.label, r.id
    # Every value the model may choose has a Vietnamese label for the review screen.
    assert set(xungho.BOND_LABELS) == set(xungho.BONDS)
    assert set(xungho.TONE_LABELS) == set(xungho.TONES)
    assert set(xungho.AGE_LABELS) == set(xungho.AGES)


@pytest.mark.parametrize(
    ("rel", "a", "b", "pair"),
    [
        (Relation(bond="lovers", age="same", tone="warm"), M, F, ("anh", "em")),
        (Relation(bond="lovers", age="same", tone="warm"), F, M, ("em", "anh")),
        (Relation(bond="friend", age="same", tone="rough"), M, M, ("tao", "mày")),
        (Relation(bond="classmate", age="same", tone="cold"), M, F, ("tôi", "cậu")),
        # Strangers keep a polite distance unless friendly (a kid to a kind older girl).
        (Relation(bond="stranger", age="younger", tone="warm"), M, F, ("em", "chị")),
        (Relation(bond="stranger", age="same", tone="cold"), M, F, ("tôi", "cậu")),
        # Benchmark (Pride and Prejudice): a cold older stranger got the intimate anh/em.
        (Relation(bond="stranger", age="older", tone="cold"), M, F, ("tôi", "cô")),
        (Relation(bond="stranger", age="younger", tone="polite"), F, M, ("tôi", "anh")),
        (Relation(bond="stranger", age="younger", tone="unknown"), F, F, ("tôi", "chị")),
        (Relation(bond="stranger", age="older", tone="polite"), F, M, ("tôi", "cậu")),
    ],
)
def test_bond_age_and_tone_pick_the_pair(
    rel: Relation, a: str, b: str, pair: tuple[str, str]
) -> None:
    got = resolve(rel, a_gender=a, b_gender=b, rules=load_rules())
    assert got is not None and got.pair() == pair


# A real run gave two old sea captains the words of classmates once they laughed together.
@pytest.mark.parametrize(
    ("rel", "a", "b", "elders", "pair"),
    [
        (Relation(bond="friend", age="same", tone="warm"), F, M, (True, True), ("tôi", "ông")),
        (Relation(bond="stranger", age="same", tone="cold"), M, F, (True, True), ("tôi", "bà")),
        (
            Relation(bond="stranger", age="younger", tone="polite"),
            M,
            M,
            (False, True),
            ("tôi", "ông"),
        ),
        # Close and far apart in age: cháu/ông, con/bác… depend on the story.
        (Relation(bond="friend", age="younger", tone="warm"), F, M, (False, True), None),
        (Relation(bond="friend", age="older", tone="warm"), M, F, (True, False), None),
        (Relation(bond="friend", age="same", tone="rough"), M, M, (True, True), ("tao", "mày")),
        (Relation(bond="friend", age="unknown", tone="warm"), M, M, (True, False), None),
        # The narration calls only one of them old, but they are of an age.
        (Relation(bond="friend", age="same", tone="warm"), M, M, (True, False), ("tôi", "ông")),
    ],
)
def test_people_the_story_calls_ong_or_ba_do_not_talk_like_pupils(
    rel: Relation, a: str, b: str, elders: tuple[bool, bool], pair: tuple[str, str] | None
) -> None:
    got = resolve(
        rel, a_gender=a, b_gender=b, rules=load_rules(), a_elder=elders[0], b_elder=elders[1]
    )
    assert (got.pair() if got else None) == pair


def test_the_notebook_tells_elders_by_the_word_the_narration_uses() -> None:
    bible = Bible(
        series="S",
        characters=[
            Character(id="a", name="Harrow", gender="female", ref_in_narration="bà ta"),
            Character(id="b", name="Marrow", gender="male", ref_in_narration="ông"),
        ],
    )
    facts = Relation(bond="friend", age="same", tone="warm")
    edge = Edge(src="a", dst="b", self_term="tớ", other_term="cậu", relation=facts)
    ruled = derive_terms(bible, edge, load_rules())
    assert ruled is not None and ruled.pair() == ("tôi", "ông")
    bible.characters[1].gender = "unknown"  # "ông" says it
    ruled = derive_terms(bible, edge, load_rules())
    assert ruled is not None and ruled.pair() == ("tôi", "ông")


# Master/servant pairs, from a survey of Vietnamese translations (66 of 202 series): the servant
# says tôi/ngài, a cold or unknown master ta/ngươi; "age" is standing (older = the superior).
@pytest.mark.parametrize(
    ("rel", "a", "b", "pair"),
    [
        (Relation(bond="master_servant", age="younger", tone="polite"), F, M, ("tôi", "ngài")),
        (Relation(bond="master_servant", age="younger", tone="warm"), M, F, ("tôi", "ngài")),
        (Relation(bond="master_servant", age="older", tone="cold"), M, F, ("ta", "ngươi")),
        (Relation(bond="master_servant", age="older", tone="unknown"), F, M, ("ta", "ngươi")),
    ],
)
def test_master_and_servant(rel: Relation, a: str, b: str, pair: tuple[str, str]) -> None:
    got = resolve(rel, a_gender=a, b_gender=b, rules=load_rules())
    assert got is not None and got.pair() == pair
    classic = resolve(rel, a_gender=a, b_gender=b, rules=load_rules(), style="classic")
    assert classic is not None and classic.pair() == pair  # a court is a court in any style


def test_master_servant_is_understood_from_the_models_words() -> None:
    for word in ("master_servant", "master-servant", "master", "servant", "lord", "maid"):
        assert xungho.lenient_relation(word, "older", "cold").bond == "master_servant", word
    assert "master_servant" in xungho.BOND_LABELS
    assert "vai" in xungho.AGE_LABELS["older"]  # standing, not just years


@pytest.mark.parametrize(
    ("rel", "a", "b"),
    [
        # a kind master: ta/cô, tôi/cô, ta/nàng… depend on the story; the model suggests,
        # a person reviews
        (Relation(bond="master_servant", age="older", tone="warm"), M, F),
        (Relation(bond="unknown"), M, F),  # the model could not tell
        (Relation(bond="lovers", age="same"), "unknown", "unknown"),  # gender decides the pair
        (Relation(bond="work", age="older"), M, M),  # boss or colleague: a person must choose
    ],
)
def test_no_rule_means_none(rel: Relation, a: str, b: str) -> None:
    assert resolve(rel, a_gender=a, b_gender=b, rules=load_rules()) is None


def test_user_file_replaces_a_rule_by_id_and_adds_its_own_first(tmp_path: Path) -> None:
    user = tmp_path / "xungho.toml"
    user.write_text(
        '[[rule]]\nid = "classmates"\nlabel = "Bạn cùng lớp (mình/cậu)"\n'
        'bond = ["classmate", "friend"]\nage = ["same", "unknown"]\nterms = ["mình", "cậu"]\n'
        '[[rule]]\nid = "my_work"\nlabel = "Đồng nghiệp"\nbond = ["work"]\n'
        'terms = ["tôi", "anh"]\n',
        encoding="utf-8",
    )
    rules = load_rules(user)
    assert [r.id for r in rules].count("classmates") == 1
    rel = Relation(bond="classmate", age="same", tone="warm")
    got = resolve(rel, a_gender=F, b_gender=M, rules=rules)
    assert got is not None and got.pair() == ("mình", "cậu") and got.rule_id == "classmates"
    work = resolve(Relation(bond="work", age="older"), a_gender=M, b_gender=M, rules=rules)
    assert work is not None and work.rule_id == "my_work"
    # Written before the rules knew old people: they still do not talk like classmates.
    old = resolve(rel, a_gender=F, b_gender=M, rules=rules, a_elder=True)
    assert old is not None and old.pair() == ("tôi", "ông")


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("[[rule]]\nid = 'x'\nlabel = 'X'\nterms = ['Aoyama', 'cậu']\n", "Aoyama"),
        ("[[rule]]\nid = 'x'\nlabel = 'X'\nbond = ['bestie']\nterms = ['tớ', 'cậu']\n", "bestie"),
        ("[[rule]]\nid = 'x'\nterms = ['tớ']\n", "terms"),
        ("not toml [", "TOML"),
    ],
)
def test_a_broken_user_file_is_refused_with_the_reason(tmp_path: Path, text: str, why: str) -> None:
    user = tmp_path / "xungho.toml"
    user.write_text(text, encoding="utf-8")
    with pytest.raises(RulesError, match=why):
        load_rules(user)


def test_a_missing_user_file_is_fine(tmp_path: Path) -> None:
    assert load_rules(tmp_path / "nope.toml") == load_rules()


@pytest.mark.parametrize(("status", "takes_new"), [("proposed", True), ("pinned", False)])
def test_a_rerun_with_the_same_words_brings_facts_to_unreviewed_edges_only(
    status: str, takes_new: bool
) -> None:
    from yomiflow.content.bible.merge import merge_bibles
    from yomiflow.content.bible.model import Character

    cast = [Character(id="a", name="A"), Character(id="b", name="B")]
    mine = Relation(bond="friend", age="same", tone="rough")
    old = Bible(
        series="S",
        characters=cast,
        edges=[
            Edge.model_validate(
                {
                    "src": "a",
                    "dst": "b",
                    "self_term": "tớ",
                    "other_term": "cậu",
                    "status": status,
                    "source_volume": 1,
                    "relation": mine if status == "pinned" else None,
                    "terms_from": "user" if status == "pinned" else "",
                }
            )
        ],
    )
    fresh_rel = Relation(bond="classmate", age="same", tone="warm")
    new = Bible(
        series="S",
        characters=cast,
        edges=[
            Edge(
                src="a",
                dst="b",
                self_term="tớ",
                other_term="cậu",
                relation=fresh_rel,
                terms_from="rule:classmates",
            )
        ],
    )
    merged = merge_bibles(old, new, volume=2)
    edge = merged.effective_edge("a", "b", (2, 1, 1))
    assert edge is not None
    if takes_new:
        assert (edge.relation, edge.terms_from) == (fresh_rel, "rule:classmates")
    else:
        assert (edge.relation, edge.terms_from) == (mine, "user")


def test_new_edge_fields_do_not_change_old_bible_digests() -> None:
    # Stored scene turns carry the bible digest: an old bible must hash the same after the upgrade.
    old = Bible(series="S", edges=[Edge(src="a", dst="b", self_term="tớ", other_term="cậu")])
    assert '"relation"' not in old.canonical_json() and '"terms_from"' not in old.canonical_json()
    new = old.model_copy(deep=True)
    new.edges[0].relation = Relation(bond="classmate", age="same")
    new.edges[0].terms_from = "rule:classmates"
    assert new.digest() != old.digest()
    assert (
        Bible.model_validate_json(new.canonical_json()).edges[0].relation == new.edges[0].relation
    )


# ---------------------------------------------------------------- register (ADR-0004)
def test_classic_register_uses_only_rules_that_opt_in() -> None:
    rules = load_rules()
    peers = Relation(bond="friend", age="same", tone="warm")
    assert resolve(peers, a_gender=M, b_gender=F, rules=rules).pair() == ("tớ", "cậu")  # type: ignore[union-attr]
    classic = resolve(peers, a_gender=M, b_gender=F, rules=rules, style="classic")
    assert classic is not None and classic.pair() == ("tôi", "cô")
    sister = Relation(bond="sibling", age="older")  # family is the same in both
    assert resolve(sister, a_gender=F, b_gender=F, rules=rules, style="classic").pair() == (  # type: ignore[union-attr]
        "chị",
        "em",
    )
    # Spouses and pairs far apart in age are left to the model in a classic book.
    spouses = Relation(bond="lovers", age="older", tone="cold")
    assert resolve(spouses, a_gender=M, b_gender=F, rules=rules, style="classic") is None
    elder = Relation(bond="stranger", age="younger", tone="polite")
    assert resolve(elder, a_gender=F, b_gender=F, rules=rules, style="classic") is None


def test_a_users_rule_without_register_stays_modern(tmp_path: Path) -> None:
    user = tmp_path / "xungho.toml"
    user.write_text(
        '[[rule]]\nid = "mine"\nlabel = "Bạn (mình/bạn)"\nbond = ["friend"]\n'
        'terms = ["mình", "bạn"]\n',
        encoding="utf-8",
    )
    rules = load_rules(user)
    rel = Relation(bond="friend", age="same")
    assert resolve(rel, a_gender=M, b_gender=M, rules=rules).rule_id == "mine"  # type: ignore[union-attr]
    assert resolve(rel, a_gender=M, b_gender=M, rules=rules, style="classic").rule_id == (  # type: ignore[union-attr]
        "classic_peer_to_m"
    )


def _couple() -> Bible:
    from yomiflow.content.bible.model import Character

    return Bible(
        series="S",
        characters=[
            Character(id="mr", name="Mr B", gender="male"),
            Character(id="mrs", name="Mrs B", gender="female"),
        ],
        edges=[
            # Ruled modern words; the model had suggested the classic ones.
            Edge(
                src="mr",
                dst="mrs",
                self_term="anh",
                other_term="em",
                relation=Relation(bond="lovers", age="older"),
                terms_from="rule:lovers_m",
                suggested=("tôi", "bà"),
            ),
            # Typed by a person: never the table's to change.
            Edge(src="mrs", dst="mr", self_term="tôi", other_term="ông", terms_from="user"),
        ],
    )


def test_switching_register_falls_back_to_the_suggestion_and_back_again() -> None:
    from yomiflow.content.bible.model import apply_style

    rules = load_rules()
    bible = _couple()
    changed = apply_style(bible, "classic", rules)
    assert [(e.self_term, e.other_term) for e in changed] == [("tôi", "bà")]
    ruled, typed = bible.edges
    assert ruled.terms_from == "llm" and ruled.suggested == ("tôi", "bà")  # always the model's
    assert (typed.self_term, typed.other_term) == ("tôi", "ông")
    apply_style(bible, "modern", rules)
    assert (ruled.self_term, ruled.other_term, ruled.terms_from) == ("anh", "em", "rule:lovers_m")
    assert ruled.suggested == ("tôi", "bà")
    assert bible.digest() == _couple().digest()  # a round trip leaves the bible as it was


def test_a_model_decided_pair_gets_the_new_styles_rule_and_comes_back() -> None:
    # Review finding: work/same has no modern rule but a classic one; the switch must apply it.
    from yomiflow.content.bible.model import Character, apply_style

    rules = load_rules()
    bible = Bible(
        series="S",
        characters=[
            Character(id="a", name="A", gender="male"),
            Character(id="b", name="B", gender="female"),
        ],
        edges=[
            Edge(
                src="a",
                dst="b",
                self_term="tôi",
                other_term="em",
                relation=Relation(bond="work", age="same"),
                terms_from="llm",
            )
        ],
    )
    apply_style(bible, "classic", rules)
    edge = bible.edges[0]
    assert (edge.self_term, edge.other_term, edge.terms_from) == (
        "tôi",
        "cô",
        "rule:classic_peer_to_f",
    )
    assert edge.suggested == ("tôi", "em")  # the model's words, kept
    apply_style(bible, "modern", rules)
    assert (edge.self_term, edge.other_term, edge.terms_from) == ("tôi", "em", "llm")


def test_an_old_ruled_pair_without_suggestion_goes_to_review_in_classic() -> None:
    from yomiflow.content.bible.model import apply_style

    bible = _couple()
    bible.edges[0].suggested = None  # saved before ``suggested`` existed
    apply_style(bible, "classic", load_rules())
    edge = bible.edges[0]
    # No classic rule for spouses: words kept, but no longer labelled as a (modern) rule's.
    assert (edge.self_term, edge.other_term, edge.terms_from) == ("anh", "em", "llm")


def test_overriding_a_family_rule_keeps_it_in_classic(tmp_path: Path) -> None:
    user = tmp_path / "xungho.toml"
    user.write_text(
        '[[rule]]\nid = "parent_m"\nlabel = "Bố xưng tôi với con"\nbond = ["parent_child"]\n'
        'age = ["older"]\na_gender = ["male"]\nterms = ["tôi", "con"]\n',
        encoding="utf-8",
    )
    rel = Relation(bond="parent_child", age="older")
    got = resolve(rel, a_gender=M, b_gender=F, rules=load_rules(user), style="classic")
    assert got is not None and got.pair() == ("tôi", "con")


def test_setting_a_relation_keeps_the_models_pair() -> None:
    from yomiflow.content.bible.model import take_rule
    from yomiflow.content.bible.xungho import Resolved

    edge = Edge(src="a", dst="b", self_term="tôi", other_term="em", terms_from="llm")
    take_rule(edge, Resolved("tớ", "cậu", "classmates"))
    assert edge.suggested == ("tôi", "em") and edge.terms_from == "rule:classmates"
    take_rule(edge, Resolved("tôi", "cậu", "peers_cold"))  # a rule never lands in suggested
    assert edge.suggested == ("tôi", "em")


def test_merge_carries_the_models_pair_with_fresh_facts() -> None:
    from yomiflow.content.bible.merge import merge_bibles

    old = Bible(series="S", edges=[Edge(src="a", dst="b", self_term="tớ", other_term="cậu")])
    new = Bible(
        series="S",
        edges=[
            Edge(
                src="a",
                dst="b",
                self_term="tớ",
                other_term="cậu",
                relation=Relation(bond="classmate", age="same"),
                terms_from="rule:classmates",
                suggested=("tôi", "cậu"),
            )
        ],
    )
    merged = merge_bibles(old, new, volume=1)
    assert merged.edges[0].suggested == ("tôi", "cậu")


def test_register_and_suggestion_keep_old_digests() -> None:
    old = Bible(series="S", edges=[Edge(src="a", dst="b", self_term="tớ", other_term="cậu")])
    text = old.canonical_json()
    assert '"address_style"' not in text and '"suggested"' not in text
    classic = old.model_copy(update={"address_style": "classic"})
    assert classic.digest() != old.digest()
    assert Bible.model_validate_json(classic.canonical_json()).address_style == "classic"
