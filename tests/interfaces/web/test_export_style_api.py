"""API v1 tests for custom fonts and EPUB export styling (ADR-0022)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import VI_CHARS, Chapter, Resource, build_epub, build_font

from yomiflow.content.epub.book import EpubBook
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub


def test_fonts_crud_and_export_style_api(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(
        tmp_path / "src.epub",
        [Chapter("ch01.xhtml", "Chapter One", "<p>Hello world.</p>")],
    )
    with open_db(settings.db_path) as conn:
        vol = import_epub(conn, epub, books_dir=settings.books_dir, series="TestSeries")
    client = TestClient(base_url="http://localhost", app=create_app(settings))

    # Built-in fonts are listed.
    r = client.get("/api/v1/fonts")
    assert r.status_code == 200
    ids = {f["id"] for f in r.json()}
    assert {"liberation-serif", "open-sans"} <= ids

    # Upload a custom Vietnamese font.
    ttf = build_font("Hello world " + VI_CHARS, family="MyNovel")
    up = client.post(
        "/api/v1/fonts",
        files={"file": ("MyNovel-Regular.ttf", ttf, "font/ttf")},
    )
    assert up.status_code == 201
    created = up.json()
    assert created["id"] == "custom:mynovel"
    assert created["vietnamese_ok"] is True

    # Invalid extension returns 400/409/422 with coded error.
    bad = client.post(
        "/api/v1/fonts",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert bad.status_code >= 400
    assert bad.json()["code"] == "unsupported_font_format"

    # Save default export style.
    style_body = {
        "font_preset": "custom:mynovel",
        "font_apply_headings": True,
        "subset_fonts": True,
        "font_size_pct": 105,
        "line_height": 1.6,
        "text_align": "justify",
        "text_indent_em": 1.2,
        "paragraph_gap_em": 0.2,
        "page_margin_pct": 4,
        "disable_hyphens": True,
    }
    put = client.put("/api/v1/settings/export-style", json=style_body)
    assert put.status_code == 200
    assert put.json()["font_preset"] == "custom:mynovel"

    got = client.get("/api/v1/settings/export-style")
    assert got.status_code == 200
    assert got.json()["line_height"] == 1.6

    # Export using saved style.
    exp = client.post(f"/api/v1/volumes/{vol}/export", json={"allow_stale": True})
    assert exp.status_code == 200
    style_report = exp.json()["report"]["style"]
    assert style_report["font_family"] == "MyNovel"
    assert style_report["css_applied"] is True
    assert style_report["apple_options"] is True

    # Missing custom font deletion returns 404.
    assert client.delete("/api/v1/fonts/custom:missing").status_code == 404
    assert client.delete("/api/v1/fonts/custom:mynovel").status_code == 204
    assert client.delete("/api/v1/fonts/custom:mynovel").status_code == 404


def test_font_upload_errors_and_size_limit(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    client = TestClient(base_url="http://localhost", app=create_app(settings))

    # Corrupt font returns 422 invalid_font (not 500).
    corrupt = client.post(
        "/api/v1/fonts",
        files={"file": ("broken.ttf", b"not a font file", "font/ttf")},
    )
    assert corrupt.status_code == 422
    assert corrupt.json()["code"] == "invalid_font"

    # A 9 MiB upload passes UploadLimit's 20 MiB font cap (not rejected by the 8 MiB JSON limit).
    nine_mb = b"x" * (9 << 20)
    big_ok = client.post(
        "/api/v1/fonts",
        files={"file": ("huge-broken.ttf", nine_mb, "font/ttf")},
    )
    assert big_ok.status_code == 422
    assert big_ok.json()["code"] == "invalid_font"

    # Over 20 MiB returns 413 font_too_large before buffering the body.
    too_big = client.post(
        "/api/v1/fonts",
        files={"file": ("too-big.ttf", b"x" * ((20 << 20) + 1024), "font/ttf")},
    )
    assert too_big.status_code == 413
    assert too_big.json()["code"] == "font_too_large"

    # Path traversal id returns 404.
    assert client.delete("/api/v1/fonts/custom:..%2Fetc").status_code == 404


def test_export_style_persists_in_app_settings(tmp_path: Path) -> None:
    import json

    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    settings._config_file = tmp_path / "config.toml"
    app_file = settings.app_settings_file
    client = TestClient(base_url="http://localhost", app=create_app(settings))

    body = {
        "font_preset": "open-sans",
        "font_apply_headings": True,
        "subset_fonts": True,
        "font_size_pct": 110,
        "line_height": 1.65,
        "text_align": "left",
        "text_indent_em": 0.0,
        "paragraph_gap_em": 0.55,
        "page_margin_pct": 4,
        "disable_hyphens": True,
    }
    put = client.put("/api/v1/settings/export-style", json=body)
    assert put.status_code == 200

    reloaded = Settings(data_dir=tmp_path / "data")
    reloaded._config_file = settings._config_file
    reloaded = reloaded.with_app_settings(json.loads(app_file.read_text(encoding="utf-8")))
    assert reloaded.export_style.font_preset == "open-sans"
    assert reloaded.export_style.line_height == 1.65
    assert reloaded.export_style.text_align == "left"


@pytest.mark.parametrize("version", ["2.0", "3.0"])
def test_caption_only_a_selected_raster(tmp_path: Path, version: str) -> None:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    png = b"\x89PNG\r\n\x1a\nfixture"
    body = (
        '<p>Before<img src="../art.png" alt="pic"/>After</p>'
        '<p><img src="../bad.svg" alt="vector"/></p>'
    )
    if version == "3.0":
        body = body.replace(
            '<img src="../art.png" alt="pic"/>',
            '<picture><img src="../art.png" alt="pic"/></picture>',
        )
    path = build_epub(
        tmp_path / "src.epub",
        [Chapter("one.xhtml", "One", body)],
        resources=[
            Resource("art.png", "image/png", png, "art"),
            Resource(
                "bad.svg", "image/svg+xml", b'<svg xmlns="http://www.w3.org/2000/svg"/>', "vec"
            ),
        ],
    )
    book = EpubBook.open(path)
    book.opf.getroot().set("version", version)
    book._opf_dirty = True
    book.save(path)
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, path, books_dir=settings.books_dir, series="TestSeries")
    with TestClient(base_url="http://localhost", app=create_app(settings)) as client:
        url = f"/api/v1/volumes/{vid}"
        listing = client.get(f"{url}/illustrations")
        assert listing.status_code == 200
        [key] = listing.json()
        assert client.post(f"{url}/jobs", json={"kind": "caption"}).status_code == 422
        assert (
            client.post(f"{url}/jobs", json={"kind": "caption", "request": key}).status_code == 409
        )
        assert client.get(f"{url}/illustrations/{key}").content == png
        assert client.get(f"{url}/illustrations/bad.svg").status_code == 404
        assert (
            client.post(f"{url}/export", json={"captions": {"bad.svg": "Unknown"}}).status_code
            == 409
        )
        assert client.post(f"{url}/export", json={"captions": {key: "x" * 1201}}).status_code == 422
        caption = "Chữ <script> & đồ họa"
        result = client.post(f"{url}/export", json={"captions": {key: caption}})
        assert result.status_code == 200
        out = EpubBook.open(result.json()["report"]["output"])
        assert out.opf.getroot().get("version") == version
        assert out.read_bytes("OEBPS/art.png") == png
        tree = out.document("OEBPS/Text/one.xhtml")
        img = next(tree.iter("{*}img"))
        wrapper = img.getparent() if version == "3.0" else img
        assert wrapper is not None
        label = wrapper.getnext()
        assert label is not None and label.text == caption and label.tail == "After"
        assert not list(tree.iter("{*}script"))
        assert caption.encode() not in EpubBook.open(path).read_bytes("OEBPS/Text/one.xhtml")
        stored = next(settings.books_dir.rglob("*.epub"))
        stored.rename(tmp_path / "moved.epub")
        assert client.get(f"{url}/illustrations").status_code == 409
        assert client.get(f"{url}/illustrations/{key}").status_code == 409
