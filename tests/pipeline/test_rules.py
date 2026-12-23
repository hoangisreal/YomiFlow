"""Post-translation replacement rules (ADR-0014): machine text only, safe markup."""

from __future__ import annotations

import time
import unicodedata
from collections.abc import Callable
from pathlib import Path

import pytest
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.rules import (
    MAX_PATTERN_LEN,
    MAX_REPLACEMENT_LEN,
    Rule,
    RuleError,
    add_rule,
    apply_rules,
    apply_rules_to_volume,
    compile_rules,
    validate,
)
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo


def _rule(pattern: str, replacement: str, rid: int = 0, **kw: object) -> Rule:
    return Rule(id=rid, series_id=None, ordinal=0, pattern=pattern, replacement=replacement, **kw)  # type: ignore[arg-type]


def test_literal_rules_ignore_case_by_default_and_run_in_order() -> None:
    rules = [_rule("senpai", "tiền bối", 0), _rule("tiền bối Rin", "chị Rin", 1)]
    text, used = apply_rules("x", "Chào Senpai Rin.", rules)
    assert text == "Chào chị Rin." and used == [0, 1]
    cased = [_rule("senpai", "tiền bối", case_sensitive=True)]
    assert apply_rules("x", "Chào Senpai.", cased) == ("Chào Senpai.", [])


def test_literal_replacement_is_not_a_template() -> None:
    # A backslash in a plain rule is text, not a group reference.
    assert apply_rules("x", "a-b", [_rule("-", r"\1")])[0] == r"a\1b"


def test_regex_rules_use_groups_and_disabled_rules_are_skipped() -> None:
    rules = [
        _rule(r"\s{2,}", " ", is_regex=True),
        _rule(r"(\w+)-kun", r"\1", is_regex=True),
        _rule("Tomo", "XXX", enabled=False),
    ]
    assert apply_rules("x", "Tomo-kun   đến.", rules)[0] == "Tomo đến."


def test_a_rule_that_breaks_placeholders_is_skipped_for_that_line() -> None:
    source = "<t1>Rin</t1> waved."
    rules = [_rule("t1", "x", 1), _rule("vẫy tay", "vẫy tay chào", 2)]
    text, used = apply_rules(source, "<t1>Rin</t1> vẫy tay.", rules)
    assert text == "<t1>Rin</t1> vẫy tay chào." and used == [2]


@pytest.mark.parametrize(
    ("pattern", "replacement", "is_regex"),
    [
        ("", "x", False),
        ("(", "x", True),
        ("(a)", r"\9", True),
        ("(a)", r"\g<x>", True),
        ("(a+)+$", "x", True),
        ("(a*)*", "x", True),
        (r"(a)\1+", "x", True),
        ("(a|aa?)+", "x", True),
        ("x" * (MAX_PATTERN_LEN + 1), "y", False),
        ("x", "y" * (MAX_REPLACEMENT_LEN + 1), False),
    ],
)
def test_validate_rejects_broken_rules(pattern: str, replacement: str, is_regex: bool) -> None:
    with pytest.raises(RuleError):
        validate(_rule(pattern, replacement, is_regex=is_regex))


@pytest.mark.parametrize(
    "pattern",
    [
        # Each hung for over six seconds on one 1,500-letter line when it was accepted.
        r"(\w\s|a\s)*!",
        r"(ab|a|b)*!",
        r"(\w{2}|\w{3})+!",
        r"(?=(\w+)+!)",
        r"(\w+){30}!",
        r"(?:a?){25}a{25}!",
        r".*.*!",
        r"(.*?)(.*?)(.*)!",
        r"\w+\w+\w+!",
        r"(\w+)?(\w+)?(\w+)?!",
    ],
)
def test_slow_patterns_are_refused(pattern: str) -> None:
    with pytest.raises(RuleError, match="quá chậm"):
        validate(_rule(pattern, "x", is_regex=True))


@pytest.mark.parametrize(
    "pattern",
    [
        r"(\w+)-kun",
        r"“(.*?)”.*?!",
        r"^(.*?): (.*)$",
        r"(\w+\s){3}",
        r"(?:anh|em|cậu)+",
        r"(?:\w+-)?san",  # an optional group is no loop
        r"(?<=\s)Onii-?chan",
        r"“([^”]*)”\s*[,.]\s*(\w+)",
        r"\w+\s*\w+",
        r"(?>\w+)+!",
        r"[ \t]{2,}",
    ],
)
def test_ordinary_patterns_are_accepted_and_fast(pattern: str) -> None:
    rule = _rule(pattern, "x", is_regex=True)
    validate(rule)
    start = time.process_time()
    for line in ("a" * 1500, "ab " * 500, "“a, " * 400):
        apply_rules(line, line, [rule])
    assert time.process_time() - start < 2


def test_rules_see_an_ampersand_as_one_character() -> None:
    # Stored as "&amp;": replacing the "&" left "amp;" in the book.
    line = "Rin &amp; Tomo &lt;3 <t1>R&amp;D</t1>"
    assert apply_rules(line, line, [_rule("&", "và")]) == (
        "Rin và Tomo &lt;3 <t1>RvàD</t1>",
        [0],
    )
    assert apply_rules(line, line, [_rule("amp", "x")]) == (line, [])
    assert apply_rules(line, line, [_rule("&amp;", "và")])[0].startswith("Rin và Tomo")
    assert apply_rules(line, line, [_rule("<3", "♥")])[0] == "Rin &amp; Tomo ♥ <t1>R&amp;D</t1>"
    assert apply_rules("x", "a và b", [_rule(r"\bvà\b", "&", is_regex=True)])[0] == "a &amp; b"


def test_a_stored_rule_that_no_longer_runs_says_why(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

    from yomiflow.infra.store.db import open_db
    from yomiflow.interfaces import cli
    from yomiflow.usecases import services
    from yomiflow.usecases.config import Settings
    from yomiflow.usecases.library.importing import import_epub

    settings = Settings(data_dir=tmp_path / "d")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vol = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
        for pattern, is_regex in (("(ab|a|b)*!", True), ("ok", False)):
            repo.insert_rule(  # past the check, like a rule saved by an older version
                conn,
                series_id=None,
                pattern=pattern,
                replacement="x",
                is_regex=is_regex,
                case_sensitive=False,
                enabled=True,
                note="",
            )
    slow, fine = services.list_rules(settings, vol).rules
    assert slow.problem is not None and slow.problem.code == "rule_unsafe_regex"
    assert fine.problem is None
    assert cli.main(["--data-dir", str(settings.data_dir), "rules", str(vol)]) == 0
    out = capsys.readouterr().out
    assert out.count("does not run: ") == 1 and "quá chậm" in out


def test_compile_rules_reuses_compiled_patterns_and_skips_unsafe() -> None:
    compiled = compile_rules(
        [
            _rule("(a+)+$", "x", 1, is_regex=True),
            _rule(r"(\w+)-kun", r"\1", 2, is_regex=True),
            _rule("off", "no", 3, enabled=False),
        ]
    )
    assert [c.rule.id for c in compiled] == [2]
    assert apply_rules("x", "Tomo-kun đến.", compiled) == ("Tomo đến.", [2])


def test_global_rules_come_before_series_rules(tmp_path: Path) -> None:
    _db, conn, vol = fixture_volume(tmp_path)
    series = repo.get_volume(conn, vol).series_id
    add_rule(conn, series_id=series, pattern="b", replacement="c")
    add_rule(conn, series_id=None, pattern="a", replacement="b")
    rules = repo.list_rules(conn, series_id=series)
    assert [(r.series_id, r.pattern) for r in rules] == [(None, "a"), (series, "b")]
    assert apply_rules("x", "a", rules)[0] == "c"
    other = repo.list_rules(conn, series_id=series + 1)
    assert [r.pattern for r in other] == ["a"]


def test_add_rule_refuses_an_invalid_rule(tmp_path: Path) -> None:
    _db, conn, _vol = fixture_volume(tmp_path)
    with pytest.raises(RuleError):
        add_rule(conn, series_id=None, pattern="(", replacement="x", is_regex=True)
    assert repo.list_rules(conn, series_id=None) == []


def test_translation_applies_rules_to_machine_text(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    add_rule(conn, series_id=None, pattern="VI·", replacement="VN·")
    mock = MockProvider(responder=translator_responder)
    runner = LLMRunner(mock, retry=RetryPolicy(sleep=lambda _: None))
    Translator(db, runner=runner, model="m", concurrency=1).translate_volume(vol)
    segs = repo.list_segments(conn, volume_id=vol)
    texts = [t.text for t in repo.get_translations(conn, [s.id for s in segs]).values()]
    assert texts and all("VI·" not in t for t in texts)
    assert any("VN·" in t for t in texts)


def _translate(db: Path, vol: int, responder: Callable[[LLMRequest], str]) -> None:
    runner = LLMRunner(MockProvider(responder=responder), retry=RetryPolicy(sleep=lambda _: None))
    Translator(db, runner=runner, model="m", concurrency=1).translate_volume(vol)


def test_a_self_matching_rule_never_compounds(tmp_path: Path) -> None:
    """Review finding: "Kei" -> "Keiichi" must not grow on a re-run, a cache hit or a re-apply."""
    db, conn, vol = fixture_volume(tmp_path)
    rid = add_rule(conn, series_id=None, pattern="VI·", replacement="VI·X")
    _translate(db, vol, translator_responder)
    segs = repo.list_segments(conn, volume_id=vol)
    trs = repo.get_translations(conn, [s.id for s in segs])
    one = next(t for t in trs.values() if t.text.startswith("VI·X"))
    assert not one.text.startswith("VI·XX") and one.base_text.startswith("VI·")
    cached = repo.cache_get(conn, one.cache_key or "")
    assert cached is not None and not cached.text.startswith("VI·X")  # the cache keeps raw text
    assert apply_rules_to_volume(conn, vol, write=False) == []  # already applied: nothing to do
    assert apply_rules_to_volume(conn, vol, write=True) == []
    # Disabling the rule undoes it: the text goes back to the model's own.
    rule = repo.get_rule(conn, rid)
    repo.update_rule(conn, rule.model_copy(update={"enabled": False}))
    undone = apply_rules_to_volume(conn, vol, write=True)
    assert undone and all(c.after.startswith("VI·") and "VI·X" not in c.after for c in undone)


def test_reimport_keeps_raw_text_and_replays_pre_rule_turns(tmp_path: Path) -> None:
    from yomiflow.usecases.library.reimport import reimport_volume

    db, conn, vol = fixture_volume(tmp_path)
    add_rule(conn, series_id=None, pattern="VI·", replacement="VI·X")
    _translate(db, vol, translator_responder)
    new = reimport_volume(conn, vol, None, books_dir=tmp_path / "books").volume_id
    segs = repo.list_segments(conn, volume_id=new)
    trs = repo.get_translations(conn, [s.id for s in segs])
    assert any(t.text.startswith("VI·X") and t.base_text.startswith("VI·") for t in trs.values())
    scenes = {s.scene_id for s in segs}
    turns = repo.get_scene_turns(conn, list(scenes))
    assert turns and all("VI·X" not in t.response for t in turns.values())
    assert apply_rules_to_volume(conn, new, write=False) == []


def test_decomposed_model_output_still_matches_a_rule(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    add_rule(conn, series_id=None, pattern="Tiền·", replacement="T·")

    def nfd(req: LLMRequest) -> str:
        return unicodedata.normalize("NFD", translator_responder(req).replace("VI·", "Tiền·"))

    _translate(db, vol, nfd)
    texts = repo.get_translations(conn, [s.id for s in repo.list_segments(conn, volume_id=vol)])
    assert any(t.text.startswith("T·") for t in texts.values())
    assert not any("Tiền·" in unicodedata.normalize("NFC", t.text) for t in texts.values())


def test_an_unvalidated_broken_rule_is_skipped_not_fatal(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    repo.insert_rule(conn, series_id=None, pattern="(", replacement="x", is_regex=True)
    add_rule(conn, series_id=None, pattern="VI·", replacement="VN·")
    _translate(db, vol, translator_responder)  # must not raise
    texts = repo.get_translations(conn, [s.id for s in repo.list_segments(conn, volume_id=vol)])
    assert texts and all(t.text.startswith("VN·") for t in texts.values() if "·" in t.text)


def test_rules_cli_add_list_apply_and_reject_broken_regex(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

    from yomiflow.infra.store.db import open_db
    from yomiflow.interfaces import cli
    from yomiflow.usecases.config import Settings
    from yomiflow.usecases.library.importing import import_epub

    settings = Settings(data_dir=tmp_path / "d")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
        seg = repo.list_segments(conn, volume_id=vid)[0]
        repo.write_machine_translation(
            conn, segment_id=seg.id, text="Chào Senpai.", origin="llm", model="m", cache_key="k"
        )
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "rules", str(vid), "add", "Senpai", "tiền bối"]) == 0
    assert cli.main([*data, "rules", str(vid), "add", "(", "x", "--regex"]) == 2
    assert cli.main([*data, "rules", str(vid)]) == 0
    assert "'Senpai' → 'tiền bối'" in capsys.readouterr().out
    assert cli.main([*data, "rules", str(vid), "apply"]) == 0
    assert "would change" in capsys.readouterr().out
    assert cli.main([*data, "rules", str(vid), "apply", "--write"]) == 0
    with open_db(settings.db_path) as conn:
        assert repo.get_translations(conn, [seg.id])[seg.id].text == "Chào tiền bối."


def test_apply_to_volume_previews_then_writes_machine_rows_only(tmp_path: Path) -> None:
    _db, conn, vol = fixture_volume(tmp_path)
    segs = repo.list_segments(conn, volume_id=vol)[:3]
    for s in segs[:2]:
        repo.write_machine_translation(
            conn, segment_id=s.id, text="Chào Senpai.", origin="llm", model="m", cache_key="k"
        )
    repo.set_human_translation(conn, segment_id=segs[2].id, text="Chào Senpai.")
    add_rule(conn, series_id=None, pattern="Senpai", replacement="tiền bối")

    preview = apply_rules_to_volume(conn, vol, write=False)
    assert [c.segment_id for c in preview] == [segs[0].id, segs[1].id]  # the hand edit is left out
    assert repo.get_translations(conn, [segs[0].id])[segs[0].id].text == "Chào Senpai."

    apply_rules_to_volume(conn, vol, write=True)
    trs = repo.get_translations(conn, [s.id for s in segs])
    assert trs[segs[0].id].text == "Chào tiền bối." and trs[segs[0].id].origin == "llm"
    assert not trs[segs[0].id].human_locked
    assert trs[segs[2].id].text == "Chào Senpai." and trs[segs[2].id].human_locked
