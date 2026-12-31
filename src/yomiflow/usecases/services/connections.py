"""AI connections: their keys, custom providers, model lists and the one-line probe."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from yomiflow.engines.translate import probe as model_probe
from yomiflow.infra.llm.errors import LLMError
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store.errors import NotFoundError
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import (
    STAGES,
    ModelChoice,
    Settings,
    custom_key_env,
    load_app_settings,
    spare_effort,
)
from yomiflow.usecases.services.app_settings import _write_app_settings
from yomiflow.usecases.services.runners import make_runner
from yomiflow.usecases.services.secret_store import (
    SecretActionError,
    _is_chosen,
    _open_store,
    secrets_dir,
)

if TYPE_CHECKING:
    from yomiflow.infra.llm.connections import Connection

logger = logging.getLogger(__name__)


# Write-only secrets (ADR-0010): a key goes in, only {configured, source, last4} comes out.
MAX_SECRET_LEN = 4096  # API keys are < 200 chars; this only stops a pasted file
LAST4_MIN_LEN = 12  # shorter values would be mostly revealed by their last 4 characters
SecretSource = Literal["env", "api_key_cmd", "store", "dotenv", "store_unavailable", "missing"]


class SecretInfo(BaseModel):
    name: str  # the env var the provider reads, e.g. DEEPSEEK_API_KEY
    configured: bool
    source: SecretSource
    backend: str | None  # the active secret store, None when none is open
    last4: str | None  # only for values held in the store and long enough


class ConnectionView(BaseModel):
    id: str
    kind: str
    preset: str | None
    label: str
    safety: str
    badge: str
    status: str
    note: str
    secret: SecretInfo | None  # api_key connections only
    # From llm/catalog.py; "custom" for providers the user added (app-settings/config.toml).
    group: Literal["official", "gateway", "local", "plan", "custom"]
    custom: bool  # added from the Settings page: it can be edited and removed there
    base_url: str | None
    key_url: str
    docs_url: str
    suggested_models: list[str]


class ProviderBody(BaseModel):
    """A custom OpenAI-compatible provider as the Settings page sends it; the name is the path."""

    model_config = ConfigDict(extra="forbid")
    base_url: str = Field(max_length=500)
    requires_key: bool = True
    headers: dict[str, str] = Field(default_factory=dict, max_length=8)


class ModelListView(BaseModel):
    models: list[str]
    problem: str  # "" when the list came back; else why (no key, rate limit...)
    prices_fetched: int = 0  # how many models advertised pricing saved to price-cache.json


def _source(label: str) -> SecretSource:
    # Mirrors keys.key_source's labels; kept here so the API exposes a closed set.
    if label.startswith("env "):
        return "env"
    if label == "api_key_cmd":
        return "api_key_cmd"
    if label.startswith(".env "):
        return "dotenv"
    if label == "missing":
        return "missing"
    if label.endswith("unavailable"):
        return "store_unavailable"
    return "store"


def _key_profile(settings: Settings, conn_id: str) -> tuple[str, str | list[str] | None]:
    """``(env name, api_key_cmd)`` of an API-key connection; the name never comes from the client,
    so a request cannot read or overwrite other entries of the store."""
    from yomiflow.infra.llm.connections import connection_for

    profile = settings.providers.get(conn_id)
    conn = connection_for(profile) if profile is not None else None
    if profile is None or conn is None:
        raise NotFoundError(f"kết nối {conn_id}")
    # A keyless remote endpoint is listed as api_key (not "local") but is never sent a key.
    if conn.kind != "api_key" or not profile.requires_key or not profile.api_key_env:
        raise coded(
            SecretActionError(f"kết nối {conn_id} không dùng API key"),
            "connection_no_key",
            conn=conn_id,
        )
    return profile.api_key_env, profile.api_key_cmd


def connection_secret(settings: Settings, conn_id: str) -> SecretInfo:
    from yomiflow.infra.llm import keys
    from yomiflow.infra.secrets.store import SecretStoreError

    name, cmd = _key_profile(settings, conn_id)
    source = _source(keys.key_source(name, cmd))
    store = keys.secret_store()
    last4 = None
    if source == "store" and store is not None:
        try:
            value = (store.get(name) or "").strip()
        except SecretStoreError:
            value = ""
        last4 = value[-4:] if len(value) >= LAST4_MIN_LEN else None
    return SecretInfo(
        name=name,
        configured=source not in {"missing", "store_unavailable"},
        source=source,
        backend=store.backend if store is not None else None,
        last4=last4,
    )


def _takes_key(settings: Settings, conn: Connection) -> bool:
    profile = settings.providers.get(conn.id)
    return conn.kind == "api_key" and profile is not None and profile.requires_key


def _connection_view(settings: Settings, conn: Connection, custom: set[str]) -> ConnectionView:
    from yomiflow.infra.llm.catalog import entry_for

    entry = entry_for(conn.id) if conn.preset else None
    profile = settings.providers.get(conn.id)
    return ConnectionView(
        **conn.model_dump(),
        badge=conn.badge,
        secret=connection_secret(settings, conn.id) if _takes_key(settings, conn) else None,
        group=entry.group if entry else "custom",
        custom=conn.id in custom,
        base_url=profile.base_url if profile else None,
        key_url=entry.key_url if entry else "",
        docs_url=entry.docs_url if entry else "",
        suggested_models=list(entry.models) if entry else [],
    )


def _custom_names(settings: Settings) -> set[str]:
    return set(load_app_settings(settings.app_settings_file).get("providers", {}))


def list_connection_views(settings: Settings) -> list[ConnectionView]:
    from yomiflow.infra.llm.connections import list_connections

    custom = _custom_names(settings)
    return [_connection_view(settings, c, custom) for c in list_connections(settings.providers)]


def set_claude_plan(
    settings: Settings, *, enabled: bool, guard: AbstractContextManager[object]
) -> ConnectionView:
    """Turn Claude Code on the user's own Claude plan on or off; off is how the app comes."""
    with guard:
        app = load_app_settings(settings.app_settings_file)
        saved = app.get("run")
        run = dict(saved) if isinstance(saved, dict) else {}
        # No entry when off, where that is enough: older versions refuse a key they do not
        # know. A config.toml that turns it on needs a plain "no".
        run.pop("claude_plan", None)
        app["run"] = {**run, "claude_plan": True} if enabled else run
        if not enabled and settings.with_app_settings(app).providers["claude-cli"].enabled:
            app["run"] = {**run, "claude_plan": False}
        if not app["run"]:
            del app["run"]
        _write_app_settings(settings, app, ("claude_plan", "providers"))
    return next(c for c in list_connection_views(settings) if c.id == "claude-cli")


def _drop_custom_key(name: str) -> None:
    """Delete a custom provider's key, or refuse when it may sit in a closed store."""
    from yomiflow.infra.llm import keys
    from yomiflow.infra.secrets.backend import load_state
    from yomiflow.infra.secrets.store import SecretStoreError

    store, choice = keys.secret_store(), load_state(secrets_dir()).choice
    if store is not None and _is_chosen(store, choice):
        try:
            store.delete(custom_key_env(name))
        except SecretStoreError as exc:
            raise coded(
                SecretActionError(f"chưa xóa được key của {name}: {exc}"),
                "provider_key_delete_failed",
                name=name,
                reason=str(exc),
            ) from None
    elif store is not None or choice in {"keyring", "vault"}:
        # A closed keyring/vault, or the one still open that is not the choice any more, may hold
        # the key; a session store dies with the process.
        raise coded(
            SecretActionError(f"mở kho bí mật trước để xóa key của {name}"),
            "provider_key_needs_store",
            name=name,
        )


def _host(url: object) -> str:
    return (urlsplit(url).hostname or "") if isinstance(url, str) else ""


def upsert_custom_provider(
    settings: Settings, name: str, body: ProviderBody, *, guard: AbstractContextManager[object]
) -> ConnectionView:
    """Add or edit a custom provider; fields set by hand in the file and not on the page stay.

    A new host drops the stored key: it was given for the old endpoint, and sending it to
    another server is a choice the user makes by pasting it again.
    """
    from yomiflow.infra.llm.connections import connection_for

    with guard:
        app = load_app_settings(settings.app_settings_file)
        old = app.get("providers", {}).get(name)
        old = old if isinstance(old, dict) else {}
        fields = {
            **old,
            # exclude_unset: a field the client sent (headers = {}) replaces the old value.
            **body.model_dump(exclude_unset=True),
            "base_url": body.base_url,
            "requires_key": body.requires_key,
        }
        app["providers"] = {**app.get("providers", {}), name: fields}
        moved = bool(old) and _host(old.get("base_url")) != _host(body.base_url)
        drop = (lambda: _drop_custom_key(name)) if moved else None
        _write_app_settings(settings, app, ("providers",), drop)
    conn = connection_for(settings.providers[name])
    assert conn is not None  # kind is always "openai" for a custom provider
    return _connection_view(settings, conn, _custom_names(settings))


def _stages_using(settings: Settings, provider: str) -> list[str]:
    stages = [s for s in STAGES if (c := getattr(settings, s)) and c.provider == provider]
    if any(c.provider == provider for c in settings.translate_chain):
        stages.append("translate_chain")
    return stages


def delete_custom_provider(
    settings: Settings, name: str, *, guard: AbstractContextManager[object]
) -> None:
    """Remove a provider added from the Settings page, and its key.

    The key goes too: a later provider given the same name would otherwise inherit it and
    send it to whatever URL that one has.
    """
    with guard:
        app = load_app_settings(settings.app_settings_file)
        providers = dict(app.get("providers", {}))
        if name not in providers:
            raise coded(
                NotFoundError(f"nhà cung cấp tự thêm {name}"), "provider_not_found", name=name
            )
        # In use now (live, maybe pinned by the command line) or by the saved choices.
        saved = settings.with_app_settings(app)
        using = sorted(set(_stages_using(settings, name)) | set(_stages_using(saved, name)))
        if using:
            raise coded(
                SecretActionError(f"{name} đang được dùng cho {', '.join(using)}; đổi model trước"),
                "provider_in_use",
                name=name,
                uses=", ".join(using),
            )
        del providers[name]
        app["providers"] = providers
        _write_app_settings(settings, app, ("providers",), lambda: _drop_custom_key(name))


def list_provider_models(settings: Settings, conn_id: str) -> ModelListView:
    """Which models a connection offers, all free: an OpenAI-compatible endpoint's
    ``GET /models``, codex's local catalog, or the models a new ACP session advertises.

    Failures come back as text, so the page can fall back to suggestions and typing.
    """
    from yomiflow.infra.llm.acp import ACPProvider
    from yomiflow.infra.llm.anthropic import AnthropicNativeProvider
    from yomiflow.infra.llm.cli import CLIProvider
    from yomiflow.infra.llm.openai_compat import OpenAICompatProvider
    from yomiflow.infra.llm.price_cache import save_provider_prices

    profile = settings.providers.get(conn_id)
    if profile is None:
        raise NotFoundError(f"kết nối {conn_id}")
    # Built inside the try below: a missing key is raised by the constructor.
    lister: Callable[[], list[str]]
    if profile.kind == "acp":
        lister = lambda: ACPProvider(profile).list_models()  # noqa: E731
    elif profile.kind == "cli":
        lister = lambda: CLIProvider(profile).list_models()  # noqa: E731
    elif profile.kind == "openai":
        try:
            provider = OpenAICompatProvider(profile)
            models = provider.list_models()
            prices = getattr(provider, "last_model_prices", {})
            reasoning = getattr(provider, "last_model_reasoning", {})
            if prices or reasoning:
                save_provider_prices(settings.price_cache_file, conn_id, prices, reasoning)
            return ModelListView(models=models, problem="", prices_fetched=len(prices))
        except LLMError as exc:
            return ModelListView(models=[], problem=str(exc)[:300])
    elif profile.kind == "anthropic":
        lister = lambda: AnthropicNativeProvider(profile).list_models()  # noqa: E731
    else:
        raise coded(
            SecretActionError(f"{conn_id} không có danh sách model qua API"),
            "connection_no_model_list",
            conn=conn_id,
        )
    try:
        return ModelListView(models=lister(), problem="")
    except LLMError as exc:
        return ModelListView(models=[], problem=str(exc)[:300])


def set_connection_secret(settings: Settings, conn_id: str, value: str) -> SecretInfo:
    from yomiflow.infra.llm import keys

    name, _cmd = _key_profile(settings, conn_id)
    value = value.strip()
    if not value or len(value) > MAX_SECRET_LEN or any(c.isspace() for c in value):
        raise coded(
            ValueError(f"API key phải là một chuỗi liền, 1 đến {MAX_SECRET_LEN} ký tự"),
            "api_key_length",
            max=MAX_SECRET_LEN,
        )
    store = _open_store()
    keys.register_secret(value)
    store.set(name, value)
    logger.info("secret %s saved to %s", name, store.backend)
    return connection_secret(settings, conn_id)


def delete_connection_secret(settings: Settings, conn_id: str) -> SecretInfo:
    """Removes the store's copy; env/.env/api_key_cmd are the user's own files and stay (the
    reply's ``source`` then names what still provides a key)."""
    name, _cmd = _key_profile(settings, conn_id)
    store = _open_store()
    store.delete(name)
    logger.info("secret %s deleted from %s", name, store.backend)
    return connection_secret(settings, conn_id)


# One short line; a cap in case a model rambles to its token limit, which is higher when it thinks.
PROBE_BUDGET_USD = 0.05
PROBE_BUDGET_THINKING_USD = 0.20


class ProbeView(BaseModel):
    """One real call translating a fixed line: does the model work, how fast, at what cost."""

    model: str  # provider:model
    ok: bool
    text: str  # its translation of the line
    problem: str  # "" when ok: format/tag problem, or the provider error
    latency_ms: int
    input_tokens: int
    cache_hit_tokens: int
    output_tokens: int
    cost_usd: float  # 0 for subscription/unpriced models


def probe_model(
    settings: Settings, model: str | None = None, thinking: Thinking | None = None
) -> ProbeView:
    """Translate :data:`probe.PROBE_SOURCE` once with ``model`` (default: the translate model)
    at ``thinking`` (default: the level it would translate at).

    Paid (one call, capped at PROBE_BUDGET_USD, or the one for thinking): callers ask first.
    Logged in ``llm_call`` without a volume, so it shows in spending totals. Provider errors
    come back as ``problem`` (no key, wrong key, unknown model…) so the page can say what to fix.
    """
    choice = ModelChoice.parse(model) if model else settings.translate
    level = thinking or spare_effort(settings, choice)
    budget = Budget(PROBE_BUDGET_USD if level == "off" else PROBE_BUDGET_THINKING_USD)
    started = datetime.now(UTC)
    try:
        runner = make_runner(choice, settings, None, budget, cancel=None)
        res = model_probe.probe(runner, choice.model, level)
    except LLMError as exc:
        elapsed = int((datetime.now(UTC) - started).total_seconds() * 1000)
        return ProbeView(
            model=str(choice),
            ok=False,
            text="",
            problem=str(exc)[:500],  # already says what failed; a class name helps no one
            latency_ms=elapsed,
            input_tokens=0,
            cache_hit_tokens=0,
            output_tokens=0,
            cost_usd=round(budget.spent_usd, 6),
        )
    return ProbeView(
        model=str(choice),
        ok=res.ok,
        text=res.text,
        problem=res.problem,
        latency_ms=res.latency_ms,
        input_tokens=res.usage.input_tokens,
        cache_hit_tokens=res.usage.cache_hit_tokens,
        output_tokens=res.usage.output_tokens,
        cost_usd=round(budget.spent_usd, 6),
    )
