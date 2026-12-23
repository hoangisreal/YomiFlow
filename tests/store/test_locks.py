"""One running job per volume across processes (CLI and web), via an OS file lock."""

from pathlib import Path

import pytest
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.infra.store.db import connect
from yomiflow.infra.store.errors import StoreError
from yomiflow.infra.system import filelock
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path).all_on("echo")


def test_a_second_holder_is_refused_and_the_lock_is_released(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    with services.volume_lock(settings, 1):
        with (
            pytest.raises(StoreError, match="tập 1 đang được"),
            services.volume_lock(settings, 1),
        ):
            raise AssertionError("must not enter")
        with services.volume_lock(settings, 2):  # other volumes are independent
            pass
    with services.volume_lock(settings, 1):  # released on exit
        pass
    with pytest.raises(RuntimeError), services.volume_lock(settings, 1):
        raise RuntimeError("job failed")
    with services.volume_lock(settings, 1):  # and after an exception
        pass


def test_paid_entry_points_refuse_a_volume_another_process_holds(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    vol = import_epub(connect(settings.db_path), epub, books_dir=settings.books_dir, series="S")
    lock_dir = tmp_path / "locks"
    lock_dir.mkdir(exist_ok=True)
    other = filelock.open_lock_file(lock_dir / f"volume-{vol}.lock")  # "another process"
    assert filelock.try_lock(other)
    try:
        for call in (
            lambda: services.prescan(settings, vol),
            lambda: services.translate(settings, vol),
            lambda: services.fix_pronouns(settings, vol),
            lambda: services.reimport(settings, vol),
        ):
            with pytest.raises(StoreError, match="đang được một lượt chạy khác"):
                call()
    finally:
        other.close()
