"""Address review (ADR-0004): review address pairs by relation, edit facts, not words."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import Chapter, build_epub

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Anchor, Bible, Character, Edge, edge_key
from yomiflow.content.bible.xungho import Relation
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect, open_db
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub
from yomiflow.usecases.services import BibleConflictError


def _volume(tmp_path: Path) -> tuple[Settings, int]:
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    conn = connect(settings.db_path)
    body = "".join(f"<p>Line {n}.</p>" for n in range(5))  # a few lines for refused edits
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", body)], title="B")
    vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S", volume=1)
    classmates = Relation(bond="classmate", age="same", tone="warm")
    bible = Bible(
        series="S",
        characters=[
            Character(id="aoi", name="Aoi", gender="female"),
            Character(id="haru", name="Haru", gender="male"),
            Character(id="ken", name="Ken", gender="male"),
        ],
        edges=[
            Edge(
                src="aoi",
                dst="haru",
                self_term="tớ",
                other_term="cậu",
                relation=classmates,
                terms_from="rule:classmates",
            ),
            # the model guessed; few lines
            Edge(src="ken", dst="haru", self_term="ta", other_term="ngươi", terms_from="llm"),
            # an old bible's edge: no facts at all; many lines
            Edge(src="haru", dst="aoi", self_term="tôi", other_term="cậu", call_name="Aoi"),
            # reviewed by the user: not in the "to review" group
            Edge(
                src="haru",
                dst="ken",
                self_term="tao",
                other_term="mày",
                status="pinned",
                terms_from="user",
            ),
        ],
    )
    save_bible(conn, repo.get_volume(conn, vid).series_id, bible)
    repo.add_event(
        conn,
        volume_id=vid,
        kind="prescan.done",
        payload={"pair_lines": {"haru>aoi": 9, "ken>haru": 2, "aoi>haru": 7}},
    )
    return settings, vid


def test_review_lists_unsure_pairs_first_then_by_dialogue(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    review = services.address_review(settings, vid)
    order = [(r.src, r.dst) for r in review.rows]
    assert order == [("haru", "aoi"), ("ken", "haru"), ("aoi", "haru"), ("haru", "ken")]
    rows = {(r.src, r.dst): r for r in review.rows}
    assert [r.needs_review for r in review.rows] == [True, True, False, False]
    assert rows[("haru", "aoi")].lines == 9 and rows[("haru", "ken")].lines == 0
    # The user reads where the words come from in plain Vietnamese.
    assert rows[("aoi", "haru")].source.startswith("Quy tắc: Bạn cùng lớp")
    assert rows[("ken", "haru")].source == "Model đoán"
    assert rows[("haru", "ken")].source == "Bạn chọn"
    assert rows[("haru", "aoi")].source == "Chưa có quan hệ"
    assert (
        rows[("aoi", "haru")].relation_label
        == "Bạn cùng lớp / cùng khối · Ngang vai (cùng tuổi / cùng khối) · Thân thiện"
    )
    assert review.revision == services.bible_view(settings, vid).revision


def test_a_doubted_rule_edge_is_reviewed_first_until_the_user_decides(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    conn = connect(settings.db_path)
    sid = repo.get_volume(conn, vid).series_id
    bible = load_bible(conn, sid)
    bible.edges[0].doubt = "Kính ngữ “Haru-senpai”: Haru ở vai trên Aoi"
    save_bible(conn, sid, bible)
    review = services.address_review(settings, vid)
    row = next(r for r in review.rows if (r.src, r.dst) == ("aoi", "haru"))
    assert row.needs_review and "Haru-senpai" in row.doubt  # rule-made, yet doubted
    # Keeping the relation as it stands is a decision: the doubt goes.
    saved = services.set_edge_relation(
        settings, vid, row.key, row.relation or Relation(), revision=review.revision
    )
    assert not saved.row.needs_review and saved.row.doubt == ""


def _refuse_edits(settings: Settings, vid: int, error: str, lines: int) -> None:
    """Log refused editor edits the way the engine does (one per line)."""
    conn = connect(settings.db_path)
    for seg in repo.list_segments(conn, volume_id=vid)[:lines]:
        repo.record_attempt(
            conn,
            segment_id=seg.id,
            text="x",
            origin="llm",
            model="m",
            cache_key=None,
            valid=False,
            error=error,
        )
    conn.commit()


_REFUSED = (
    "refine: QA kém hơn bản nháp: aoi→haru: dùng “chị, em” nhưng bảng xưng hô là tớ/cậu; "
    "aoi→haru: dùng “chị” nhưng bảng xưng hô là tớ/cậu"
)


def test_an_edge_the_editor_keeps_contradicting_is_flagged(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    _refuse_edits(settings, vid, _REFUSED, 3)
    assert services.flagged_pairs(settings, vid) == 0  # three lines may be the editor's slip
    _refuse_edits(settings, vid, _REFUSED, 4)
    review = services.address_review(settings, vid)
    row = next(r for r in review.rows if (r.src, r.dst) == ("aoi", "haru"))
    assert row.needs_review and row.doubt == (
        "Biên tập muốn dùng “chị, em” ở 4 đoạn nhưng sổ tay ghi tớ/cậu"
    )
    assert services.flagged_pairs(settings, vid) == 1
    issues = services.qa(settings, vid)
    assert any(i.code == "bible_suspect" and "aoi→haru" in i.message for i in issues)
    # Changing the pair to what the editor wanted retires the warning: the words moved on.
    older = Relation(bond="senior_junior", age="older", tone="warm")
    saved = services.set_edge_relation(settings, vid, row.key, older, revision=review.revision)
    assert saved.row.doubt == "" and saved.changed_characters  # their scenes get retranslated
    assert services.flagged_pairs(settings, vid) == 0
    assert not any(i.code == "bible_suspect" for i in services.qa(settings, vid))


def test_pushback_spares_pinned_edges_and_edges_not_in_force(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    conn = connect(settings.db_path)
    sid = repo.get_volume(conn, vid).series_id
    bible = load_bible(conn, sid)
    first = next(e for e in bible.edges if e.pair() == ("aoi", "haru"))
    first.status = "pinned"  # the user settled tớ/cậu
    # A later call-name change keeps the words; it does not govern the refused lines.
    later = first.model_copy(
        update={"status": "proposed", "anchor": Anchor(volume=1, chapter=99, segment=0)}
    )
    bible.edges.append(later)
    save_bible(conn, sid, bible)
    conn.commit()
    _refuse_edits(settings, vid, _REFUSED, 5)
    assert services.flagged_pairs(settings, vid) == 0
    assert not any(i.code == "bible_suspect" for i in services.qa(settings, vid))


def test_approving_the_volume_settles_its_doubts(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    conn = connect(settings.db_path)
    sid = repo.get_volume(conn, vid).series_id
    bible = load_bible(conn, sid)
    bible.edges[0].doubt = "Kính ngữ “Haru-senpai”: Haru ở vai trên Aoi"
    bible.edges[0].source_volume = 1
    bible.edges[1].doubt = "an earlier volume's doubt"  # not this volume's: no stop
    bible.edges[1].source_volume = None
    save_bible(conn, sid, bible)
    conn.commit()
    assert services.flagged_pairs(settings, vid) == 1
    services.approve_bible(settings, vid)
    assert services.flagged_pairs(settings, vid) == 0
    assert not load_bible(connect(settings.db_path), sid).edges[0].doubt


def test_setting_the_relation_recomputes_the_words_and_pins(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    review = services.address_review(settings, vid)
    key = next(r.key for r in review.rows if (r.src, r.dst) == ("haru", "aoi"))
    rel = Relation(bond="childhood_friend", age="same", tone="teasing")
    saved = services.set_edge_relation(settings, vid, key, rel, revision=review.revision)
    assert saved.row.self_term == "tôi" and saved.row.other_term == "bà"
    assert saved.row.terms_from == "rule:childhood_bicker_f" and saved.row.status == "pinned"
    assert not saved.row.needs_review and saved.row.call_name == "Aoi"  # the name stays
    assert saved.changed_characters == ["aoi", "haru"]  # their scenes need a retranslate
    edge = next(
        e for e in services.bible_view(settings, vid).bible.edges if e.pair() == ("haru", "aoi")
    )
    assert edge.relation == rel
    # The revision guards against a Phase 1 merge landing meanwhile.
    with pytest.raises(BibleConflictError):
        services.set_edge_relation(settings, vid, key, rel, revision=review.revision)


def test_a_relation_no_rule_covers_keeps_the_words_and_stays_to_review(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    review = services.address_review(settings, vid)
    key = next(r.key for r in review.rows if (r.src, r.dst) == ("ken", "haru"))
    work = Relation(bond="work", age="older", tone="polite")
    saved = services.set_edge_relation(settings, vid, key, work, revision=review.revision)
    assert (saved.row.self_term, saved.row.other_term) == ("ta", "ngươi")
    assert saved.row.needs_review and saved.row.relation == work
    assert saved.changed_characters == []
    # The user's relation is a decision: a Phase 1 rerun may only propose, not replace it.
    assert saved.row.status == "confirmed"


def test_a_rule_made_edge_moved_to_an_uncovered_relation_loses_its_rule_label(
    tmp_path: Path,
) -> None:
    settings, vid = _volume(tmp_path)
    review = services.address_review(settings, vid)
    key = next(r.key for r in review.rows if (r.src, r.dst) == ("aoi", "haru"))
    saved = services.set_edge_relation(
        settings, vid, key, Relation(bond="sibling"), revision=review.revision
    )
    assert saved.row.terms_from == "llm" and saved.row.source == "Model đoán"
    assert saved.row.needs_review


def test_an_ambiguous_edge_key_is_refused(tmp_path: Path) -> None:
    # Two untouched edges may share pair and anchor; editing "the first" would be a guess.
    settings, vid = _volume(tmp_path)
    conn = connect(settings.db_path)
    sid = repo.get_volume(conn, vid).series_id
    bible = load_bible(conn, sid)
    bible.edges.append(bible.edges[0].model_copy(update={"self_term": "mình"}))
    save_bible(conn, sid, bible)
    review = services.address_review(settings, vid)
    with pytest.raises(ValueError, match="trùng"):
        services.set_edge_relation(
            settings, vid, edge_key(bible.edges[0]), Relation(), revision=review.revision
        )


def test_a_broken_user_rule_file_is_a_422_not_a_500(tmp_path: Path) -> None:
    from yomiflow.shared.paths import config_dir

    settings, vid = _volume(tmp_path)
    config_dir().mkdir(parents=True, exist_ok=True)
    (config_dir() / "xungho.toml").write_text("not toml [", encoding="utf-8")
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    r = client.get(f"/api/v1/volumes/{vid}/bible/address")
    assert r.status_code == 422 and "xungho.toml" in r.text


def test_an_unknown_edge_key_is_refused(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    rev = services.address_review(settings, vid).revision
    with pytest.raises(ValueError, match="cặp xưng hô"):
        services.set_edge_relation(settings, vid, "x>y@0.0.0", Relation(), revision=rev)


def test_cli_bible_review_prints_the_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings, vid = _volume(tmp_path)
    assert cli.main(["--data-dir", str(settings.data_dir), "bible", str(vid), "--review"]) == 0
    out = capsys.readouterr().out
    lines = [ln for ln in out.splitlines() if "→" in ln]
    assert lines[0].startswith("! Haru → Aoi") and "Chưa có quan hệ" in lines[0]
    assert "Model đoán" in out and "Quy tắc: Bạn cùng lớp" in out
    # -o writes the review as JSON instead of being ignored.
    target = tmp_path / "review.json"
    argv = ["--data-dir", str(settings.data_dir), "bible", str(vid), "--review", "-o", str(target)]
    assert cli.main(argv) == 0
    assert services.AddressReview.model_validate_json(target.read_text(encoding="utf-8")).rows


def test_api_v1_address_review_and_relation(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    got = client.get(f"/api/v1/volumes/{vid}/bible/address")
    assert got.status_code == 200
    body = got.json()
    key = body["rows"][0]["key"]
    put = {
        "key": key,
        "relation": {"bond": "childhood_friend", "age": "same", "tone": "teasing"},
        "revision": body["revision"],
    }
    saved = client.put(f"/api/v1/volumes/{vid}/bible/address", json=put)
    assert saved.status_code == 200 and saved.json()["row"]["other_term"] == "bà"
    assert client.put(f"/api/v1/volumes/{vid}/bible/address", json=put).status_code == 409
    assert client.get("/api/v1/volumes/999/bible/address").status_code == 404
    stale = {**put, "key": "x>y@0.0.0", "revision": saved.json()["revision"]}
    assert client.put(f"/api/v1/volumes/{vid}/bible/address", json=stale).status_code == 422


def test_prescan_records_dialogue_lines_per_pair(tmp_path: Path) -> None:
    import json

    from support.yf_helpers import fixture_volume, translator_responder

    from yomiflow.engines.prescan.phase1 import run_prescan
    from yomiflow.infra.llm.mock import MockProvider
    from yomiflow.infra.llm.runtime import LLMRunner
    from yomiflow.infra.llm.types import LLMRequest

    def responder(request: LLMRequest) -> str:
        if request.messages[0].content.startswith("TASK: map"):
            talk = [{"speaker": "Rin", "addressee": "Tomo", "quote": "", "address": ""}] * 2
            return json.dumps({"present": ["Rin", "Tomo"], "interactions": talk})
        return translator_responder(request)

    db, conn, vol = fixture_volume(tmp_path)
    runner = LLMRunner(MockProvider(responder=responder))
    run_prescan(db, vol, map_runner=runner, map_model="m", reduce_runner=runner, reduce_model="r")
    done = repo.latest_event(conn, volume_id=vol, kind="prescan.done")
    assert done is not None and done["pair_lines"] == {"rin>tomo": 4}  # 2 chapters, 2 each


def test_bible_anchor_keys_match_review_keys(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    conn = connect(settings.db_path)
    sid = repo.get_volume(conn, vid).series_id
    bible = load_bible(conn, sid)
    bible.edges.append(
        Edge(
            src="aoi",
            dst="haru",
            self_term="em",
            other_term="anh",
            anchor=Anchor(volume=1, chapter=3, segment=4),
        )
    )
    save_bible(conn, sid, bible)
    keys = {r.key for r in services.address_review(settings, vid).rows}
    assert {edge_key(e) for e in bible.edges} == keys
    later = next(r for r in services.address_review(settings, vid).rows if r.chapter == 3)
    assert later.src == "aoi"


def test_a_relation_set_in_a_later_volume_leaves_the_earlier_ones_alone(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    conn = connect(settings.db_path)
    conn.execute("UPDATE volume SET ordinal = 2 WHERE id = ?", (vid,))
    conn.commit()
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    url = f"/api/v1/volumes/{vid}/bible/address"
    body = client.get(url).json()
    put = {
        "key": "haru>aoi@0.0.0",
        "relation": {"bond": "childhood_friend", "age": "same", "tone": "teasing"},
        "revision": body["revision"],
    }
    saved = client.put(url, json=put)
    assert saved.status_code == 200, saved.text
    assert (saved.json()["row"]["key"], saved.json()["row"]["other_term"]) == (
        "haru>aoi@2.1.1",
        "bà",
    )
    bible = load_bible(conn, repo.get_volume(conn, vid).series_id)
    first = bible.effective_edge("haru", "aoi", (1, 1, 1))
    assert first is not None and (first.self_term, first.other_term) == ("tôi", "cậu")


def test_a_settled_pair_of_a_renumbered_volume_stops_nothing(tmp_path: Path) -> None:
    """The words before this volume stay, and are not this volume's to review."""
    settings, vid = _volume(tmp_path)
    conn = connect(settings.db_path)
    conn.execute("UPDATE volume SET ordinal = 3 WHERE id = ?", (vid,))
    sid = repo.get_volume(conn, vid).series_id
    bible = load_bible(conn, sid)
    bible.edges = [bible.edges[1].model_copy(update={"doubt": "?", "source_volume": 3})]
    save_bible(conn, sid, bible)
    conn.commit()
    assert services.flagged_pairs(settings, vid) == 1
    review = services.address_review(settings, vid)
    saved = services.set_edge_words(
        settings, vid, review.rows[0].key, "tớ", "cậu", revision=review.revision
    )
    assert saved.row.volume == 3
    assert services.flagged_pairs(settings, vid) == 0
    assert not any(r.needs_review for r in services.address_review(settings, vid).rows)
    # Nor does a doubt about words that others have replaced by this volume.
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, sid)
        for edge in bible.edges:
            if edge.anchor is None:
                edge.doubt, edge.source_volume = "?", 3
        save_bible(conn, sid, bible)
        conn.commit()
    assert not any(r.needs_review for r in services.address_review(settings, vid).rows)
    assert services.flagged_pairs(settings, vid) == 0
