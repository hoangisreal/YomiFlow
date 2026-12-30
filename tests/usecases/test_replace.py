"""Find & replace across a volume or series, with a preview, written as hand edits."""

import io
import unicodedata
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import Chapter, build_epub

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.replace import apply_replacements, find_replacements

BODY = "<p>Alpha speaks.</p><p>Beta <i>stresses</i> it.</p><p>Gamma walks.</p><p>Delta waits.</p>"


def _import(client: TestClient, epub: Path, series: str, volume: int | None = None) -> int:
    r = client.post(
        "/api/v1/volumes/import",
        files={"file": ("b.epub", io.BytesIO(epub.read_bytes()), "application/epub+zip")},
        data={"series": series} | ({"volume": str(volume)} if volume else {}),
    )
    assert r.status_code == 201, r.text
    return int(r.json()["volume_id"])


def _setup(tmp_path: Path, series: str = "S") -> tuple[TestClient, Settings, int]:
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    epub = build_epub(tmp_path / f"{series}.epub", [Chapter("c.xhtml", "C", BODY)], title=series)
    vid = _import(client, epub, series)
    conn = connect(settings.db_path)
    texts = {
        "Alpha speaks.": "Alpha nói, Tomo ạ.",
        "Beta stresses it.": "Beta <t1>nhấn mạnh</t1> việc đó, Tomo.",
        "Gamma walks.": "Gamma đi bộ.",
    }
    for seg in repo.list_segments(conn, volume_id=vid):
        if seg.plain_text in texts:
            repo.write_machine_translation(
                conn,
                segment_id=seg.id,
                text=texts[seg.plain_text],
                origin="llm",
                model="m",
                cache_key=None,
            )
    return client, settings, vid


def test_find_is_literal_and_reports_each_match(tmp_path: Path) -> None:
    _client, settings, vid = _setup(tmp_path)
    conn = connect(settings.db_path)
    found = find_replacements(conn, [vid], "Tomo", "Tô-mô")
    assert [m.after for m in found] == [
        "Alpha nói, Tô-mô ạ.",
        "Beta <t1>nhấn mạnh</t1> việc đó, Tô-mô.",
    ]
    assert all(m.error is None for m in found)
    assert find_replacements(conn, [vid], "tomo", "x") == []  # case-sensitive by default
    assert len(find_replacements(conn, [vid], "tomo", "x", ignore_case=True)) == 2
    assert len(find_replacements(conn, [vid], "đi", "x", whole_word=True)) == 1  # "đi bộ", not "đó"
    assert find_replacements(conn, [vid], ".", "!")[0].after.count("!") == 1  # "." is not a regex
    assert find_replacements(conn, [vid], "", "x") == []


def test_replacing_an_ampersand_leaves_no_entity_behind(tmp_path: Path) -> None:
    _client, settings, vid = _setup(tmp_path)
    conn = connect(settings.db_path)
    alpha, beta = repo.list_segments(conn, volume_id=vid)[:2]
    repo.set_human_translation(conn, segment_id=alpha.id, text="Rin &amp; Tomo &lt;3")
    # Typed by hand, never escaped.
    repo.set_human_translation(conn, segment_id=beta.id, text="Rin & <t1>Tomo</t1>")
    found = find_replacements(conn, [vid], "&", "và")
    assert [m.after for m in found] == ["Rin và Tomo &lt;3", "Rin và <t1>Tomo</t1>"]
    assert [m.error for m in found] == [None, None]
    assert find_replacements(conn, [vid], "amp", "x") == []
    assert [m.after for m in find_replacements(conn, [vid], "<3", "♥")] == ["Rin &amp; Tomo ♥"]


def test_replacement_that_breaks_tags_is_flagged_and_never_applied(tmp_path: Path) -> None:
    _client, settings, vid = _setup(tmp_path)
    conn = connect(settings.db_path)
    found = find_replacements(conn, [vid], "<t1>", "")  # would drop an opening tag
    assert len(found) == 1 and found[0].error
    assert apply_replacements(conn, found) == (0, 1)
    assert "<t1>" in next(
        t.text for t in repo.get_translations(conn, [found[0].segment_id]).values()
    )


def test_apply_keeps_lines_unlocked_unless_asked_and_skips_stale_rows(tmp_path: Path) -> None:
    _client, settings, vid = _setup(tmp_path)
    conn = connect(settings.db_path)
    found = find_replacements(conn, [vid], "Tomo", "Tô-mô")
    # the first segment changes under the user's feet between preview and apply
    repo.write_machine_translation(
        conn,
        segment_id=found[0].segment_id,
        text="Alpha nói, Tomo ơi.",
        origin="llm",
        model="m",
        cache_key=None,
    )
    assert apply_replacements(conn, found) == (1, 1)  # one applied, one stale
    trs = repo.get_translations(conn, [m.segment_id for m in found])
    first, second = trs[found[0].segment_id], trs[found[1].segment_id]
    assert first.text == "Alpha nói, Tomo ơi." and not first.human_locked
    # Release audit: a find/replace is not a hand edit: the line stays machine text, unlocked,
    # and the replaced text is what later replacement rules start from.
    assert second.text.endswith("Tô-mô.") and not second.human_locked
    assert (second.origin, second.model, second.base_text) == ("llm", "m", second.text)
    # Asked to, it locks the line as a hand edit.
    again = find_replacements(conn, [vid], "Tô-mô", "Tomo-kun")
    assert apply_replacements(conn, again, lock=True) == (1, 0)
    locked = repo.get_translations(conn, [found[1].segment_id])[found[1].segment_id]
    assert locked.text.endswith("Tomo-kun.") and locked.human_locked and locked.origin == "human"


def test_series_scope_covers_other_volumes_but_not_archived_ones(tmp_path: Path) -> None:
    client, settings, vid = _setup(tmp_path)
    conn = connect(settings.db_path)
    epub = build_epub(tmp_path / "v2.epub", [Chapter("c.xhtml", "C", BODY)], title="V2")
    v2 = _import(client, epub, "S", volume=2)
    for seg in repo.list_segments(conn, volume_id=v2):
        if seg.plain_text == "Alpha speaks.":
            repo.write_machine_translation(
                conn, segment_id=seg.id, text="Tomo đây.", origin="llm", model="m", cache_key=None
            )
    preview = f"/api/v1/volumes/{vid}/replace/preview"
    series = client.post(preview, json={"find": "Tomo", "replace": "Tô-mô", "scope": "series"})
    # two in volume 1, one in volume 2
    assert {m["volume_id"] for m in series.json()["matches"]} == {vid, v2}
    assert len(series.json()["matches"]) == 3
    only_vol = client.post(preview, json={"find": "Tomo", "replace": "X", "scope": "volume"})
    assert {m["volume_id"] for m in only_vol.json()["matches"]} == {vid}
    client.delete(f"/api/v1/volumes/{v2}")  # archived volumes drop out of the series scope
    series = client.post(preview, json={"find": "Tomo", "replace": "Tô-mô", "scope": "series"})
    assert {m["volume_id"] for m in series.json()["matches"]} == {vid}


def test_api_preview_changes_nothing_and_apply_does(tmp_path: Path) -> None:
    client, settings, vid = _setup(tmp_path)
    conn = connect(settings.db_path)
    query = {"find": "Tomo", "replace": "Tô-mô", "scope": "volume"}
    preview = client.post(f"/api/v1/volumes/{vid}/replace/preview", json=query)
    assert preview.status_code == 200
    ids = [m["segment_id"] for m in preview.json()["matches"]]
    assert len(ids) == 2
    assert all(
        "Tô-mô" not in t.text
        for t in repo.get_translations(
            conn, [s.id for s in repo.list_segments(conn, volume_id=vid)]
        ).values()
    )
    # un-picking a row leaves that segment alone
    done = client.post(
        f"/api/v1/volumes/{vid}/replace/apply", json={"query": query, "segment_ids": [ids[1]]}
    )
    assert done.status_code == 200 and done.json()["applied"] == 1
    after = repo.get_translations(conn, ids)
    assert after[ids[0]].text.count("Tomo") == 1 and "Tô-mô" in after[ids[1]].text
    assert not after[ids[1]].human_locked  # not a hand edit unless asked (release audit)
    query["replace"] = "Tomo-kun"
    query["find"] = "Tô-mô"
    body = {"query": query, "segment_ids": [ids[1]], "lock": True}
    assert client.post(f"/api/v1/volumes/{vid}/replace/apply", json=body).json()["applied"] == 1
    assert repo.get_translations(conn, [ids[1]])[ids[1]].human_locked
    missing = client.post("/api/v1/volumes/999/replace/preview", json=query)
    assert missing.status_code == 404


@pytest.mark.parametrize("scope", ["volume", "series"])
def test_blank_search_is_refused(scope: str, tmp_path: Path) -> None:
    client, _settings, vid = _setup(tmp_path)
    for find in ("", "  "):
        r = client.post(
            f"/api/v1/volumes/{vid}/replace/preview",
            json={"find": find, "replace": "x", "scope": scope},
        )
        assert r.status_code in (400, 422), (find, r.status_code)


def test_a_line_rewritten_after_the_preview_is_left_alone(tmp_path: Path) -> None:
    client, settings, vid = _setup(tmp_path)
    conn = connect(settings.db_path)
    query = {"find": "Tomo", "replace": "Tô-mô", "scope": "volume"}
    shown = client.post(f"/api/v1/volumes/{vid}/replace/preview", json=query).json()["matches"]
    first, second = (m["segment_id"] for m in shown)
    mine = "Alpha gọi to: Tomo ơi!"  # saved in another window; still has the word
    client.put(f"/api/v1/segments/{first}", json={"text": mine})
    body = {
        "query": query,
        "segment_ids": [first, second],
        "before": {m["segment_id"]: m["before"] for m in shown},
    }
    done = client.post(f"/api/v1/volumes/{vid}/replace/apply", json=body).json()
    assert (done["applied"], done["skipped"]) == (1, 1)
    after = repo.get_translations(conn, [first, second])
    assert after[first].text == mine and "Tô-mô" in after[second].text


def test_an_edit_from_an_old_window_does_not_replace_a_newer_one(tmp_path: Path) -> None:
    client, settings, vid = _setup(tmp_path)
    conn = connect(settings.db_path)
    lines = repo.list_segments(conn, volume_id=vid)
    old = "Alpha nói, Tomo ạ."
    decomposed = unicodedata.normalize("NFD", "Bản B.")  # stored composed
    url = f"/api/v1/segments/{lines[0].id}"
    assert client.put(url, json={"text": "Bản B.", "seen": old}).status_code == 200
    late = client.put(url, json={"text": "Bản C.", "seen": old})
    assert (late.status_code, late.json()["code"]) == (409, "line_changed")
    assert repo.get_translations(conn, [lines[0].id])[lines[0].id].text == "Bản B."
    # The same for an earlier text taken back from the history.
    first = client.get(f"{url}/attempts").json()[-1]
    back = f"{url}/attempts/{first['id']}/restore"
    assert client.post(back, json={"seen": old}).json()["code"] == "line_changed"
    assert client.post(back, json={"seen": "Bản B."}).json()["translation"]["text"] == old
    client.put(url, json={"text": "Bản B."})
    # Having seen B, the reader may replace it; a line without a translation shows as empty.
    assert client.put(url, json={"text": "Bản C.", "seen": decomposed}).status_code == 200
    empty = f"/api/v1/segments/{lines[3].id}"
    assert client.put(empty, json={"text": "Delta chờ.", "seen": ""}).status_code == 200
