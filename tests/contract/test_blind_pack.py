"""bench/blind_pack.py: blind A/B from two finished volumes, scored back without leaking sides."""

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub
from support.paths import REPO_ROOT

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub

pytestmark = pytest.mark.contract
ROOT = REPO_ROOT


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("blind_pack", ROOT / "bench/blind_pack.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _translated(tmp_path: Path, name: str, epub: Path) -> tuple[Path, int]:
    settings = Settings(data_dir=tmp_path / name).all_on("echo")
    settings.ensure_dirs()
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
    services.translate(settings, vid)
    return settings.data_dir, vid


def test_pack_keeps_only_differing_paragraphs_and_scores_by_side(tmp_path: Path) -> None:
    bp = _module()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY)])
    a = _translated(tmp_path, "a", epub)
    b = _translated(tmp_path, "b", epub)
    with open_db(b[0] / "yomiflow.db") as conn:
        segs = repo.list_segments(conn, volume_id=b[1])
        plain = [s for s in segs if "<t" not in s.source_text][:2]
        with transaction(conn):
            for s in plain:
                repo.set_human_translation(conn, segment_id=s.id, text=f"Bản B {s.id}")
    out = tmp_path / "blind"
    assert bp.main(["pack", "--a", f"{a[0]}:{a[1]}", "--b", f"{b[0]}:{b[1]}", "-o", str(out)]) == 0
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    assert len(key) == len(plain)  # identical paragraphs are not worth a grader's time
    text = (out / "blind.txt").read_text(encoding="utf-8")
    assert "Bản B" in text and "A:" not in text and "B:" not in text  # sides never named
    a_votes = {item: side for item, side in key.items()}  # always picking A
    assert bp.tally(key, a_votes) == {"A": len(key), "B": 0, "=": 0, "invalid": 0}
    assert bp.tally(key, {"1": "=", "99": "X", "2": "maybe"})["invalid"] == 2
