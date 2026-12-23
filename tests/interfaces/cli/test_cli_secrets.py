"""`secrets`, `chatgpt`, `probe` and the startup wiring of the secret backend into llm/keys."""

import io
import json
from collections.abc import Callable, Iterator
from pathlib import Path

import keyring
import pytest
from keyring.backends import fail
from support.keyring import DictKeyring

from yomiflow.infra.llm import keys
from yomiflow.infra.secrets.backend import DeferredStore
from yomiflow.infra.secrets.keyring_store import KeyringStore
from yomiflow.infra.secrets.store import SessionStore
from yomiflow.interfaces import cli
from yomiflow.interfaces.cli.output import ExitCode
from yomiflow.usecases import services


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("YOMIFLOW_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # no ./.env from the repo
    previous = keyring.get_keyring()
    keys.reset_for_tests()
    yield
    keyring.set_keyring(previous)
    keys.reset_for_tests()


def _run(tmp_path: Path, *argv: str) -> int:
    return cli.main(["--data-dir", str(tmp_path / "d"), *argv])


def test_nothing_chosen_leaves_no_store(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(tmp_path, "secrets", "status") == 0
    assert keys.secret_store() is None
    assert "chưa chọn" in capsys.readouterr().out


def test_setup_keyring_then_set_and_use_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    kr = DictKeyring()
    keyring.set_keyring(kr)
    assert _run(tmp_path, "secrets", "setup") == 0
    assert isinstance(keys.secret_store(), KeyringStore)
    monkeypatch.setattr("sys.stdin", io.StringIO("sk-from-stdin-123456\n"))
    assert _run(tmp_path, "secrets", "set", "DEEPSEEK_API_KEY") == 0
    out = capsys.readouterr().out
    assert "sk-from-stdin" not in out and "3456" in out  # last4 only
    keys.reset_for_tests()  # a new process: startup must reopen the chosen keyring
    assert _run(tmp_path, "providers") == 0
    assert "key: keyring DEEPSEEK_API_KEY" in capsys.readouterr().out
    assert _run(tmp_path, "secrets", "delete", "DEEPSEEK_API_KEY") == 0
    assert not any(v == "sk-from-stdin-123456" for v in kr.store.values())


def test_setup_without_keyring_explains_the_choice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    keyring.set_keyring(fail.Keyring())  # type: ignore[no-untyped-call]
    assert _run(tmp_path, "secrets", "setup") == 2
    err = capsys.readouterr().err
    assert "--backend vault" in err and "--backend session" in err
    assert keys.secret_store() is None


def test_session_backend(tmp_path: Path) -> None:
    assert _run(tmp_path, "secrets", "setup", "--backend", "session") == 0
    assert isinstance(keys.secret_store(), SessionStore)


def test_vault_is_unlocked_only_when_a_key_is_needed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return "master-pass" if "mật khẩu" in prompt.lower() else "sk-vault-key-987654"

    monkeypatch.setattr(cli.app, "_ask_secret", ask)  # unlocking the vault
    monkeypatch.setattr(cli.connections, "_ask_secret", ask)  # `secrets setup`, `secrets set`
    assert _run(tmp_path, "secrets", "setup", "--backend", "vault") == 0
    assert _run(tmp_path, "secrets", "set", "DEEPSEEK_API_KEY") == 0
    keys.reset_for_tests()
    asked.clear()
    assert _run(tmp_path, "list") == 0
    assert isinstance(keys.secret_store(), DeferredStore)
    assert asked == []  # `list` needs no key: no password prompt
    assert _run(tmp_path, "providers") == 0
    assert "key: vault DEEPSEEK_API_KEY" in capsys.readouterr().out
    assert len(asked) == 1


def test_empty_vault_password_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert _run(tmp_path, "secrets", "setup", "--backend", "vault") == 2
    assert "để trống" in capsys.readouterr().err


def test_session_set_is_refused_in_the_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "secrets", "setup", "--backend", "session") == 0
    assert _run(tmp_path, "secrets", "set", "DEEPSEEK_API_KEY") == 2
    assert "session" in capsys.readouterr().err


def test_piped_vault_set_reads_the_password_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("master-pass\nmaster-pass\n"))
    assert _run(tmp_path, "secrets", "setup", "--backend", "vault") == 0
    keys.reset_for_tests()
    monkeypatch.setattr("sys.stdin", io.StringIO("master-pass\nsk-piped-key-123456\n"))
    assert _run(tmp_path, "secrets", "set", "DEEPSEEK_API_KEY") == 0
    keys.reset_for_tests()
    monkeypatch.setattr("sys.stdin", io.StringIO("master-pass\n"))
    assert _run(tmp_path, "providers") == 0
    assert "key: vault DEEPSEEK_API_KEY" in capsys.readouterr().out
    store = keys.secret_store()
    assert store is not None and store.get("DEEPSEEK_API_KEY") == "sk-piped-key-123456"


def test_serve_never_prompts_for_the_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from yomiflow.usecases import services

    seen: list[object] = []

    def fake_init(ask_password: object) -> None:
        seen.append(ask_password)

    monkeypatch.setattr(services, "init_secret_store", fake_init)
    monkeypatch.setitem(cli.app._COMMANDS, "serve", lambda args, settings: 0)
    assert _run(tmp_path, "serve") == 0
    assert seen == [None]


@pytest.mark.parametrize(
    ("typed", "said"),
    [
        ("short\nshort\n", "ít nhất"),
        ("master-pass\nmaster-past\n", "không khớp"),
        ("master-pass\n", "không khớp"),  # the pipe ended before the second line
    ],
)
def test_a_new_vault_password_is_checked_before_anything_is_written(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    typed: str,
    said: str,
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(typed))
    assert _run(tmp_path, "secrets", "setup", "--backend", "vault") == 2
    assert said in capsys.readouterr().err
    assert keys.secret_store() is None
    assert _run(tmp_path, "secrets", "status") == 0
    assert "chưa chọn" in capsys.readouterr().out


def test_an_existing_vault_is_opened_with_its_password_never_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("master-pass\nmaster-pass\n"))
    assert _run(tmp_path, "secrets", "setup", "--backend", "vault") == 0
    monkeypatch.setattr("sys.stdin", io.StringIO("master-pass\nsk-kept-key-123456\n"))
    assert _run(tmp_path, "secrets", "set", "DEEPSEEK_API_KEY") == 0
    keys.reset_for_tests()
    monkeypatch.setattr("sys.stdin", io.StringIO("another-pass\n"))
    assert _run(tmp_path, "secrets", "setup", "--backend", "vault") == ExitCode.AUTH
    keys.reset_for_tests()
    monkeypatch.setattr("sys.stdin", io.StringIO("master-pass\n"))  # asked once, not twice
    assert _run(tmp_path, "secrets", "setup") == 0
    store = keys.secret_store()
    assert store is not None and store.get("DEEPSEEK_API_KEY") == "sk-kept-key-123456"


def test_changing_the_backend_says_the_keys_stay_behind(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    keyring.set_keyring(DictKeyring())
    assert _run(tmp_path, "secrets", "setup") == 0
    capsys.readouterr()
    assert _run(tmp_path, "secrets", "status") == 0
    assert "backend: keyring (probe " in capsys.readouterr().out
    assert _run(tmp_path, "secrets", "setup", "--backend", "session") == 0
    assert "khóa đã lưu trong keyring không được chuyển sang" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv", [("set", "DEEPSEEK_API_KEY"), ("setup", "--backend", "vault")], ids=["set", "setup"]
)
def test_json_mode_refuses_what_would_have_to_ask(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], argv: tuple[str, ...]
) -> None:
    assert _run(tmp_path, "--json", "secrets", *argv) == ExitCode.USAGE
    out = capsys.readouterr()
    assert json.loads(out.out.splitlines()[-1])["error"]["type"] == "UsageError"
    assert "không kèm --json" in out.err


def test_set_and_delete_need_a_name_a_store_and_a_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "secrets", "set") == 2
    assert "cần TÊN" in capsys.readouterr().err
    assert _run(tmp_path, "secrets", "delete", "DEEPSEEK_API_KEY") == 2
    assert "chưa chọn kho bí mật" in capsys.readouterr().err
    kr = DictKeyring()
    keyring.set_keyring(kr)
    assert _run(tmp_path, "secrets", "setup") == 0
    before = dict(kr.store)
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    assert _run(tmp_path, "secrets", "set", "DEEPSEEK_API_KEY") == 2
    assert "giá trị trống" in capsys.readouterr().err
    assert kr.store == before


def test_a_short_value_is_saved_without_showing_its_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    keyring.set_keyring(DictKeyring())
    assert _run(tmp_path, "secrets", "setup") == 0
    monkeypatch.setattr("sys.stdin", io.StringIO("tiny-key\n"))
    assert _run(tmp_path, "secrets", "set", "DEEPSEEK_API_KEY") == 0
    out = capsys.readouterr().out
    assert "đã lưu vào keyring" in out and "…" not in out


def test_ctrl_c_at_the_password_prompt_is_a_plain_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupted(_prompt: str) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.connections, "_ask_secret", interrupted)
    argv = ("secrets", "setup", "--backend", "vault")
    assert _run(tmp_path, *argv) == ExitCode.INTERRUPTED
    err = capsys.readouterr().err
    assert "đã hủy" in err and "checkpoint" not in err  # nothing was being translated


def test_chatgpt_status_and_logout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(tmp_path, "chatgpt", "status") == 0
    assert "chatgpt: signed_out" in capsys.readouterr().out
    assert _run(tmp_path, "chatgpt", "logout") == ExitCode.AUTH  # no store to forget it from
    assert _run(tmp_path, "secrets", "setup", "--backend", "session") == 0
    capsys.readouterr()
    assert _run(tmp_path, "chatgpt", "logout") == 0
    assert "Đã quên phiên ChatGPT" in capsys.readouterr().out


def test_chatgpt_login_needs_a_browser_and_a_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "--json", "chatgpt", "login") == ExitCode.USAGE
    assert "cần trình duyệt" in capsys.readouterr().err
    assert _run(tmp_path, "chatgpt", "login") == ExitCode.AUTH
    assert "yomiflow secrets setup" in capsys.readouterr().err
    opened: list[str] = []

    def login(open_browser: Callable[[str], object]) -> None:
        open_browser("https://auth.example/start")

    monkeypatch.setattr(services, "chatgpt_login", login)
    monkeypatch.setattr(services.chatgpt, "_open_browser", opened.append)
    assert _run(tmp_path, "chatgpt", "login") == 0
    out = capsys.readouterr().out
    # The link is printed too: the browser may not open.
    assert "https://auth.example/start" in out and "Đã đăng nhập ChatGPT" in out
    assert opened == ["https://auth.example/start"]


def test_a_failed_probe_says_why_and_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ("--json", "--yes", "probe", "--model", "deepseek:deepseek-flash")  # no key set
    assert _run(tmp_path, *argv) == ExitCode.ERROR
    out = capsys.readouterr()
    last = json.loads(out.out.splitlines()[-1])
    assert last["error"]["type"] == "ProbeFailed" and "DEEPSEEK_API_KEY" in last["error"]["message"]
    assert "LỖI" in out.err


def test_providers_lists_a_missing_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[models]\nfallback = "none"\n', encoding="utf-8")
    monkeypatch.setenv("YOMIFLOW_CONFIG", str(config))
    assert _run(tmp_path, "providers") == 0
    assert "fallback        (none)" in capsys.readouterr().out
