"""Sign in with ChatGPT (SIWC) for a local open-source app — experimental, **UNVERIFIED**.

Written from developers.openai.com/siwc/token-sharing-open-source (read 2026-12-08) and tested
only against ``tests/support/fake_siwc.py``: nobody on the project has a ChatGPT plan yet, so the UI
must label this connection "thử nghiệm, chưa kiểm chứng" until a beta tester confirms it.

Flow: OAuth authorization code + PKCE (S256) through a loopback redirect
``http://127.0.0.1:<port>/auth/callback`` (port 1455 for the first registration; never
``localhost``). The first sign-in registers the app on the fly with
``client_id=dynamic_agent_client`` and gets its real ``client_id`` back in the callback; later
sign-ins use that saved id. ``ext_agent_host_id`` is an opaque per-machine id created once.
Inference goes to the public Responses API with the access token, always ``stream:true,
store:false`` and without ``temperature``/``max_output_tokens`` (rejected in the preview).
"""

import base64
import contextlib
import hashlib
import http.client
import json
import logging
import os
import secrets
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlencode, urlparse

import jwt

from yomiflow.infra.llm import keys
from yomiflow.infra.llm.cli import QuotaExhaustedError, flatten
from yomiflow.infra.llm.errors import (
    AccountError,
    ConnectionLostError,
    FatalProviderError,
    LLMError,
    ProviderError,
    TransientError,
)
from yomiflow.infra.llm.keys import register_secret
from yomiflow.infra.llm.profiles import ProviderProfile
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Usage
from yomiflow.infra.secrets.store import SecretStore, SecretStoreError
from yomiflow.shared.errors import coded

logger = logging.getLogger(__name__)

FIRST_REGISTRATION_CLIENT = "dynamic_agent_client"
FIRST_REGISTRATION_PORT = 1455
SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
DIRECT_USE_SCOPE = "chatgpt.tokens.use.direct"
RESOURCE = "https://api.openai.com/v1"
APP_NAME = "YomiFlow"
# The secret-store entry holding the TokenSet JSON (client_id included, for later sign-ins).
TOKEN_SECRET = "SIWC_TOKENS"
# The app's registration, kept after sign-out so signing in again skips the first-time port.
CLIENT_SECRET = "SIWC_CLIENT"
# Every read-modify-write of the saved sign-in in this process goes through this lock: refresh
# tokens rotate (two sessions must not spend the same one) and a refresh in flight must not
# write back tokens the user just signed out of.
_STORE_LOCK = threading.RLock()
# Shown next to the connection until a real Plus/Pro account confirms the flow.
UNVERIFIED_LABEL = "thử nghiệm, chưa kiểm chứng"
# Refresh this long before expiry so a request never starts with a dying token.
REFRESH_MARGIN_S = 120
LOGIN_TIMEOUT_S = 300
HTTP_TIMEOUT_S = 60
STREAM_TIMEOUT_S = 600
# Refresh errors after which only a new sign-in helps (token-reference.md).
_DEAD_REFRESH = {
    "invalid_grant",
    "invalid_refresh_token",
    "token_expired",
    "refresh_token_expired",
    "refresh_token_invalidated",
    "refresh_token_reused",
}


class SiwcAuthError(AccountError):
    """Sign-in failed or the session can no longer be refreshed: ask the user to sign in."""


def endpoints() -> Endpoints:
    """The real service (tests point this at tests/support/fake_siwc.py)."""
    return Endpoints()


@dataclass(frozen=True)
class Endpoints:
    issuer: str = "https://auth.openai.com"
    api_base: str = "https://api.openai.com/v1"

    @property
    def authorize(self) -> str:
        return f"{self.issuer}/api/accounts/authorize"

    @property
    def token(self) -> str:
        return f"{self.issuer}/api/accounts/oauth/token"

    def discovery(self) -> dict[str, Any]:
        """OIDC discovery: the docs give no fixed JWKS/revocation URLs, only this document."""
        return _get_json(f"{self.issuer}/.well-known/openid-configuration")


@dataclass(frozen=True)
class TokenSet:
    client_id: str
    # Kept out of repr: a TokenSet in a log line, assertion or traceback must not leak them.
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    id_token: str = field(repr=False)
    expires_at: float
    subject: str

    def to_json(self) -> str:
        return json.dumps(self.__dict__)

    @classmethod
    def from_json(cls, raw: str) -> TokenSet:
        return cls(**json.loads(raw))


# --------------------------------------------------------------------------- helpers
def _get_json(url: str) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT_S) as resp:
            data: dict[str, Any] = json.load(resp)
    except urllib.error.HTTPError as err:  # an answer, not an outage: retrying will not help
        if err.code >= 500:
            raise coded(
                TransientError(f"ChatGPT tạm thời lỗi ({err.code})"),
                "chatgpt_unavailable",
                status=err.code,
            ) from None
        raise coded(
            FatalProviderError(f"ChatGPT từ chối {url} ({err.code})"),
            "chatgpt_refused",
            status=err.code,
        ) from None
    except urllib.error.URLError as err:  # never got an answer: the network is not there
        raise _unreachable(err.reason) from None
    except OSError as err:  # timeouts, resets after the server answered: retried in full
        raise coded(
            TransientError(f"không kết nối được ChatGPT: {err}"),
            "chatgpt_unreachable",
            reason=str(err),
        ) from None
    return data


def _unreachable(reason: object) -> ConnectionLostError:
    """urllib raises URLError only while it opens the connection and sends the request (DNS,
    refused, connect timeout, TLS), so no answer came: a lost network, which the runner gives
    up on quickly, not a busy server."""
    return coded(
        ConnectionLostError(f"không kết nối được ChatGPT: {reason}"),
        "chatgpt_unreachable",
        reason=str(reason),
    )


def _post_form(url: str, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        url,
        data=urlencode(form).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as err:
        return err.code, _error_body(err)
    except urllib.error.URLError as err:
        raise _unreachable(err.reason) from None
    except OSError as err:
        raise coded(
            TransientError(f"không kết nối được ChatGPT: {err}"),
            "chatgpt_unreachable",
            reason=str(err),
        ) from None


def _error_body(err: urllib.error.HTTPError) -> dict[str, Any]:
    try:
        body = json.loads(err.read() or b"{}")
    except ValueError, OSError, http.client.HTTPException:  # a gateway's HTML page, or cut off
        return {}
    return body if isinstance(body, dict) else {}


def _error_code(body: dict[str, Any]) -> str:
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("code") or err.get("type") or "")
    if isinstance(err, str):
        return err
    # A streamed `error` event carries its code at the top level.
    return str(body.get("code") or body.get("detail") or "")


def load_or_create_host_id(path: Path) -> str:
    """The per-machine ``ext_agent_host_id``: random, created once, never an email/user id."""
    with contextlib.suppress(FileNotFoundError, json.JSONDecodeError, KeyError):
        value = json.loads(path.read_text(encoding="utf-8"))["ext_agent_host_id"]
        if isinstance(value, str) and value.startswith("urn:uuid:"):
            return value
    value = f"urn:uuid:{uuid.uuid4()}"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"ext_agent_host_id": value}, fh)
    os.replace(tmp, path)
    return value


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


# --------------------------------------------------------------------------- sign-in
class _Callback:
    """One-shot loopback HTTP server that captures the OAuth redirect carrying ``state``.

    Any other request to the callback (another tab, a local process) gets a 400 and the wait goes
    on: taking the first one would let anything on the machine end the sign-in."""

    def __init__(self, port: int, state: str) -> None:
        self.query: dict[str, str] | None = None
        self.done = threading.Event()
        cb = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass  # the query holds the auth code: keep it out of logs

            def do_GET(self) -> None:
                url = urlparse(self.path)
                if url.path != "/auth/callback":
                    self.send_response(404)
                    self.end_headers()
                    return
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                if cb.done.is_set() or not secrets.compare_digest(query.get("state", ""), state):
                    self.send_response(400)
                    self.end_headers()
                    return
                cb.query = query
                page = "Đã nhận phản hồi đăng nhập. Bạn có thể đóng tab này và quay lại YomiFlow."
                data = f"<!doctype html><meta charset=utf-8><p>{page}</p>".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                cb.done.set()

        try:
            self.server = HTTPServer(("127.0.0.1", port), Handler)
        except OSError as err:  # `codex login` listens on the same fixed port
            raise coded(
                SiwcAuthError(
                    f"không mở được cổng {port} để nhận đăng nhập ({err.strerror}); "
                    "đóng `codex login` hoặc ứng dụng đang dùng cổng này rồi thử lại"
                ),
                "chatgpt_port_busy",
                port=port,
                reason=str(err.strerror),
            ) from None
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def login(
    ep: Endpoints,
    host_id: str,
    *,
    client_id: str | None,
    open_browser: Callable[[str], object],
    port: int | None = None,
    timeout: float = LOGIN_TIMEOUT_S,
) -> TokenSet:
    """Run one interactive sign-in; ``client_id=None`` means first registration."""
    first = client_id is None
    if port is None:
        port = FIRST_REGISTRATION_PORT if first else 0
    verifier, challenge = _pkce()
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    callback = _Callback(port, state)
    redirect_uri = f"http://127.0.0.1:{callback.port}/auth/callback"
    params = {
        "response_type": "code",
        "client_id": client_id or FIRST_REGISTRATION_CLIENT,
        "redirect_uri": redirect_uri,
        "scope": SCOPE,
        "resource": RESOURCE,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "nonce": nonce,
        "ext_agent_host_id": host_id,
    }
    if first:
        params["agent_name_hint"] = APP_NAME
    try:
        open_browser(f"{ep.authorize}?{urlencode(params)}")
        if not callback.done.wait(timeout):
            raise coded(
                SiwcAuthError("hết thời gian chờ đăng nhập ChatGPT"), "chatgpt_login_timeout"
            )
    finally:
        callback.close()
    q = callback.query or {}
    if not secrets.compare_digest(q.get("state", ""), state):
        raise coded(
            SiwcAuthError("phản hồi đăng nhập không khớp (state)"), "chatgpt_login_mismatch"
        )
    if "error" in q:
        raise coded(
            SiwcAuthError(f"đăng nhập ChatGPT bị từ chối: {q['error']}"),
            "chatgpt_login_denied",
            reason=str(q["error"]),
        )
    issued = q.get("client_id")
    if first:
        if not issued or issued == FIRST_REGISTRATION_CLIENT:
            raise coded(
                SiwcAuthError("đăng ký ứng dụng chưa hoàn tất (không nhận được client_id)"),
                "chatgpt_no_client_id",
            )
        client_id = issued
    elif issued and issued != client_id:
        raise coded(
            SiwcAuthError("client_id trả về khác client_id đã lưu"), "chatgpt_client_id_changed"
        )
    assert client_id is not None
    status, body = _post_form(
        ep.token,
        {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": q.get("code", ""),
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "resource": RESOURCE,
        },
    )
    if status != 200:
        raise coded(
            SiwcAuthError(f"đổi mã đăng nhập thất bại: {_error_code(body) or status}"),
            "chatgpt_exchange_failed",
            reason=str(_error_code(body) or status),
        )
    return _token_set(ep, client_id, body, nonce=nonce)


def _token_set(
    ep: Endpoints,
    client_id: str,
    body: dict[str, Any],
    *,
    nonce: str | None,
    previous: TokenSet | None = None,
) -> TokenSet:
    """Tokens from a token reply. On a refresh (``previous``) OIDC lets the server leave out
    an unchanged scope, refresh token or ID token: the previous ones stay valid."""
    if (previous is None or "scope" in body) and DIRECT_USE_SCOPE not in str(
        body.get("scope", "")
    ).split():
        raise coded(
            SiwcAuthError(f"tài khoản không cấp quyền {DIRECT_USE_SCOPE}; không thể dùng gói"),
            "chatgpt_no_scope",
        )
    if "access_token" not in body:
        raise coded(
            SiwcAuthError("máy chủ không trả access token"), "chatgpt_no_token", token="access"
        )
    if "id_token" in body:
        id_token = str(body["id_token"])
        subject = str(_verify_id_token(ep, id_token, client_id, nonce)["sub"])
    elif previous is not None:
        id_token, subject = previous.id_token, previous.subject
    else:
        raise coded(SiwcAuthError("máy chủ không trả ID token"), "chatgpt_no_token", token="ID")
    refresh = body.get("refresh_token") or (previous.refresh_token if previous else None)
    if not refresh:
        raise coded(
            SiwcAuthError("máy chủ không trả refresh token"), "chatgpt_no_token", token="refresh"
        )
    return TokenSet(
        client_id=client_id,
        access_token=str(body["access_token"]),
        refresh_token=str(refresh),
        id_token=id_token,
        expires_at=time.time() + float(body.get("expires_in") or 3600),
        subject=subject,
    )


def _verify_id_token(
    ep: Endpoints, id_token: str, client_id: str, nonce: str | None
) -> dict[str, Any]:
    jwks_uri = str(ep.discovery()["jwks_uri"])
    try:
        key = jwt.PyJWKClient(jwks_uri).get_signing_key_from_jwt(id_token)
    except jwt.PyJWKClientConnectionError as err:
        raise coded(
            TransientError(f"không tải được khóa ký của ChatGPT: {err}"),
            "chatgpt_keys_unreachable",
            reason=str(err),
        ) from None
    except jwt.PyJWTError as err:  # no matching key, malformed token header
        raise coded(
            SiwcAuthError(f"ID token không hợp lệ: {err}"), "chatgpt_bad_id_token", reason=str(err)
        ) from None
    try:
        claims: dict[str, Any] = jwt.decode(
            id_token,
            key.key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=ep.issuer,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as err:
        raise coded(
            SiwcAuthError(f"ID token không hợp lệ: {err}"), "chatgpt_bad_id_token", reason=str(err)
        ) from None
    if nonce is not None and not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
        raise coded(SiwcAuthError("ID token không khớp (nonce)"), "chatgpt_id_token_nonce")
    return claims


# --------------------------------------------------------------------------- session
def classify_error(status: int, body: dict[str, Any]) -> LLMError:
    """Map the documented ``subscription_sharing_*`` errors onto our provider errors."""
    code = _error_code(body)
    if status == 429 or code == "subscription_sharing_usage_limit_exceeded":
        return QuotaExhaustedError(f"ChatGPT: đã hết hạn mức gói ({code or status})")
    if status == 503 or code == "subscription_sharing_usage_unavailable":
        return TransientError(f"ChatGPT tạm thời không phục vụ ({code or status})")
    if status == 401 or code == "subscription_sharing_invalid_user":
        return SiwcAuthError(f"ChatGPT: phiên đăng nhập không còn hợp lệ ({code or status})")
    if status >= 500 or code == "server_error":  # a hiccup on their side: the runner retries
        return TransientError(f"ChatGPT tạm thời lỗi ({code or status})")
    return FatalProviderError(f"ChatGPT từ chối yêu cầu ({status} {code})")


class SiwcSession:
    """A signed-in session: refreshes tokens (serialized) and streams Responses calls."""

    def __init__(
        self,
        ep: Endpoints,
        tokens: TokenSet,
        save: Callable[[TokenSet], None],
        clock: Callable[[], float] = time.time,
        reload: Callable[[], TokenSet | None] | None = None,
    ) -> None:
        self.ep = ep
        self.tokens = tokens
        self._save = save
        self._clock = clock
        self._reload = reload
        # Refresh tokens rotate: two concurrent refreshes would burn each other's token.
        self._lock = threading.Lock()

    def refresh(self) -> None:
        with _STORE_LOCK, self._lock:
            if self._reload is not None:
                latest = self._reload()
                if latest is None:  # signed out on this machine meanwhile
                    raise coded(
                        SiwcAuthError(
                            "chưa đăng nhập ChatGPT: vào Cài đặt → Kết nối AI để đăng nhập"
                        ),
                        "chatgpt_signed_out",
                    )
                if (
                    latest.refresh_token != self.tokens.refresh_token
                    and latest.expires_at > self.tokens.expires_at
                ):
                    # Another session of this process refreshed (or a new sign-in): our refresh
                    # token is spent, theirs is current.
                    self.tokens = latest
                    if latest.expires_at - self._clock() >= REFRESH_MARGIN_S:
                        return
            status, body = _post_form(
                self.ep.token,
                {
                    "grant_type": "refresh_token",
                    "client_id": self.tokens.client_id,
                    "refresh_token": self.tokens.refresh_token,
                    "resource": RESOURCE,
                },
            )
            if status != 200:
                code = _error_code(body)
                if code in _DEAD_REFRESH or status in (400, 401):
                    raise coded(
                        SiwcAuthError(f"cần đăng nhập ChatGPT lại ({code or status})"),
                        "chatgpt_relogin",
                        status=str(code or status),
                    )
                raise coded(
                    TransientError(f"làm mới phiên ChatGPT thất bại ({code or status})"),
                    "chatgpt_refresh_failed",
                    status=str(code or status),
                )
            new = _token_set(self.ep, self.tokens.client_id, body, nonce=None, previous=self.tokens)
            self.tokens = replace(new, subject=self.tokens.subject)
            self._save(self.tokens)

    def _fresh_token(self) -> str:
        if self.tokens.expires_at - self._clock() < REFRESH_MARGIN_S:
            self.refresh()
        return self.tokens.access_token

    def respond(self, model: str, instructions: str, text: str) -> tuple[str, Usage]:
        body = {
            "model": model,
            "instructions": instructions,
            "input": [{"role": "user", "content": [{"type": "input_text", "text": text}]}],
            "stream": True,
            "store": False,
        }
        for attempt in range(2):
            try:
                return self._stream(body, self._fresh_token())
            except SiwcAuthError:
                if attempt:
                    raise
                self.refresh()  # the server may expire tokens before expires_in says
        raise AssertionError("unreachable")

    def models(self) -> list[str]:
        """``GET /models`` with the plan's token (unverified: the preview may not answer it)."""
        req = urllib.request.Request(
            f"{self.ep.api_base}/models",
            headers={"Authorization": f"Bearer {self._fresh_token()}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as err:
            raise classify_error(err.code, _error_body(err)) from None
        except urllib.error.URLError as err:
            raise _unreachable(err.reason) from None
        except json.JSONDecodeError:
            raise ProviderError("ChatGPT: danh sách model không đọc được") from None
        entries = data.get("data", []) if isinstance(data, dict) else []
        return sorted(str(m["id"]) for m in entries if isinstance(m, dict) and m.get("id"))

    def _stream(self, body: dict[str, Any], token: str) -> tuple[str, Usage]:
        req = urllib.request.Request(
            f"{self.ep.api_base}/responses",
            data=json.dumps(body, ensure_ascii=False).encode(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
            method="POST",
        )
        try:
            resp = urllib.request.urlopen(req, timeout=STREAM_TIMEOUT_S)
        except urllib.error.HTTPError as err:
            raise classify_error(err.code, _error_body(err)) from None
        except urllib.error.URLError as err:
            raise _unreachable(err.reason) from None
        except OSError as err:  # connected, then reset, closed or silent before any header
            raise coded(
                TransientError(f"không kết nối được ChatGPT: {err}"),
                "chatgpt_unreachable",
                reason=str(err),
            ) from None
        parts: list[str] = []
        usage = Usage()
        try:
            with resp:
                for event in _sse(resp):
                    kind = event.get("type")
                    if kind == "response.output_text.delta":
                        parts.append(str(event.get("delta") or ""))
                    elif kind in ("response.failed", "error"):
                        payload = event.get("response") or event
                        raise classify_error(0, payload if isinstance(payload, dict) else {})
                    elif kind == "response.completed":
                        usage = _usage((event.get("response") or {}).get("usage") or {})
        except OSError as err:  # a read timeout or reset mid-stream
            raise coded(
                TransientError(f"ChatGPT ngắt giữa chừng: {err}"),
                "chatgpt_stream_broken",
                reason=str(err),
            ) from None
        return "".join(parts), usage


# --------------------------------------------------------------------------- persistence
class DamagedTokensError(SecretStoreError):
    """The stored entry is not a TokenSet: a fresh sign-in replaces it."""


def load_tokens(store: SecretStore) -> TokenSet | None:
    """The saved sign-in, or None; a damaged entry means signing in again."""
    raw = store.get(TOKEN_SECRET)
    if not raw:
        return None
    try:
        tokens = TokenSet.from_json(raw)
    except ValueError, TypeError:
        raise coded(
            DamagedTokensError("mục token ChatGPT bị hỏng; hãy đăng nhập lại"),
            "chatgpt_tokens_damaged",
        ) from None
    for value in (tokens.access_token, tokens.refresh_token, tokens.id_token):
        register_secret(value)
    return tokens


def save_tokens(store: SecretStore, tokens: TokenSet) -> None:
    for value in (tokens.access_token, tokens.refresh_token, tokens.id_token):
        register_secret(value)
    store.set(TOKEN_SECRET, tokens.to_json())


def forget_tokens(store: SecretStore) -> None:
    """Sign out here: drop the tokens, keep the app's registration (``client_id``)."""
    with _STORE_LOCK:
        try:
            previous = load_tokens(store)
        except DamagedTokensError:
            previous = None
        if previous is not None:
            store.set(CLIENT_SECRET, previous.client_id)
        store.delete(TOKEN_SECRET)


def saved_client_id(store: SecretStore) -> str | None:
    return store.get(CLIENT_SECRET) or None


def sign_in(
    ep: Endpoints,
    store: SecretStore,
    host_id_path: Path,
    *,
    open_browser: Callable[[str], object],
    port: int | None = None,
    keep: Callable[[], bool] | None = None,
) -> TokenSet:
    """Interactive sign-in that reuses the saved ``client_id`` and saves the new tokens.

    ``keep`` is asked once the browser came back: False (the user signed out or started another
    sign-in meanwhile) drops the tokens instead of saving them.
    """
    # Read errors (locked keyring) propagate: signing in first and failing to save after
    # would waste the user's login and register a new client for nothing.
    try:
        previous = load_tokens(store)
    except DamagedTokensError:
        previous = None  # a damaged entry is exactly what a fresh sign-in replaces
    # No id_token_hint (optional in OIDC): the URL goes to the browser's argv and the page.
    tokens = login(
        ep,
        load_or_create_host_id(host_id_path),
        client_id=previous.client_id if previous else saved_client_id(store),
        open_browser=open_browser,
        port=port,
    )
    with _STORE_LOCK:
        if keep is not None and not keep():
            raise coded(SiwcAuthError("đăng nhập ChatGPT đã bị hủy"), "chatgpt_login_cancelled")
        save_tokens(store, tokens)
    return tokens


def open_session(ep: Endpoints, store: SecretStore) -> SiwcSession | None:
    """A session over the saved tokens whose refreshes are written back to ``store``."""
    tokens = load_tokens(store)
    if tokens is None:
        return None

    def save(new: TokenSet) -> None:
        # The server already rotated the refresh token: crashing here would lose the new one
        # too. Keep the session alive in memory; the next process may need a new sign-in.
        try:
            save_tokens(store, new)
        except SecretStoreError as err:
            logger.warning("không lưu được token ChatGPT mới (%s)", type(err).__name__)

    return SiwcSession(ep, tokens, save, reload=lambda: load_tokens(store))


class SiwcProvider:
    """The ChatGPT plan behind the provider interface: the signed-in session from the secret
    store, the whole task in one Responses call (like the CLI agents), quota not money."""

    subscription = True
    # The quota is per account: one gate per profile name across provider instances.
    _gates: ClassVar[dict[str, threading.BoundedSemaphore]] = {}
    _gates_lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(
        self,
        profile: ProviderProfile,
        *,
        store: SecretStore | None = None,
        ep: Endpoints | None = None,
    ) -> None:
        self.profile = profile
        self.name = profile.name
        self.prices = profile.prices
        self._ep = ep or endpoints()
        self._store = store
        self._session: SiwcSession | None = None
        self._lock = threading.Lock()
        with SiwcProvider._gates_lock:
            gate = SiwcProvider._gates.setdefault(
                profile.name, threading.BoundedSemaphore(profile.parallel_limit() or 1)
            )
        self._gate = gate

    def _open(self) -> SiwcSession:
        with self._lock:
            if self._session is None:
                store = self._store or keys.secret_store()
                if store is None:
                    raise coded(
                        AccountError("kho bí mật chưa mở: mở kho rồi đăng nhập ChatGPT"),
                        "chatgpt_store_closed",
                    )
                session = open_session(self._ep, store)
                if session is None:
                    raise coded(
                        SiwcAuthError(
                            "chưa đăng nhập ChatGPT: vào Cài đặt → Kết nối AI để đăng nhập"
                        ),
                        "chatgpt_signed_out",
                    )
                self._session = session
            return self._session

    def complete(self, request: LLMRequest) -> LLMResult:
        system, task = flatten(request.messages, json_mode=request.json_mode)
        started = time.monotonic()
        with self._gate:
            text, usage = self._open().respond(request.model, system, task)
        if not text.strip():
            raise coded(
                TransientError(f"{self.name}: trả lời rỗng"), "llm_empty_reply", name=self.name
            )
        return LLMResult(
            provider=self.name,
            model=request.model,
            text=text,
            usage=usage,
            finish_reason="stop",
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    def list_models(self) -> list[str]:
        return self._open().models()


def _sse(stream: Any) -> Iterator[dict[str, Any]]:
    data: list[str] = []
    for raw in stream:
        line = raw.decode("utf-8").rstrip("\r\n")
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
        elif not line and data:
            joined = "\n".join(data)
            data = []
            if joined == "[DONE]":
                return
            with contextlib.suppress(json.JSONDecodeError):
                yield json.loads(joined)


def _usage(u: dict[str, Any]) -> Usage:
    total = int(u.get("input_tokens") or 0)
    hit = int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0)
    return Usage(
        input_tokens=total,
        cache_hit_tokens=hit,
        cache_miss_tokens=max(0, total - hit),
        output_tokens=int(u.get("output_tokens") or 0),
        reasoning_tokens=int((u.get("output_tokens_details") or {}).get("reasoning_tokens") or 0),
    )
