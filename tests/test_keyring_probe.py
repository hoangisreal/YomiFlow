"""Keyring probe: real round-trip at real sizes, insecure/failing backends reported as unusable."""

import keyring.backend
import keyring.errors
import pytest

from yomiflow.secrets.keyring_store import PROBE_NAME, probe


class DictKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def __init__(self, limit: int | None = None) -> None:
        super().__init__()  # type: ignore[no-untyped-call]
        self.store: dict[tuple[str, str], str] = {}
        self.limit = limit

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        # Windows Credential Manager caps a blob at 2560 bytes (UTF-16 -> 1280 chars).
        if self.limit is not None and len(password) > self.limit:
            raise keyring.errors.PasswordSetError("blob too large")
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.store.pop((service, username))


class BrokenKeyring(DictKeyring):
    def set_password(self, service: str, username: str, password: str) -> None:
        raise keyring.errors.KeyringLocked("locked")


def test_probe_ok_reports_largest_size_and_cleans_up() -> None:
    kr = DictKeyring()
    result = probe(kr)
    assert result.ok and result.max_size == 4096 and result.error == ""
    assert result.backend.endswith("DictKeyring")
    assert ("YomiFlow", PROBE_NAME) not in kr.store


def test_probe_finds_the_size_limit() -> None:
    result = probe(DictKeyring(limit=1280))
    assert result.ok and result.max_size == 1024
    assert "blob too large" in result.error


def test_probe_failure_is_not_ok() -> None:
    result = probe(BrokenKeyring())
    assert not result.ok and result.max_size == 0 and "locked" in result.error


def test_chainer_is_unwrapped_to_the_backend_it_writes_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two viable backends (e.g. SecretService + KWallet, or keyrings.alt installed) make
    # get_keyring() return a ChainerBackend; judge and name the store it really writes to.
    from keyring.backends import chainer, fail

    unsafe = fail.Keyring()  # type: ignore[no-untyped-call]
    monkeypatch.setattr(chainer.ChainerBackend, "backends", [unsafe, DictKeyring()])
    result = probe(chainer.ChainerBackend())  # type: ignore[no-untyped-call]
    assert not result.ok and "fail.Keyring" in result.backend

    good = DictKeyring()
    monkeypatch.setattr(chainer.ChainerBackend, "backends", [good])
    result = probe(chainer.ChainerBackend())  # type: ignore[no-untyped-call]
    assert result.ok and result.backend.endswith("DictKeyring")


def test_fail_backend_is_not_ok() -> None:
    from keyring.backends import fail

    result = probe(fail.Keyring())  # type: ignore[no-untyped-call]
    assert not result.ok
