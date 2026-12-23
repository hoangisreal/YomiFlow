"""`yomiflow secrets` and the startup wiring of the chosen secret backend into llm/keys."""

import io
from collections.abc import Iterator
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
