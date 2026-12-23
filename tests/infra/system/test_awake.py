"""Sleep inhibitor across Linux, macOS and Windows (awake.py)."""

from __future__ import annotations

import subprocess
import threading
import types
from typing import Any

import pytest

from yomiflow.infra.system import awake


class _FakeProc:
    def __init__(self, argv: list[str], *, hang: bool = False, fail_term: bool = False) -> None:
        self.argv = argv
        self.hang = hang
        self.fail_term = fail_term
        self.terminated = False
        self.killed = False

    def terminate(self) -> None:
        if self.fail_term:
            raise OSError("gone")
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        if self.hang:
            raise subprocess.TimeoutExpired(self.argv, timeout or 0)
        return 0

    def kill(self) -> None:
        self.killed = True


def _reset_awake(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(awake, "ENABLED", True)
    monkeypatch.setattr(awake, "_holders", 0)
    monkeypatch.setattr(awake, "_release", None)


def test_linux_inhibitor_refcounts_nested_blocks_and_kills_on_wait_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_awake(monkeypatch)
    spawned: list[_FakeProc] = []

    def fake_popen(argv: list[str], **_kw: Any) -> _FakeProc:
        proc = _FakeProc(argv, hang=True)
        spawned.append(proc)
        return proc

    monkeypatch.setattr("yomiflow.infra.system.awake.sys.platform", "linux")
    monkeypatch.setattr("yomiflow.infra.system.awake.shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr("yomiflow.infra.system.awake.subprocess.Popen", fake_popen)

    with awake.keep_awake("job 1"):
        assert len(spawned) == 1
        assert spawned[0].argv[0] == "/usr/bin/systemd-inhibit"
        with awake.keep_awake("job 2"):
            assert len(spawned) == 1
            assert not spawned[0].terminated
        assert not spawned[0].terminated
    assert spawned[0].terminated and spawned[0].killed
    assert awake._holders == 0 and awake._release is None


def test_macos_inhibitor_uses_caffeinate_and_skips_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_awake(monkeypatch)
    spawned: list[_FakeProc] = []
    monkeypatch.setattr("yomiflow.infra.system.awake.sys.platform", "darwin")
    monkeypatch.setattr("yomiflow.infra.system.awake.shutil.which", lambda name: f"/usr/bin/{name}")

    def spawn_mac(argv: list[str], **_k: Any) -> _FakeProc:
        proc = _FakeProc(argv)
        spawned.append(proc)
        return proc

    monkeypatch.setattr("yomiflow.infra.system.awake.subprocess.Popen", spawn_mac)
    with awake.keep_awake("job"):
        assert spawned[0].argv[:3] == ["/usr/bin/caffeinate", "-i", "-w"]
    assert spawned[0].terminated and not spawned[0].killed

    spawned.clear()
    monkeypatch.setattr("yomiflow.infra.system.awake.shutil.which", lambda _n: None)
    with awake.keep_awake("job"):
        assert spawned == []


def test_windows_inhibitor_sets_and_clears_execution_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_awake(monkeypatch)
    calls: list[int] = []
    released = threading.Event()

    class _Kernel32:
        def SetThreadExecutionState(self, flags: int) -> int:
            calls.append(flags)
            if flags == awake._ES_CONTINUOUS:
                released.set()
            return flags

    fake_ctypes = types.SimpleNamespace(windll=types.SimpleNamespace(kernel32=_Kernel32()))
    monkeypatch.setattr("yomiflow.infra.system.awake.sys.platform", "win32")
    monkeypatch.setitem(__import__("sys").modules, "ctypes", fake_ctypes)

    with awake.keep_awake("job"):
        pass
    assert released.wait(timeout=3.0)
    assert calls == [awake._ES_CONTINUOUS | awake._ES_SYSTEM_REQUIRED, awake._ES_CONTINUOUS]


def test_os_errors_on_spawn_or_release_and_inner_exceptions_never_leak_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_awake(monkeypatch)
    monkeypatch.setattr("yomiflow.infra.system.awake.sys.platform", "linux")
    monkeypatch.setattr("yomiflow.infra.system.awake.shutil.which", lambda name: f"/usr/bin/{name}")

    # Spawn OSError is swallowed cleanly.
    def boom(*_a: object, **_k: object) -> Any:
        raise OSError("cannot exec")

    monkeypatch.setattr("yomiflow.infra.system.awake.subprocess.Popen", boom)
    with awake.keep_awake("job"):
        assert awake._release is None
    assert awake._holders == 0

    # Release OSError is swallowed and inner exception still propagates cleanly.
    proc = _FakeProc(["systemd-inhibit"], fail_term=True)
    monkeypatch.setattr("yomiflow.infra.system.awake.subprocess.Popen", lambda *_a, **_k: proc)
    with pytest.raises(RuntimeError, match="inner"), awake.keep_awake("job"):
        raise RuntimeError("inner")
    assert awake._holders == 0 and awake._release is None
