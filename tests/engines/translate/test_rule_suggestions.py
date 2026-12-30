"""Rules and notebook terms suggested by the reader's own hand edits (offline, no model call)."""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import Chapter, build_epub

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Bible, GlossaryEntry
from yomiflow.engines.translate.rules import Rule, apply_rules
from yomiflow.engines.translate.suggest import (
    EditedLine,
    MachineLine,
    phrase_changes,
    proposed_rule,
    suggest,
)
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub


def _edit(sid: int, machine: str, edited: str, source: str = "", key: str = "") -> EditedLine:
    return EditedLine(
        segment_id=sid,
        volume_id=1,
        source_key=key or f"k{sid}",
        source=source or f"line {sid}",
        machine=machine,
        edited=edited,
    )


def _rule(pattern: str, replacement: str, **kw: object) -> Rule:
    return Rule(id=1, series_id=None, ordinal=0, pattern=pattern, replacement=replacement, **kw)  # type: ignore[arg-type]


# ------------------------------------------------------------------ the diff
@pytest.mark.parametrize(
    ("machine", "edited", "expected"),
    [
        ("Chào tiền bối, hôm nay đẹp.", "Chào senpai, hôm nay đẹp.", [("tiền bối", "senpai")]),
        ("Thủ lĩnh hội đã đến.", "Hội trưởng đã đến.", [("Thủ lĩnh hội", "Hội trưởng")]),
        # "hội" survives the rewording: deletion + insertion around it form one phrase.
        ("thủ lĩnh hội đã đến.", "hội trưởng đã đến.", [("thủ lĩnh hội", "hội trưởng")]),
        # An insertion takes the next word as context, so the rule has something to find.
        ("Rin đến rồi.", "chị Rin đến rồi.", [("Rin", "chị Rin")]),
        ("Anh ấy thì đi.", "Anh ấy đi.", [("thì đi", "đi")]),
        # Two separate replacements around a word stay two edits.
        ("anh và cô", "cậu và em", [("anh", "cậu"), ("cô", "em")]),
        # Diacritics are real differences.
        ("Tiên bối cười.", "Tiền bối cười.", [("Tiên", "Tiền")]),
        # Whitespace and punctuation alone are not corrections worth a rule.
        ("Anh ấy  nói.", "Anh ấy nói!", []),
        ("Thật sao ?", "Thật sao?", []),
        # Markup stays out of the phrase; the change inside it is still found.
        ("<t1>tiền bối</t1> cười.", "<t1>senpai</t1> cười.", [("tiền bối", "senpai")]),
        ("<t1>Rin</t1> cười.", "Rin cười.", []),
    ],
)
def test_phrase_changes(machine: str, edited: str, expected: list[tuple[str, str]]) -> None:
    assert [(c.old, c.new) for c in phrase_changes(machine, edited)] == expected


def test_long_rewrites_are_not_phrases() -> None:
    machine = "một hai ba bốn năm sáu bảy tám"
    edited = "chín mười mười một mười hai mười ba mười bốn"
    assert phrase_changes(machine, edited, max_words=6) == []
    assert phrase_changes(machine, edited, max_words=20)


def test_snippets_show_the_change_in_context_without_markup() -> None:
    long = "Sáng hôm ấy trời trong xanh và gió thổi rất nhẹ qua cánh đồng, <t1>tiền bối</t1> cười."
    [change] = phrase_changes(long, long.replace("tiền bối", "senpai"))
    assert change.before.startswith("…") and "tiền bối cười." in change.before
    assert "<t1>" not in change.before and "senpai cười." in change.after


def test_decomposed_text_groups_with_precomposed_text() -> None:
    nfd = unicodedata.normalize("NFD", "Cảm ơn tiền bối.")
    edits = [
        _edit(1, nfd, unicodedata.normalize("NFD", "Cảm ơn senpai.")),
        _edit(2, "Chào tiền bối.", "Chào senpai."),
    ]
    [found] = suggest(edits, [])
    assert (found.old, found.new, found.count) == ("tiền bối", "senpai", 2)


# ------------------------------------------------------------------ grouping
def test_groups_repeated_changes_by_count_with_examples() -> None:
    edits = [_edit(i, f"Câu {i}: tiền bối đến.", f"Câu {i}: senpai đến.") for i in range(1, 6)]
    edits += [
        _edit(10 + i, f"Dòng {i} của Thủ lĩnh hội.", f"Dòng {i} của Hội trưởng.") for i in range(3)
    ]
    edits.append(_edit(20, "Cô ấy cười.", "Cô ấy mỉm cười."))  # once only
    found = suggest(edits, [], max_examples=2)
    assert [(s.old, s.new, s.count) for s in found] == [
        ("tiền bối", "senpai", 5),
        ("Thủ lĩnh hội", "Hội trưởng", 3),
    ]
    assert [e.segment_id for e in found[0].examples] == [1, 2]
    assert found[0].examples[0].before == "Câu 1: tiền bối đến."
    assert found[0].examples[0].after == "Câu 1: senpai đến."


def test_threshold_is_configurable() -> None:
    edits = [_edit(1, "Cô ấy cười.", "Cô ấy mỉm cười.")]
    assert suggest(edits, []) == []
    assert [(s.old, s.new) for s in suggest(edits, [], min_count=1)] == [("cười", "mỉm cười")]
    three = [_edit(i, "tiền bối", "senpai") for i in range(2)]
    assert suggest(three, [], min_count=3) == []


def test_a_line_counts_once_and_a_copied_edit_counts_once() -> None:
    edits = [
        _edit(1, "tiền bối và tiền bối", "senpai và senpai"),
        # The series copies a hand edit onto the same sentence in another volume.
        _edit(2, "tiền bối và tiền bối", "senpai và senpai", key="k1"),
    ]
    assert suggest(edits, []) == []
    edits.append(_edit(3, "Chào tiền bối.", "Chào senpai."))
    [found] = suggest(edits, [])
    assert found.count == 2


def test_unchanged_edits_are_ignored() -> None:
    edits = [_edit(1, "Chào tiền bối.", "Chào tiền bối.", key="same")]
    edits += [_edit(i, "Chào tiền bối.", "Chào senpai.", key="same") for i in (2, 3)]
    [found] = suggest(edits, [], min_count=1)  # the locked-but-unchanged copy took no key
    assert found.count == 1


def test_changes_a_rule_or_the_notebook_already_cover_are_left_out() -> None:
    edits = [_edit(i, f"Chào tiền bối {i}.", f"Chào senpai {i}.") for i in range(3)]
    assert suggest(edits, [])
    assert suggest(edits, [], rules=[_rule("tiền bối", "x")]) == []
    # A switched-off rule the reader wrote for the phrase still says "I know about it".
    assert suggest(edits, [], rules=[_rule("Tiền Bối", "x", enabled=False)]) == []
    assert suggest(edits, [], rules=[_rule(r"tiền\s+bối", "senpai", is_regex=True)]) == []
    # An unrelated rule does not hide it.
    assert suggest(edits, [], rules=[_rule("Onii-chan", "anh hai")])
    glossary = [GlossaryEntry(source="senpai", target="Senpai")]
    assert suggest(edits, [], glossary=glossary) == []
    assert suggest(edits, [], dismissed={("tiền bối", "senpai")}) == []


def test_also_changes_counts_whole_words_in_unedited_machine_text() -> None:
    edits = [_edit(i, f"Anh {i} đi.", f"Cậu {i} đi.") for i in range(2)]
    machine = [
        MachineLine(10, "x", "Anh nói."),
        MachineLine(11, "x", "Nhanh lên!"),  # "anh" inside a word: not changed
        MachineLine(12, "x", "anh nói."),  # other case: the rule is case-sensitive
        MachineLine(13, "x", "Anh và Anh."),
        MachineLine(14, "x", "Anh2 đến."),  # not a whole word either
    ]
    [found] = suggest(edits, machine)
    assert (found.old, found.new, found.also_changes) == ("Anh", "Cậu", 2)


def test_suggestions_with_more_reach_come_first_on_a_tie() -> None:
    edits = [_edit(i, f"A{i} tiền bối.", f"A{i} senpai.") for i in range(2)]
    edits += [_edit(10 + i, f"B{i} hội.", f"B{i} hội quán.") for i in range(2)]
    machine = [MachineLine(30, "x", "Một hội lớn.")]
    assert [s.new for s in suggest(edits, machine)] == ["hội quán", "senpai"]


# ------------------------------------------------------------------ the proposed rule
def test_the_proposed_rule_is_whole_word_and_case_sensitive() -> None:
    rule = proposed_rule("Anh", "Cậu")
    assert (rule.pattern, rule.is_regex, rule.case_sensitive) == (r"\bAnh\b", True, True)
    row = _rule(rule.pattern, rule.replacement, is_regex=True, case_sensitive=True)
    assert apply_rules("x", "Anh nói nhanh. Nhanh lên Anh!", [row])[0] == (
        "Cậu nói nhanh. Nhanh lên Cậu!"
    )
    # Regex characters in the phrase are literal, and a backslash in the new text stays one.
    odd = proposed_rule("(cười)", r"a\1")
    row = _rule(odd.pattern, odd.replacement, is_regex=True, case_sensitive=True)
    assert apply_rules("x", "Cô (cười) nói.", [row])[0] == r"Cô a\1 nói."


# ------------------------------------------------------------------ notebook term detection
def _guild_edits() -> list[EditedLine]:
    return [
        _edit(1, "Thủ lĩnh hội mỉm cười.", "Hội trưởng mỉm cười.", "The Guild Master smiled."),
        _edit(
            2,
            "Rin cúi chào Thủ lĩnh hội.",
            "Rin cúi chào Hội trưởng.",
            "Rin bowed to the Guild Master.",
        ),
    ]


def test_the_english_term_is_found_when_every_source_names_it() -> None:
    machine = [
        MachineLine(3, "The Guild Master was late again.", "Thủ lĩnh hội lại đến muộn."),
        # "guild" alone is translated otherwise: it is not the term.
        MachineLine(4, "The guild hall smelled of bread.", "Sảnh hội có mùi bánh mì."),
    ]
    [found] = suggest(_guild_edits(), machine)
    assert found.source_term == "Guild Master" and found.also_changes == 1


def test_a_name_carried_over_by_the_edit_is_not_part_of_the_term() -> None:
    edits = [
        _edit(1, "Thủ lĩnh hội Kael đến.", "Hội trưởng Kael đến.", "Guild Master Kael came."),
        _edit(
            2,
            "Rin gặp Thủ lĩnh hội Kael.",
            "Rin gặp Hội trưởng Kael.",
            "Rin met Guild Master Kael.",
        ),
    ]
    [found] = suggest(edits, [])
    assert found.source_term == "Guild Master"


def test_no_term_when_the_sources_share_nothing_specific() -> None:
    edits = [
        _edit(1, "Chào tiền bối.", "Chào senpai.", "Hello there."),
        _edit(2, "Cảm ơn tiền bối.", "Cảm ơn senpai.", "Thanks a lot."),
    ]
    [found] = suggest(edits, [])
    assert found.source_term is None


def test_no_term_when_two_unrelated_words_tie() -> None:
    edits = [
        _edit(1, "Chào tiền bối.", "Chào senpai.", "Mira and Joss came."),
        _edit(2, "Cảm ơn tiền bối.", "Cảm ơn senpai.", "Joss and Mira left."),
    ]
    [found] = suggest(edits, [])
    assert found.source_term is None


def test_no_term_when_other_lines_translate_it_differently() -> None:
    machine = [
        MachineLine(3, "The Guild Master left.", "Ông chủ rời đi."),
        MachineLine(4, "A Guild Master is old.", "Người đứng đầu già rồi."),
    ]
    [found] = suggest(_guild_edits(), machine)
    assert found.source_term is None


# ------------------------------------------------------------------ store, services, API, CLI
BODY = """<h1>One</h1>
<p>The Guild Master smiled.</p>
<p>Rin bowed to the Guild Master.</p>
<p>The Guild Master was late again.</p>
<p>Good morning, senpai.</p>
<p>Thank you, senpai.</p>
<p>The guild hall smelled of bread.</p>"""

MACHINE = {
    "The Guild Master smiled.": "Thủ lĩnh hội mỉm cười.",
    "Rin bowed to the Guild Master.": "Rin cúi chào Thủ lĩnh hội.",
    "The Guild Master was late again.": "Thủ lĩnh hội lại đến muộn.",
    "Good morning, senpai.": "Chào buổi sáng, tiền bối.",
    "Thank you, senpai.": "Cảm ơn tiền bối.",
    "The guild hall smelled of bread.": "Sảnh hội có mùi bánh mì.",
}
EDITED = {
    "The Guild Master smiled.": "Hội trưởng mỉm cười.",
    "Rin bowed to the Guild Master.": "Rin cúi chào Hội trưởng.",
    "Good morning, senpai.": "Chào buổi sáng, senpai.",
    "Thank you, senpai.": "Cảm ơn senpai.",
}


def _seed(settings: Settings, tmp_path: Path, name: str = "b") -> int:
    """A volume whose machine text the reader corrected by hand in four lines."""
    epub = build_epub(tmp_path / f"{name}.epub", [Chapter("c1.xhtml", "One", BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Fixture")
        for seg in repo.list_segments(conn, volume_id=vid):
            if seg.plain_text in MACHINE:
                repo.write_machine_translation(
                    conn,
                    segment_id=seg.id,
                    text=MACHINE[seg.plain_text],
                    origin="llm",
                    model="m",
                    cache_key=None,
                )
        for seg in repo.list_segments(conn, volume_id=vid):
            if seg.plain_text in EDITED:
                repo.set_human_translation(conn, segment_id=seg.id, text=EDITED[seg.plain_text])
    return vid


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    return s


def test_hand_edits_are_compared_with_the_machine_text_they_replaced(
    settings: Settings, tmp_path: Path
) -> None:
    vid = _seed(settings, tmp_path)
    with open_db(settings.db_path) as conn:
        series = repo.get_volume(conn, vid).series_id
        edits = repo.hand_edits(conn, series)
        machine = repo.machine_lines(conn, series)
    assert {e.plain_text: (e.machine_text, e.text) for e in edits} == {
        k: (MACHINE[k], v) for k, v in EDITED.items()
    }
    assert {m.plain_text for m in machine} == set(MACHINE) - set(EDITED)


def test_a_hand_edit_without_its_own_machine_attempt_uses_the_same_source_elsewhere(
    settings: Settings, tmp_path: Path
) -> None:
    vid = _seed(settings, tmp_path)
    epub = build_epub(tmp_path / "two.epub", [Chapter("c1.xhtml", "One", BODY)], title="Book Two")
    with open_db(settings.db_path) as conn:
        vid2 = import_epub(conn, epub, books_dir=settings.books_dir, series="Fixture")
        seg = next(s for s in repo.list_segments(conn, volume_id=vid2) if s.plain_text in EDITED)
        repo.set_human_translation(conn, segment_id=seg.id, text=EDITED[seg.plain_text])
        series = repo.get_volume(conn, vid).series_id
        row = next(e for e in repo.hand_edits(conn, series) if e.segment_id == seg.id)
    assert row.machine_text == MACHINE[seg.plain_text]
    # The same sentence corrected in two volumes is still one correction.
    view = services.rule_suggestions(settings, vid)
    assert {(s.old, s.count) for s in view.suggestions} == {("Thủ lĩnh hội", 2), ("tiền bối", 2)}


def test_api_round_trip_rule_term_and_dismiss(settings: Settings, tmp_path: Path) -> None:
    vid = _seed(settings, tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    base = f"/api/v1/volumes/{vid}/rule-suggestions"

    view = client.get(base).json()
    assert view["edited_lines"] == 4 and view["min_count"] == 2
    guild, senpai = view["suggestions"]
    assert (guild["old"], guild["new"], guild["count"], guild["also_changes"]) == (
        "Thủ lĩnh hội",
        "Hội trưởng",
        2,
        1,
    )
    assert guild["source_term"] == "Guild Master" and senpai["source_term"] == "senpai"
    assert guild["rule"] == {
        "pattern": r"\bThủ lĩnh hội\b",
        "replacement": "Hội trưởng",
        "is_regex": True,
        "case_sensitive": True,
    }
    assert client.get(base + "?min_count=3").json()["suggestions"] == []

    # (a) a rule: it goes through the rule path, and the usual preview shows the one unedited
    # line it rewrites; the hand edits are never in it.
    key = {"old": guild["old"], "new": guild["new"]}
    added = client.post(base + "/rule", json=key)
    assert added.status_code == 201 and added.json()["pattern"] == r"\bThủ lĩnh hội\b"
    assert [r["id"] for r in client.get(f"/api/v1/volumes/{vid}/rules").json()["rules"]] == [
        added.json()["id"]
    ]
    preview = client.post(f"/api/v1/volumes/{vid}/rules/apply").json()
    assert [(c["before"], c["after"]) for c in preview["changes"]] == [
        ("Thủ lĩnh hội lại đến muộn.", "Hội trưởng lại đến muộn.")
    ]
    assert [s["old"] for s in client.get(base).json()["suggestions"]] == ["tiền bối"]
    gone = client.post(base + "/rule", json=key)
    assert (gone.status_code, gone.json()["code"]) == (422, "suggestion_gone")

    # (b) a notebook entry from the English term.
    skey = {"old": "tiền bối", "new": "senpai"}
    term = client.post(base + "/glossary", json=skey)
    assert term.status_code == 201
    assert (term.json()["source"], term.json()["target"], term.json()["status"]) == (
        "senpai",
        "senpai",
        "confirmed",
    )
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, repo.get_volume(conn, vid).series_id)
    assert [(g.source, g.target) for g in bible.glossary] == [("senpai", "senpai")]
    assert client.get(base).json()["suggestions"] == []

    assert client.get(f"/api/v1/volumes/{vid + 99}/rule-suggestions").status_code == 404
    for action in ("rule", "glossary", "dismiss"):
        assert (
            client.post(f"{base.replace(str(vid), str(vid + 99))}/{action}", json=skey).status_code
            == 404
        )
    assert client.post(base + "/rule", json={"old": "", "new": "x"}).status_code == 422


def test_a_suggestion_changes_the_term_that_has_its_word_as_another_name(
    settings: Settings, tmp_path: Path
) -> None:
    vid = _seed(settings, tmp_path)
    senpai = GlossaryEntry(source="先輩", aliases=["senpai"], target="đàn anh", note="lớp trên")
    with open_db(settings.db_path) as conn:
        series = repo.get_volume(conn, vid).series_id
        save_bible(conn, series, Bible(series="S", glossary=[senpai]))
        conn.commit()
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    key = {"old": "tiền bối", "new": "senpai"}
    assert client.post(f"/api/v1/volumes/{vid}/rule-suggestions/glossary", json=key).is_success
    with open_db(settings.db_path) as conn:
        [term] = load_bible(conn, series).glossary
    assert (term.names(), term.target, term.note) == (["先輩", "senpai"], "senpai", "lớp trên")


def test_dismissed_suggestions_stay_gone_for_the_series(settings: Settings, tmp_path: Path) -> None:
    vid = _seed(settings, tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    base = f"/api/v1/volumes/{vid}/rule-suggestions"
    key = {"old": "tiền bối", "new": "senpai"}
    assert client.post(base + "/dismiss", json=key).status_code == 204
    assert client.post(base + "/dismiss", json=key).status_code == 204  # idempotent
    assert [s["old"] for s in client.get(base).json()["suggestions"]] == ["Thủ lĩnh hội"]
    with open_db(settings.db_path) as conn:
        series = repo.get_volume(conn, vid).series_id
        assert repo.dismissed_suggestions(conn, series) == {("tiền bối", "senpai")}
        assert repo.dismissed_suggestions(conn, series + 1) == set()
    gone = client.post(base + "/rule", json=key)
    assert (gone.status_code, gone.json()["code"]) == (422, "suggestion_gone")


def test_a_suggestion_without_an_english_term_cannot_go_to_the_notebook(
    settings: Settings, tmp_path: Path
) -> None:
    vid = _seed(settings, tmp_path)
    with open_db(settings.db_path) as conn:
        sid = repo.get_volume(conn, vid).series_id
        bible = load_bible(conn, sid)
        bible.glossary.append(GlossaryEntry(source="Guild Master", target="Thủ lĩnh hội"))
        save_bible(conn, sid, bible)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    base = f"/api/v1/volumes/{vid}/rule-suggestions"
    # The reader's choice replaces the notebook's old translation of the same term.
    done = client.post(base + "/glossary", json={"old": "Thủ lĩnh hội", "new": "Hội trưởng"})
    assert done.status_code == 201
    with open_db(settings.db_path) as conn:
        entries = [(g.source, g.target, g.status) for g in load_bible(conn, sid).glossary]
    assert entries == [("Guild Master", "Hội trưởng", "confirmed")]

    with open_db(settings.db_path) as conn:
        seg = next(
            s
            for s in repo.list_segments(conn, volume_id=vid)
            if s.plain_text.startswith("The guild")
        )
        repo.write_machine_translation(
            conn, segment_id=seg.id, text="Sảnh tiền bối.", origin="llm", model="m", cache_key=None
        )
        repo.set_human_translation(conn, segment_id=seg.id, text="Sảnh senpai.")
    # Three "senpai" lines now, one of them from a source without "senpai" in it.
    [senpai] = client.get(base).json()["suggestions"]
    assert senpai["count"] == 3 and senpai["source_term"] is None
    refused = client.post(base + "/glossary", json={"old": "tiền bối", "new": "senpai"})
    assert (refused.status_code, refused.json()["code"]) == (422, "suggestion_no_term")


def test_cli_lists_suggestions_as_json(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vid = _seed(settings, tmp_path)
    data = ["--data-dir", str(settings.data_dir)]
    assert cli.main([*data, "rules", str(vid), "suggest"]) == 0
    out = capsys.readouterr().out
    assert "'Thủ lĩnh hội' → 'Hội trưởng', would also change 1 lines" in out
    assert "notebook: 'Guild Master'" in out
    assert cli.main([*data, "--json", "rules", str(vid), "suggest", "--min-count", "3"]) == 0
    row = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert row["data"]["suggestions"] == [] and row["data"]["edited_lines"] == 4


# ------------------------------------------------------------------ review fixes
def test_a_rule_from_an_insertion_leaves_lines_already_written_that_way() -> None:
    # "Rin" → "chị Rin": a line the model already wrote as "chị Rin" must not become
    # "chị chị Rin", and it is not counted as a line the rule would change.
    rule = proposed_rule("Rin", "chị Rin")
    row = _rule(rule.pattern, rule.replacement, is_regex=True, case_sensitive=True)
    assert apply_rules("x", "chị Rin gặp Rin.", [row])[0] == "chị Rin gặp chị Rin."
    tail = proposed_rule("cười", "cười khẽ")
    row = _rule(tail.pattern, tail.replacement, is_regex=True, case_sensitive=True)
    assert apply_rules("x", "Cô cười khẽ rồi cười.", [row])[0] == "Cô cười khẽ rồi cười khẽ."
    edits = [_edit(i, f"Rin {i} đến.", f"chị Rin {i} đến.") for i in range(2)]
    machine = [MachineLine(10, "x", "chị Rin nói."), MachineLine(11, "x", "Rin nói.")]
    [found] = suggest(edits, machine)
    assert (found.old, found.new, found.also_changes) == ("Rin", "chị Rin", 1)


def test_term_agreement_counts_whole_vietnamese_words_only() -> None:
    # "ma" (ghost) sits inside "mang", "mau", "mai": those lines do not translate "night" as it.
    edits = [
        _edit(1, "Một con quỷ hiện ra.", "Một con ma hiện ra.", "A ghost appeared at night."),
        _edit(2, "Con quỷ biến mất.", "Con ma biến mất.", "The ghost vanished at night."),
    ]
    machine = [
        MachineLine(3, "The night was cold.", "Đêm ấy mang theo gió lạnh."),
        MachineLine(4, "Come back before night.", "Về mau trước khi trời tối."),
        MachineLine(5, "Every night she waited.", "Đêm nào cô cũng chờ đến mai."),
    ]
    [found] = suggest(edits, machine)
    assert found.source_term == "ghost"


def test_a_change_of_address_never_becomes_a_notebook_term() -> None:
    # Both lines are about Kael and the edit only changes how he is addressed: "Kael" → "cậu"
    # in the notebook would put a pronoun in place of his name in every later translation.
    edits = [
        _edit(1, "Anh mỉm cười.", "Cậu mỉm cười.", "Kael smiled."),
        _edit(2, "Anh gật đầu.", "Cậu gật đầu.", "Kael nodded."),
    ]
    machine = [MachineLine(3, "Kael left.", "Anh rời đi.")]
    [found] = suggest(edits, machine)
    assert (found.old, found.new, found.source_term) == ("Anh", "Cậu", None)
    assert (
        suggest(
            [
                _edit(1, "anh ấy cười.", "cậu ấy cười.", "Kael smiled."),
                _edit(2, "anh ấy gật đầu.", "cậu ấy gật đầu.", "Kael nodded."),
            ],
            [],
        )[0].source_term
        is None
    )


def test_one_suggestion_can_be_looked_up_without_computing_the_rest() -> None:
    edits = [_edit(i, f"Chào tiền bối {i}.", f"Chào senpai {i}.") for i in range(2)]
    edits.append(_edit(5, "Cô ấy cười.", "Cô ấy mỉm cười."))
    [found] = suggest(edits, [], min_count=1, only=("tiền bối", "senpai"))
    assert (found.old, found.new, found.count) == ("tiền bối", "senpai", 2)
    assert suggest(edits, [], min_count=1, only=("không", "có")) == []


def test_whole_word_rules_treat_vietnamese_letters_as_letters() -> None:
    # Python's str patterns are Unicode-aware: "đ", "ê", "é" are word characters, so "\bem\b"
    # never fires inside "đem", "xem" or "kém", and a rule ending in a diacritic stays whole.
    rule = proposed_rule("em", "cậu")
    row = _rule(rule.pattern, rule.replacement, is_regex=True, case_sensitive=True)
    assert apply_rules("x", "em đem xem kém em.", [row])[0] == "cậu đem xem kém cậu."
    rule = proposed_rule("tiền bối", "senpai")
    row = _rule(rule.pattern, rule.replacement, is_regex=True, case_sensitive=True)
    assert apply_rules("x", "tiền bốiđ tiền bối.", [row])[0] == "tiền bốiđ senpai."


def test_disabling_a_suggested_regex_rule_keeps_it_suppressed() -> None:
    edits = [_edit(i, f"Chào tiền bối {i}.", f"Chào senpai {i}.") for i in range(2)]
    proposed = proposed_rule("tiền bối", "senpai")
    off = _rule(
        proposed.pattern,
        proposed.replacement,
        is_regex=True,
        case_sensitive=True,
        enabled=False,
    )
    assert suggest(edits, [], rules=[off]) == []


def test_extended_address_words_never_become_notebook_terms() -> None:
    for old, new in (("Anh", "Chú"), ("Cô", "Nàng"), ("anh", "ngài"), ("ông", "lão")):
        edits = [
            _edit(1, f"{old} mỉm cười.", f"{new} mỉm cười.", "Kael smiled."),
            _edit(2, f"{old} gật đầu.", f"{new} gật đầu.", "Kael nodded."),
        ]
        [found] = suggest(edits, [])
        assert found.source_term is None, (old, new)


def test_self_repeating_insertion_skips_already_doubled_text() -> None:
    rule = proposed_rule("Rin", "Rin Rin")
    row = _rule(rule.pattern, rule.replacement, is_regex=True, case_sensitive=True)
    assert apply_rules("x", "Rin Rin gặp Rin.", [row])[0] == "Rin Rin gặp Rin Rin."


def test_copied_edits_do_not_inflate_term_agreement() -> None:
    edits = [
        _edit(1, "Thủ lĩnh hội đến.", "Hội trưởng đến.", "The Guild Master came.", key="k1"),
        _edit(2, "Thủ lĩnh hội đến.", "Hội trưởng đến.", "The Guild Master came.", key="k1"),
        _edit(3, "Thủ lĩnh hội đi.", "Hội trưởng đi.", "The Guild Master left.", key="k3"),
    ]
    machine = [MachineLine(4, "The Guild Master slept.", "Ông chủ ngủ.")]
    # With k1 counted once, agreement is 2/3 (< 0.8), not 3/4.
    [found] = suggest(edits, machine)
    assert found.source_term is None


def test_archived_volume_refuses_rule_and_glossary_actions(
    settings: Settings, tmp_path: Path
) -> None:
    vid = _seed(settings, tmp_path)
    with open_db(settings.db_path) as conn:
        repo.archive_volume(conn, vid)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    base = f"/api/v1/volumes/{vid}/rule-suggestions"
    key = {"old": "tiền bối", "new": "senpai"}
    assert client.post(base + "/rule", json=key).status_code == 409
    assert client.post(base + "/glossary", json=key).status_code == 409
