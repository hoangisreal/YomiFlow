"""Sign in with ChatGPT wired in (ADR-0009): sign-in from the API, then translate with the plan.

Against tests/support/fake_siwc.py only — the real service is still unverified.
"""

import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.fake_siwc import FakeSiwc

from yomiflow.infra.llm import siwc
from yomiflow.infra.llm.base import make_provider
from yomiflow.infra.llm.profiles import PRESETS
from yomiflow.infra.llm.siwc import Endpoints, SiwcAuthError, SiwcProvider
from yomiflow.infra.llm.types import LLMRequest, Message
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.app import create_app
from yomiflow.shared.errors import code_of
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings

REQ = LLMRequest(
    model="gpt-plan-a",
    messages=(
        Message(role="system", content="Bạn là dịch giả."),
        Message(role="user", content="Dịch: [1] Hello"),
    ),
)


def browser(url: str) -> None:
    """The user's browser: follow the 302 back to the loopback callback."""
    with urllib.request.urlopen(url, timeout=10) as resp:
        resp.read()


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSiwc]:
    with FakeSiwc() as server:
        ep = Endpoints(issuer=server.base, api_base=f"{server.base}/v1")
        monkeypatch.setattr(siwc, "endpoints", lambda: ep)
        monkeypatch.setattr(services.chatgpt, "SIGN_IN_PORT", 0)  # any free port, not 1455
        monkeypatch.setattr(services.chatgpt, "_open_browser", browser)
        yield server


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.chdir(tmp_path)
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    with TestClient(base_url="http://localhost", app=create_app(settings)) as c:
        assert c.post("/api/v1/secrets/setup", json={"backend": "session"}).status_code == 200
        yield c


def _chatgpt(client: TestClient) -> dict[str, object]:
    conns = {c["id"]: c for c in client.get("/api/v1/connections").json()}
    found: dict[str, object] = conns["chatgpt"]
    return found


def _wait_signed_in(client: TestClient) -> dict[str, object]:
    for _ in range(200):
        state: dict[str, object] = client.get("/api/v1/chatgpt/sign-in").json()
        if state["state"] != "waiting":
            return state
        time.sleep(0.02)
    raise AssertionError("sign-in never finished")


def test_preset_and_provider() -> None:
    profile = PRESETS["chatgpt"]
    assert (profile.kind, profile.requires_key) == ("siwc", False)
    assert isinstance(make_provider("chatgpt"), SiwcProvider)


def test_sign_in_from_the_app_then_translate_and_list_models(
    fake: FakeSiwc, client: TestClient
) -> None:
    assert _chatgpt(client)["status"] == "signed_out"
    started = client.post("/api/v1/chatgpt/sign-in").json()
    assert started["state"] in {"waiting", "done"}
    assert started["url"].startswith(f"{fake.base}/api/accounts/authorize?")
    assert _wait_signed_in(client)["state"] == "done"
    assert _chatgpt(client)["status"] == "ready"  # the run checks pass now

    models = client.get("/api/v1/connections/chatgpt/models").json()
    assert models == {"models": ["gpt-plan-a", "gpt-plan-b"], "problem": "", "prices_fetched": 0}
    result = make_provider("chatgpt").complete(REQ)
    assert result.text and result.provider == "chatgpt"
    sent = [r for r in fake.state.requests if r[1] == "/v1/responses"][-1][2]
    assert sent["model"] == "gpt-plan-a" and "Bạn là dịch giả." in sent["instructions"]

    assert client.delete("/api/v1/chatgpt/sign-in").json()["state"] == "idle"
    assert _chatgpt(client)["status"] == "signed_out"


def test_a_refused_sign_in_reports_why(fake: FakeSiwc, client: TestClient) -> None:
    fake.state.deny = True
    client.post("/api/v1/chatgpt/sign-in")
    state = _wait_signed_in(client)
    assert (state["state"], state["code"]) == ("failed", "chatgpt_login_denied")
    assert _chatgpt(client)["status"] == "signed_out"


def test_translating_before_signing_in_names_the_fix(fake: FakeSiwc, client: TestClient) -> None:
    with pytest.raises(SiwcAuthError) as err:
        make_provider("chatgpt").complete(REQ)
    assert code_of(err.value) == ("chatgpt_signed_out", {})


def test_cli_login_status_logout(
    fake: FakeSiwc, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.infra.llm import keys
    from yomiflow.infra.secrets.store import SessionStore

    monkeypatch.setattr(services, "init_secret_store", lambda ask_password=None: None)
    monkeypatch.setattr(keys, "_store", SessionStore())
    assert cli.main(["chatgpt", "status"]) == 0
    assert "signed_out" in capsys.readouterr().out
    assert cli.main(["chatgpt", "login"]) == 0
    out = capsys.readouterr().out
    assert f"{fake.base}/api/accounts/authorize?" in out and "Đã đăng nhập" in out
    assert cli.main(["--json", "chatgpt", "status"]) == 0
    assert '"data": {"status": "ready"' in capsys.readouterr().out
    assert cli.main(["chatgpt", "logout"]) == 0
    assert cli.main(["chatgpt", "status"]) == 0
    assert "signed_out" in capsys.readouterr().out
    assert cli.main(["--json", "chatgpt", "login"]) == 2


def test_cli_login_without_a_store_names_the_fix(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["chatgpt", "login"]) == cli.ExitCode.AUTH
    assert "yomiflow secrets setup" in capsys.readouterr().err
