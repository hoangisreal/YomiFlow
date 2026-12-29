"""Provider profiles: where to send requests, where the key comes from, what it costs.

Every OpenAI-compatible API is one profile over the same adapter, so switching vendors is a
config change. Presets were checked on the vendors' docs on 2026-12-06 and 2026-12-12
(ADR-0008); labels and key links for the UI live in ``llm/catalog.py``;
``[providers.<name>]`` in config.toml adds a provider or overrides fields of a preset.
"""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Iterable
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from yomiflow.infra.llm.errors import ProviderError
from yomiflow.shared.errors import coded

Kind = Literal["openai", "gemini", "anthropic", "echo", "cli", "acp"]
# Kinds that spend a subscription plan's quota rather than money (ADR-0009).
PLAN_KINDS = frozenset({"cli", "acp"})
# Presets an older version had. Settings that name one still load, so the app opens and can say
# what to choose instead; the name is never given to another provider.
REMOVED_PROVIDERS = frozenset({"chatgpt"})
# Vendor CLIs signed in to a subscription plan (llm/cli.py).
# agy runs over ACP (kind="acp"); its command line was removed 2026-12-09 (ADR-0009).
CliTool = Literal["codex", "claude"]
# How a vendor switches reasoning: DeepSeek's extra_body flag, OpenAI's reasoning_effort,
# OpenRouter's unified reasoning parameter, or none.
ThinkingStyle = Literal["deepseek", "effort", "openrouter", "none"]

LOOPBACK_NAMES = frozenset({"localhost", "localhost.localdomain"})


class ModelPrice(BaseModel):
    """USD per 1M tokens; ``cached_input`` defaults to ``input`` (no cache discount known)."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cached_input: float | None = Field(default=None, ge=0)
    cache_write: float | None = Field(default=None, ge=0)
    # Without effect; still read, so that a config.toml naming it opens.
    batch_discount: float | None = Field(default=None, ge=0, le=1)


# Effort levels from least to most reasoning; "none" is handled separately (it disables).
_EFFORT_ORDER = ("minimal", "low", "medium", "high", "xhigh", "max")


# DeepSeek itself turns "medium" into "high" (api-docs.deepseek.com, read 2026-12-26).
DEEPSEEK_EFFORTS = ("low", "high", "max")


def nearest_effort(level: str, supported: Iterable[str]) -> str | None:
    """``level`` if a model takes it, else the next lower one it takes, else its lowest.

    Down, not up: nobody pays for more reasoning than they chose. None: no known level at all."""
    offered = set(supported)
    known = [e for e in _EFFORT_ORDER if e in offered]
    lower = [e for e in known if _EFFORT_ORDER.index(e) <= _EFFORT_ORDER.index(level)]
    return lower[-1] if lower else known[0] if known else None


class ModelReasoning(BaseModel):
    """Reasoning control advertised by a gateway's ``GET /models`` (OpenRouter).

    Some models reject disabling reasoning completely; for those, the lowest advertised effort
    is the closest safe "off". Missing metadata means the caller must fall back conservatively.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)
    mandatory: bool
    supported_efforts: tuple[str, ...] = ()

    def effort(self, level: str) -> str:
        """What to send for ``level``: a model that says nothing takes the usual ones."""
        return nearest_effort(level, self.supported_efforts) or level


class ModelCaps(BaseModel):
    """What a model accepts, so the engine adapts instead of failing (ADR-0008).

    ``json_mode`` means a native ``response_format``; without it adapters ask for JSON in the
    prompt. ``prompt_cache``/``reasoning`` only inform model choice for now.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    temperature: bool = True
    max_output_tokens: bool = True
    json_mode: bool = True
    prompt_cache: bool = False
    reasoning: bool = False


_CAP_NAMES = frozenset(ModelCaps.model_fields)


class ProviderProfile(BaseModel):
    # extra="forbid" also rejects an ``api_key = "..."`` line: keys never live in config files.
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    kind: Kind = "openai"
    base_url: str | None = None
    api_key_env: str | None = None
    api_key_cmd: str | list[str] | None = None
    # Local servers (Ollama, LM Studio) take any key; we send a dummy instead of a secret.
    requires_key: bool = True
    family: str = ""
    thinking: ThinkingStyle = "none"
    caps: ModelCaps = ModelCaps()
    # Per-model overrides of ``caps``: only the flags that differ (``{"temperature": false}``).
    model_caps: dict[str, dict[str, bool]] = Field(default_factory=dict)
    prices: dict[str, ModelPrice] = Field(default_factory=dict)
    # kind="cli" only: which vendor CLI, an optional path to it, how many runs at once (a plan
    # is one person's quota), and how long one run may take.
    # kind="acp": the agent is started as ``binary *args`` and spoken to over stdio (llm/acp.py).
    cli: CliTool | None = None
    # False: built in, but the user has to turn it on first (its terms need reading).
    enabled: bool = True
    binary: str | None = None
    args: list[str] = Field(default_factory=list)
    # Unset: see parallel_limit() / request_timeout() for what each kind of provider gets.
    max_parallel: int | None = Field(default=None, ge=1, le=4)
    timeout_s: int | None = Field(default=None, ge=30)
    # Static extra headers (``X-Title``) and the header that carries a per-conversation id
    # (the vendor sends one conversation to the server that holds its cache). Never credentials.
    headers: dict[str, str] = Field(default_factory=dict)
    session_header: str | None = None
    # Send OpenAI's top-level ``prompt_cache_key`` (hash of the shared prefix) to keep cached
    # sessions pinned to the same routing bucket. Only for vendors that document it.
    cache_key_param: bool = False
    # Model ids starting with one of these cache only what a ``cache_control`` mark says
    # (Claude and Qwen on OpenRouter); every other model there caches by itself.
    cache_marks: tuple[str, ...] = ()
    # For kind="anthropic": request 1-hour ephemeral prompt cache TTL (ideal for Batch/long runs).
    long_cache_ttl: bool = False

    @model_validator(mode="before")
    @classmethod
    def _legacy_json_mode(cls, data: Any) -> Any:
        # ``json_mode = false`` predates caps; config files written before 2026-12-09 keep it.
        if isinstance(data, dict) and "json_mode" in data:
            data = dict(data)
            caps = data.get("caps")
            caps = caps.model_dump() if isinstance(caps, ModelCaps) else dict(caps or {})
            caps["json_mode"] = data.pop("json_mode")
            data["caps"] = caps
        return data

    @field_validator("model_caps")
    @classmethod
    def _cap_names(cls, value: dict[str, dict[str, bool]]) -> dict[str, dict[str, bool]]:
        for model, flags in value.items():
            unknown = set(flags) - _CAP_NAMES
            if unknown:
                raise ValueError(f"model_caps.{model}: cờ không hợp lệ {sorted(unknown)}")
        return value

    @field_validator("headers")
    @classmethod
    def _headers(cls, value: dict[str, str]) -> dict[str, str]:
        for name, header in value.items():
            _check_header_name(name)
            # Printable ASCII only: CR/LF would inject headers, and httpx refuses non-ASCII at
            # send time with a bare UnicodeEncodeError that would crash the job mid-book.
            if len(header) > 256 or not all(32 <= ord(ch) < 127 for ch in header):
                raise ValueError(f"header {name}: giá trị phải là một dòng ASCII ngắn")
        return value

    @field_validator("session_header")
    @classmethod
    def _session_header(cls, value: str | None) -> str | None:
        if value is not None:
            _check_header_name(value)
        return value

    @property
    def json_mode(self) -> bool:
        return self.caps.json_mode

    def caps_for(self, model: str) -> ModelCaps:
        override = self.model_caps.get(model)
        return self.caps.model_copy(update=override) if override else self.caps

    @field_validator("base_url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value)
        # No message repeats the URL: a password or key in it (even one typed without a scheme,
        # "user:pass@host", which parses as scheme "user") must not reach an error, a log or the
        # settings page (release audit). Keys go through the key store, never the URL.
        if "@" in value or parts.username is not None or parts.password is not None:
            raise ValueError(
                "base_url không được chứa tên người dùng hay mật khẩu; hãy dùng kho bí mật"
            )
        if parts.query or parts.fragment:
            raise ValueError("base_url không được chứa query (?…) hay fragment (#…)")
        if parts.scheme not in {"https", "http"} or not parts.hostname:
            raise ValueError("base_url phải là URL http(s) có tên máy, ví dụ https://host/v1")
        return value

    @property
    def model_family(self) -> str:
        return self.family or self.name

    def check_transport(self) -> None:
        """Keys only travel over TLS; plain http is allowed for this machine only."""
        if self.kind not in {"openai", "anthropic"}:
            return
        # No base_url: the SDK falls back to OPENAI_BASE_URL, which must pass the same check.
        url = self.base_url or os.environ.get("OPENAI_BASE_URL", "").strip()
        if not url:
            return
        parts = urlsplit(url)
        if parts.scheme == "https" or not self.requires_key or is_loopback(parts.hostname or ""):
            return
        raise ProviderError(
            f"nhà cung cấp {self.name}: không gửi khóa API qua http thường tới "
            f"{parts.hostname}; hãy dùng https"
        )

    @property
    def is_local(self) -> bool:
        """A keyless OpenAI-compatible server on this machine (Ollama, LM Studio)."""
        host = urlsplit(self.base_url or "").hostname or ""
        return self.kind == "openai" and not self.requires_key and is_loopback(host)

    def parallel_limit(self) -> int | None:
        """Requests at once to this provider. Unset, a local server gets 1 (one machine: two
        requests only slow each other down and can run it out of memory) and so does an
        agent, CLI or plan (one person's quota); a cloud API has no limit of its own beyond
        the job's ``concurrency``."""
        if self.max_parallel is not None:
            return self.max_parallel
        return 1 if self.is_local or self.kind in PLAN_KINDS else None

    def request_timeout(self) -> float:
        """Seconds one request may take. Unset: 600 for a cloud API (as before 2026-12-16),
        900 for a local model, an agent or a CLI run, which answer much more slowly."""
        if self.timeout_s is not None:
            return float(self.timeout_s)
        return 900.0 if self.is_local or self.kind in PLAN_KINDS else 600.0


_HEADER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,63}")
# Keys come only from llm/keys.py; a header that looks like a credential would let one slip
# into a config file, so these names are refused outright.
_CREDENTIAL_WORDS = ("auth", "key", "token", "secret", "cookie", "password")


def _check_header_name(name: str) -> None:
    if not _HEADER_NAME.fullmatch(name):
        raise ValueError(f"tên header {name!r}: chỉ gồm chữ, số và '-'")
    if any(word in name.lower() for word in _CREDENTIAL_WORDS):
        raise ValueError(
            f"header {name}: thông tin đăng nhập không bao giờ nằm trong cấu hình; "
            "hãy dùng kho bí mật"
        )


def is_loopback(host: str) -> bool:
    if host.lower() in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _p(name: str, url: str, env: str, **kw: Any) -> ProviderProfile:
    return ProviderProfile(name=name, base_url=url, api_key_env=env, **kw)


_CACHED_REASONING = ModelCaps(prompt_cache=True, reasoning=True)
# Agents (codex, agy) take neither sampling nor length parameters and answer in prose.
_AGENT = ModelCaps(temperature=False, max_output_tokens=False, json_mode=False, reasoning=True)


def vendor_of(profile: ProviderProfile | None) -> str | None:
    """Whose own API a profile calls, for vendor-only pricing (DeepSeek off-peak): the Gemini SDK
    kind, a base URL on api.deepseek.com, else the URL's host (a gateway, even under the name
    "deepseek" in config.toml) or the profile's name (a plan agent)."""
    if profile is None:
        return None
    if profile.kind == "gemini":
        return "gemini"
    host = urlsplit(profile.base_url or "").hostname
    if host == "api.deepseek.com":
        return "deepseek"
    return host or profile.name


PRESETS: dict[str, ProviderProfile] = {
    p.name: p
    for p in (
        _p(
            "deepseek",
            "https://api.deepseek.com",
            "DEEPSEEK_API_KEY",
            thinking="deepseek",
            caps=_CACHED_REASONING,
        ),
        ProviderProfile(
            name="gemini", kind="gemini", api_key_env="GEMINI_API_KEY", caps=_CACHED_REASONING
        ),
        # Reasoning models (o-series, gpt-5) reject any temperature but the default; gpt-4.1
        # users can turn it back on with [providers.openai.model_caps."gpt-4.1"].
        _p(
            "openai",
            "https://api.openai.com/v1",
            "OPENAI_API_KEY",
            thinking="effort",
            caps=_CACHED_REASONING.model_copy(update={"temperature": False}),
            cache_key_param=True,
        ),
        # OpenRouter routes many families; the model id ("vendor/model") names the real one.
        _p(
            "openrouter",
            "https://openrouter.ai/api/v1",
            "OPENROUTER_API_KEY",
            thinking="openrouter",
            session_header="x-session-id",
            cache_marks=("anthropic/", "qwen/qwen3-max", "qwen/qwen-plus", "qwen/qwen3.6-plus"),
        ),
        _p("groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY"),
        _p("together", "https://api.together.ai/v1", "TOGETHER_API_KEY"),
        _p("mistral", "https://api.mistral.ai/v1", "MISTRAL_API_KEY", cache_key_param=True),
        _p(
            "xai",
            "https://api.x.ai/v1",
            "XAI_API_KEY",
            family="grok",
            session_header="x-grok-conv-id",
        ),
        _p("moonshot", "https://api.moonshot.ai/v1", "MOONSHOT_API_KEY", family="kimi"),
        _p("zai", "https://api.z.ai/api/paas/v4", "ZAI_API_KEY", family="glm"),
        # Added 2026-12-12 from the vendors' docs (ADR-0008).
        _p("minimax", "https://api.minimax.io/v1", "MINIMAX_API_KEY", family="minimax"),
        _p("stepfun", "https://api.stepfun.ai/v1", "STEPFUN_API_KEY", family="step"),
        _p("siliconflow", "https://api.siliconflow.com/v1", "SILICONFLOW_API_KEY"),
        _p(
            "fireworks",
            "https://api.fireworks.ai/inference/v1",
            "FIREWORKS_API_KEY",
            session_header="x-session-affinity",
        ),
        _p("cerebras", "https://api.cerebras.ai/v1", "CEREBRAS_API_KEY"),
        _p("nvidia", "https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY"),
        _p("nebius", "https://api.tokenfactory.nebius.com/v1", "NEBIUS_API_KEY"),
        _p("deepinfra", "https://api.deepinfra.com/v1/openai", "DEEPINFRA_API_KEY"),
        _p("baseten", "https://inference.baseten.co/v1", "BASETEN_API_KEY"),
        _p("tencent", "https://tokenhub-intl.tencentcloudmaas.com/v1", "TENCENT_TOKENHUB_API_KEY"),
        # Gateways selling many vendors' models behind one key.
        _p(
            "opencode-go",
            "https://opencode.ai/inference/go/openai/v1",
            "OPENCODE_API_KEY",
            session_header="x-opencode-session",
        ),
        _p("bai", "https://api.b.ai/v1", "BAI_API_KEY"),
        # The native API: Anthropic's OpenAI-compatible one has no prompt cache. No json_object.
        _p(
            "anthropic",
            "https://api.anthropic.com/v1",
            "ANTHROPIC_API_KEY",
            kind="anthropic",
            caps=_CACHED_REASONING.model_copy(update={"json_mode": False}),
        ),
        _p("ollama", "http://localhost:11434/v1", "OLLAMA_API_KEY", requires_key=False),
        _p("lmstudio", "http://localhost:1234/v1", "LMSTUDIO_API_KEY", requires_key=False),
        ProviderProfile(name="echo", kind="echo", requires_key=False),
        # Subscription plans through the vendors' own CLIs (ADR-0009).
        ProviderProfile(
            name="codex-cli",
            kind="cli",
            cli="codex",
            requires_key=False,
            family="gpt",
            max_parallel=2,
            caps=_AGENT,
        ),
        # Off until the user has read what Anthropic's terms say (``claude_plan`` in [run]).
        ProviderProfile(
            name="claude-cli",
            kind="cli",
            cli="claude",
            enabled=False,
            requires_key=False,
            family="claude",
            max_parallel=2,
            caps=_AGENT,
        ),
        # agy over ACP, scene in the prompt (ADR-0009).
        ProviderProfile(
            name="agy",
            kind="acp",
            binary="agy",
            args=["acp"],
            requires_key=False,
            family="gemini",
            max_parallel=1,
            caps=_AGENT,
        ),
    )
}


def _is_anthropic(url: str) -> bool:
    try:
        return urlsplit(url).hostname == "api.anthropic.com"
    except ValueError:  # malformed: the profile's own check names it
        return False


def build_profiles(raw: dict[str, Any] | None) -> dict[str, ProviderProfile]:
    """Presets merged with the ``[providers]`` table of config.toml."""
    profiles = dict(PRESETS)
    for name, fields in (raw or {}).items():
        if not isinstance(fields, dict):
            raise ProviderError(f"[providers.{name}] phải là một bảng")
        if name in REMOVED_PROVIDERS and fields.get("kind", "siwc") == "siwc":
            continue  # settings of the preset that is gone
        base = profiles.get(name)
        data = {**(base.model_dump() if base else {}), **fields, "name": name}
        if (
            base
            and base.kind == "anthropic"
            and "kind" not in fields
            and fields.get("base_url")
            and not _is_anthropic(str(fields["base_url"]))
        ):
            # A gateway of the user's: written for the OpenAI form this preset used to have.
            data["kind"] = "openai"
        # Tables merge over the preset, so ``caps = {prompt_cache = false}`` keeps the rest.
        for table in ("prices", "caps", "model_caps"):
            if base and isinstance(fields.get(table), dict):
                data[table] = {**base.model_dump()[table], **fields[table]}
        try:
            profiles[name] = ProviderProfile.model_validate(data)
        except ValidationError as exc:
            problems = "; ".join(
                # Our validators' messages are Vietnamese; pydantic prefixes them in English.
                f"{'.'.join(str(p) for p in e['loc'])}: {e['msg'].removeprefix('Value error, ')}"
                for e in exc.errors()
            )
            raise ProviderError(f"[providers.{name}] trong config.toml: {problems}") from None
    return profiles


def removed_provider[E: Exception](kind: type[E], models: str) -> E:
    """The error for a model on a preset that is gone (only the ChatGPT sign-in so far)."""
    return coded(
        kind(
            f"app không còn đăng nhập ChatGPT trực tiếp ({models}): cài Codex CLI, đăng nhập trong "
            "đó rồi chọn model của “ChatGPT qua Codex CLI”"
        ),
        "ai_provider_removed",
        models=models,
    )


def get_profile(name: str, profiles: dict[str, ProviderProfile] | None = None) -> ProviderProfile:
    table = profiles if profiles is not None else PRESETS
    try:
        return table[name]
    except KeyError:
        if name in REMOVED_PROVIDERS:
            raise removed_provider(ProviderError, name) from None
        known = ", ".join(sorted(table))
        raise ProviderError(
            f"không có nhà cung cấp {name!r}; có: {known} (thêm nhà cung cấp trong mục "
            "[providers] của config.toml)"
        ) from None
