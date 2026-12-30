"""Give a series' notebook to somebody, and take one over entry by entry (ADR-0014)."""

from __future__ import annotations

from pydantic import BaseModel

from yomiflow.content.bible.io import load_bible
from yomiflow.content.bible.share import SharedDiff, compare, read_shared, share, shared_text
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.usecases.config import Settings
from yomiflow.usecases.services.address import address_rules
from yomiflow.usecases.services.exports import SavedExport, _safe, save_to_downloads
from yomiflow.usecases.services.notebook import BibleSaved
from yomiflow.usecases.services.notebook_changes import change_notebook


class SharePreview(BaseModel):
    revision: str  # of the notebook it was compared with: send it back with the ticked changes
    series: str  # the series the file is about, to see a mix-up
    diff: SharedDiff


def share_notebook(settings: Settings, volume_id: int) -> tuple[str, str]:
    """(file name, JSON) of the notebook to share: nothing in it quotes the book."""
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        bible = load_bible(conn, vol.series_id)
    text = shared_text(share(bible, vol.series_name))  # the notebook may know an older name
    return f"{_safe(vol.series_name)} - sổ tay.json", text


def save_shared_notebook(settings: Settings, volume_id: int) -> SavedExport:
    """The same into Downloads: the desktop shell cannot download (see `save_export_copy`)."""
    name, text = share_notebook(settings, volume_id)
    return save_to_downloads(name, text.encode())


def preview_shared(settings: Settings, volume_id: int, text: str) -> SharePreview:
    """What a shared file would change here; nothing is stored (ShareError)."""
    shared = read_shared(text)
    rules = address_rules()
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, repo.get_volume(conn, volume_id).series_id)
    return SharePreview(
        revision=bible.digest(), series=shared.series, diff=compare(bible, shared, rules)
    )


def merge_shared(
    settings: Settings, volume_id: int, text: str
) -> tuple[SharePreview, BibleSaved | None]:
    """Take what the notebook lacks and leave all it says; None when there is nothing to take.
    The style note is left out too: it speaks to the AI about the whole series."""
    seen = preview_shared(settings, volume_id, text)
    changes = [
        change
        for e in seen.diff.entries
        if e.state in ("new", "adds") and e.kind != "style"
        for change in e.changes
    ]
    if not changes:
        return seen, None
    return seen, change_notebook(settings, volume_id, changes, revision=seen.revision)
