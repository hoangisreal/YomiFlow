"""SIWC tokens persist in the secret store (KeyringStore), still labelled unverified."""

import urllib.request
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from support.fake_siwc import FakeSiwc
from support.keyring import DictKeyring

from yomiflow.infra.llm import keys
from yomiflow.infra.llm.siwc import (
    TOKEN_SECRET,
    UNVERIFIED_LABEL,
    Endpoints,
    SiwcAuthError,
    TokenSet,
    forget_tokens,
    load_tokens,
    open_session,
    save_tokens,
    sign_in,
)
from yomiflow.infra.secrets.keyring_store import BLOB_PREFIX, SERVICE, KeyringStore
from yomiflow.infra.secrets.store import SecretStoreError, SessionStore
from yomiflow.shared.errors import code_of


def _browser(url: str) -> None:
    with urllib.request.urlopen(url, timeout=10) as resp:
        resp.read()


@pytest.fixture
def fake() -> Iterator[FakeSiwc]:
    with FakeSiwc() as server:
        yield server


@pytest.fixture(autouse=True)
def _clean_keys() -> Iterator[None]:
    keys.reset_for_tests()
    yield
    keys.reset_for_tests()


def _ep(fake: FakeSiwc) -> Endpoints:
    return Endpoints(issuer=fake.base, api_base=f"{fake.base}/v1")


def _tokens(access: str = "at-1") -> TokenSet:
    return TokenSet("oaiapp_x", access, "rt-1", "id-1", 1e10, "user-x")


def test_label_says_unverified() -> None:
    assert "chưa kiểm chứng" in UNVERIFIED_LABEL


def test_long_token_set_round_trips_through_a_blob(tmp_path: Path) -> None:
    kr = DictKeyring(limit=1024)  # Windows-like cap: a real JWT set does not fit
    store = KeyringStore(kr, max_size=1024, blob_dir=tmp_path / "blobs")
    tokens = _tokens(access="at-" + "x" * 3000)
    save_tokens(store, tokens)
    entry = kr.store[(SERVICE, TOKEN_SECRET)]
    assert entry.startswith(BLOB_PREFIX) and "x" * 50 not in entry
    assert load_tokens(store) == tokens
    forget_tokens(store)
    assert load_tokens(store) is None


def test_loaded_tokens_are_redacted_from_logs() -> None:
    store = SessionStore()
    save_tokens(store, _tokens(access="at-secret-access-123"))
    keys.reset_for_tests()
    load_tokens(store)
    assert keys.redact("Bearer at-secret-access-123 rt") == "Bearer *** rt"


def test_damaged_entry_asks_for_a_new_sign_in() -> None:
    store = SessionStore()
    store.set(TOKEN_SECRET, "{not json")
    with pytest.raises(SecretStoreError, match="đăng nhập lại"):
        load_tokens(store)
    store.set(TOKEN_SECRET, '{"client_id": "x"}')  # missing fields
    with pytest.raises(SecretStoreError):
        load_tokens(store)


def test_sign_in_saves_and_reuses_client_id(fake: FakeSiwc, tmp_path: Path) -> None:
    store = SessionStore()
    host = tmp_path / "chatgpt-host.json"
    first = sign_in(_ep(fake), store, host, open_browser=_browser, port=0)
    assert load_tokens(store) == first
    again = sign_in(_ep(fake), store, host, open_browser=_browser, port=0)
    assert again.client_id == first.client_id
    authorize = [q for _m, p, q in fake.state.requests if p.endswith("/authorize")]
    assert authorize[-1]["client_id"] == first.client_id
    assert "id_token_hint" not in authorize[-1]  # never in a URL the browser's argv shows
    assert authorize[0]["ext_agent_host_id"] == authorize[-1]["ext_agent_host_id"]


def test_session_writes_rotated_tokens_back(fake: FakeSiwc, tmp_path: Path) -> None:
    store = SessionStore()
    first = sign_in(_ep(fake), store, tmp_path / "h.json", open_browser=_browser, port=0)
    session = open_session(_ep(fake), store)
    assert session is not None
    fake.revoke_access_tokens()
    session.respond("gpt-6.2-sol", "x", "y")
    stored = load_tokens(store)
    assert stored is not None and stored.refresh_token != first.refresh_token
    assert stored == replace(session.tokens)


def test_no_tokens_no_session() -> None:
    assert open_session(Endpoints(), SessionStore()) is None


class _ReadOnly(SessionStore):
    def set(self, name: str, value: str) -> None:
        raise SecretStoreError("keyring write failed (KeyringLocked)")


def test_failed_save_after_refresh_keeps_the_session(
    fake: FakeSiwc, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = _ReadOnly()
    tokens = sign_in(_ep(fake), SessionStore(), tmp_path / "h.json", open_browser=_browser, port=0)
    SessionStore.set(store, TOKEN_SECRET, tokens.to_json())
    session = open_session(_ep(fake), store)
    assert session is not None
    fake.revoke_access_tokens()
    text, _ = session.respond("gpt-6.2-sol", "x", "y")  # does not raise
    assert text
    assert "không lưu được token ChatGPT mới" in caplog.text
    assert session.tokens.access_token not in caplog.text


class _Locked(SessionStore):
    def get(self, name: str) -> str | None:
        raise SecretStoreError("keyring read failed (KeyringLocked)")


def test_sign_in_with_an_unreadable_store_does_not_start_a_login(
    fake: FakeSiwc, tmp_path: Path
) -> None:
    with pytest.raises(SecretStoreError):
        sign_in(_ep(fake), _Locked(), tmp_path / "h.json", open_browser=_browser, port=0)
    assert not [p for _m, p, _q in fake.state.requests if p.endswith("/authorize")]


def test_two_sessions_of_one_store_do_not_spend_the_same_refresh_token(
    fake: FakeSiwc, tmp_path: Path
) -> None:
    store = SessionStore()
    sign_in(_ep(fake), store, tmp_path / "h.json", open_browser=_browser, port=0)
    job, settings_page = open_session(_ep(fake), store), open_session(_ep(fake), store)
    assert job is not None and settings_page is not None
    fake.revoke_access_tokens()
    settings_page.respond("gpt-6.2-sol", "x", "y")  # refreshes and saves
    text, _ = job.respond("gpt-6.2-sol", "x", "y")  # takes the saved tokens, no reuse
    assert text and job.tokens == load_tokens(store)


def test_a_refresh_after_sign_out_does_not_sign_back_in(fake: FakeSiwc, tmp_path: Path) -> None:
    store = SessionStore()
    sign_in(_ep(fake), store, tmp_path / "h.json", open_browser=_browser, port=0)
    job = open_session(_ep(fake), store)
    assert job is not None
    forget_tokens(store)
    fake.revoke_access_tokens()
    with pytest.raises(SiwcAuthError) as err:
        job.respond("gpt-6.2-sol", "x", "y")
    assert code_of(err.value) == ("chatgpt_signed_out", {})
    assert load_tokens(store) is None


def test_signing_in_after_sign_out_keeps_the_registration(fake: FakeSiwc, tmp_path: Path) -> None:
    store = SessionStore()
    first = sign_in(_ep(fake), store, tmp_path / "h.json", open_browser=_browser, port=0)
    forget_tokens(store)
    again = sign_in(_ep(fake), store, tmp_path / "h.json", open_browser=_browser, port=0)
    assert again.client_id == first.client_id


def test_a_sign_in_cancelled_meanwhile_is_not_saved(fake: FakeSiwc, tmp_path: Path) -> None:
    store = SessionStore()
    with pytest.raises(SiwcAuthError) as err:
        sign_in(
            _ep(fake), store, tmp_path / "h.json", open_browser=_browser, port=0, keep=lambda: False
        )
    assert code_of(err.value) == ("chatgpt_login_cancelled", {})
    assert load_tokens(store) is None
