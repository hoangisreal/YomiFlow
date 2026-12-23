"""Links and folders open in the user's own browser and file manager:
the desktop shell has no opener, so the sidecar launches the system one."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from yomiflow.infra.system import opener
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings


@pytest.fixture
def launched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    monkeypatch.setattr(opener, "_launch", seen.append)
    return seen


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    return TestClient(base_url="http://localhost", app=create_app(Settings(data_dir=tmp_path)))


def test_a_key_page_opens_in_the_browser(client: TestClient, launched: list[str]) -> None:
    url = "https://platform.example.com/api_keys?x=1&y=2"
    assert client.post("/api/v1/open-link", json={"url": url}).status_code == 204
    assert launched == [url]


@pytest.mark.parametrize(
    "url",
    ["http://plain.example", "file:///etc/passwd", "javascript:alert(1)", "https://", "x" * 3000],
)
def test_only_https_links_open(client: TestClient, launched: list[str], url: str) -> None:
    assert client.post("/api/v1/open-link", json={"url": url}).status_code == 422
    assert launched == []


def test_the_export_folder_opens(
    client: TestClient, launched: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(services, "downloads_dir", lambda: tmp_path / "Downloads")
    (tmp_path / "Downloads").mkdir()
    assert client.post("/api/v1/open-downloads").status_code == 204
    assert launched == [str(tmp_path / "Downloads")]


def test_settings_show_and_open_the_data_folder(
    client: TestClient, launched: list[str], tmp_path: Path
) -> None:
    # Testers could not find where books and the database live.
    folders = client.get("/api/v1/folders").json()
    assert folders["data"] == str(tmp_path.resolve())
    assert folders["config"]
    assert client.post("/api/v1/open-data-folder").status_code == 204
    assert launched == [str(tmp_path.resolve())]


def test_the_chatgpt_sign_in_opens_through_the_same_opener(launched: list[str]) -> None:
    # Webbrowser in a frozen sidecar inherits its bundled libraries and opens
    # nothing; the system opener gets a clean environment.
    services.chatgpt._open_browser("https://auth.example.com/oauth/authorize?state=x")
    assert launched == ["https://auth.example.com/oauth/authorize?state=x"]
    services.chatgpt._open_browser(
        "http://plain.example/"
    )  # refused quietly: the page shows the link
    assert len(launched) == 1


class _Exit:
    def __init__(self, code: int) -> None:
        self.code = code

    def __call__(self, *_a: object, **_k: object) -> _Exit:
        return self

    def wait(self, timeout: float | None = None) -> int:
        return self.code


def test_a_failing_opener_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("yomiflow.infra.system.opener.sys.platform", "linux")
    monkeypatch.setattr("yomiflow.infra.system.opener.subprocess.Popen", _Exit(3))
    with pytest.raises(OSError, match="thoát với mã 3"):
        opener.open_link("https://example.com")
    monkeypatch.setattr("yomiflow.infra.system.opener.subprocess.Popen", _Exit(0))
    opener.open_link("https://example.com")


def test_the_child_gets_the_system_libraries(monkeypatch: pytest.MonkeyPatch) -> None:
    # A frozen sidecar points LD_LIBRARY_PATH at its bundle; xdg-open must not load those.
    env = {"LD_LIBRARY_PATH": "/tmp/_MEI123", "LD_LIBRARY_PATH_ORIG": "/usr/lib/x", "PATH": "/b"}
    assert opener.child_env(env) == {"LD_LIBRARY_PATH": "/usr/lib/x", "PATH": "/b"}
    assert opener.child_env({"LD_LIBRARY_PATH": "/tmp/_MEI1", "PATH": "/b"}, frozen=True) == {
        "PATH": "/b"
    }
