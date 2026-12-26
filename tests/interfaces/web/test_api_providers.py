"""Settings API: catalog fields, custom providers, model per stage, model lists (2026-12-12)."""

import json
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from yomiflow.infra.llm import keys
from yomiflow.infra.llm.acp import ACPProvider
from yomiflow.infra.llm.cli import CLIProvider
from yomiflow.infra.llm.errors import ProviderError, RateLimitError
from yomiflow.infra.llm.openai_compat import OpenAICompatProvider
from yomiflow.interfaces.web.app import create_app
from yomiflow.interfaces.web.jobs.manager import JobManager
from yomiflow.usecases import services
from yomiflow.usecases.config import (
    ModelChoice,
    Settings,
    StepEffort,
    app_settings_path,
    config_path,
    custom_key_env,
)

KEY = "sk-test-0123456789abcd"
GW = {"base_url": "https://gw.example/v1"}


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    for var in ("DEEPSEEK_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    return Settings(data_dir=tmp_path / "data").all_on("echo")


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    keys.reset_for_tests()
    yield TestClient(base_url="http://localhost", app=create_app(settings))
    keys.reset_for_tests()


def _conns(client: TestClient) -> dict[str, dict[str, object]]:
    return {c["id"]: c for c in client.get("/api/v1/connections").json()}


def test_connections_carry_catalog_fields(client: TestClient) -> None:
    conns = _conns(client)
    ds = conns["deepseek"]
    assert ds["group"] == "official" and ds["custom"] is False
    assert ds["key_url"] == "https://platform.deepseek.com/api_keys"
    assert "deepseek-flash" in ds["suggested_models"]  # type: ignore[operator]
    assert conns["opencode-go"]["group"] == "gateway"
    assert conns["opencode-go"]["safety"] == "conditional"
    assert conns["ollama"]["group"] == "local"
    assert conns["codex-cli"]["group"] == "plan"


def test_the_claude_plan_is_off_until_it_is_turned_on(
    client: TestClient, settings: Settings
) -> None:
    assert _conns(client)["claude-cli"]["status"] == "disabled"
    assert _conns(client)["claude-cli"]["custom"] is False
    off = settings.model_copy(
        update={"translate": ModelChoice.parse("claude-cli:claude-haiku-5-5")}
    )
    assert services.stage_readiness(off, ("translate",))[0].status == "disabled"
    view = client.put("/api/v1/connections/claude-cli/enabled", json={"enabled": True}).json()
    assert view["status"] in {"ready", "not_installed"}
    assert settings.providers["claude-cli"].enabled  # live, and in the file for the next start
    assert Settings.load().providers["claude-cli"].enabled
    client.put("/api/v1/connections/claude-cli/enabled", json={"enabled": False})
    assert not settings.providers["claude-cli"].enabled
    assert _conns(client)["claude-cli"]["status"] == "disabled"
    # An older version refuses keys it does not know, so none is left behind.
    assert "claude_plan" not in app_settings_path().read_text(encoding="utf-8")


def test_turning_claude_off_wins_over_config_toml(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[run]\nclaude_plan = true\n", encoding="utf-8")
    settings = Settings.load(config)
    assert settings.providers["claude-cli"].enabled
    services.set_claude_plan(settings, enabled=False, guard=nullcontext())
    assert not Settings.load(config).providers["claude-cli"].enabled


def test_the_claude_switch_covers_hand_written_tables() -> None:
    tables = {"claude-cli": {"enabled": True}, "mine": {"kind": "cli", "cli": "claude"}}
    off = Settings.from_config({"providers": tables}).providers
    assert not off["claude-cli"].enabled and not off["mine"].enabled
    on = Settings.from_config({"providers": tables, "run": {"claude_plan": True}}).providers
    assert on["claude-cli"].enabled and on["mine"].enabled


def test_a_spare_model_that_is_turned_off_is_left_out(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude = ModelChoice.parse("claude-cli:claude-haiku-5-5")
    settings.ensure_dirs()
    spare = settings.model_copy(update={"translate_chain": (claude,), "fallback": claude})
    services.translation.translator(spare, 1)  # raises when a spare model stops the run


def test_add_edit_and_remove_a_custom_provider(client: TestClient, settings: Settings) -> None:
    reply = client.put("/api/v1/providers/my-gw", json=GW)
    assert reply.status_code == 200, reply.text
    view = reply.json()
    assert (view["id"], view["custom"], view["group"], view["kind"]) == (
        "my-gw",
        True,
        "custom",
        "api_key",
    )
    assert view["secret"]["name"] == custom_key_env("my-gw")
    assert view["base_url"] == GW["base_url"]
    # Written to the app's file, live in this process without a restart.
    saved = json.loads(app_settings_path().read_text(encoding="utf-8"))
    assert saved["providers"]["my-gw"]["base_url"] == GW["base_url"]
    assert settings.providers["my-gw"].base_url == GW["base_url"]
    assert str(settings.translate) == "echo:echo"  # adding a provider changes no model

    edited = client.put("/api/v1/providers/my-gw", json={"base_url": "https://gw2.example/v1"})
    assert edited.json()["base_url"] == "https://gw2.example/v1"

    assert client.delete("/api/v1/providers/my-gw").status_code == 200
    assert "my-gw" not in _conns(client) and "my-gw" not in settings.providers
    assert client.delete("/api/v1/providers/my-gw").status_code == 404


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("deepseek", GW),  # built-in
        ("Bad Name", GW),
        ("gw", {"base_url": "ftp://gw.example"}),
        ("gw", {**GW, "api_key_cmd": "cat ~/.ssh/id_rsa"}),
        ("gw", {**GW, "headers": {"Authorization": "Bearer x"}}),
    ],
)
def test_bad_custom_providers_are_refused(
    client: TestClient, name: str, body: dict[str, object]
) -> None:
    assert client.put(f"/api/v1/providers/{name}", json=body).status_code == 422
    assert not app_settings_path().exists()


def test_built_in_providers_cannot_be_deleted(client: TestClient) -> None:
    assert client.delete("/api/v1/providers/deepseek").status_code == 404


def test_stage_models_round_trip(client: TestClient, settings: Settings) -> None:
    assert client.put("/api/v1/providers/my-gw", json=GW).status_code == 200
    body = {
        "translate": "my-gw:glm-9",
        "prescan_map": "my-gw:glm-9",
        "prescan_reduce": "deepseek:deepseek-v4-pro",
        "fallback": None,
        "translate_chain": ["deepseek:deepseek-flash"],
    }
    reply = client.put("/api/v1/stage-models", json=body)
    assert reply.status_code == 200, reply.text
    unset = {"review": None, "effort": StepEffort().model_dump()}
    assert reply.json() == {**body, **unset}
    assert client.get("/api/v1/stage-models").json() == {**body, **unset}
    assert "effort" not in json.loads(app_settings_path().read_text())  # 0.5.0 still loads it
    assert str(settings.translate) == "my-gw:glm-9" and settings.fallback is None
    assert [str(c) for c in settings.translate_chain] == ["deepseek:deepseek-flash"]
    # A provider in use cannot be removed out from under the stages.
    assert client.delete("/api/v1/providers/my-gw").status_code == 409
    # Survives a restart: the next load reads the same file.
    assert str(Settings.load().translate) == "my-gw:glm-9"


def test_the_review_model_and_effort_levels_are_saved(
    client: TestClient, settings: Settings
) -> None:
    levels = {"translate": "low", "review": "medium", "spares": {"echo:echo": "high"}}
    body = {**ECHO, "fallback": None, "review": "echo:judge", "effort": levels}
    reply = client.put("/api/v1/stage-models", json=body)
    assert reply.status_code == 200, reply.text
    assert reply.json()["review"] == "echo:judge"
    assert reply.json()["effort"] == {**StepEffort().model_dump(), **levels}
    assert str(settings.review) == "echo:judge" and settings.effort.review == "medium"
    assert Settings.load().effort == settings.effort
    # A client that knows neither field changes neither.
    assert client.put("/api/v1/stage-models", json={**ECHO, "fallback": None}).status_code == 200
    assert str(settings.review) == "echo:judge" and settings.effort.review == "medium"
    bad = {**body, "effort": {"translate": "turbo"}}
    assert client.put("/api/v1/stage-models", json=bad).status_code == 422
    cleared: dict[str, object] = {**ECHO, "fallback": None, "review": None, "effort": {}}
    assert client.put("/api/v1/stage-models", json=cleared).status_code == 200
    assert Settings.load().review is None and Settings.load().effort == StepEffort()


def test_saving_models_keeps_the_effort_of_the_command_line(
    client: TestClient, settings: Settings
) -> None:
    body: dict[str, object] = {**ECHO, "fallback": None}
    saved = {**body, "effort": {"translate": "high"}}
    assert client.put("/api/v1/stage-models", json=saved).status_code == 200
    settings.effort = StepEffort()  # as after a restart with serve --thinking low
    for unchanged in (body, saved):
        assert client.put("/api/v1/stage-models", json=unchanged).status_code == 200
        assert settings.effort == StepEffort()
    changed = {**body, "effort": {"translate": "medium"}}
    assert client.put("/api/v1/stage-models", json=changed).status_code == 200
    assert settings.effort.translate == "medium"


def test_a_review_model_written_in_the_config_file_later_still_counts(client: TestClient) -> None:
    """The app sends back the whole page, "review": null included, whatever was changed."""
    body = {**ECHO, "fallback": None, "review": None}
    assert client.put("/api/v1/stage-models", json=body).status_code == 200
    config_path().write_text('[models]\nreview = "echo:judge"\n')
    assert str(Settings.load().review) == "echo:judge"
    # Cleared in the app while the file names one: the app wins.
    assert client.put("/api/v1/stage-models", json=body).status_code == 200
    assert Settings.load().review is None


def test_effort_is_saved_over_a_model_only_the_config_file_has(client: TestClient) -> None:
    """The app's models replaced the one of a provider that is gone: that loads, so it saves."""
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text('[models]\ntranslate = "gone:m"\n')
    body = {**ECHO, "fallback": None, "effort": {"translate": "low"}}
    reply = client.put("/api/v1/stage-models", json=body)
    assert reply.status_code == 200, reply.text
    assert reply.json()["effort"]["translate"] == "low"


def test_unknown_provider_in_stage_models_is_refused(client: TestClient) -> None:
    body = {
        "translate": "nope:m",
        "prescan_map": "echo:echo",
        "prescan_reduce": "echo:echo",
        "fallback": None,
    }
    assert client.put("/api/v1/stage-models", json=body).status_code == 422
    assert not app_settings_path().exists()


def test_budget_round_trip(client: TestClient, settings: Settings) -> None:
    assert client.get("/api/v1/settings/budget").json() == {"budget_usd": 5.0}
    reply = client.put("/api/v1/settings/budget", json={"budget_usd": 2.5})
    assert reply.status_code == 200, reply.text
    assert reply.json() == {"budget_usd": 2.5} and settings.budget_usd == 2.5
    assert Settings.load().budget_usd == 2.5  # survives a restart
    for bad in (0, -1, 100_001):
        assert client.put("/api/v1/settings/budget", json={"budget_usd": bad}).status_code == 422
    # The models picked in the app stay as they were.
    assert json.loads(app_settings_path().read_text())["run"] == {"budget_usd": 2.5}
    # Turning the cap off and on is allowed while another volume runs (review 2026-12-16).
    jobs: JobManager = client.app.state.jobs  # type: ignore[attr-defined]
    jobs._running[1] = 99
    try:
        off = client.put("/api/v1/settings/budget", json={"budget_usd": None})
        assert off.status_code == 200, off.text
        assert off.json() == {"budget_usd": None}
        assert settings.budget_usd is None and Settings.load().budget_usd is None
        assert client.get("/api/v1/settings/budget").json() is None
        assert json.loads(app_settings_path().read_text())["run"] == {"budget_usd": None}
        assert client.put("/api/v1/settings/budget", json={"budget_usd": 3}).status_code == 200
        assert settings.budget_usd == 3 and Settings.load().budget_usd == 3
    finally:
        jobs._running.clear()
    # A cap config.toml allows but the app would not set still shows.
    settings.budget_usd = 0.0
    assert client.get("/api/v1/settings/budget").json() == {"budget_usd": 0.0}


def test_thinking_round_trip(client: TestClient, settings: Settings) -> None:
    assert client.get("/api/v1/settings/thinking").json() == {"thinking": "off"}
    reply = client.put("/api/v1/settings/thinking", json={"thinking": "low"})
    assert reply.status_code == 200, reply.text
    assert reply.json() == {"thinking": "low"} and settings.thinking == "low"
    assert Settings.load().thinking == "low"
    assert client.put("/api/v1/settings/thinking", json={"thinking": "turbo"}).status_code == 422
    # Budget and thinking share app-settings.json [run] without clobbering each other.
    assert client.put("/api/v1/settings/budget", json={"budget_usd": 2.5}).status_code == 200
    assert json.loads(app_settings_path().read_text())["run"] == {
        "thinking": "low",
        "budget_usd": 2.5,
    }


ECHO = {"translate": "echo:echo", "prescan_map": "echo:echo", "prescan_reduce": "echo:echo"}


def test_settings_writes_wait_for_running_jobs(client: TestClient) -> None:
    # A job reads settings while it runs; swapping its model or endpoint mid-book is refused.
    jobs: JobManager = client.app.state.jobs  # type: ignore[attr-defined]
    jobs._running[1] = 99  # as start_or_get records a running job
    try:
        assert client.put("/api/v1/providers/my-gw", json=GW).status_code == 409
        assert (
            client.put("/api/v1/stage-models", json={**ECHO, "fallback": None}).status_code == 409
        )
    finally:
        jobs._running.clear()
    assert not app_settings_path().exists()


def test_settings_write_holds_off_new_jobs(tmp_path: Path) -> None:
    manager = JobManager(tmp_path / "yomiflow.db")
    with manager.settings_write():
        # start_or_get takes the same lock: a job cannot start halfway through a change.
        assert not manager._lock.acquire(blocking=False)
    manager._running[1] = 7
    with pytest.raises(services.SettingsBusyError), manager.settings_write():
        pass


def test_pinned_models_are_not_saved_from_the_page(tmp_path: Path) -> None:
    # serve --dry-run: the page shows the saved choice and refuses to change it in this run.
    settings = Settings(data_dir=tmp_path / "d").all_on("echo").pin_models()
    shown = services.stage_models(settings)
    assert shown.translate == "deepseek:deepseek-flash"  # the saved default, not echo
    with pytest.raises(services.ModelsPinnedError):
        services.set_stage_models(settings, shown, guard=nullcontext())
    assert str(settings.translate) == "echo:echo"


def test_delete_checks_saved_choices_before_dropping_the_key(client: TestClient) -> None:
    assert client.post("/api/v1/secrets/setup", json={"backend": "session"}).status_code == 200
    assert client.put("/api/v1/providers/my-gw", json=GW).status_code == 200
    assert client.put("/api/v1/connections/my-gw/secret", json={"value": KEY}).status_code == 200
    # Saved for translate, while this process runs on echo (as with serve --model).
    app = json.loads(app_settings_path().read_text(encoding="utf-8"))
    app["models"] = {"translate": "my-gw:glm-9"}
    app_settings_path().write_text(json.dumps(app), encoding="utf-8")
    assert client.delete("/api/v1/providers/my-gw").status_code == 409
    assert _conns(client)["my-gw"]["secret"]["configured"] is True  # type: ignore[index]


def test_edit_keeps_hand_set_fields_and_a_new_host_drops_the_key(client: TestClient) -> None:
    assert client.post("/api/v1/secrets/setup", json={"backend": "session"}).status_code == 200
    assert client.put("/api/v1/providers/my-gw", json=GW).status_code == 200
    app = json.loads(app_settings_path().read_text(encoding="utf-8"))
    app["providers"]["my-gw"]["family"] = "glm"
    app_settings_path().write_text(json.dumps(app), encoding="utf-8")
    assert client.put("/api/v1/connections/my-gw/secret", json={"value": KEY}).status_code == 200

    same_host = {"base_url": "https://gw.example/v2"}
    assert client.put("/api/v1/providers/my-gw", json=same_host).status_code == 200
    saved = json.loads(app_settings_path().read_text(encoding="utf-8"))["providers"]["my-gw"]
    assert saved["family"] == "glm" and saved["base_url"] == same_host["base_url"]
    assert _conns(client)["my-gw"]["secret"]["configured"] is True  # type: ignore[index]

    # The key was given for gw.example; another server must get it pasted again.
    other = {"base_url": "https://other.example/v1"}
    assert client.put("/api/v1/providers/my-gw", json=other).status_code == 200
    assert _conns(client)["my-gw"]["secret"]["configured"] is False  # type: ignore[index]


def test_the_removed_chatgpt_preset_is_not_a_custom_provider_name(client: TestClient) -> None:
    assert client.put("/api/v1/providers/chatgpt", json=GW).status_code == 422


def test_app_settings_live_beside_the_config_file_in_use(tmp_path: Path) -> None:
    cfg = tmp_path / "elsewhere" / "config.toml"
    cfg.parent.mkdir()
    cfg.write_text("", encoding="utf-8")
    settings = Settings.load(cfg)
    assert settings.app_settings_file == cfg.parent / "app-settings.json"
    # Survives the copies cli.settings_from makes (--data-dir, --dry-run...).
    copied = settings.model_copy(update={"budget_usd": 1.0}).all_on("echo").pin_models()
    assert copied.app_settings_file == settings.app_settings_file and copied.models_pinned
    assert not settings.models_pinned


def test_deleting_a_provider_drops_its_key(client: TestClient) -> None:
    # A new provider reusing the name must not inherit the old key and send it to a new URL.
    assert client.post("/api/v1/secrets/setup", json={"backend": "session"}).status_code == 200
    assert client.put("/api/v1/providers/my-gw", json=GW).status_code == 200
    put = client.put("/api/v1/connections/my-gw/secret", json={"value": KEY})
    assert put.status_code == 200 and put.json()["configured"] is True
    assert client.delete("/api/v1/providers/my-gw").status_code == 200
    assert client.put("/api/v1/providers/my-gw", json=GW).status_code == 200
    assert _conns(client)["my-gw"]["secret"]["configured"] is False  # type: ignore[index]


def test_model_list_from_the_endpoint(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(OpenAICompatProvider, "list_models", lambda self: ["a", "b"])
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert client.get("/api/v1/connections/openai/models").json() == {
        "models": ["a", "b"],
        "problem": "",
        "prices_fetched": 0,
    }


def test_model_list_problems_come_back_as_text(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = client.get("/api/v1/connections/openai/models").json()
    assert missing["models"] == [] and "OPENAI_API_KEY" in missing["problem"]

    def slow(self: OpenAICompatProvider) -> list[str]:
        raise RateLimitError("openai: đang bị giới hạn tốc độ", None)

    monkeypatch.setattr(OpenAICompatProvider, "list_models", slow)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    problem = client.get("/api/v1/connections/openai/models").json()["problem"]
    # The error's own words, never a Python class name (trial report 2026-12-18).
    assert problem == "openai: đang bị giới hạn tốc độ"
    assert client.get("/api/v1/connections/nope/models").status_code == 404
    assert client.get("/api/v1/connections/gemini/models").status_code == 409


def test_model_list_of_plan_agents(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ACPProvider, "list_models", lambda self: ["gemini-4-neon"])
    monkeypatch.setattr(CLIProvider, "list_models", lambda self: ["gpt-6-luna"])
    assert client.get("/api/v1/connections/agy/models").json()["models"] == ["gemini-4-neon"]
    assert client.get("/api/v1/connections/codex-cli/models").json()["models"] == ["gpt-6-luna"]


def test_model_list_from_a_wrong_base_url_is_text_not_a_crash(client: TestClient) -> None:
    def html(self: OpenAICompatProvider) -> list[str]:
        raise ProviderError("gw: not a model list; check base_url")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(OpenAICompatProvider, "list_models", html)
        keyless = {**GW, "requires_key": False}
        assert client.put("/api/v1/providers/my-gw", json=keyless).status_code == 200
        reply = client.get("/api/v1/connections/my-gw/models")
    assert reply.status_code == 200 and "base_url" in reply.json()["problem"]
