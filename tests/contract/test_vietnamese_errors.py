"""Errors and warnings a person reads are Vietnamese (CLI) and coded for the app (ADR-0011).

A new-user trial of 0.1.0 saw English mixed into Vietnamese messages: the missing-key error,
the keyring probe, the paid-command confirmation and the CLI's "error:" prefixes. These tests
pin the Vietnamese wording where it matters and keep the ``--json`` contract (``type`` names and
exit codes) unchanged.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any

import pytest

from yomiflow.infra.llm import keys
from yomiflow.infra.llm.errors import MissingAPIKeyError
from yomiflow.shared.errors import code_of

pytestmark = pytest.mark.contract


def _code(err: BaseException) -> str | None:
    found = code_of(err)
    return found[0] if found else None


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


# --------------------------------------------------------------------------- API keys
def test_missing_key_is_vietnamese_names_the_variable_and_is_coded() -> None:
    with pytest.raises(MissingAPIKeyError) as err:
        keys.resolve_key("YF_TEST_KEY", who="deepseek")
    text = str(err.value)
    assert text.startswith("chưa có khóa API cho deepseek")
    assert "YF_TEST_KEY" in text and "yomiflow secrets set YF_TEST_KEY" in text
    assert "no API key" not in text and " set " not in text.replace("secrets set", "")
    assert code_of(err.value) == ("api_key_missing", {"who": "deepseek", "env": "YF_TEST_KEY"})


@pytest.mark.parametrize(
    ("cmd", "code", "words"),
    [
        (_py("pass"), "api_key_cmd_no_output", "không in ra"),
        (_py("import sys; sys.exit(3)"), "api_key_cmd_failed", "mã thoát 3"),
        (["/nonexistent/yomiflow-key-helper"], "api_key_cmd_not_run", "không chạy được"),
    ],
)
def test_a_failing_key_command_is_vietnamese_and_coded(
    cmd: list[str], code: str, words: str
) -> None:
    with pytest.raises(MissingAPIKeyError) as err:
        keys.resolve_key(None, cmd, who="t")
    assert words in str(err.value)
    assert _code(err.value) == code


def test_an_empty_key_command_is_coded() -> None:
    with pytest.raises(MissingAPIKeyError) as err:
        keys.resolve_key(None, "   ", who="t")
    assert "trống" in str(err.value) and _code(err.value) == "api_key_cmd_empty"


def _json_rows(out: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in out.splitlines() if line.strip()]


# --------------------------------------------------------------------------- secret store
def test_an_insecure_keyring_is_vietnamese_and_coded(tmp_path: Path) -> None:
    from keyring.backends import fail

    from yomiflow.infra.secrets.backend import BackendChoiceNeeded, setup
    from yomiflow.infra.secrets.keyring_store import probe

    result = probe(fail.Keyring())  # type: ignore[no-untyped-call]
    assert not result.ok and result.error == "máy không có kho khóa an toàn của hệ điều hành"
    with pytest.raises(BackendChoiceNeeded) as err:
        setup(tmp_path, kr=fail.Keyring())  # type: ignore[no-untyped-call]
    assert "no secure" not in str(err.value)
    found = code_of(err.value)
    assert found is not None and found[0] == "keyring_insecure"
    assert "fail.Keyring" in str(found[1]["backend"])


def test_vault_errors_are_vietnamese_and_coded(tmp_path: Path) -> None:
    from yomiflow.infra.secrets.vault import KdfParams, Vault, VaultError, WrongPasswordError

    fast = KdfParams(memory_kib=64, iterations=1, lanes=1)
    path = tmp_path / "v.vault"
    Vault.create(path, "pw", fast)
    with pytest.raises(VaultError) as exists:
        Vault.create(path, "pw", fast)
    assert "đã có" in str(exists.value) and _code(exists.value) == "vault_exists"
    with pytest.raises(WrongPasswordError) as wrong:
        Vault.unlock(path, "nope")
    assert "sai mật khẩu chủ" in str(wrong.value)
    assert _code(wrong.value) == "wrong_master_password"
    junk = tmp_path / "junk.vault"
    junk.write_bytes(b"not a vault at all, just bytes......")
    with pytest.raises(VaultError) as bad:
        Vault.unlock(junk, "pw")
    assert "không phải kho mật khẩu" in str(bad.value) and _code(bad.value) == "vault_not_vault"


def test_keyring_call_failures_are_vietnamese_and_coded(tmp_path: Path) -> None:
    import keyring.backend
    import keyring.errors

    from yomiflow.infra.secrets.keyring_store import KeyringStore
    from yomiflow.infra.secrets.store import SecretStoreError

    class Locked(keyring.backend.KeyringBackend):
        priority = 1

        def get_password(self, service: str, username: str) -> str | None:
            raise keyring.errors.KeyringLocked("locked")

        def set_password(self, service: str, username: str, password: str) -> None:
            raise keyring.errors.KeyringLocked("locked")

        def delete_password(self, service: str, username: str) -> None:
            raise keyring.errors.KeyringLocked("locked")

    store = KeyringStore(Locked(), 1024, tmp_path / "blobs")  # type: ignore[no-untyped-call]
    with pytest.raises(SecretStoreError) as err:
        store.get("K")
    assert str(err.value) == "không đọc được kho khóa hệ điều hành (KeyringLocked)"
    assert code_of(err.value) == ("keyring_read_failed", {"reason": "KeyringLocked"})


# --------------------------------------------------------------------------- CLI
def test_paid_command_confirmation_is_vietnamese_and_keeps_the_json_contract(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.interfaces import cli

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # no ./.env
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "translate", "1"]) == cli.ExitCode.USAGE  # pytest's stdin: no tty
    err = capsys.readouterr().err
    assert err.startswith("lỗi: `translate` tốn tiền")
    assert "--budget USD" in err and "--yes" in err and "spends money" not in err
    assert cli.main([*data, "--json", "translate", "1"]) == 2
    row = _json_rows(capsys.readouterr().out)[-1]
    assert row["exit_code"] == 2 and row["error"]["type"] == "ConfirmationRequired"
    assert "tốn tiền" in row["error"]["message"]


def test_config_errors_use_the_vietnamese_prefix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from yomiflow.interfaces import cli

    assert cli.main(["--config", str(tmp_path / "typo.toml"), "providers"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("lỗi cấu hình: ") and "typo.toml: không tìm thấy" in err
    assert cli.main(["--json", "--config", str(tmp_path / "typo.toml"), "providers"]) == 2
    row = _json_rows(capsys.readouterr().out)[-1]
    assert row["error"]["type"] == "ConfigError"


def test_an_interrupted_command_says_so_in_vietnamese(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.interfaces import cli

    def stop(*_args: object) -> int:
        raise KeyboardInterrupt

    monkeypatch.setitem(cli.app._COMMANDS, "list", stop)
    assert cli.main(["--data-dir", str(tmp_path / "d"), "list"]) == 130
    assert "đã dừng; tiến độ đã được lưu" in capsys.readouterr().err
    assert cli.main(["--data-dir", str(tmp_path / "d"), "--json", "list"]) == 130
    row = _json_rows(capsys.readouterr().out)[-1]
    assert row["error"]["type"] == "Interrupted" and "đã dừng" in row["error"]["message"]


# Words that gave English away in the trial; a Vietnamese sentence never needs them.
_ENGLISH = ("error:", "warning:", "WARNING", "not found", "must be", "cannot", "refusing", " got ")


@pytest.mark.parametrize(
    "argv",
    [
        ["--config", "{tmp}/typo.toml", "list"],
        ["--data-dir", "{tmp}/file", "list"],
        ["--data-dir", "{tmp}/d", "translate", "1"],
        ["--data-dir", "{tmp}/d", "--yes", "--model", "openrouter:vendor/m", "translate", "1"],
        ["--data-dir", "{tmp}/d", "--dry-run", "translate", "1", "--chapters", "7"],
        ["--data-dir", "{tmp}/d", "retranslate-lines", "1"],
        ["--data-dir", "{tmp}/d", "serve", "--host", "0.0.0.0"],
        ["--data-dir", "{tmp}/d", "serve", "--origin", "http://evil.example"],
        ["--data-dir", "{tmp}/d", "secrets", "set"],
        ["--data-dir", "{tmp}/d", "import", "{tmp}/missing.epub"],
        ["--data-dir", "{tmp}/d", "--budget", "-1", "list"],
        ["--data-dir", "{tmp}/d", "--concurrency", "0", "list"],
    ],
)
def test_failing_cli_calls_print_no_english_error_words(
    argv: list[str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from yomiflow.interfaces import cli

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # no ./.env
    (tmp_path / "file").write_text("not a folder")
    args = [a.replace("{tmp}", str(tmp_path)) for a in argv]
    try:
        code = cli.main(args)
    except SystemExit as exc:  # argparse refuses the value itself
        code = int(exc.code or 0)
    assert code != 0
    err = capsys.readouterr().err
    assert err.strip(), "a failing call says why"
    assert "lỗi" in err
    for word in _ENGLISH:
        assert word not in err, f"{word!r} in {err!r}"


def _record(level: int, message: str) -> logging.LogRecord:
    return logging.LogRecord("yomiflow.infra.llm.x", level, __file__, 1, message, None, None)


def test_console_log_lines_are_short_and_vietnamese() -> None:
    from yomiflow.interfaces import cli

    plain = cli.log_setup._ConsoleFormatter(verbose=False)
    assert plain.format(_record(logging.WARNING, "mạng chập chờn")) == "cảnh báo: mạng chập chờn"
    assert plain.format(_record(logging.ERROR, "hỏng")) == "lỗi: hỏng"
    verbose = cli.log_setup._ConsoleFormatter(verbose=True)
    line = verbose.format(_record(logging.INFO, "đang chạy"))
    assert line == "thông tin yomiflow.infra.llm.x: đang chạy"
    try:
        raise ValueError("x")
    except ValueError:
        rec = logging.LogRecord(
            "yomiflow", logging.ERROR, __file__, 1, "thất bại", None, sys.exc_info()
        )
    assert plain.format(rec).startswith("lỗi: thất bại\nTraceback")


def test_the_cli_console_handler_gets_the_vietnamese_format(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from yomiflow.interfaces import cli

    root = logging.getLogger()
    console = logging.StreamHandler(sys.stderr)
    root.addHandler(console)
    try:
        assert cli.main(["--data-dir", str(tmp_path / "d"), "list"]) == 0
        assert isinstance(console.formatter, cli.log_setup._ConsoleFormatter)
        assert console.formatter.verbose is False
        logging.getLogger("yomiflow.test").warning("chú ý %s", 1)
        assert "cảnh báo: chú ý 1" in capsys.readouterr().err
        assert cli.main(["--data-dir", str(tmp_path / "d"), "-v", "list"]) == 0
        assert console.formatter.verbose is True
    finally:
        root.removeHandler(console)


# --------------------------------------------------------------------------- books and config
def _drm_epub(tmp_path: Path) -> Path:
    import zipfile

    from support.epub_builder import Chapter, build_epub

    src = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", "<p>x</p>")])
    out = tmp_path / "drm.epub"
    enc = (
        '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
        'xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData>'
        '<enc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/>'
        '<enc:CipherData><enc:CipherReference URI="OEBPS/c.xhtml"/></enc:CipherData>'
        "</enc:EncryptedData></encryption>"
    )
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(out, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info))
        zout.writestr("META-INF/encryption.xml", enc)
    return out


def test_epub_refusals_are_vietnamese_and_coded(tmp_path: Path) -> None:
    import zipfile

    from yomiflow.content.epub.book import EpubBook
    from yomiflow.content.epub.errors import EpubError

    with pytest.raises(EpubError) as drm:
        EpubBook.open(_drm_epub(tmp_path))
    assert "DRM" in str(drm.value) and "chỉ mở được EPUB không có DRM" in str(drm.value)
    assert code_of(drm.value) == ("epub_drm", {"name": "drm.epub"})
    bare = tmp_path / "bare.epub"
    with zipfile.ZipFile(bare, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
    with pytest.raises(EpubError) as missing:
        EpubBook.open(bare)
    assert "thiếu META-INF/container.xml" in str(missing.value)
    assert _code(missing.value) == "epub_no_container"


@pytest.mark.parametrize(
    ("data", "words"),
    [
        ({"bogus": {}}, "mục không hợp lệ"),
        ({"run": {"nope": 1}}, "[run] chỉ nhận"),
        ({"models": {"translate": []}}, "chỉ dùng được cho translate"),
        ({"models": {"translate": ":x"}}, "model phải có dạng provider:model"),
    ],
)
def test_config_errors_are_vietnamese(data: dict[str, Any], words: str) -> None:
    from yomiflow.usecases.config import ConfigError, Settings

    with pytest.raises(ConfigError) as err:
        Settings.from_config(data)
    assert words in str(err.value)


@pytest.mark.parametrize(
    ("fields", "words"),
    [
        ({"base_url": "ftp://host/v1"}, "base_url phải là URL http(s)"),
        ({"base_url": "https://u:p@host/v1"}, "không được chứa tên người dùng"),
        ({"base_url": "https://host/v1?x=1"}, "không được chứa query"),
        ({"base_url": "https://host/v1", "headers": {"Authorization": "x"}}, "kho bí mật"),
        ({"base_url": "https://host/v1", "headers": {"X Bad": "x"}}, "tên header"),
    ],
)
def test_provider_profile_errors_are_vietnamese(fields: dict[str, Any], words: str) -> None:
    from yomiflow.infra.llm.errors import ProviderError
    from yomiflow.infra.llm.profiles import build_profiles

    profile = {"kind": "openai", "api_key_env": "YF_GW_API_KEY", **fields}
    with pytest.raises(ProviderError) as err:
        build_profiles({"gw": profile})
    assert words in str(err.value)


def test_plain_http_with_a_key_is_refused_in_vietnamese() -> None:
    from yomiflow.infra.llm.errors import ProviderError
    from yomiflow.infra.llm.profiles import build_profiles

    raw = {"kind": "openai", "api_key_env": "YF_GW_API_KEY", "base_url": "http://example.com/v1"}
    profile = build_profiles({"gw": raw})["gw"]
    with pytest.raises(ProviderError, match="không gửi khóa API qua http thường"):
        profile.check_transport()


# --------------------------------------------------------------------------- model adapters
def test_model_refusals_and_cut_offs_are_vietnamese() -> None:
    from support.llm_fakes import (
        SAMPLE_REQ,
        FakeGenai,
        FakeOpenAI,
        make_completion,
        make_gemini_response,
    )

    from yomiflow.infra.llm.errors import RefusalError, TruncatedError
    from yomiflow.infra.llm.gemini import GeminiProvider
    from yomiflow.infra.llm.openai_compat import OpenAICompatProvider
    from yomiflow.infra.llm.profiles import PRESETS

    with pytest.raises(RefusalError, match="gemini dừng vì SAFETY"):
        GeminiProvider(client=FakeGenai(make_gemini_response("SAFETY"))).complete(SAMPLE_REQ)
    with pytest.raises(TruncatedError, match="chạm giới hạn max_output_tokens"):
        GeminiProvider(client=FakeGenai(make_gemini_response("MAX_TOKENS"))).complete(SAMPLE_REQ)
    with pytest.raises(RefusalError, match="bộ lọc nội dung"):
        OpenAICompatProvider(
            PRESETS["deepseek"], client=FakeOpenAI(make_completion("content_filter"))
        ).complete(SAMPLE_REQ)
    with pytest.raises(TruncatedError, match="chạm giới hạn max_tokens"):
        OpenAICompatProvider(
            PRESETS["deepseek"], client=FakeOpenAI(make_completion("length"))
        ).complete(SAMPLE_REQ)


# --------------------------------------------------------------------------- the rest
def test_a_lock_that_times_out_says_so_in_vietnamese(tmp_path: Path) -> None:
    from yomiflow.infra.system import filelock

    path = tmp_path / "x.lock"
    with filelock.held(path, timeout=1), pytest.raises(TimeoutError) as err:  # noqa: SIM117
        with filelock.held(path, timeout=0.1):
            pass
    assert "bị một tiến trình khác khóa" in str(err.value)


def test_queue_on_an_unknown_series_is_vietnamese_and_coded(tmp_path: Path) -> None:
    from yomiflow.infra.store.errors import StoreError
    from yomiflow.usecases import services
    from yomiflow.usecases.config import Settings

    settings = Settings(data_dir=tmp_path).all_on("echo")
    settings.ensure_dirs()
    with pytest.raises(StoreError) as err:
        services.run_queue(settings, "Không có")
    assert str(err.value) == "không có bộ truyện tên 'Không có'"
    assert code_of(err.value) == ("series_unknown", {"name": "Không có"})


def test_a_newer_database_is_refused_in_vietnamese_with_a_code(tmp_path: Path) -> None:
    from yomiflow.infra.store.db import connect, migrate
    from yomiflow.infra.store.errors import MigrationError

    conn = connect(tmp_path / "s.db")
    conn.execute("PRAGMA user_version = 9999")
    with pytest.raises(MigrationError) as err:
        migrate(conn)
    assert "YomiFlow mới hơn" in str(err.value)
    assert _code(err.value) == "db_too_new"


def test_keep_plain_english_detail_is_vietnamese(tmp_path: Path) -> None:
    from yomiflow.usecases import services
    from yomiflow.usecases.config import Settings

    settings = Settings(data_dir=tmp_path).all_on("echo")
    with pytest.raises(ValueError) as err:
        services.keep_phrase(settings, 1, "the")
    assert "tiếng Anh thường" in str(err.value) and _code(err.value) == "keep_plain_english"


# --------------------------------------------------------------------------- API import race
def test_import_race_is_a_coded_vietnamese_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from fastapi.testclient import TestClient
    from support.epub_builder import Chapter, build_epub

    from yomiflow.interfaces.web.app import create_app
    from yomiflow.usecases import services
    from yomiflow.usecases.config import Settings

    def lost_race(*args: object, **kwargs: object) -> object:
        raise sqlite3.IntegrityError("UNIQUE constraint failed: volumes.series_id, volumes.ordinal")

    monkeypatch.setattr(services, "import_book", lost_race)
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    book = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", "<p>A.</p>")])
    r = client.post(
        "/api/v1/volumes/import",
        files={"file": ("b.epub", book.read_bytes(), "application/epub+zip")},
        data={"series": "S", "volume": "1"},
    )
    body = r.json()
    assert r.status_code == 409 and body["code"] == "import_conflict"
    assert "UNIQUE" not in body["detail"] and "vừa được nhập" in body["detail"]


# --------------------------------------------------------------------------- missing rows
def test_a_missing_volume_is_said_in_vietnamese(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from yomiflow.interfaces import cli

    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "export", "99"]) == 1
    assert "lỗi: không tìm thấy tập 99" in capsys.readouterr().err
    assert cli.main([*data, "--json", "export", "99"]) == 1
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert out["error"]["type"] == "NotFoundError"  # the --json contract is unchanged
    assert out["error"]["message"] == "không tìm thấy tập 99"


# --------------------------------------------------------------------------- argparse's own errors
@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (["list", "--nope"], "tham số không nhận ra: --nope"),
        (["run"], "thiếu tham số bắt buộc: epub, --series"),
        (["secrets", "get"], "lựa chọn không hợp lệ: 'get' (chọn một trong:"),
        (["export"], "thiếu tham số bắt buộc:"),
        (["--data-dir"], "tham số --data-dir: cần một giá trị"),
        # Trial 2026-12-18: argparse's own int check printed "invalid int value".
        (["notebook", "x"], "tham số volume_id: không phải số nguyên: 'x'"),
        (["notebook", "1", "lines", "term", "k", "--limit", "z"], "--limit: không phải số nguyên"),
    ],
)
def test_argparse_errors_are_vietnamese(
    argv: list[str], said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from yomiflow.interfaces import cli

    with pytest.raises(SystemExit) as stop:
        cli.main(argv)
    assert stop.value.code == 2  # usage exit code unchanged
    err = capsys.readouterr().err
    assert ": lỗi: " in err and said in err, err
    for english in ("unrecognized", "required", "invalid", "expected one", "maybe you meant"):
        assert english not in err.split("lỗi:", 1)[1], err
