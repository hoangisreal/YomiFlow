"""Connection registry: kind, safety badge and local status per provider (ADR-0008)."""

import os
import socket
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from yomiflow.infra.llm import keys
from yomiflow.infra.llm.connections import BADGE, Connection, list_connections
from yomiflow.infra.llm.siwc import TokenSet, save_tokens
from yomiflow.infra.secrets.store import SecretStoreError, SessionStore
from yomiflow.usecases.config import Settings


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for var in ("DEEPSEEK_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    keys.reset_for_tests()
    yield
    keys.reset_for_tests()


def _by_id(settings: Settings | None = None) -> dict[str, Connection]:
    return {c.id: c for c in list_connections((settings or Settings()).providers)}


def test_kinds_and_safety_follow_the_plan_table() -> None:
    conns = _by_id()
    assert "echo" not in conns  # a test double, not a connection
    assert (conns["deepseek"].kind, conns["deepseek"].safety) == ("api_key", "official")
    assert (conns["ollama"].kind, conns["ollama"].safety) == ("local", "official")
    assert (conns["agy"].kind, conns["agy"].safety) == ("acp_agent", "conditional")
    assert conns["chatgpt"].kind == "chatgpt_plan"
    assert conns["deepseek"].preset == "deepseek"
    assert all(c.note for c in conns.values() if c.safety != "official")
    assert BADGE["conditional"] == "⚠️"


def test_status_is_computed_locally(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from yomiflow.infra.llm import connections

    # Test report 2026-12-15: Ollama/LM Studio were "ready" with nothing on their port.
    monkeypatch.setattr(connections, "listening", lambda _host, _port: False)
    conns = _by_id()
    assert conns["deepseek"].status == "missing_key"
    assert conns["ollama"].status == "not_running"
    assert conns["agy"].status == "not_installed"
    monkeypatch.setattr(
        connections, "listening", lambda host, port: (host, port) == ("localhost", 11434)
    )
    assert _by_id()["ollama"].status == "ready"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-123456")
    # shutil.which only finds names with a PATHEXT suffix on Windows.
    agy = tmp_path / "bin" / ("agy.cmd" if os.name == "nt" else "agy")
    agy.parent.mkdir()
    agy.write_text("#!/bin/sh\n", encoding="utf-8")
    agy.chmod(0o755)
    conns = _by_id()
    assert conns["deepseek"].status == "ready"
    assert conns["agy"].status == "ready"


def test_listening_tells_an_open_port_from_a_closed_one() -> None:
    from yomiflow.infra.llm.connections import listening

    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        assert listening("127.0.0.1", port)
    assert not listening("127.0.0.1", port)  # closed now: refused at once


def test_local_servers_are_probed_together(monkeypatch: pytest.MonkeyPatch) -> None:
    from yomiflow.infra.llm import connections

    # Windows waits out the whole timeout on a closed port: one after another adds up.
    both = threading.Barrier(2, timeout=5)

    def probe(_host: str, _port: int) -> bool:
        both.wait()  # breaks unless the other server is probed at the same time
        return False

    monkeypatch.setattr(connections, "listening", probe)
    conns = _by_id()
    assert conns["ollama"].status == conns["lmstudio"].status == "not_running"


def test_addresses_of_a_host_are_tried_together(monkeypatch: pytest.MonkeyPatch) -> None:
    from yomiflow.infra.llm.connections import listening

    both = threading.Barrier(2, timeout=5)

    def resolve(_host: str, port: int, **_kwargs: object) -> list[tuple[object, ...]]:
        return [(None, None, None, "", (ip, port)) for ip in ("::1", "127.0.0.1")]

    def connect(address: tuple[str, int], timeout: float) -> socket.socket:
        both.wait()
        if address[0] == "::1":
            raise ConnectionRefusedError
        return socket.socket()

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", connect)
    assert listening("localhost", 11434)


def test_key_in_the_secret_store_counts() -> None:
    store = SessionStore()
    store.set("GEMINI_API_KEY", "AIza-test-123456")
    keys.set_secret_store(store)
    assert _by_id()["gemini"].status == "ready"


class _Locked(SessionStore):
    backend = "vault"

    def get(self, name: str) -> str | None:
        raise SecretStoreError("locked")


def test_unreadable_store_is_reported() -> None:
    keys.set_secret_store(_Locked())
    conns = _by_id()
    assert conns["gemini"].status == "store_unavailable"
    assert conns["chatgpt"].status == "store_unavailable"


def test_chatgpt_is_signed_out_then_ready_but_labelled_unverified() -> None:
    assert _by_id()["chatgpt"].status == "signed_out"
    store = SessionStore()
    keys.set_secret_store(store)
    save_tokens(store, TokenSet("oaiapp_x", "at-123456789", "rt-123456789", "id-1", 1e10, "u"))
    chatgpt = _by_id()["chatgpt"]
    assert chatgpt.status == "ready"  # signed in: the run checks pass
    assert "chưa kiểm chứng" in chatgpt.note  # the flow itself is still unverified
    store.set("SIWC_TOKENS", "{damaged")
    assert _by_id()["chatgpt"].status == "signed_out"  # sign in again, not a store problem


def test_providers_command_shows_badges(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from yomiflow.interfaces import cli

    assert cli.main(["--data-dir", str(tmp_path / "d"), "providers"]) == 0
    out = capsys.readouterr().out
    assert "⚠️ agy" in out and "not_installed" in out
    assert "✅ chatgpt" in out and "chưa kiểm chứng" in out


def test_custom_provider_is_listed() -> None:
    s = Settings.from_config(
        {"providers": {"myhost": {"base_url": "https://x.test/v1", "api_key_env": "MYHOST_KEY"}}}
    )
    mine = _by_id(s)["myhost"]
    assert (mine.kind, mine.preset, mine.label) == ("api_key", None, "myhost")
