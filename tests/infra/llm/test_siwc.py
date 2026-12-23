"""Sign in with ChatGPT against a fake server (UNVERIFIED against the real service)."""

import json
import socket
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from support.fake_siwc import FakeSiwc

from yomiflow.infra.llm import siwc
from yomiflow.infra.llm.cli import QuotaExhaustedError
from yomiflow.infra.llm.errors import ConnectionLostError, FatalProviderError, TransientError
from yomiflow.infra.llm.profiles import PRESETS
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.llm.siwc import (
    FIRST_REGISTRATION_CLIENT,
    Endpoints,
    SiwcAuthError,
    SiwcProvider,
    SiwcSession,
    TokenSet,
    load_or_create_host_id,
    login,
)
from yomiflow.infra.llm.types import LLMRequest, Message
from yomiflow.shared.errors import code_of


def browser(url: str) -> None:
    """Stand-in for the user's browser: follow the 302 back to our loopback server."""
    with urllib.request.urlopen(url, timeout=10) as resp:
        resp.read()


@pytest.fixture
def fake() -> Iterator[FakeSiwc]:
    with FakeSiwc() as server:
        yield server


def _ep(fake: FakeSiwc) -> Endpoints:
    return Endpoints(issuer=fake.base, api_base=f"{fake.base}/v1")


def _login(fake: FakeSiwc, tmp_path: Path, client_id: str | None = None) -> TokenSet:
    host = load_or_create_host_id(tmp_path / "chatgpt-host.json")
    return login(_ep(fake), host, client_id=client_id, open_browser=browser, port=0)


def test_host_id_is_created_once_and_is_not_personal(tmp_path: Path) -> None:
    path = tmp_path / "chatgpt-host.json"
    first = load_or_create_host_id(path)
    assert first.startswith("urn:uuid:")
    assert load_or_create_host_id(path) == first
    assert json.loads(path.read_text(encoding="utf-8")) == {"ext_agent_host_id": first}


def test_first_login_registers_and_validates_id_token(fake: FakeSiwc, tmp_path: Path) -> None:
    tokens = _login(fake, tmp_path)
    assert tokens.client_id == "oaiapp_fake123"
    assert tokens.subject == "user-fake"
    assert tokens.access_token.startswith("at-")
    authorize = next(q for m, p, q in fake.state.requests if p.endswith("/authorize"))
    assert authorize["client_id"] == FIRST_REGISTRATION_CLIENT
    assert authorize["agent_name_hint"] == "YomiFlow"


def test_relogin_uses_the_saved_client_id(fake: FakeSiwc, tmp_path: Path) -> None:
    _login(fake, tmp_path)
    tokens = _login(fake, tmp_path, client_id="oaiapp_fake123")
    assert tokens.client_id == "oaiapp_fake123"
    authorize = [q for m, p, q in fake.state.requests if p.endswith("/authorize")][-1]
    assert authorize["client_id"] == "oaiapp_fake123"
    assert "agent_name_hint" not in authorize


def test_a_stray_request_to_the_callback_does_not_end_the_sign_in(
    fake: FakeSiwc, tmp_path: Path
) -> None:
    # Audit 2026-12-13: any local GET to /auth/callback used to end the login as "state mismatch".
    statuses: list[int] = []

    def noisy_browser(url: str) -> None:
        redirect = parse_qs(urlparse(url).query)["redirect_uri"][0]
        try:
            urllib.request.urlopen(f"{redirect}?state=forged&code=x", timeout=10)
        except urllib.error.HTTPError as err:
            statuses.append(err.code)
        browser(url)

    host = load_or_create_host_id(tmp_path / "chatgpt-host.json")
    tokens = login(_ep(fake), host, client_id=None, open_browser=noisy_browser, port=0)
    assert statuses == [400] and tokens.client_id == "oaiapp_fake123"


def test_token_set_repr_hides_the_tokens() -> None:
    tokens = TokenSet("cid", "ACCESS-SECRET", "REFRESH-SECRET", "ID-SECRET", 1.0, "sub")
    assert "SECRET" not in repr(tokens) and "cid" in repr(tokens)
    assert TokenSet.from_json(tokens.to_json()) == tokens


def test_denied_login(fake: FakeSiwc, tmp_path: Path) -> None:
    fake.state.deny = True
    with pytest.raises(SiwcAuthError, match="access_denied"):
        _login(fake, tmp_path)


def test_missing_direct_use_scope_is_refused(fake: FakeSiwc, tmp_path: Path) -> None:
    fake.state.grant_scope = "openid profile email offline_access"
    with pytest.raises(SiwcAuthError, match=r"chatgpt\.tokens\.use\.direct"):
        _login(fake, tmp_path)


def test_streamed_reply_with_plan_safe_body(fake: FakeSiwc, tmp_path: Path) -> None:
    saved: list[TokenSet] = []
    session = SiwcSession(_ep(fake), _login(fake, tmp_path), saved.append)
    text, usage = session.respond("gpt-6.2-sol", "Dịch sang tiếng Việt.", "Hello, I'm Haruka.")
    assert text == "Xin chào, tớ là Haruka."
    assert (usage.input_tokens, usage.cache_hit_tokens, usage.output_tokens) == (120, 20, 30)
    body = [q for m, p, q in fake.state.requests if p == "/v1/responses"][-1]
    assert body["store"] is False and body["stream"] is True
    assert body["instructions"] == "Dịch sang tiếng Việt."
    assert "temperature" not in body and "max_output_tokens" not in body


def test_expired_access_token_refreshes_once_and_rotates(fake: FakeSiwc, tmp_path: Path) -> None:
    saved: list[TokenSet] = []
    first = _login(fake, tmp_path)
    session = SiwcSession(_ep(fake), first, saved.append)
    fake.revoke_access_tokens()  # server-side expiry
    text, _ = session.respond("gpt-6.2-sol", "x", "y")
    assert text
    assert saved and saved[-1].refresh_token != first.refresh_token
    refresh = [q for m, p, q in fake.state.requests if q.get("grant_type") == "refresh_token"]
    assert len(refresh) == 1 and "scope" not in refresh[0]


def test_proactive_refresh_before_expiry(fake: FakeSiwc, tmp_path: Path) -> None:
    fake.state.expires_in = 30  # inside the refresh margin
    saved: list[TokenSet] = []
    session = SiwcSession(_ep(fake), _login(fake, tmp_path), saved.append)
    session.respond("gpt-6.2-sol", "x", "y")
    assert len(saved) == 1


def test_reused_refresh_token_requires_sign_in(fake: FakeSiwc, tmp_path: Path) -> None:
    first = _login(fake, tmp_path)
    SiwcSession(_ep(fake), first, lambda t: None).refresh()
    stale = SiwcSession(_ep(fake), first, lambda t: None)  # another copy kept the old token
    with pytest.raises(SiwcAuthError, match="refresh_token_reused"):
        stale.refresh()


def test_quota_exhausted_stops_the_run(fake: FakeSiwc, tmp_path: Path) -> None:
    fake.state.quota_exhausted = True
    session = SiwcSession(_ep(fake), _login(fake, tmp_path), lambda t: None)
    with pytest.raises(QuotaExhaustedError):
        session.respond("gpt-6.2-sol", "x", "y")


def test_quota_exhausted_mid_stream(fake: FakeSiwc, tmp_path: Path) -> None:
    fake.state.fail_midstream = True
    session = SiwcSession(_ep(fake), _login(fake, tmp_path), lambda t: None)
    with pytest.raises(QuotaExhaustedError):
        session.respond("gpt-6.2-sol", "x", "y")


def test_quota_exhausted_as_a_bare_error_event(fake: FakeSiwc, tmp_path: Path) -> None:
    # An `error` event carries its code at the top level, not under "error".
    fake.state.error_event = True
    session = SiwcSession(_ep(fake), _login(fake, tmp_path), lambda t: None)
    with pytest.raises(QuotaExhaustedError):
        session.respond("gpt-6.2-sol", "x", "y")


def test_refresh_without_new_refresh_or_id_token_keeps_the_old_ones(
    fake: FakeSiwc, tmp_path: Path
) -> None:
    first = _login(fake, tmp_path)
    fake.state.refresh_omits = ("refresh_token", "id_token", "scope")
    session = SiwcSession(_ep(fake), first, lambda t: None)
    session.refresh()
    assert session.tokens.access_token != first.access_token
    assert (session.tokens.refresh_token, session.tokens.id_token) == (
        first.refresh_token,
        first.id_token,
    )
    assert session.tokens.subject == first.subject


def test_network_failures_are_typed_so_the_runner_can_retry(tmp_path: Path) -> None:
    # Nothing listens on port 1: typed, not URLError, and a lost network (no answer came) so
    # the runner gives up in seconds instead of saying the model is busy.
    dead = Endpoints(issuer="http://127.0.0.1:1", api_base="http://127.0.0.1:1/v1")
    tokens = TokenSet(
        client_id="c",
        access_token="a",
        refresh_token="r",
        id_token="i",
        expires_at=0,
        subject="s",
    )
    with pytest.raises(ConnectionLostError):
        SiwcSession(dead, tokens, lambda t: None).refresh()
    fresh = TokenSet(**{**tokens.__dict__, "expires_at": 2**40})  # no refresh before the call
    session = SiwcSession(dead, fresh, lambda t: None)
    with pytest.raises(ConnectionLostError):
        session.models()
    assert issubclass(ConnectionLostError, TransientError)  # still retried by older callers


@pytest.mark.parametrize("trouble", [500, 502, 504, "server_error", "reset", "close"])
def test_a_server_hiccup_is_retried_and_the_run_goes_on(
    fake: FakeSiwc, tmp_path: Path, trouble: int | str
) -> None:
    # One 502 or a dropped connection used to end a whole-book run after a single call.
    profile = PRESETS["chatgpt"]
    provider = SiwcProvider(profile, ep=_ep(fake))
    provider._session = SiwcSession(_ep(fake), _login(fake, tmp_path), lambda t: None)
    runner = LLMRunner(provider, retry=RetryPolicy(sleep=lambda _: None))
    fake.state.trouble = [trouble]
    request = LLMRequest(model="gpt-6.2-sol", messages=(Message(role="user", content="hi"),))
    assert runner.complete(request, purpose="t").text == fake.state.reply
    assert sum(path == "/v1/responses" for _m, path, _b in fake.state.requests) == 2


def test_account_errors_keep_their_type_whatever_the_status() -> None:
    from yomiflow.infra.llm.siwc import classify_error

    quota = {"error": {"code": "subscription_sharing_usage_limit_exceeded"}}
    signed_out = {"error": {"code": "subscription_sharing_invalid_user"}}
    assert isinstance(classify_error(500, quota), QuotaExhaustedError)
    assert isinstance(classify_error(500, signed_out), SiwcAuthError)


def test_a_busy_callback_port_is_a_sign_in_error(fake: FakeSiwc, tmp_path: Path) -> None:
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        host = load_or_create_host_id(tmp_path / "chatgpt-host.json")
        with pytest.raises(SiwcAuthError, match="cổng"):
            login(_ep(fake), host, client_id=None, open_browser=browser, port=busy.getsockname()[1])


def test_error_mapping_helpers() -> None:
    from yomiflow.infra.llm.siwc import classify_error

    assert isinstance(
        classify_error(503, {"error": {"code": "subscription_sharing_usage_unavailable"}}),
        TransientError,
    )
    err = classify_error(400, {"error": {"code": "subscription_sharing_unsupported_capability"}})
    assert isinstance(err, FatalProviderError)
    assert isinstance(classify_error(403, {"detail": "Forbidden"}), FatalProviderError)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"access_token": None}, "chatgpt_no_token"),
        ({"refresh_token": None}, "chatgpt_no_token"),
        ({"id_token": None}, "chatgpt_no_token"),
        ({"id_token": "not-a-jwt"}, "chatgpt_bad_id_token"),
        ({"scope": "openid"}, "chatgpt_no_scope"),
    ],
)
def test_an_incomplete_token_reply_is_not_a_sign_in(
    fake: FakeSiwc, change: dict[str, str | None], code: str
) -> None:
    reply = {**fake._tokens("cid", "n1"), **change}
    body = {k: v for k, v in reply.items() if v is not None}
    with pytest.raises(SiwcAuthError) as err:
        siwc._token_set(_ep(fake), "cid", body, nonce="n1")
    found = code_of(err.value)
    assert found is not None and found[0] == code


def test_an_id_token_for_someone_else_is_refused(fake: FakeSiwc) -> None:
    ours = fake._tokens("cid", "n1")
    assert siwc._token_set(_ep(fake), "cid", ours, nonce="n1").subject == "user-fake"
    with pytest.raises(SiwcAuthError, match="nonce"):  # a replayed reply
        siwc._token_set(_ep(fake), "cid", ours, nonce="n2")
    with pytest.raises(SiwcAuthError, match="không hợp lệ"):  # issued to another app
        siwc._token_set(_ep(fake), "other", ours, nonce="n1")
    with FakeSiwc() as stranger:  # same key id, another key
        stranger.base = fake.base
        forged = stranger._tokens("cid", "n1")
    with pytest.raises(SiwcAuthError, match="không hợp lệ"):
        siwc._token_set(_ep(fake), "cid", forged, nonce="n1")


def test_a_sign_in_nobody_finishes_times_out_and_frees_the_port(
    fake: FakeSiwc, tmp_path: Path
) -> None:
    host = load_or_create_host_id(tmp_path / "chatgpt-host.json")
    ports: list[int] = []

    def closed_tab(url: str) -> None:
        back = parse_qs(urlparse(url).query)["redirect_uri"][0]
        ports.append(urlparse(back).port or 0)

    with pytest.raises(SiwcAuthError, match="hết thời gian"):
        login(_ep(fake), host, client_id=None, open_browser=closed_tab, port=0, timeout=0.01)
    with socket.socket() as again:
        again.bind(("127.0.0.1", ports[0]))


def test_a_changed_client_id_is_refused(fake: FakeSiwc, tmp_path: Path) -> None:
    def tampered(url: str) -> None:
        q = parse_qs(urlparse(url).query)
        back = urlencode({"state": q["state"][0], "code": "x", "client_id": "someone-else"})
        browser(f"{q['redirect_uri'][0]}?{back}")

    host = load_or_create_host_id(tmp_path / "chatgpt-host.json")
    with pytest.raises(SiwcAuthError, match="client_id"):
        login(_ep(fake), host, client_id="oaiapp_fake123", open_browser=tampered, port=0)


def test_discovery_errors_tell_an_outage_from_a_refusal(fake: FakeSiwc) -> None:
    with pytest.raises(FatalProviderError, match="404"):
        siwc._get_json(f"{fake.base}/nowhere")
    assert siwc._get_json(f"{fake.base}/.well-known/jwks.json")["keys"]
