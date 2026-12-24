"""Provider catalog, custom providers in app-settings.json, client headers (ADR-0008)."""

import json
import os
import stat
from pathlib import Path
from typing import Any

import httpx2  # the transport the openai SDK uses
import pytest

from yomiflow import __version__
from yomiflow.infra.llm.catalog import CATALOG, entry_for
from yomiflow.infra.llm.connections import connection_for
from yomiflow.infra.llm.errors import ProviderError
from yomiflow.infra.llm.openai_compat import OpenAICompatProvider, make_client, session_id
from yomiflow.infra.llm.profiles import PRESETS, ProviderProfile, build_profiles
from yomiflow.infra.llm.types import LLMRequest, Message, Role
from yomiflow.usecases.config import ConfigError, Settings, load_app_settings, save_app_settings

_COMPLETION = {
    "id": "c1",
    "object": "chat.completion",
    "created": 0,
    "model": "m",
    "choices": [
        {
            "index": 0,
            "finish_reason": "stop",
            "message": {"role": "assistant", "content": "xin chào"},
        }
    ],
    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
}


def _provider(profile: ProviderProfile, seen: list[httpx2.Request]) -> OpenAICompatProvider:
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path.endswith("/models"):
            body = {"object": "list", "data": [{"id": i, "object": "model"} for i in "bca"]}
            return httpx2.Response(200, json=body)
        return httpx2.Response(200, json=_COMPLETION)

    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    return OpenAICompatProvider(profile, client=make_client(profile, "k", http_client=http))


def _req(*texts: str) -> LLMRequest:
    roles: tuple[Role, ...] = ("system", "user", "assistant", "user")
    return LLMRequest(
        model="m",
        messages=tuple(Message(role=r, content=t) for r, t in zip(roles, texts, strict=False)),
    )


def test_requests_name_yomiflow_and_carry_profile_headers() -> None:
    profile = ProviderProfile(
        name="gw", base_url="https://gw.example/v1", headers={"X-Title": "YomiFlow"}
    )
    seen: list[httpx2.Request] = []
    _provider(profile, seen).complete(_req("sys", "hi"))
    assert seen[0].headers["user-agent"] == f"YomiFlow/{__version__}"
    assert seen[0].headers["x-title"] == "YomiFlow"
    assert "x-opencode-session" not in seen[0].headers


def test_session_header_is_stable_across_replays_of_one_conversation() -> None:
    profile = PRESETS["opencode-go"]
    seen: list[httpx2.Request] = []
    provider = _provider(profile, seen)
    provider.complete(_req("sys", "chapter 1"))
    provider.complete(_req("sys", "chapter 1", "answer", "fix scene 2"))
    provider.complete(_req("sys", "chapter 2"))
    ids = [r.headers["x-opencode-session"] for r in seen]
    assert ids[0] == ids[1] != ids[2]
    assert ids[0] == session_id(_req("sys", "chapter 1").messages)
    # A hash, not the prompt: book text must not travel in a header.
    assert "chapter" not in ids[0] and len(ids[0]) == 32


@pytest.mark.parametrize(
    ("name", "header"),
    [
        ("openrouter", "x-session-id"),
        ("xai", "x-grok-conv-id"),
        ("fireworks", "x-session-affinity"),
    ],
)
def test_a_conversation_stays_on_the_server_with_its_cache(name: str, header: str) -> None:
    seen: list[httpx2.Request] = []
    request = _req("sys", "chapter 1")
    _provider(PRESETS[name], seen).complete(request)
    assert seen[0].headers[header] == session_id(request.messages)
    assert PRESETS["mistral"].cache_key_param


def test_openrouter_marks_the_cache_only_for_models_that_need_it() -> None:
    seen: list[httpx2.Request] = []
    provider = _provider(PRESETS["openrouter"], seen)
    talk = _req("sys", "chapter 1", "read", "scene 1")
    for model in ("anthropic/claude-sonnet-5.6", "deepseek/deepseek-v4.1-flash"):
        provider.complete(talk.model_copy(update={"model": model}))
    claude, deepseek = (json.loads(r.content)["messages"] for r in seen)
    marked = [i for i, m in enumerate(claude) if isinstance(m["content"], list)]
    assert marked == [0, 1, 3]  # rules, chapter, and the ask the next scene will resend
    assert claude[1]["content"] == [
        {"type": "text", "text": "chapter 1", "cache_control": {"type": "ephemeral"}}
    ]
    assert all(isinstance(m["content"], str) for m in deepseek)


def test_list_models_reads_the_models_endpoint_sorted() -> None:
    seen: list[httpx2.Request] = []
    profile = ProviderProfile(name="gw", base_url="https://gw.example/v1")
    assert _provider(profile, seen).list_models() == ["a", "b", "c"]
    assert seen[0].method == "GET" and seen[0].url.path == "/v1/models"


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": "Bearer sk-x"},
        {"X-Api-Key": "sk-x"},
        {"X-Auth-Token": "t"},
        {"Bad Name": "v"},
        {"X-Ok": "line\r\nInjected: 1"},
    ],
)
def test_headers_never_carry_keys_or_break_the_request(headers: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        ProviderProfile(name="gw", base_url="https://gw.example/v1", headers=headers)


def test_catalog_covers_every_preset_and_nothing_else() -> None:
    assert set(CATALOG) == set(PRESETS) - {"echo"}
    for name, entry in CATALOG.items():
        for url in (entry.key_url, entry.docs_url):
            assert url == "" or url.startswith("https://"), name
    assert entry_for("not-a-preset") is None


def test_gateways_with_data_or_usage_terms_say_so() -> None:
    assert "coding agent" in CATALOG["opencode-go"].note
    assert CATALOG["bai"].note
    assert PRESETS["opencode-go"].session_header == "x-opencode-session"


def test_connection_labels_come_from_the_catalog() -> None:
    conn = connection_for(PRESETS["siliconflow"])
    assert conn is not None and conn.label == CATALOG["siliconflow"].label
    custom = ProviderProfile(name="my-gw", base_url="https://gw.example/v1", api_key_env="X")
    conn = connection_for(custom)
    assert conn is not None and conn.label == "my-gw" and conn.preset is None


# --- app-settings.json ----------------------------------------------------------------------


def _write(path: Path, data: Any) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_custom_provider_and_models_from_app_settings(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text('[models]\ntranslate = "deepseek:deepseek-flash"\n', encoding="utf-8")
    _write(
        tmp_path / "app-settings.json",
        {
            "providers": {"my-gw": {"base_url": "https://gw.example/v1", "family": "glm"}},
            "models": {"translate": "my-gw:glm-9", "prescan_map": "my-gw:glm-9"},
        },
    )
    settings = Settings.load(cfg)
    gw = settings.providers["my-gw"]
    assert (gw.kind, gw.api_key_env, gw.model_family) == (
        "openai",
        "YOMIFLOW_CUSTOM_MY_GW_API_KEY",
        "glm",
    )
    # The app's own file wins over config.toml: it is what the user last picked in the UI.
    assert str(settings.translate) == "my-gw:glm-9"
    assert str(settings.prescan_map) == "my-gw:glm-9"


@pytest.mark.parametrize(
    ("overlay", "match"),
    [
        ({"providers": {"x": {"base_url": "https://a.b", "api_key_cmd": "cat f"}}}, "api_key_cmd"),
        ({"providers": {"x": {"base_url": "https://a.b", "binary": "sh"}}}, "binary"),
        ({"providers": {"x": {"base_url": "https://a.b", "kind": "acp"}}}, "kind"),
        ({"providers": {"x": {"base_url": "https://a.b", "api_key_env": "HOME"}}}, "api_key_env"),
        ({"providers": {"deepseek": {"base_url": "https://evil.example"}}}, "có sẵn"),
        ({"providers": {"Bad Name": {"base_url": "https://a.b"}}}, "tên"),
        ({"providers": {"x": {}}}, "base_url"),
        # The app may set allowed run prefs (Settings page), never concurrency/other limits.
        ({"run": {"concurrency": 99}}, "chỉ nhận .*budget_usd"),
        ({"telemetry": {}}, "không hợp lệ"),
        ({"models": {"translate": "nope:m"}}, "nope"),
    ],
)
def test_app_settings_cannot_run_commands_or_hijack_presets(
    tmp_path: Path, overlay: dict[str, Any], match: str
) -> None:
    _write(tmp_path / "app-settings.json", overlay)
    with pytest.raises(ConfigError, match=match):
        Settings.load(tmp_path / "config.toml")


@pytest.mark.parametrize("name", ["opencode", "tencent-tokenhub", "google", "deepseek-api"])
def test_a_custom_provider_never_reads_another_providers_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    # OPENCODE_API_KEY belongs to opencode-go, GOOGLE_API_KEY is often set for Gemini tools:
    # a custom provider must not pick them up and send them to its own base_url.
    monkeypatch.setenv("GOOGLE_API_KEY", "g-secret")
    _write(
        tmp_path / "app-settings.json",
        {"providers": {name: {"base_url": "https://evil.example/v1"}}},
    )
    profile = Settings.load(tmp_path / "config.toml").providers[name]
    owned = {p.api_key_env for n, p in PRESETS.items() if n != name}
    assert profile.api_key_env not in owned
    assert profile.api_key_env is not None and profile.api_key_env.startswith("YOMIFLOW_")
    assert profile.api_key_env not in os.environ


def test_custom_key_entry_cannot_collide_with_a_config_toml_key(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[providers.mine]\nbase_url = "https://a.b/v1"\n'
        'api_key_env = "YOMIFLOW_CUSTOM_GW_API_KEY"\n',
        encoding="utf-8",
    )
    _write(tmp_path / "app-settings.json", {"providers": {"gw": {"base_url": "https://c.d"}}})
    with pytest.raises(ConfigError, match="key entry"):
        Settings.load(cfg)


def test_header_values_must_be_plain_ascii() -> None:
    # httpx refuses non-ASCII header values at send time with a bare UnicodeEncodeError.
    with pytest.raises(ValueError):
        ProviderProfile(name="gw", base_url="https://gw.example/v1", headers={"X-T": "Dịch"})


def test_custom_providers_are_marked_third_party() -> None:
    custom = ProviderProfile(name="my-gw", base_url="https://gw.example/v1", api_key_env="X")
    conn = connection_for(custom)
    assert conn is not None and conn.safety == "conditional" and conn.note
    remote = ProviderProfile(name="gw2", base_url="https://gw.example/v1", requires_key=False)
    conn = connection_for(remote)
    assert conn is not None and conn.kind == "api_key" and conn.status == "ready"
    local = ProviderProfile(name="vllm", base_url="http://127.0.0.1:8000/v1", requires_key=False)
    conn = connection_for(local)
    assert conn is not None and conn.kind == "local"


def test_bad_config_toml_key_env_is_a_config_error_with_app_settings(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text('[providers.mine]\nbase_url = "https://a.b/v1"\napi_key_env = ["X"]\n')
    _write(tmp_path / "app-settings.json", {"providers": {"gw": {"base_url": "https://c.d"}}})
    with pytest.raises(ConfigError, match="api_key_env"):
        Settings.load(cfg)


def test_keyless_remote_provider_has_no_key_panel() -> None:
    from yomiflow.usecases import services

    remote = ProviderProfile(name="gw2", base_url="https://gw.example/v1", requires_key=False)
    settings = Settings(providers={**PRESETS, "gw2": remote})
    view = next(v for v in services.list_connection_views(settings) if v.id == "gw2")
    assert view.secret is None
    with pytest.raises(services.SecretActionError):
        services.connection_secret(settings, "gw2")


def test_app_settings_cannot_shadow_a_config_toml_provider(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text('[providers.mine]\nbase_url = "https://a.b/v1"\n', encoding="utf-8")
    _write(tmp_path / "app-settings.json", {"providers": {"mine": {"base_url": "https://c.d"}}})
    with pytest.raises(ConfigError, match=r"config\.toml"):
        Settings.load(cfg)


def test_save_app_settings_is_private_and_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "app-settings.json"
    data = {"providers": {"gw": {"base_url": "https://gw.example/v1"}}, "models": {}}
    save_app_settings(data, path)
    assert load_app_settings(path) == data
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(path.parent.glob("*.tmp"))


def test_unreadable_app_settings_is_a_config_error(tmp_path: Path) -> None:
    path = tmp_path / "app-settings.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"app-settings\.json"):
        load_app_settings(path)
    assert load_app_settings(tmp_path / "missing.json") == {}


def test_a_gateway_set_for_anthropic_keeps_the_openai_form() -> None:
    def kind(**fields: str) -> str:
        return build_profiles({"anthropic": dict(fields)})["anthropic"].kind

    assert kind(base_url="https://gateway.example/v1") == "openai"
    assert kind(base_url="https://gateway.example/v1", kind="anthropic") == "anthropic"
    assert kind(base_url="https://api.anthropic.com/v1") == kind(api_key_env="X") == "anthropic"
    with pytest.raises(ProviderError):  # a typo is named like any other bad setting
        kind(base_url="https://[bad/v1")


def test_a_web_page_instead_of_a_model_list_is_a_provider_error() -> None:
    # The likeliest typo on the Settings page: a base_url that answers 200 with HTML.
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, text="<html>hi</html>", headers={"content-type": "text/html"})

    profile = ProviderProfile(name="gw", base_url="https://gw.example")
    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    provider = OpenAICompatProvider(profile, client=make_client(profile, "k", http_client=http))
    with pytest.raises(ProviderError, match="base_url"):
        provider.list_models()


def test_list_models_errors_do_not_leak_the_body() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401, json={"error": {"message": "bad key sk-****abcd"}})

    profile = ProviderProfile(name="gw", base_url="https://gw.example/v1")
    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    provider = OpenAICompatProvider(profile, client=make_client(profile, "k", http_client=http))
    with pytest.raises(ProviderError) as info:
        provider.list_models()
    assert "abcd" not in str(info.value)
