"""In-process fake of the SIWC OAuth server + Responses API (no ChatGPT plan here).

Mirrors the documented contract (developers.openai.com/siwc/token-sharing-open-source, read
2026-12-08) closely enough to catch client mistakes: PKCE S256, required authorize params,
dynamic registration via ``client_id=dynamic_agent_client``, rotating refresh tokens with
reuse detection, ``store:false``/``stream:true`` and the forbidden-parameter list, and the
``subscription_sharing_*`` error codes. It cannot prove the real service behaves the same.
"""

import base64
import hashlib
import json
import secrets
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
RESOURCE = "https://api.openai.com/v1"
FORBIDDEN = {
    "background",
    "conversation",
    "max_output_tokens",
    "max_tool_calls",
    "metadata",
    "moderation",
    "multi_agent",
    "prompt",
    "prompt_cache_retention",
    "safety_identifier",
    "temperature",
    "top_logprobs",
    "top_p",
    "truncation",
    "user",
    "previous_response_id",
}


def _b64url_sha256(text: str) -> str:
    digest = hashlib.sha256(text.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


@dataclass
class FakeState:
    issued_client_id: str = "oaiapp_fake123"
    codes: dict[str, dict[str, str]] = field(default_factory=dict)
    access: set[str] = field(default_factory=set)
    refresh: str | None = None
    used_refresh: set[str] = field(default_factory=set)
    requests: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)
    # Knobs for tests.
    deny: bool = False
    grant_scope: str = SCOPE
    quota_exhausted: bool = False
    fail_midstream: bool = False
    expires_in: int = 3600
    reply: str = "Xin chào, tớ là Haruka."
    refresh_omits: tuple[str, ...] = ()  # keys a refresh reply leaves out (OIDC allows it)
    error_event: bool = False  # quota runs out mid-stream as a bare `error` event
    # One-off server trouble, one entry per /responses call: an HTTP status, "server_error"
    # (mid-stream), "reset" or "close" (the connection ends before any header).
    trouble: list[int | str] = field(default_factory=list)


class FakeSiwc:
    def __init__(self) -> None:
        self.state = FakeState()
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.base = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> FakeSiwc:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    def revoke_access_tokens(self) -> None:
        self.state.access.clear()

    # ----------------------------------------------------------------- tokens
    def _tokens(self, client_id: str, nonce: str | None) -> dict[str, Any]:
        access, refresh = f"at-{secrets.token_hex(8)}", f"rt-{secrets.token_hex(8)}"
        self.state.access.add(access)
        self.state.refresh = refresh
        claims: dict[str, Any] = {
            "iss": self.base,
            "aud": client_id,
            "sub": "user-fake",
            "exp": int(time.time()) + 3600,
            "iat": int(time.time()),
            "email": "reader@example.com",
        }
        if nonce:
            claims["nonce"] = nonce
        id_token = jwt.encode(claims, self._key, algorithm="RS256", headers={"kid": "k1"})
        return {
            "access_token": access,
            "refresh_token": refresh,
            "id_token": id_token,
            "token_type": "Bearer",
            "expires_in": self.state.expires_in,
            "scope": self.state.grant_scope,
        }

    def _jwks(self) -> dict[str, Any]:
        jwk = json.loads(RSAAlgorithm.to_jwk(self._key.public_key()))
        jwk.update({"kid": "k1", "use": "sig", "alg": "RS256"})
        return {"keys": [jwk]}

    # ---------------------------------------------------------------- handler
    def _handler(self) -> type[BaseHTTPRequestHandler]:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, status: int, body: Any, headers: dict[str, str] | None = None) -> None:
                data = json.dumps(body).encode() if body is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                url = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                fake.state.requests.append(("GET", url.path, q))
                if url.path == "/.well-known/openid-configuration":
                    self._send(
                        200,
                        {
                            "issuer": fake.base,
                            "authorization_endpoint": f"{fake.base}/api/accounts/authorize",
                            "token_endpoint": f"{fake.base}/api/accounts/oauth/token",
                            "jwks_uri": f"{fake.base}/.well-known/jwks.json",
                            "revocation_endpoint": f"{fake.base}/api/accounts/oauth/revoke",
                        },
                    )
                elif url.path == "/.well-known/jwks.json":
                    self._send(200, fake._jwks())
                elif url.path == "/api/accounts/authorize":
                    self._authorize(q)
                elif url.path == "/v1/models":
                    auth = self.headers.get("Authorization", "")
                    if auth.removeprefix("Bearer ") not in fake.state.access:
                        self._send(401, {"detail": "Unauthorized"})
                    else:
                        self._send(200, {"data": [{"id": "gpt-plan-b"}, {"id": "gpt-plan-a"}]})
                else:
                    self._send(404, {"detail": "not found"})

            def _authorize(self, q: dict[str, str]) -> None:
                problems = []
                for key, want in (
                    ("response_type", "code"),
                    ("code_challenge_method", "S256"),
                    ("resource", RESOURCE),
                ):
                    if q.get(key) != want:
                        problems.append(key)
                if set(SCOPE.split()) - set(q.get("scope", "").split()):
                    problems.append("scope")
                for key in ("state", "nonce", "code_challenge", "ext_agent_host_id"):
                    if not q.get(key):
                        problems.append(key)
                host = q.get("ext_agent_host_id", "")
                if not host.startswith(("urn:uuid:", "urn:ietf:params:oauth:jwk-thumbprint:")):
                    problems.append("ext_agent_host_id format")
                redirect = urlparse(q.get("redirect_uri", ""))
                if redirect.scheme != "http" or redirect.hostname != "127.0.0.1":
                    problems.append("redirect_uri host")
                if redirect.path != "/auth/callback":
                    problems.append("redirect_uri path")
                first = q.get("client_id") == "dynamic_agent_client"
                if first and not q.get("agent_name_hint"):
                    problems.append("agent_name_hint")
                if not first and q.get("client_id") != fake.state.issued_client_id:
                    problems.append("client_id")
                if problems:
                    self._send(400, {"error": "invalid_request", "problems": problems})
                    return
                back: dict[str, str] = {"state": q["state"]}
                if fake.state.deny:
                    back["error"] = "access_denied"
                else:
                    code = secrets.token_hex(8)
                    fake.state.codes[code] = {
                        "challenge": q["code_challenge"],
                        "nonce": q["nonce"],
                        "redirect_uri": q["redirect_uri"],
                    }
                    back["code"] = code
                    if first:
                        back["client_id"] = fake.state.issued_client_id
                self.send_response(302)
                self.send_header("Location", f"{q['redirect_uri']}?{urlencode(back)}")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self) -> None:
                url = urlparse(self.path)
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                if url.path == "/v1/responses":
                    body = json.loads(raw)
                    fake.state.requests.append(("POST", url.path, body))
                    self._responses(body)
                    return
                form = {k: v[0] for k, v in parse_qs(raw).items()}
                fake.state.requests.append(("POST", url.path, form))
                if url.path == "/api/accounts/oauth/token":
                    self._token(form)
                elif url.path == "/api/accounts/oauth/revoke":
                    fake.state.refresh = None
                    self._send(200, None)
                else:
                    self._send(404, {"detail": "not found"})

            def _token(self, f: dict[str, str]) -> None:
                if f.get("resource") != RESOURCE or "client_secret" in f:
                    self._send(400, {"error": "invalid_request"})
                    return
                if f.get("client_id") != fake.state.issued_client_id:
                    self._send(401, {"error": "invalid_client"})
                    return
                grant = f.get("grant_type")
                if grant == "authorization_code":
                    entry = fake.state.codes.pop(f.get("code", ""), None)
                    if (
                        entry is None
                        or _b64url_sha256(f.get("code_verifier", "")) != entry["challenge"]
                        or f.get("redirect_uri") != entry["redirect_uri"]
                    ):
                        self._send(400, {"error": "invalid_grant"})
                        return
                    self._send(200, fake._tokens(fake.state.issued_client_id, entry["nonce"]))
                elif grant == "refresh_token":
                    rt = f.get("refresh_token", "")
                    if "scope" in f:
                        self._send(400, {"error": "invalid_request"})
                    elif rt in fake.state.used_refresh:
                        self._send(400, {"error": "refresh_token_reused"})
                    elif rt != fake.state.refresh:
                        self._send(400, {"error": "invalid_grant"})
                    else:
                        fake.state.used_refresh.add(rt)
                        tokens = fake._tokens(fake.state.issued_client_id, None)
                        for key in fake.state.refresh_omits:
                            tokens.pop(key)
                        if "refresh_token" in fake.state.refresh_omits:
                            fake.state.refresh = rt  # not rotated: the old one stays valid
                            fake.state.used_refresh.discard(rt)
                        self._send(200, tokens)
                else:
                    self._send(400, {"error": "unsupported_grant_type"})

            def _drop(self, *, reset: bool) -> None:
                if reset:  # linger 0: the client sees RST, not an orderly end
                    self.connection.setsockopt(
                        socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                    )
                self.close_connection = True
                self.wfile.close()
                self.rfile.close()
                self.connection.close()

            def _responses(self, body: dict[str, Any]) -> None:
                trouble = fake.state.trouble.pop(0) if fake.state.trouble else None
                if isinstance(trouble, int):
                    self._send(trouble, None)  # a gateway's own page: no error code in it
                    return
                if trouble in ("reset", "close"):
                    self._drop(reset=trouble == "reset")
                    return
                auth = self.headers.get("Authorization", "")
                if auth.removeprefix("Bearer ") not in fake.state.access:
                    self._send(401, {"detail": "Unauthorized"})
                    return
                bad = sorted(FORBIDDEN & set(body))
                if body.get("store") is not False or body.get("stream") is not True:
                    bad.append("store/stream")
                if not isinstance(body.get("input"), list) or any(
                    isinstance(i, dict) and i.get("role") == "system" for i in body["input"]
                ):
                    bad.append("input")
                if bad:
                    err = {
                        "code": "subscription_sharing_unsupported_capability",
                        "message": "unsupported",
                        "param": bad[0],
                    }
                    self._send(400, {"error": err})
                    return
                if fake.state.quota_exhausted:
                    err = {
                        "code": "subscription_sharing_usage_limit_exceeded",
                        "message": "You've hit your usage limit.",
                    }
                    self._send(429, {"error": err})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def event(kind: str, data: dict[str, Any]) -> None:
                    payload = json.dumps({"type": kind, **data}, ensure_ascii=False)
                    self.wfile.write(f"event: {kind}\ndata: {payload}\n\n".encode())
                    self.wfile.flush()

                event("response.created", {"response": {"id": "resp_1"}})
                words = fake.state.reply.split(" ")
                for i, word in enumerate(words):
                    event("response.output_text.delta", {"delta": word if i == 0 else f" {word}"})
                    if fake.state.fail_midstream and i == 1:
                        err = {"code": "subscription_sharing_usage_limit_exceeded"}
                        event("response.failed", {"response": {"error": err}})
                        return
                    if trouble == "server_error" and i == 1:
                        err = {"code": "server_error", "message": "try again"}
                        event("response.failed", {"response": {"error": err}})
                        return
                    if fake.state.error_event and i == 1:
                        code = "subscription_sharing_usage_limit_exceeded"
                        event("error", {"code": code, "message": "limit"})
                        return
                usage = {
                    "input_tokens": 120,
                    "input_tokens_details": {"cached_tokens": 20},
                    "output_tokens": 30,
                    "output_tokens_details": {"reasoning_tokens": 5},
                }
                event("response.completed", {"response": {"id": "resp_1", "usage": usage}})

        return Handler
