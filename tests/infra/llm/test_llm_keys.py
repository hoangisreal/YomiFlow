"""Key sources, redaction, env scrubbing, provider profiles and config.toml (offline)."""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from openai.types.chat import ChatCompletion

from yomiflow.infra.llm import keys
from yomiflow.infra.llm.base import make_provider, model_family
from yomiflow.infra.llm.errors import (
    AccountError,
    BudgetExceededError,
    MissingAPIKeyError,
    ProviderError,
    RateLimitError,
)
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.openai_compat import OpenAICompatProvider
from yomiflow.infra.llm.pricing import Budget, price_for
from yomiflow.infra.llm.profiles import PRESETS, build_profiles
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest, Message
from yomiflow.infra.secrets.store import SecretStoreError, SessionStore
from yomiflow.interfaces import cli
from yomiflow.usecases.config import ConfigError, ModelChoice, Settings

SECRET = "sk-test-0123456789abcdef"
REQ = LLMRequest(model="m1", messages=(Message(role="user", content="Hi"),), json_mode=True)


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No real .env/config from the developer's machine leaks into these tests."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("YOMIFLOW_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    for name in ("YF_TEST_KEY", "DEEPSEEK_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    keys.reset_for_tests()
    yield
    keys.reset_for_tests()


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


# ------------------------------------------------------------------ .env and key sources
def test_parse_dotenv_forms() -> None:
    text = (
        "# comment\nexport A_KEY=one\nB_KEY = 'two words'\nC_KEY=\"three\"\n"
        "D_KEY=four # trailing\nnot a line\n1BAD=x\nE_KEY=$A_KEY\n"
        'F_KEY="five" # prod\nG_KEY=six\t# tab comment\nexport\tH_KEY=seven\n'
        "I_KEY=a#b\n"
    )
    assert keys.parse_dotenv(text) == {
        "A_KEY": "one",
        "B_KEY": "two words",
        "C_KEY": "three",
        "D_KEY": "four",
        "E_KEY": "$A_KEY",  # no expansion: a .env must not read other secrets
        "F_KEY": "five",
        "G_KEY": "six",
        "H_KEY": "seven",
        "I_KEY": "a#b",  # '#' inside a value is not a comment
    }


def test_key_order_env_then_cmd_then_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text(f"YF_TEST_KEY={SECRET}-dotenv\n")
    (tmp_path / ".env").chmod(0o600)
    assert keys.resolve_key("YF_TEST_KEY", who="t") == f"{SECRET}-dotenv"
    # .env values stay out of os.environ, so child processes never inherit them.
    assert "YF_TEST_KEY" not in os.environ
    cmd = _py(f"print('{SECRET}-cmd')")
    assert keys.resolve_key("YF_TEST_KEY", cmd, who="t") == f"{SECRET}-cmd"
    monkeypatch.setenv("YF_TEST_KEY", f"{SECRET}-env")
    assert keys.resolve_key("YF_TEST_KEY", cmd, who="t") == f"{SECRET}-env"


def test_secret_store_sits_between_key_cmd_and_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text(f"YF_TEST_KEY={SECRET}-dotenv\n")
    store = SessionStore()
    store.set("YF_TEST_KEY", f"{SECRET}-store")
    keys.set_secret_store(store)
    assert keys.key_source("YF_TEST_KEY", None) == "session YF_TEST_KEY"
    assert keys.resolve_key("YF_TEST_KEY", who="t") == f"{SECRET}-store"
    assert keys.redact(f"x {SECRET}-store") == "x ***"  # store values are redacted too
    cmd = _py(f"print('{SECRET}-cmd')")
    assert keys.resolve_key("YF_TEST_KEY", cmd, who="t") == f"{SECRET}-cmd"
    monkeypatch.setenv("YF_TEST_KEY", f"{SECRET}-env")
    assert keys.resolve_key("YF_TEST_KEY", cmd, who="t") == f"{SECRET}-env"
    monkeypatch.delenv("YF_TEST_KEY")
    store.delete("YF_TEST_KEY")
    assert keys.resolve_key("YF_TEST_KEY", who="t") == f"{SECRET}-dotenv"
    keys.set_secret_store(None)
    assert keys.key_source("YF_TEST_KEY", None) == ".env YF_TEST_KEY"


class _LockedStore(SessionStore):
    backend = "keyring"

    def get(self, name: str) -> str | None:
        raise SecretStoreError("keyring read failed (KeyringLocked)")


def test_failing_secret_store_is_reported_not_skipped_silently(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    keys.set_secret_store(_LockedStore())
    assert keys.key_source("YF_TEST_KEY", None) == "keyring unavailable"
    with pytest.raises(MissingAPIKeyError, match="KeyringLocked"):
        keys.resolve_key("YF_TEST_KEY", who="t")
    # A .env key still works, with a warning that the store could not be read.
    (tmp_path / ".env").write_text(f"YF_TEST_KEY={SECRET}-dotenv\n")
    keys.load_dotenv([tmp_path / ".env"])
    # key_source names the source resolve_key really uses.
    assert keys.key_source("YF_TEST_KEY", None) == ".env YF_TEST_KEY (keyring unavailable)"
    with caplog.at_level(logging.WARNING):
        assert keys.resolve_key("YF_TEST_KEY", who="t") == f"{SECRET}-dotenv"
    assert "KeyringLocked" in caplog.text


def test_a_dotenv_saved_with_a_bom_keeps_its_first_key(tmp_path: Path) -> None:
    # Notepad saves UTF-8 with a BOM, which glued itself to the first name.
    env = tmp_path / ".env"
    env.write_bytes(f"YF_TEST_KEY={SECRET}-bom\r\nOTHER_KEY=x\r\n".encode("utf-8-sig"))
    keys.load_dotenv([env])
    assert keys.resolve_key("YF_TEST_KEY", who="t") == f"{SECRET}-bom"


def test_user_config_dotenv_is_read_after_project_one(tmp_path: Path) -> None:
    user_env = tmp_path / "xdg" / "yomiflow" / ".env"
    user_env.parent.mkdir(parents=True)
    user_env.write_text(f"YF_TEST_KEY={SECRET}-user\nOTHER_KEY=u\n")
    (tmp_path / ".env").write_text("OTHER_KEY=project\n")
    assert keys.resolve_key("YF_TEST_KEY", who="t") == f"{SECRET}-user"
    assert keys.resolve_key("OTHER_KEY", who="t") == "project"


def test_missing_key_and_failing_cmd_never_show_values() -> None:
    with pytest.raises(MissingAPIKeyError, match="YF_TEST_KEY") as exc:
        keys.resolve_key("YF_TEST_KEY", who="t")
    assert "api_key_cmd" in str(exc.value)
    noisy = _py(f"import sys; print('{SECRET}', file=sys.stderr); sys.exit(3)")
    with pytest.raises(MissingAPIKeyError, match="mã thoát 3") as exc:
        keys.resolve_key("YF_TEST_KEY", noisy, who="t")
    assert SECRET not in str(exc.value)
    with pytest.raises(MissingAPIKeyError, match="không in ra gì"):
        keys.resolve_key(None, _py("pass"), who="t")
    with pytest.raises(MissingAPIKeyError, match="không chạy được"):
        keys.resolve_key(None, ["/nonexistent/yomiflow-key-helper"], who="t")


def test_shared_dotenv_warns(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    if os.name != "posix":
        pytest.skip("POSIX permissions")
    env = tmp_path / ".env"
    env.write_text(f"YF_TEST_KEY={SECRET}\n")
    env.chmod(0o644)
    with caplog.at_level(logging.WARNING):
        keys.load_dotenv([env])
    assert "chmod 600" in caplog.text
    assert SECRET not in caplog.text


def test_redaction_covers_messages_args_and_tracebacks() -> None:
    keys.register_secret(SECRET)
    keys.register_secret("short")  # too short to redact safely
    record = logging.LogRecord("x", logging.ERROR, __file__, 1, "key %s used", (SECRET,), None)
    try:
        raise RuntimeError(f"boom {SECRET}")
    except RuntimeError:
        record.exc_info = sys.exc_info()
    assert keys.RedactingFilter().filter(record)
    assert record.getMessage() == "key *** used"
    assert record.exc_text is not None
    assert SECRET not in record.exc_text
    assert "***" in record.exc_text
    assert keys.redact("short words") == "short words"


def test_scrubbed_env_drops_credentials() -> None:
    keys.register_secret(SECRET)
    env = {
        "PATH": "/bin",
        "LANG": "C",
        "DEEPSEEK_API_KEY": "x",
        "DEEPSEEK_API_KEY_PROD": "x",
        "GEMINI_APIKEY": "x",
        "GH_TOKEN": "y",
        "MY_LLM": SECRET,  # custom name, caught by its value
        "OTHER": "z",
    }
    assert keys.scrubbed_env(env, extra_names={"OTHER"}) == {"PATH": "/bin", "LANG": "C"}


def test_key_cmd_runs_once_per_process(tmp_path: Path) -> None:
    counter = tmp_path / "n"
    cmd = _py(
        f"import pathlib; p = pathlib.Path({str(counter)!r}); "
        f"p.write_text(p.read_text() + 'x' if p.exists() else 'x'); print('{SECRET}')"
    )
    assert keys.resolve_key(None, cmd, who="t") == SECRET
    assert keys.resolve_key(None, cmd, who="t") == SECRET
    assert counter.read_text() == "x"


# ------------------------------------------------------------------ profiles
def test_profiles_merge_presets_and_reject_keys_in_config() -> None:
    profiles = build_profiles(
        {
            "deepseek": {"api_key_cmd": ["pass", "show", "deepseek"]},
            "myhost": {
                "base_url": "https://llm.example/v1",
                "api_key_env": "MYHOST_API_KEY",
                "prices": {"m1": {"input": 1.0, "output": 2.0}},
            },
        }
    )
    assert profiles["deepseek"].base_url == "https://api.deepseek.com"
    assert profiles["deepseek"].api_key_cmd == ["pass", "show", "deepseek"]
    assert profiles["myhost"].prices["m1"].output == 2.0
    with pytest.raises(ProviderError, match="api_key"):
        build_profiles({"bad": {"base_url": "https://x.example/v1", "api_key": SECRET}})
    with pytest.raises(ProviderError, match="base_url"):
        build_profiles({"bad": {"base_url": "ftp://x.example"}})


def test_keys_only_travel_over_https_or_loopback() -> None:
    remote = build_profiles({"p": {"base_url": "http://llm.example/v1", "api_key_env": "K"}})
    with pytest.raises(ProviderError, match="http thường"):
        remote["p"].check_transport()
    local = build_profiles({"p": {"base_url": "http://127.0.0.1:8080/v1", "api_key_env": "K"}})
    local["p"].check_transport()
    PRESETS["ollama"].check_transport()  # keyless local server


def test_local_provider_needs_no_key() -> None:
    provider = make_provider("ollama")
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.name == "ollama"


def test_unknown_provider_lists_known_ones() -> None:
    with pytest.raises(ProviderError, match="openrouter"):
        make_provider("nope")


def test_model_family_uses_router_prefix() -> None:
    assert model_family("openrouter", "deepseek/deepseek-chat", None) == "deepseek"
    assert model_family("together", "deepseek-ai/DeepSeek-V3", None) == "deepseek"
    assert model_family("gemini", "gemini-3.8-flash", None) == "gemini"
    assert model_family("xai", "grok-5", None) == "grok"
    # Router prefixes map onto preset families, so a Gemini fallback is not the "same" family.
    assert model_family("openrouter", "google/gemini-3.8-flash", None) == "gemini"
    assert model_family("openrouter", "x-ai/grok-5", None) == "grok"
    assert model_family("openrouter", "moonshotai/kimi-k3", None) == "kimi"
    assert model_family("openrouter", "z-ai/glm-5", None) == "glm"


def test_auth_errors_carry_no_vendor_message() -> None:
    import httpx
    import openai

    req = httpx.Request("POST", "https://api.example/v1/chat/completions")
    response: Any = httpx.Response(401, request=req)
    exc = openai.AuthenticationError(
        "Incorrect API key provided: ****cdef",
        response=response,
        body=None,
    )

    class _Raises:
        chat = completions = None

        def create(self, **kwargs: Any) -> None:
            raise exc

    fake = _Raises()
    fake.chat = fake  # type: ignore[assignment]
    fake.completions = fake  # type: ignore[assignment]
    with pytest.raises(ProviderError) as info:
        OpenAICompatProvider(PRESETS["openai"], client=fake).complete(REQ)
    assert info.value.__cause__ is None and info.value.__suppress_context__
    assert "cdef" not in str(info.value)


def _raising(exc: Exception) -> Any:
    class _Raises:
        def __init__(self) -> None:
            self.chat = self
            self.completions = self

        def create(self, **kwargs: Any) -> None:
            raise exc

    return _Raises()


def _rate_limit(body: dict[str, Any] | None) -> Exception:
    import httpx
    import openai

    req = httpx.Request("POST", "https://api.example/v1/chat/completions")
    response: Any = httpx.Response(429, request=req, headers={"retry-after": "3"})
    return openai.RateLimitError("You exceeded your current quota", response=response, body=body)


@pytest.mark.parametrize("field", ["code", "type"])
def test_out_of_credit_429_is_an_account_error_not_a_rate_limit(field: str) -> None:
    # OpenAI answers an empty balance with 429 insufficient_quota, not 402: retrying cannot help.
    fake = _raising(_rate_limit({"message": "quota ****cdef", field: "insufficient_quota"}))
    with pytest.raises(AccountError) as info:
        OpenAICompatProvider(PRESETS["openai"], client=fake).complete(REQ)
    assert info.value.status == 402
    assert info.value.__cause__ is None and info.value.__suppress_context__
    assert "cdef" not in str(info.value)


def test_plain_429_stays_a_retryable_rate_limit() -> None:
    fake = _raising(_rate_limit({"message": "slow down", "code": "rate_limit_exceeded"}))
    with pytest.raises(RateLimitError) as info:
        OpenAICompatProvider(PRESETS["openai"], client=fake).complete(REQ)
    assert info.value.retry_after == 3.0
    with pytest.raises(RateLimitError):
        OpenAICompatProvider(PRESETS["openai"], client=_raising(_rate_limit(None))).complete(REQ)


# ------------------------------------------------------------------ generic adapter
class _Fake:
    def __init__(self, resp: ChatCompletion) -> None:
        self.resp = resp
        self.kwargs: dict[str, Any] = {}
        self.chat = self
        self.completions = self

    def create(self, **kwargs: Any) -> ChatCompletion:
        self.kwargs = kwargs
        return self.resp


def _resp(usage: dict[str, Any]) -> ChatCompletion:
    return ChatCompletion.model_validate(
        {
            "id": "x",
            "object": "chat.completion",
            "created": 0,
            "model": "m1",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "ok"},
                }
            ],
            "usage": usage,
        }
    )


def test_generic_adapter_reads_standard_cache_fields_and_sends_no_vendor_extras() -> None:
    fake = _Fake(
        _resp(
            {
                "prompt_tokens": 100,
                "completion_tokens": 5,
                "total_tokens": 105,
                "prompt_tokens_details": {"cached_tokens": 60},
            }
        )
    )
    result = OpenAICompatProvider(PRESETS["together"], client=fake).complete(REQ)
    assert (result.usage.cache_hit_tokens, result.usage.cache_miss_tokens) == (60, 40)
    assert "extra_body" not in fake.kwargs
    assert fake.kwargs["response_format"] == {"type": "json_object"}


def test_openai_sends_prompt_cache_key_and_deepseek_does_not() -> None:
    fake_oai = _Fake(_resp({"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11}))
    OpenAICompatProvider(PRESETS["openai"], client=fake_oai).complete(REQ)
    assert isinstance(fake_oai.kwargs.get("prompt_cache_key"), str)
    assert len(fake_oai.kwargs["prompt_cache_key"]) >= 8

    fake_ds = _Fake(_resp({"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11}))
    OpenAICompatProvider(PRESETS["deepseek"], client=fake_ds).complete(REQ)
    assert "prompt_cache_key" not in fake_ds.kwargs


def test_top_level_cached_tokens_and_json_mode_off() -> None:
    usage = {"prompt_tokens": 50, "completion_tokens": 1, "total_tokens": 51, "cached_tokens": 20}
    fake = _Fake(_resp(usage))
    result = OpenAICompatProvider(PRESETS["anthropic"], client=fake).complete(REQ)
    assert result.usage.cache_hit_tokens == 20
    assert "response_format" not in fake.kwargs  # Anthropic rejects json_object


def test_effort_style_thinking() -> None:
    fake = _Fake(_resp({"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}))
    req = REQ.model_copy(update={"thinking": "high"})
    OpenAICompatProvider(PRESETS["openai"], client=fake).complete(req)
    assert fake.kwargs["reasoning_effort"] == "high"


def test_openai_reasoning_models_get_max_completion_tokens_and_no_temperature() -> None:
    # o-series/gpt-5 answer 400 to max_tokens and to any temperature but 1 (2026-12-13 audit).
    req = REQ.model_copy(update={"model": "gpt-5", "temperature": 0.2, "max_output_tokens": 900})
    fake = _Fake(_resp({"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}))
    provider = OpenAICompatProvider(PRESETS["openai"], client=fake)
    LLMRunner(provider).complete(req, purpose="t")
    assert fake.kwargs["max_completion_tokens"] == 900
    assert "max_tokens" not in fake.kwargs and "temperature" not in fake.kwargs
    # Other OpenAI-compatible vendors keep the classic parameters.
    other = _Fake(_resp({"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}))
    LLMRunner(OpenAICompatProvider(PRESETS["deepseek"], client=other)).complete(req, purpose="t")
    assert other.kwargs["max_tokens"] == 900 and other.kwargs["temperature"] == 0.2
    assert "max_completion_tokens" not in other.kwargs


# ------------------------------------------------------------------ prices and budget
def test_profile_prices_feed_the_budget() -> None:
    profiles = build_profiles(
        {"p": {"base_url": "https://x.example/v1", "prices": {"m1": {"input": 1e6, "output": 0}}}}
    )
    price = price_for("m1", extra=profiles["p"].prices)
    assert price is not None
    assert price.input_hit == price.input_miss  # no cached price declared
    mock = MockProvider(["a", "b"])
    mock.prices = profiles["p"].prices  # type: ignore[attr-defined]
    big = REQ.model_copy(update={"messages": (Message(role="user", content="x" * 60),)})
    # 20 tokens at 1 USD/token exceeds 5 USD: refused before anything is sent.
    with pytest.raises(BudgetExceededError):
        LLMRunner(mock, budget=Budget(5.0)).complete(big, purpose="t")
    assert mock.calls == []
    unpriced = MockProvider(["a"])
    LLMRunner(unpriced, budget=Budget(5.0)).complete(big, purpose="t")  # counts as 0 USD


def test_a_batch_discount_left_in_the_config_is_still_read() -> None:
    # Nothing uses it any more, but unknown fields are refused: the whole config would not open.
    price = {"input": 1, "output": 2, "batch_discount": 0.5}
    profiles = build_profiles({"p": {"base_url": "https://x.example/v1", "prices": {"m1": price}}})
    assert price_for("m1", extra=profiles["p"].prices) is not None


def test_unpriced_model_warns_once(caplog: pytest.LogCaptureFixture) -> None:
    mock = MockProvider(["a", "b"])
    mock.name = "custom"
    runner = LLMRunner(mock, budget=Budget(5.0))
    with caplog.at_level(logging.WARNING):
        runner.complete(REQ, purpose="t")
        runner.complete(REQ, purpose="t")
    assert caplog.text.count("không có giá") == 1


# ------------------------------------------------------------------ config.toml + CLI
def test_config_models_runs_and_errors(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[models]\ntranslate = "openrouter:deepseek/deepseek-chat"\nfallback = "none"\n'
        "[run]\nbudget_usd = 2.5\n"
    )
    settings = Settings.load(cfg)
    assert settings.translate == ModelChoice(provider="openrouter", model="deepseek/deepseek-chat")
    assert settings.fallback is None
    assert settings.budget_usd == 2.5
    assert Settings.load(tmp_path / "missing.toml").translate.provider == "deepseek"
    for bad in (
        '[models]\ntranslate = "typo:m"\n',
        "[secrets]\nx = 1\n",
        '[models]\nwhatever = "deepseek:x"\n',
        "[run]\nbudget = 1\n",
        "[run]\nconcurrency = 0\n",
        "not toml [",
    ):
        cfg.write_text(bad)
        with pytest.raises(ConfigError):
            Settings.load(cfg)


def test_free_tier_is_refused_for_phase2(tmp_path: Path) -> None:
    from yomiflow.usecases import services

    settings = Settings(
        data_dir=tmp_path / "d",
        translate=ModelChoice.parse("openrouter:deepseek/deepseek-chat:free"),
    )
    settings.ensure_dirs()
    with pytest.raises(ProviderError, match="miễn phí"):
        services.translator(settings, 1)
    fb_free = settings.model_copy(
        update={
            "translate": ModelChoice.parse("deepseek:deepseek-flash"),
            "fallback": ModelChoice.parse("openrouter:google/gemma:free"),
        }
    )
    with pytest.raises(ProviderError, match="miễn phí"):
        services.translator(fb_free, 1)


def test_cli_providers_shows_sources_not_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", SECRET)
    (tmp_path / ".env").write_text(f"DEEPSEEK_API_KEY={SECRET}x\n")
    rc = cli.main(["--data-dir", str(tmp_path / "d"), "providers"])
    out = capsys.readouterr().out
    assert rc == 0
    assert SECRET not in out
    assert "env OPENROUTER_API_KEY" in out
    assert ".env DEEPSEEK_API_KEY" in out
    assert "not needed" in out  # ollama


def test_cli_bad_config_and_lan_serve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text('[models]\ntranslate = "typo:m"\n')
    assert cli.main(["--config", str(cfg), "providers"]) == 2
    assert "lỗi cấu hình" in capsys.readouterr().err
    # A mistyped --config is refused, not run silently on the defaults (a paid model).
    assert cli.main(["--config", str(tmp_path / "typo.toml"), "providers"]) == 2
    assert "typo.toml: không tìm thấy" in capsys.readouterr().err
    monkeypatch.setenv("YOMIFLOW_CONFIG", str(tmp_path / "typo-env.toml"))
    assert cli.main(["providers"]) == 0  # the app may create it later: warn, do not stop
    assert "YOMIFLOW_CONFIG" in capsys.readouterr().err
    monkeypatch.delenv("YOMIFLOW_CONFIG")
    for host in ("192.168.1.5", "0.0.0.0"):
        rc = cli.main(["--data-dir", str(tmp_path / "d"), "serve", "--host", host])
        assert rc == 2
        assert "loopback" in capsys.readouterr().err


def test_cli_missing_key_is_a_clean_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The provider is built (and the key resolved) before any request, so nothing is sent.
    argv = ["--data-dir", str(tmp_path / "d"), "--model", "openrouter:vendor/m", "translate", "1"]
    assert cli.main([*argv, "--yes"]) == 6  # ExitCode.AUTH
    err = capsys.readouterr().err
    assert "chưa có khóa API cho openrouter" in err
    assert "OPENROUTER_API_KEY" in err


def test_truncated_calls_are_billed_and_recorded() -> None:
    from yomiflow.infra.llm.errors import TruncatedError
    from yomiflow.infra.llm.types import Usage

    usage = Usage(input_tokens=1000, cache_miss_tokens=1000, output_tokens=16000)
    rows: list[tuple[str, float, str | None]] = []
    runner = LLMRunner(
        MockProvider([TruncatedError("cut", usage)]),
        budget=Budget(10.0),
        recorder=lambda call: rows.append((call.purpose, call.cost_usd, call.error)),
    )
    req = REQ.model_copy(update={"model": "deepseek-flash"})
    with pytest.raises(TruncatedError):
        runner.complete(req, purpose="p")
    assert runner.budget.spent_usd > 0
    assert [(p, e) for p, _, e in rows] == [("p", "TruncatedError")]
    assert rows[0][1] == pytest.approx(runner.budget.spent_usd)


def test_run_section_tunes_thinking_temperature_caps_and_output(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[run]\nthinking = "low"\ntemperature = 0.7\nsession_token_cap = 8000\n'
        "max_output_tokens = 12000\n"
    )
    settings = Settings.load(cfg)
    assert (settings.thinking, settings.temperature) == ("low", 0.7)
    assert (settings.session_token_cap, settings.max_output_tokens) == (8000, 12000)
    # defaults match what was hard-coded before
    default = Settings()
    assert (default.thinking, default.temperature, default.max_output_tokens) == ("off", 1.0, 16000)
    for bad in (
        '[run]\nthinking = "most"\n',
        "[run]\ntemperature = 3\n",
        "[run]\nmax_output_tokens = 10\n",
        "[run]\nsession_token_cap = 100\n",
    ):
        cfg.write_text(bad)
        with pytest.raises(ConfigError):
            Settings.load(cfg)


def test_translator_sends_the_configured_run_parameters(tmp_path: Path) -> None:
    from support.yf_helpers import fixture_volume, translator_responder

    from yomiflow.engines.translate.engine import Translator
    from yomiflow.infra.llm.mock import MockProvider
    from yomiflow.infra.llm.runtime import LLMRunner

    db, _conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    Translator(
        db,
        runner=LLMRunner(mock),
        model="m",
        thinking="low",
        temperature=0.3,
        max_output_tokens=9000,
    ).translate_volume(vol)
    assert {(c.thinking, c.temperature, c.max_output_tokens) for c in mock.calls} == {
        ("low", 0.3, 9000)
    }


@pytest.mark.parametrize(
    ("cmd", "argv"),
    [
        (r"C:\tools\pass.exe show ds", [r"C:\tools\pass.exe", "show", "ds"]),
        (
            r'"C:\Program Files\pass\pass.exe" show ds',
            [r"C:\Program Files\pass\pass.exe", "show", "ds"],
        ),
        (r"op read 'op://vault/item key'", ["op", "read", "op://vault/item key"]),
    ],
)
def test_key_cmd_keeps_windows_paths(cmd: str, argv: list[str]) -> None:
    # POSIX shlex eats the backslashes of an unquoted Windows path (C:toolspass.exe).
    assert keys.split_cmd(cmd, windows=True) == argv


def test_key_cmd_splits_posix_quoting_elsewhere() -> None:
    assert keys.split_cmd(r"pass show a\ b", windows=False) == ["pass", "show", "a b"]


def test_missing_key_names_the_secrets_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("YF_TEST_NO_KEY", raising=False)
    monkeypatch.setattr(keys, "_from_store", lambda _env: ("", ""))
    monkeypatch.setattr(keys, "load_dotenv", lambda: None)
    with pytest.raises(MissingAPIKeyError) as exc:
        keys.resolve_key("YF_TEST_NO_KEY", who="t")
    assert "yomiflow secrets set YF_TEST_NO_KEY" in str(exc.value)
