"""What an older version's "Sign in with ChatGPT" left behind: settings and saved tokens."""

from __future__ import annotations

from pathlib import Path

import pytest

from yomiflow.infra.llm import keys
from yomiflow.infra.llm.errors import ProviderError
from yomiflow.infra.llm.profiles import get_profile
from yomiflow.infra.secrets.store import SecretStoreError, SessionStore
from yomiflow.interfaces import cli
from yomiflow.shared.errors import code_of
from yomiflow.usecases import services
from yomiflow.usecases.config import ConfigError, Settings


def _settings(**models: object) -> Settings:
    return Settings.from_config({"models": models})


def test_settings_that_name_it_still_open_and_say_what_to_choose() -> None:
    settings = _settings(translate="chatgpt:gpt-5")  # a refused file would keep the app closed
    row = services.stage_readiness(settings, ("translate",))[0]
    assert row.status == "removed"
    with pytest.raises(services.ModelNotReadyError, match="Codex CLI") as err:
        services.require_ready(settings, ("translate",))
    assert code_of(err.value) == ("ai_provider_removed", {"models": "chatgpt:gpt-5"})
    with pytest.raises(ProviderError, match="Codex CLI"):
        get_profile("chatgpt", settings.providers)


def test_a_typo_is_still_refused() -> None:
    with pytest.raises(ConfigError, match="chatgtp"):
        _settings(translate="chatgtp:gpt-5")


def test_spare_models_on_it_are_left_out() -> None:
    settings = _settings(
        translate=["deepseek:deepseek-flash", "chatgpt:gpt-5", "gemini:gemini-flash"],
        fallback="chatgpt:gpt-5",
    )
    assert [str(c) for c in settings.translate_chain] == ["gemini:gemini-flash"]
    assert settings.fallback is None


def test_a_table_that_tuned_the_preset_is_ignored() -> None:
    settings = Settings.from_config({"providers": {"chatgpt": {"max_parallel": 1}}})
    assert "chatgpt" not in settings.providers
    own = {"kind": "openai", "base_url": "https://x.example/v1", "api_key_env": "X_KEY"}
    settings = Settings.from_config(
        {"providers": {"chatgpt": own}, "models": {"translate": "chatgpt:m", "fallback": "none"}}
    )
    assert services.stage_readiness(settings, ("translate",))[0].status == "missing_key"


def test_the_providers_command_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[models]\ntranslate = "chatgpt:gpt-5"\n', encoding="utf-8")
    monkeypatch.setenv("YOMIFLOW_CONFIG", str(config))
    assert cli.main(["--data-dir", str(tmp_path / "d"), "providers"]) == 0
    assert "chatgpt:gpt-5 (kết nối đã gỡ" in capsys.readouterr().out


class _Keyring(SessionStore):
    backend = "keyring"
    broken = False

    def delete(self, name: str) -> None:
        if self.broken:
            raise SecretStoreError("locked")
        super().delete(name)


def _signed_in() -> _Keyring:
    store = _Keyring()
    for name in ("SIWC_TOKENS", "SIWC_CLIENT", "DEEPSEEK_API_KEY"):
        store.set(name, "value-123456")
    return store


def test_saved_tokens_are_deleted_once_and_nothing_else() -> None:
    marker = services.secrets_dir() / "chatgpt-host.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{}", encoding="utf-8")
    store = _signed_in()
    store.broken = True
    services.use_secret_store(store)
    assert marker.exists() and keys.secret_store() is store  # tried again at the next start
    store.broken = False
    services.use_secret_store(store)
    assert not marker.exists()
    assert store.get("SIWC_TOKENS") is None and store.get("SIWC_CLIENT") is None
    assert store.get("DEEPSEEK_API_KEY") == "value-123456"


def test_tokens_in_another_store_are_found_when_it_is_back() -> None:
    marker = services.secret_store.secrets_dir() / services.secret_store.OLD_SIGN_IN_FILE
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{}", encoding="utf-8")
    services.use_secret_store(_Keyring())  # the user moved to a new, empty store
    assert marker.exists()
    before = _signed_in()
    services.use_secret_store(before)
    assert not marker.exists() and before.get("SIWC_TOKENS") is None


def test_a_store_without_a_sign_in_is_not_asked() -> None:
    store = _signed_in()
    services.use_secret_store(store)
    assert store.get("SIWC_TOKENS") is not None
