"""The series notebook: characters, address terms, style, reference translation, term sets."""

from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, File, Query, Response, UploadFile
from pydantic import BaseModel, Field

from yomiflow.content.bible.changes import MAX_CHANGES, NotebookChange
from yomiflow.content.bible.model import Bible
from yomiflow.content.bible.xungho import AddressStyle, Relation
from yomiflow.content.epub.errors import EpubError
from yomiflow.content.formats.errors import FormatError
from yomiflow.engines.align.reader import MAX_REFERENCE_BYTES
from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces.web.errors import edit_call, http_error, store_call
from yomiflow.interfaces.web.uploads import save_upload
from yomiflow.shared.errors import code_of
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings


class PendingDismissBody(BaseModel):
    characters: list[str]  # the ``pending_characters`` the page showed


class StylePresetBody(BaseModel):
    text: Annotated[str, Field(max_length=8000)]


class PresetApplyBody(BaseModel):
    revision: str  # from GET .../bible
    mode: Literal["replace", "append"] = "replace"


class ProbeBody(BaseModel):
    model: str | None = None  # "provider:model"; default the translate model
    thinking: Thinking | None = None  # default: the level this model would translate at


class BibleBody(BaseModel):
    bible: Bible
    revision: str  # from GET .../bible; 409 if the bible changed since


class IdentityBody(BaseModel):
    source: str
    target: Annotated[str, Field(min_length=1, max_length=200)]
    mode: Literal["merge", "split"]
    revision: str


class ChangesBody(BaseModel):
    changes: Annotated[list[NotebookChange], Field(min_length=1, max_length=MAX_CHANGES)]
    revision: str  # from GET .../bible; 409 if the bible changed since


class SharedBody(BaseModel):
    text: str  # the file as it is; one too large is refused with its reason


class AddressBody(BaseModel):
    key: str  # AddressRow.key
    relation: Relation
    revision: str  # from GET .../bible/address; 409 if the bible changed since


class AddressWordsBody(BaseModel):
    key: str  # AddressRow.key
    self_term: Annotated[str, Field(max_length=40)]
    other_term: Annotated[str, Field(max_length=40)]
    revision: str  # from GET .../bible/address; 409 if the bible changed since


class StyleBody(BaseModel):
    address_style: AddressStyle  # modern light novel or classic novel convention
    revision: str  # from GET .../bible; 409 if the bible changed since


class ExamplesBody(BaseModel):
    # Candidate ids in the order to show them; null = pick automatically, [] = no examples.
    ids: Annotated[list[str], Field(max_length=20)] | None
    revision: str  # from GET .../reference/examples; 409 if the bible changed since


class ReferenceRemoved(BaseModel):
    removed: bool


class TranslatorNotesBody(BaseModel):
    enabled: bool
    revision: str  # from GET .../bible; 409 if the bible changed since


def add_routes(r: APIRouter, settings: Settings) -> None:
    @r.get("/volumes/{vid}/bible")
    def bible(vid: int) -> services.BibleView:
        return store_call(lambda: services.bible_view(settings, vid))

    @r.put("/volumes/{vid}/bible")
    def bible_put(vid: int, body: BibleBody) -> services.BibleSaved:
        """Replace the series bible; start a ``bible-retranslate`` job with the returned
        ``changed_characters`` to bring already translated scenes in line. 422 for duplicate
        ids/codes or edges to unknown characters."""
        return edit_call(
            lambda: services.replace_bible(settings, vid, body.bible, revision=body.revision)
        )

    @r.post("/volumes/{vid}/bible/identity/preview")
    def identity_preview(vid: int, body: IdentityBody) -> services.IdentityPreview:
        return edit_call(
            lambda: services.preview_identity(
                settings,
                vid,
                body.source,
                body.target,
                split=body.mode == "split",
                revision=body.revision,
            )
        )

    @r.post("/volumes/{vid}/bible/changes")
    def bible_change(vid: int, body: ChangesBody) -> services.BibleSaved:
        """Add, edit or delete people, address pairs and terms, or set the style notes: every
        change of the list, in order, or none. Works before the volume was read ahead. 422 for
        a change the notebook cannot take (``code`` says why)."""
        return edit_call(
            lambda: services.change_notebook(settings, vid, body.changes, revision=body.revision)
        )

    @r.get("/volumes/{vid}/bible/share")
    def bible_share(vid: int) -> Response:
        """The notebook as a file for somebody else: no quotes of the book, style examples, open
        suggestions or narrators by chapter."""
        name, text = edit_call(lambda: services.share_notebook(settings, vid))
        disposition = f"attachment; filename*=UTF-8''{quote(name)}"
        return Response(
            text, media_type="application/json", headers={"Content-Disposition": disposition}
        )

    @r.post("/volumes/{vid}/bible/share/save")
    def bible_share_save(vid: int) -> services.SavedExport:
        """The same file into the user's Downloads folder (desktop shell)."""
        return edit_call(lambda: services.save_shared_notebook(settings, vid))

    @r.post("/volumes/{vid}/bible/share/preview")
    def bible_share_preview(vid: int, body: SharedBody) -> services.SharePreview:
        """What a shared file says that this notebook does not, entry by entry. Nothing is stored:
        send the ``change`` of the ticked entries to ``bible/changes``. 422 for another file."""
        return edit_call(lambda: services.preview_shared(settings, vid, body.text))

    @r.get("/volumes/{vid}/bible/proposal")
    def bible_proposal(vid: int) -> services.ProposalView:
        """What a model proposed last (job ``notebook-suggest``) against the notebook as it is
        now, and what asking costs. Send the ``changes`` of the ticked entries to
        ``bible/changes``: nothing is saved before."""
        return edit_call(lambda: services.proposal_view(settings, vid))

    @r.delete("/volumes/{vid}/bible/proposal/{proposal_id}")
    def bible_proposal_dismiss(vid: int, proposal_id: str) -> services.ProposalView:
        """Drops this one; a newer one stays and is in the answer."""
        return edit_call(lambda: services.dismiss_proposal(settings, vid, proposal_id))

    @r.post("/volumes/{vid}/reference", status_code=201)
    def reference_add(vid: int, file: Annotated[UploadFile, File()]) -> services.ReferenceView:
        """Align the user's own Vietnamese translation of this volume (EPUB or TXT, from their
        disk). Nothing goes to a model here; the file's paragraphs stay in the data folder.
        404 unknown volume, 409 removed volume, 413 too large, 422 not a usable or matching
        translation (``code`` says which)."""

        def check_active() -> None:
            with open_db(settings.db_path) as conn:
                repo.require_active(conn, vid)

        store_call(check_active)
        tmp = save_upload(
            settings.data_dir, file, limit=MAX_REFERENCE_BYTES, code="reference_too_large"
        )
        try:
            return store_call(
                lambda: services.add_reference(settings, vid, tmp, name=file.filename or None)
            )
        except (EpubError, FormatError) as err:
            found = code_of(err)
            status = 413 if found and found[0] == "reference_too_large" else 422
            raise http_error(status, err) from None
        finally:
            tmp.unlink(missing_ok=True)

    @r.get("/volumes/{vid}/reference")
    def reference(vid: int) -> services.ReferenceView | None:
        """The stored alignment's numbers and what learning from it would cost; null = none."""
        return store_call(lambda: services.reference_view(settings, vid))

    @r.delete("/volumes/{vid}/reference")
    def reference_remove(vid: int) -> ReferenceRemoved:
        """Delete the stored alignment (what was learnt stays in the notebook)."""
        return ReferenceRemoved(
            removed=store_call(lambda: services.remove_reference(settings, vid))
        )

    @r.get("/volumes/{vid}/reference/examples")
    def reference_examples(vid: int) -> services.ExamplesView:
        """Passages that could serve as style examples, and the series' current ones; 409
        (``reference_missing``) without a reference translation."""
        return store_call(lambda: services.style_examples(settings, vid))

    @r.put("/volumes/{vid}/reference/examples")
    def reference_examples_put(vid: int, body: ExamplesBody) -> services.BibleSaved:
        """Set the series' style examples (sent to the model with every translated scene)."""
        return edit_call(
            lambda: services.set_style_examples(settings, vid, ids=body.ids, revision=body.revision)
        )

    @r.get("/volumes/{vid}/bible/address")
    def address(vid: int) -> services.AddressReview:
        """Address edges to review: unsure ones first, then the pairs that talk most. 422 when
        the user's xungho.toml is broken (the message says where)."""
        return edit_call(lambda: services.address_review(settings, vid))

    @r.put("/volumes/{vid}/bible/address")
    def address_put(vid: int, body: AddressBody) -> services.RelationSaved:
        """Set one edge's relation; the rule table picks the words. 409 if the bible changed
        since ``revision``, 422 for an unknown edge key."""
        return edit_call(
            lambda: services.set_edge_relation(
                settings, vid, body.key, body.relation, revision=body.revision
            )
        )

    @r.put("/volumes/{vid}/bible/address/words")
    def address_words_put(vid: int, body: AddressWordsBody) -> services.RelationSaved:
        """Give one edge its words: a row's ``suggestion`` to take it, the row's own pair to
        keep that. 409 if the bible changed since ``revision``, 422 for an unknown edge key or
        a word that is no Vietnamese term of address."""
        return edit_call(
            lambda: services.set_edge_words(
                settings, vid, body.key, body.self_term, body.other_term, revision=body.revision
            )
        )

    @r.put("/volumes/{vid}/bible/style")
    def style_put(vid: int, body: StyleBody) -> services.StyleSaved:
        """Switch the address convention; every rule-decided pair is re-derived. 409 if the
        bible changed since ``revision``."""
        return store_call(
            lambda: services.set_address_style(
                settings, vid, body.address_style, revision=body.revision
            )
        )

    @r.put("/volumes/{vid}/bible/translator-notes")
    def translator_notes_put(vid: int, body: TranslatorNotesBody) -> services.TranslatorNotesSaved:
        """Turn translator's notes (EPUB footnotes) on or off for the series; lines translated
        from now on change, earlier ones keep theirs. 409 if the bible changed since
        ``revision``."""
        return store_call(
            lambda: services.set_translator_notes(
                settings, vid, body.enabled, revision=body.revision
            )
        )

    @r.post("/volumes/{vid}/bible/approve")
    def bible_approve(vid: int) -> services.BibleView:
        """Mark the bible reviewed (also confirms this volume's proposed edges)."""

        def approve() -> services.BibleView:
            services.approve_bible(settings, vid)
            return services.bible_view(settings, vid)

        return store_call(approve)

    @r.post("/volumes/{vid}/bible/pending/dismiss")
    def bible_pending_dismiss(vid: int, body: PendingDismissBody) -> services.BibleView:
        """Stop offering to retranslate these changed characters' scenes (until they change
        again); a finished ``bible-retranslate`` job does the same by itself."""
        return store_call(lambda: services.dismiss_bible_changes(settings, vid, body.characters))

    @r.get("/volumes/{vid}/bible/usage")
    def bible_usage(vid: int) -> services.NotebookUsage:
        """How many of this volume's lines mention each notebook entry, and nested names."""
        return store_call(lambda: services.notebook_usage(settings, vid))

    @r.get("/volumes/{vid}/bible/usage/lines")
    def bible_usage_lines(
        vid: int,
        kind: Literal["character", "term"],
        key: str,
        limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    ) -> list[services.EntryLine]:
        """The lines mentioning one entry (``key`` = character id or glossary source)."""
        return store_call(lambda: services.notebook_lines(settings, vid, kind, key, limit=limit))

    @r.get("/style-presets")
    def style_presets_list() -> list[services.StylePresetView]:
        """Style-note templates: built-in genres, then the user's own."""
        return services.list_style_presets(settings)

    @r.put("/style-presets/{name}")
    def style_preset_put(name: str, body: StylePresetBody) -> services.StylePresetView:
        """Save (or overwrite) one of the user's presets; built-in names are refused (422)."""
        return edit_call(lambda: services.save_style_preset(settings, name, body.text))

    @r.delete("/style-presets/{name}", status_code=204)
    def style_preset_delete(name: str) -> None:
        edit_call(lambda: services.delete_style_preset(settings, name))

    @r.post("/volumes/{vid}/style-presets/{name}/apply")
    def style_preset_apply(vid: int, name: str, body: PresetApplyBody) -> services.BibleSaved:
        """Fill the series' style notes from a preset; 409 if the bible changed since."""
        return edit_call(  # BibleConflictError is a StoreError: 409
            lambda: services.apply_style_preset(
                settings, vid, name, revision=body.revision, mode=body.mode
            )
        )

    @r.post("/probe")
    def probe(body: ProbeBody) -> services.ProbeView:
        """One real, paid call (≤ 0.05 USD, 0.20 when it thinks) translating a fixed line with
        ``model`` (default: the translate model): format, latency, tokens and cost. The UI asks
        before calling."""
        return edit_call(lambda: services.probe_model(settings, body.model, body.thinking))

    @r.get("/termsets")
    def termsets_list() -> list[services.TermsetView]:
        """Shared CSV term sets in ``<data>/termsets/`` (``entries`` -1 = unreadable file)."""
        return services.list_termsets(settings)

    @r.post("/volumes/{vid}/termsets/{name}/import")
    def termset_import(vid: int, name: str) -> services.TermsetImported:
        """Add the set's entries this series lacks; entries already in the notebook are kept."""
        return edit_call(lambda: services.import_termset(settings, vid, name))

    @r.post("/volumes/{vid}/termsets/{name}/export", status_code=201)
    def termset_export(vid: int, name: str, overwrite: bool = False) -> services.TermsetView:
        """Save the series glossary as a shared set; 409 if the name exists and not overwrite."""
        try:
            return edit_call(
                lambda: services.export_termset(settings, vid, name, overwrite=overwrite)
            )
        except FileExistsError as err:
            raise http_error(409, err) from None
