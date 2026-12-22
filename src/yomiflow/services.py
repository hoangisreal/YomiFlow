"""Use cases shared by the CLI and the web UI: build metered runners, run each pipeline stage."""

from __future__ import annotations

import contextlib
import functools
import logging
import os
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
import weakref
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, BinaryIO, Literal
from urllib.parse import urlsplit

import platformdirs
from pydantic import BaseModel, ConfigDict, Field

from yomiflow import filelock
from yomiflow.align import learn as ref_learn
from yomiflow.align.reader import read_reference
from yomiflow.align.store import (
    MIN_ALIGNED_SHARE,
    ReferenceAlignment,
    ReferenceStats,
    build_alignment,
    delete_alignment,
    load_alignment,
    reference_path,
    save_alignment,
)
from yomiflow.bible import style_presets, termsets
from yomiflow.bible import usage as bible_usage
from yomiflow.bible.io import load_bible, save_bible
from yomiflow.bible.model import (
    GROUP,
    MAX_STYLE_EXAMPLES,
    REFERENCE,
    Bible,
    Edge,
    GlossaryEntry,
    Status,
    StyleExample,
    apply_style,
    bible_problems,
    changed_characters,
    confirm_volume_edges,
    derive_terms,
    edge_key,
    take_rule,
)
from yomiflow.bible.xungho import (
    AGE_LABELS,
    BOND_LABELS,
    TONE_LABELS,
    AddressStyle,
    Relation,
    Rule,
    load_rules,
)
from yomiflow.config import (
    STAGES,
    ModelChoice,
    Settings,
    config_dir,
    custom_key_env,
    load_app_settings,
    save_app_settings,
)
from yomiflow.epub.cover import has_cover
from yomiflow.epub.style import (
    ExportStyle,
    FontFamilyInfo,
    delete_custom_font,
    list_fonts,
    save_custom_font,
)
from yomiflow.errors import code_of, coded
from yomiflow.estimate import Estimate, estimate_volume
from yomiflow.formats.errors import FormatError
from yomiflow.llm.base import make_provider, model_family
from yomiflow.llm.errors import (
    BudgetExceededError,
    LLMError,
    LocalServerDownError,
    MissingAPIKeyError,
    ProviderError,
)
from yomiflow.llm.pricing import (
    Budget,
    estimate_cost,
    has_offpeak,
    price_for,
    seconds_until_offpeak,
)
from yomiflow.llm.profiles import vendor_of
from yomiflow.llm.runtime import LLMRunner, OnRetry, Retrying
from yomiflow.llm.types import LLMResult, Thinking
from yomiflow.prescan.phase1 import Cancelled as PrescanCancelled
from yomiflow.prescan.phase1 import run_prescan
from yomiflow.project import (
    MAX_REPLACEMENTS,
    ExportReport,
    ReimportReport,
    Replacement,
    apply_replacements,
    export_volume,
    find_replacements,
    preview_apply,
    reimport_volume,
    source_file,
)
from yomiflow.qa.checks import (
    EN_STOPWORDS,
    KEEP_CATEGORY,
    SWITCHABLE_CODES,
    Issue,
    refine_pushback,
    run_qa,
)
from yomiflow.source_lang import SourceLang
from yomiflow.store import repo
from yomiflow.store.db import backup_db, connect, open_db, transaction
from yomiflow.store.errors import NotFoundError, StoreError
from yomiflow.translate import probe as model_probe
from yomiflow.translate import reviewer as ai_reviewer
from yomiflow.translate import rules as replace_rules
from yomiflow.translate import suggest as edit_suggest
from yomiflow.translate.engine import (
    REASONING_RESERVE,
    Cancelled,
    RefineMode,
    RouteEntry,
    RunStats,
    Translator,
)
from yomiflow.translate.parse import (
    TN_MAX_CHARS,
    clean_note_text,
    note_has_placeholder,
    translator_note_of,
    with_translator_note,
)

if TYPE_CHECKING:
    from yomiflow.llm.connections import Connection
    from yomiflow.secrets.store import SecretStore

logger = logging.getLogger(__name__)

REFINE_TEMPERATURE = 0.3
REFINE_MAX_OUTPUT = 8_000
REVIEW_MAX_OUTPUT = 4_000  # consistency and audit replies: short JSON

Progress = Callable[[float, str], None]


def _free_refused[E: Exception](kind: type[E], choice: ModelChoice, step: str) -> E:
    """ADR-0008: no rate-limited free tier (``:free``) for paid steps."""
    return coded(
        kind(f"{choice}: không dùng model miễn phí (:free) cho {step}"),
        "free_model_refused",
        model=str(choice),
    )


@contextlib.contextmanager
def volume_lock(settings: Settings, volume_id: int) -> Iterator[None]:
    """One running job per volume across processes: an OS file lock, not memory.

    The web job registry only knows its own process; a CLI run on the same volume would pay
    for the same scenes twice. The OS releases the lock if the process dies, so a crash
    never leaves a stale lock. Non-blocking: a second holder is refused, not queued.
    """
    lock_dir = settings.data_dir / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    with filelock.open_lock_file(lock_dir / f"volume-{volume_id}.lock") as fh:
        if not filelock.try_lock(fh):
            raise coded(
                StoreError(
                    f"tập {volume_id} đang được một lượt chạy khác xử lý (dòng lệnh hoặc app); "
                    "chờ nó xong hoặc dừng nó"
                ),
                "volume_busy",
                volume=volume_id,
            )
        try:
            yield
        finally:
            filelock.unlock(fh)


def _locked[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Run a use case under :func:`volume_lock`; its args are ``(settings, volume_id, ...)``."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        settings, volume_id = args[0], args[1]
        assert isinstance(settings, Settings) and isinstance(volume_id, int)
        with volume_lock(settings, volume_id):
            return fn(*args, **kwargs)

    return wrapper


class _Recorder:
    """Writes one ``llm_call`` row per call; shared by worker threads."""

    def __init__(self, db_path: Path, volume_id: int | None, purpose_prefix: str = "") -> None:
        self._conn = connect(db_path)
        # Runners are built per call and dropped; close the connection with the recorder.
        weakref.finalize(self, self._conn.close)
        self._lock = threading.Lock()
        self._volume_id = volume_id
        # "compare.": calls of a model comparison count apart from the volume's translation.
        self._prefix = purpose_prefix

    def __call__(
        self,
        purpose: str,
        provider: str,
        model: str,
        result: LLMResult | None,
        cost: float,
        error: str | None,
    ) -> None:
        u = result.usage if result else None
        with self._lock:
            repo.record_llm_call(
                self._conn,
                volume_id=self._volume_id,
                purpose=self._prefix + purpose,
                provider=provider,
                model=model,
                input_tokens=u.input_tokens if u else 0,
                output_tokens=u.output_tokens if u else 0,
                cache_hit_tokens=u.cache_hit_tokens if u else 0,
                cache_miss_tokens=u.cache_miss_tokens if u else 0,
                reasoning_tokens=u.reasoning_tokens if u else 0,
                cost_usd=cost,
                latency_ms=result.latency_ms if result else 0,
                error=error,
            )


def secrets_dir() -> Path:
    """Backend choice, vault file and keyring blobs: per user, next to config.toml."""
    return config_dir() / "secrets"


def init_secret_store(ask_password: Callable[[], str] | None = None) -> None:
    """Startup: activate the backend the user chose; none chosen yet → no store, no probe.

    A broken store is reported and left out (keys then come from env/.env as before); it is
    never swapped for another backend behind the user's back (ADR-0010).
    """
    from yomiflow.llm.keys import set_secret_store
    from yomiflow.secrets.backend import VaultLocked, open_saved
    from yomiflow.secrets.store import SecretStoreError

    store: SecretStore | None = None
    try:
        store = open_saved(secrets_dir(), ask_password=ask_password)
    except VaultLocked:
        # `serve`: the vault waits for an explicit unlock (from the UI); setup would not help.
        logger.info("vault chosen but locked; keys come from env/.env until it is unlocked")
    except SecretStoreError as err:
        logger.warning("chưa mở được kho bí mật: %s (chạy `yomiflow secrets setup`)", err)
    set_secret_store(store)


# ---------------------------------------------------------------- connections & secrets (API v1)
# Write-only secrets (ADR-0010): a key goes in, only {configured, source, last4} comes out.
MAX_SECRET_LEN = 4096  # API keys are < 200 chars; this only stops a pasted file
MAX_PASSWORD_LEN = 1024  # keeps a pasted file out of the KDF
MIN_NEW_PASSWORD_LEN = 8  # for a vault being created; an existing one opens with what it has
LAST4_MIN_LEN = 12  # shorter values would be mostly revealed by their last 4 characters
_unlock_lock = threading.Lock()  # one Argon2id derivation (64 MiB) at a time

SecretSource = Literal["env", "api_key_cmd", "store", "dotenv", "store_unavailable", "missing"]


class SecretActionError(Exception):
    """The request cannot be done in the current state (no store chosen, wrong kind...)."""


class SecretBusyError(SecretActionError):
    """Another unlock is deriving its key right now."""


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


class StageModels(BaseModel):
    """``provider:model`` per step; the chain lists what translate may switch to, in order."""

    model_config = ConfigDict(extra="forbid")
    translate: str = Field(max_length=200)
    prescan_map: str = Field(max_length=200)
    prescan_reduce: str = Field(max_length=200)
    fallback: str | None = Field(max_length=200)
    translate_chain: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list, max_length=8
    )


class BudgetView(BaseModel):
    """The spending cap per volume in USD, set from the app (Settings or the start question)."""

    model_config = ConfigDict(extra="forbid")
    budget_usd: float = Field(gt=0, le=100_000, allow_inf_nan=False)


class ModelListView(BaseModel):
    models: list[str]
    problem: str  # "" when the list came back; else why (no key, rate limit...)


class SettingsBusyError(Exception):
    """A job is running and reads these settings: change them after it ends."""


class ModelsPinnedError(SettingsBusyError):
    """This process runs with models fixed on the command line (--model, --dry-run...)."""


class SecretBackendView(BaseModel):
    choice: Literal["keyring", "vault", "session"] | None
    open: bool  # a store is active in this process
    locked: bool  # the vault is chosen but not unlocked in this process
    vault_exists: bool
    probe_backend: str | None
    probe_ok: bool | None


def _check_password(password: str) -> None:
    if not password or len(password) > MAX_PASSWORD_LEN:
        raise coded(
            ValueError(f"mật khẩu chủ phải dài 1 đến {MAX_PASSWORD_LEN} ký tự"),
            "master_password_length",
            max=MAX_PASSWORD_LEN,
        )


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
    so a request cannot read or overwrite other entries of the store (e.g. ``SIWC_TOKENS``)."""
    from yomiflow.llm.connections import connection_for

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
    from yomiflow.llm.siwc import TOKEN_SECRET

    if profile.api_key_env == TOKEN_SECRET:
        # A config.toml profile naming this entry would let PUT overwrite the sign-in tokens.
        raise coded(
            SecretActionError(f"{TOKEN_SECRET} là mục dành riêng, không dùng làm api_key_env"),
            "secret_reserved",
            name=TOKEN_SECRET,
        )
    return profile.api_key_env, profile.api_key_cmd


def connection_secret(settings: Settings, conn_id: str) -> SecretInfo:
    from yomiflow.llm import keys
    from yomiflow.secrets.store import SecretStoreError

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
    from yomiflow.llm.catalog import entry_for
    from yomiflow.llm.connections import CHATGPT_ID

    entry = entry_for(conn.id) if conn.preset else None
    profile = settings.providers.get(conn.id)
    return ConnectionView(
        **conn.model_dump(),
        badge=conn.badge,
        secret=connection_secret(settings, conn.id) if _takes_key(settings, conn) else None,
        group=entry.group if entry else ("plan" if conn.id == CHATGPT_ID else "custom"),
        custom=conn.id in custom,
        base_url=profile.base_url if profile else None,
        key_url=entry.key_url if entry else "",
        docs_url=entry.docs_url if entry else "",
        suggested_models=list(entry.models) if entry else [],
    )


def _custom_names(settings: Settings) -> set[str]:
    return set(load_app_settings(settings.app_settings_file).get("providers", {}))


def list_connection_views(settings: Settings) -> list[ConnectionView]:
    from yomiflow.llm.connections import list_connections

    custom = _custom_names(settings)
    return [_connection_view(settings, c, custom) for c in list_connections(settings.providers)]


# Steps that cannot run without their model; the refusal fallback and the translate chain are
# optional (a model without a key is left out there, see ``translator``).
PaidStage = Literal["translate", "prescan_map", "prescan_reduce"]
PAID_STAGES: tuple[PaidStage, ...] = ("translate", "prescan_map", "prescan_reduce")
PRESCAN_STAGES: tuple[PaidStage, ...] = ("prescan_map", "prescan_reduce")
_STAGE_VI: dict[PaidStage, str] = {
    "translate": "Dịch",
    "prescan_map": "Đọc trước",
    "prescan_reduce": "Gộp sổ tay",
}
_NOT_READY_VI = {
    "missing_key": "chưa có khóa API",
    "not_running": "chương trình chưa chạy",
    "signed_out": "chưa đăng nhập",
    "store_unavailable": "kho bí mật đang khóa hoặc lỗi",
    "not_installed": "chưa cài chương trình",
    "unknown_provider": "không có nhà cung cấp này",
}


# What the app says for each status (errors.<code>), so it names the cause in its own language.
_NOT_READY_CODES = {
    "missing_key": "ai_missing_key",
    "not_running": "ai_not_running",
    "signed_out": "ai_signed_out",
    "store_unavailable": "ai_store_unavailable",
    "not_installed": "ai_not_installed",
    "unknown_provider": "ai_unknown_provider",
}


class ModelNotReadyError(StoreError):
    """A step's model cannot run on this machine (no key, store locked, binary missing).

    A StoreError like :class:`yomiflow.pipeline.PipelineError`, so every start path answers
    409 with this message instead of a job that fails after the cost question."""


class StageReadiness(BaseModel):
    """Whether the model a paid step is routed to can run here; computed without the network."""

    stage: PaidStage
    model: str  # provider:model
    connection: str  # the connection id on the Settings page (= the provider name)
    label: str = ""  # the program/service it names ("Ollama"), for "Ollama is not running"
    status: str  # a connection status (llm/connections.py) or "unknown_provider"; "ready" runs


def stage_readiness(
    settings: Settings, stages: tuple[PaidStage, ...] = PAID_STAGES
) -> list[StageReadiness]:
    """Key present, store open, binary on PATH: the readiness check before any cost question."""
    from yomiflow.llm.connections import app_name, connection_for

    out: list[StageReadiness] = []
    for stage in stages:
        choice: ModelChoice = getattr(settings, stage)
        profile = settings.providers.get(choice.provider)
        conn = connection_for(profile) if profile is not None else None
        # The echo test double has no connection and needs nothing.
        status = "unknown_provider" if profile is None else conn.status if conn else "ready"
        out.append(
            StageReadiness(
                stage=stage,
                model=str(choice),
                connection=choice.provider,
                label=app_name(conn.label) if conn else choice.provider,
                status=status,
            )
        )
    return out


def require_ready(settings: Settings, stages: tuple[PaidStage, ...]) -> None:
    """Raise :class:`ModelNotReadyError` naming every step that cannot run, never a key."""
    missing = [r for r in stage_readiness(settings, stages) if r.status != "ready"]
    if missing:
        why = "; ".join(
            f"{_STAGE_VI[r.stage]} ({r.model}): {_NOT_READY_VI.get(r.status, r.status)}"
            for r in missing
        )
        first = missing[0]
        models = ", ".join(r.model for r in missing if r.status == first.status)
        message = (
            # Not a key problem: the program is installed and only needs starting.
            f"{first.label} chưa chạy: mở {first.label} rồi bấm Kiểm tra lại ({models})"
            if first.status == "not_running"
            else f"chưa kết nối AI: {why}. Mở Cài đặt → Kết nối AI để thêm"
        )
        raise coded(
            ModelNotReadyError(message),
            _NOT_READY_CODES.get(first.status, "ai_not_connected"),
            models=models,
            app=first.label,
        )


def _drop_custom_key(name: str) -> None:
    """Delete a custom provider's key, or refuse when it may sit in a closed store."""
    from yomiflow.llm import keys
    from yomiflow.secrets.backend import load_state
    from yomiflow.secrets.store import SecretStoreError

    store = keys.secret_store()
    if store is not None:
        try:
            store.delete(custom_key_env(name))
        except SecretStoreError as exc:
            raise coded(
                SecretActionError(f"chưa xóa được key của {name}: {exc}"),
                "provider_key_delete_failed",
                name=name,
                reason=str(exc),
            ) from None
    elif load_state(secrets_dir()).choice in {"keyring", "vault"}:
        # A closed keyring/vault may still hold the key; a session store dies with the process.
        raise coded(
            SecretActionError(f"mở kho bí mật trước để xóa key của {name}"),
            "provider_key_needs_store",
            name=name,
        )


def _write_app_settings(
    settings: Settings,
    app: dict[str, Any],
    fields: tuple[str, ...],
    before_save: Callable[[], None] | None = None,
) -> None:
    """Check ``app`` as a fresh load would, save it, then update the live ``settings``.

    ``before_save`` (dropping a key) runs only once the change is known to be valid, so a
    refused change never costs the user a key. Only ``fields`` are copied: adding a provider
    must not reset models the process was started with (``serve --model``, a test's
    ``all_on``). Callers hold the job manager's ``settings_write`` guard.
    """
    fresh = settings.with_app_settings(app)
    if before_save is not None:
        before_save()
    save_app_settings(app, settings.app_settings_file)
    for name in fields:
        setattr(settings, name, getattr(fresh, name))


def _host(url: object) -> str:
    return (urlsplit(url).hostname or "") if isinstance(url, str) else ""


def upsert_custom_provider(
    settings: Settings, name: str, body: ProviderBody, *, guard: AbstractContextManager[object]
) -> ConnectionView:
    """Add or edit a custom provider; fields set by hand in the file and not on the page stay.

    A new host drops the stored key: it was given for the old endpoint, and sending it to
    another server is a choice the user makes by pasting it again.
    """
    from yomiflow.llm.connections import connection_for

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


def stage_models(settings: Settings) -> StageModels:
    """The saved choice (config.toml + app-settings.json), not command-line overrides: the
    page edits what the next session will use."""
    saved = settings.with_app_settings(load_app_settings(settings.app_settings_file))
    return StageModels(
        translate=str(saved.translate),
        prescan_map=str(saved.prescan_map),
        prescan_reduce=str(saved.prescan_reduce),
        fallback=str(saved.fallback) if saved.fallback else None,
        translate_chain=[str(c) for c in saved.translate_chain],
    )


def set_stage_models(
    settings: Settings, body: StageModels, *, guard: AbstractContextManager[object]
) -> StageModels:
    if settings.models_pinned:
        raise coded(
            ModelsPinnedError(
                "model đang cố định bởi dòng lệnh (--model, --all-models, --dry-run); "
                "chạy lại không có cờ đó để đổi ở đây"
            ),
            "models_pinned",
        )
    with guard:
        app = load_app_settings(settings.app_settings_file)
        app["models"] = {
            "translate": [body.translate, *body.translate_chain]
            if body.translate_chain
            else body.translate,
            "prescan_map": body.prescan_map,
            "prescan_reduce": body.prescan_reduce,
            "fallback": body.fallback or "none",
        }
        _write_app_settings(settings, app, (*STAGES, "translate_chain"))
    return stage_models(settings)


class BudgetNow(BaseModel):
    """The cap in force: what config.toml allows (0 included), not only what the app may set."""

    budget_usd: float


def budget_view(settings: Settings) -> BudgetNow | None:
    """None when config.toml switched the cap off (``budget_usd`` unset): nothing to show."""
    return None if settings.budget_usd is None else BudgetNow(budget_usd=settings.budget_usd)


def set_budget(
    settings: Settings, body: BudgetView, *, guard: AbstractContextManager[object]
) -> BudgetView:
    """Save the cap in app-settings.json. Allowed while jobs run: a running step keeps the
    budget it built, and a pipeline's later steps (each builds its own) use the new cap."""
    with guard:
        app = load_app_settings(settings.app_settings_file)
        run = app.get("run")
        app["run"] = {**(run if isinstance(run, dict) else {}), "budget_usd": body.budget_usd}
        _write_app_settings(settings, app, ("budget_usd",))
    return BudgetView(budget_usd=body.budget_usd)


class ThinkingView(BaseModel):
    """Reasoning effort saved in app-settings.json (overrides config.toml [run] thinking)."""

    model_config = ConfigDict(extra="forbid")
    thinking: Thinking


def thinking_view(settings: Settings) -> ThinkingView:
    return ThinkingView(thinking=settings.thinking)


def set_thinking(
    settings: Settings, body: ThinkingView, *, guard: AbstractContextManager[object]
) -> ThinkingView:
    """Save the reasoning effort in app-settings.json; waits for running jobs like stage models."""
    with guard:
        app = load_app_settings(settings.app_settings_file)
        run = app.get("run")
        app["run"] = {**(run if isinstance(run, dict) else {}), "thinking": body.thinking}
        _write_app_settings(settings, app, ("thinking",))
    return ThinkingView(thinking=body.thinking)


class ReviewSettingsView(BaseModel):
    """Autonomous AI review settings saved in app-settings.json (ADR-0023)."""

    model_config = ConfigDict(extra="forbid")
    refine_mode: RefineMode = "session"
    auto_review: bool = False


def review_settings_view(settings: Settings) -> ReviewSettingsView:
    return ReviewSettingsView(
        refine_mode=settings.refine_mode,
        auto_review=settings.auto_review,
    )


def set_review_settings(
    settings: Settings, body: ReviewSettingsView, *, guard: AbstractContextManager[object]
) -> ReviewSettingsView:
    """Save default refine mode and auto-review flag in app-settings.json."""
    with guard:
        app = load_app_settings(settings.app_settings_file)
        run = app.get("run")
        app["run"] = {
            **(run if isinstance(run, dict) else {}),
            "refine_mode": body.refine_mode,
            "auto_review": body.auto_review,
        }
        _write_app_settings(settings, app, ("refine_mode", "auto_review"))
    return review_settings_view(settings)


def review_model(settings: Settings) -> ModelChoice:
    """Model used for independent editor refine and autonomous AI review (ADR-0023)."""
    return settings.review or settings.prescan_reduce


def list_provider_models(settings: Settings, conn_id: str) -> ModelListView:
    """Which models a connection offers, all free: an OpenAI-compatible endpoint's
    ``GET /models``, codex's local catalog, or the models a new ACP session advertises.

    Failures come back as text, so the page can fall back to suggestions and typing.
    """
    from yomiflow.llm.acp import ACPProvider
    from yomiflow.llm.cli import CLIProvider
    from yomiflow.llm.openai_compat import OpenAICompatProvider
    from yomiflow.llm.siwc import SiwcProvider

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
        lister = lambda: OpenAICompatProvider(profile).list_models()  # noqa: E731
    elif profile.kind == "siwc":
        lister = lambda: SiwcProvider(profile).list_models()  # noqa: E731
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


def _open_store() -> SecretStore:
    from yomiflow.llm import keys
    from yomiflow.secrets.backend import VaultLocked, load_state

    store = keys.secret_store()
    if store is not None:
        return store
    choice = load_state(secrets_dir()).choice
    if choice == "vault":
        raise coded(VaultLocked("kho mật khẩu đang khóa; mở khóa trước"), "vault_locked")
    if choice:
        raise coded(
            SecretActionError(f"kho đã chọn ({choice}) chưa mở được"),
            "secret_store_not_open",
            store=choice,
        )
    raise coded(SecretActionError("chưa chọn kho bí mật"), "secret_store_not_chosen")


# ---------------------------------------------------------------- Sign in with ChatGPT (ADR-0009)

SIGN_IN_PORT: int | None = None  # None: siwc's fixed port for the first registration
HOST_ID_FILE = "chatgpt-host.json"
SIGN_IN_URL_WAIT_S = 15.0


def _open_browser(url: str) -> None:
    """Best effort: the page also shows the link in case no browser opens. Through the opener,
    whose child gets the system libraries: webbrowser in a frozen sidecar opened nothing."""
    from yomiflow import opener

    with contextlib.suppress(OSError, ValueError):  # no opener; not an https link
        opener.open_link(url)


class ChatGptSignIn(BaseModel):
    """The app's one sign-in at a time, polled by the Settings page."""

    state: Literal["idle", "waiting", "done", "failed"] = "idle"
    url: str = ""
    detail: str = ""
    code: str = ""
    params: dict[str, str | int | float] = Field(default_factory=dict)


_sign_in_lock = threading.Lock()
_sign_in = ChatGptSignIn()
_sign_in_run = 0  # bumped per start/sign-out so a stale login thread cannot overwrite state


def chatgpt_login(
    open_browser: Callable[[str], object], keep: Callable[[], bool] | None = None
) -> None:
    """One blocking sign-in (`yomiflow chatgpt login`, and the app's background thread)."""
    from yomiflow.llm import siwc

    siwc.sign_in(
        siwc.endpoints(),
        _open_store(),
        secrets_dir() / HOST_ID_FILE,
        open_browser=open_browser,
        port=SIGN_IN_PORT,
        keep=keep,
    )


def _set_sign_in(run: int, **changes: Any) -> None:
    global _sign_in
    with _sign_in_lock:
        if run == _sign_in_run:
            _sign_in = _sign_in.model_copy(update=changes)


def chatgpt_sign_in_state() -> ChatGptSignIn:
    with _sign_in_lock:
        return _sign_in.model_copy()


def start_chatgpt_sign_in() -> ChatGptSignIn:
    """Start the browser sign-in in the background; returns once the link is known."""
    global _sign_in, _sign_in_run
    _open_store()  # a closed store fails here, as a 409, not later in the thread
    with _sign_in_lock:
        if _sign_in.state == "waiting":
            return _sign_in.model_copy()
        _sign_in_run += 1
        run = _sign_in_run
        _sign_in = ChatGptSignIn(state="waiting")
    linked = threading.Event()

    def opened(url: str) -> None:
        _set_sign_in(run, url=url)
        linked.set()
        _open_browser(url)

    def work() -> None:
        try:
            # A sign-out (or a newer start) meanwhile: the late browser reply is not saved.
            chatgpt_login(opened, keep=lambda: _sign_in_run == run)
        except Exception as exc:  # any failure is shown on the page, by code
            code, params = code_of(exc) or ("", {})
            _set_sign_in(run, state="failed", detail=str(exc)[:300], code=code, params=params)
        else:
            _set_sign_in(run, state="done")
        finally:
            linked.set()

    threading.Thread(target=work, name="chatgpt-sign-in", daemon=True).start()
    linked.wait(SIGN_IN_URL_WAIT_S)
    return chatgpt_sign_in_state()


def chatgpt_sign_out() -> ChatGptSignIn:
    """Forget the saved tokens (the account stays signed in at OpenAI's side)."""
    from yomiflow.llm import siwc

    global _sign_in, _sign_in_run
    store = _open_store()
    # One step for a login thread's `keep()` (asked under the same lock): no tokens saved
    # between the delete and the bump.
    with siwc._STORE_LOCK:
        siwc.forget_tokens(store)
        with _sign_in_lock:
            _sign_in_run += 1
            _sign_in = ChatGptSignIn()
            return _sign_in.model_copy()


def set_connection_secret(settings: Settings, conn_id: str, value: str) -> SecretInfo:
    from yomiflow.llm import keys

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


def secret_backend_view() -> SecretBackendView:
    from yomiflow.llm import keys
    from yomiflow.secrets.backend import VAULT_FILE, load_state

    root = secrets_dir()
    state = load_state(root)
    is_open = keys.secret_store() is not None
    return SecretBackendView(
        choice=state.choice,
        open=is_open,
        locked=state.choice == "vault" and not is_open,
        vault_exists=(root / VAULT_FILE).exists(),
        probe_backend=state.probe.backend if state.probe else None,
        probe_ok=state.probe.ok if state.probe else None,
    )


def setup_secret_backend(
    choice: Literal["keyring", "vault", "session"] | None, password: str | None = None
) -> SecretBackendView:
    """Same rules as ``yomiflow secrets setup``: an existing vault is unlocked, never re-created;
    a failing keyring raises BackendChoiceNeeded so the UI offers vault/session instead."""
    from yomiflow.llm import keys
    from yomiflow.secrets.backend import VAULT_FILE, load_state, setup

    if choice == "vault" or password:
        _check_password(password or "")
    if (
        choice == "vault"
        and not (secrets_dir() / VAULT_FILE).exists()
        and len(password or "") < MIN_NEW_PASSWORD_LEN
    ):
        raise coded(
            ValueError(f"mật khẩu chủ mới cần ít nhất {MIN_NEW_PASSWORD_LEN} ký tự"),
            "master_password_short",
            min=MIN_NEW_PASSWORD_LEN,
        )
    if not _unlock_lock.acquire(blocking=False):
        raise coded(SecretBusyError("đang mở kho bí mật, thử lại sau"), "secret_busy_open")
    try:
        current = keys.secret_store()
        if (choice or load_state(secrets_dir()).choice) == "session" and (
            current is not None and current.backend == "session"
        ):
            # A new SessionStore is empty: "check again" or a double submit must not wipe keys.
            return secret_backend_view()
        keys.set_secret_store(setup(secrets_dir(), choice, password=password or None))
    finally:
        _unlock_lock.release()
    return secret_backend_view()


def unlock_vault(password: str) -> SecretBackendView:
    from yomiflow.llm import keys
    from yomiflow.secrets.backend import load_state, open_saved

    if load_state(secrets_dir()).choice != "vault":
        raise coded(SecretActionError("kho đã chọn không phải vault"), "vault_not_chosen")
    _check_password(password)
    if not _unlock_lock.acquire(blocking=False):
        raise coded(SecretBusyError("đang mở khóa, thử lại sau"), "secret_busy_unlock")
    try:
        keys.set_secret_store(open_saved(secrets_dir(), password=password))
    finally:
        _unlock_lock.release()
    logger.info("vault unlocked")
    return secret_backend_view()


def lock_vault() -> SecretBackendView:
    """Forget the unlocked vault in this process; runners already built keep their key."""
    from yomiflow.llm import keys
    from yomiflow.secrets.backend import load_state

    if load_state(secrets_dir()).choice != "vault":
        raise coded(SecretActionError("chỉ vault mới khóa được"), "vault_only_lock")
    # Waits for a running unlock (one key derivation): otherwise it would finish after this
    # and leave the vault open while the UI shows it locked.
    with _unlock_lock:
        keys.set_secret_store(None)
    return secret_backend_view()


def volume_budget(conn: sqlite3.Connection, settings: Settings, volume_id: int) -> Budget:
    """The cap covers everything already spent on this volume, across runs.

    Every paid path builds its budget here, so this is also where an archived volume (replaced
    by a reimport) is refused before any money is spent on it.
    """
    repo.require_active(conn, volume_id, missing_ok=True)
    return Budget(settings.budget_usd, spent_usd=repo.volume_cost(conn, volume_id).cost_usd)


class RetryNotice:
    """Puts a waiting retry in a job's progress line, then the last real line back.

    Without it the app sat on "bắt đầu" for the whole backoff while the network was down
    (trial report 2026-12-18). Wrap the job's progress with :meth:`report` and pass the
    notice as a runner's ``on_retry``; parallel workers share it. In the pipeline the
    progress given here is the step's own report, which adds "2/5 Dịch: " itself.
    """

    def __init__(self, progress: Progress | None) -> None:
        self._progress = progress
        self._lock = threading.Lock()
        # What the line said before any report of this job: the pipeline's "bắt đầu".
        self._last: tuple[float, str] = (0.0, "bắt đầu")
        self._showing = False

    def report(self, frac: float, message: str) -> None:
        with self._lock:  # held while calling out: a stale line must never overwrite a newer
            self._last = (frac, message)
            self._showing = False
            if self._progress is not None:
                self._progress(frac, message)

    def __call__(self, retrying: Retrying | None) -> None:
        if self._progress is None:
            return
        with self._lock:
            frac, message = self._last
            if retrying is None:
                if not self._showing:
                    return
                self._showing = False
            else:
                self._showing = True
                # Fixed forms: the app translates them (desktop/app/src/lib/progress.ts).
                what = "mất kết nối tới model" if retrying.lost else "model bận"
                message = f"{what}, thử lại lần {retrying.attempt + 1}/{retrying.attempts}"
            self._progress(frac, message)


def make_runner(
    choice: ModelChoice,
    settings: Settings,
    volume_id: int | None,
    budget: Budget,
    on_retry: OnRetry | None = None,
    *,
    purpose_prefix: str = "",
) -> LLMRunner:
    from yomiflow.llm.catalog import entry_for
    from yomiflow.llm.connections import app_name, local_server_down

    profile = settings.providers.get(choice.provider)
    if profile is not None and local_server_down(profile):
        # A closed port would cost every scene the whole retry backoff (~40 s) and end in
        # "transient failure"; one loopback connect says what is wrong now.
        entry = entry_for(profile.name)
        app = app_name(entry.label) if entry else profile.name
        raise coded(
            LocalServerDownError(
                f"{app} chưa chạy ({profile.base_url}): mở {app} rồi chạy lại lệnh"
            ),
            "ai_not_running",
            app=app,
            models=str(choice),
        )
    return LLMRunner(
        make_provider(choice.provider, settings.providers),
        budget=budget,
        recorder=_Recorder(settings.db_path, volume_id, purpose_prefix),
        on_retry=on_retry,
    )


@_locked
def prescan(
    settings: Settings,
    volume_id: int,
    *,
    compact_reduce: bool = False,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> Bible:
    # A broken user rule file must stop the run before anything is paid for.
    rules = address_rules()
    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
    notice = RetryNotice(progress)
    return run_prescan(
        settings.db_path,
        volume_id,
        map_runner=make_runner(settings.prescan_map, settings, volume_id, budget, notice),
        map_model=settings.prescan_map.model,
        reduce_runner=make_runner(settings.prescan_reduce, settings, volume_id, budget, notice),
        reduce_model=settings.prescan_reduce.model,
        concurrency=settings.concurrency,
        progress=notice.report if progress is not None else None,
        cancel=cancel,
        before_call=offpeak_gate(settings, cancel),
        rules=rules,
        checkpoint_reduce=True,
        compact_reduce=compact_reduce,
    )


class Imported(BaseModel):
    volume_id: int
    chapters: int
    segments: int
    source_lang: str = "en"  # what import detected or was told (ADR-0018)


def import_book(
    settings: Settings,
    path: Path,
    *,
    series: str = "",
    volume: int | None = None,
    title: str | None = None,
    encoding: str | None = None,
    source_name: str | None = None,
    source_lang: SourceLang | None = None,
) -> Imported:
    """Add a book (EPUB, TXT, or via Calibre) to the library; see ``project.import_epub``."""
    from yomiflow.project import import_epub

    with open_db(settings.db_path) as conn:
        vid = import_epub(
            conn,
            path,
            books_dir=settings.books_dir,
            series=series,
            volume=volume,
            title=title,
            session_cap=settings.session_token_cap,
            encoding=encoding,
            source_name=source_name,
            source_lang=source_lang,
        )
        return Imported(
            volume_id=vid,
            chapters=len(repo.list_chapters(conn, vid)),
            segments=len(repo.list_segments(conn, volume_id=vid)),
            source_lang=repo.get_volume(conn, vid).source_lang,
        )


class SeriesLine(Estimate):
    ordinal: int
    title: str


class SeriesEstimate(BaseModel):
    """Every active volume of a series, in order, and what the rest of it would cost."""

    series: str
    volumes: list[SeriesLine]
    total_usd: float | None  # None: a model without a known price
    minutes: float
    spent_usd: float  # already spent on the series (what --series-budget counts)


def estimate_series(settings: Settings, series_name: str) -> SeriesEstimate:
    with open_db(settings.db_path) as conn:
        series = repo.find_series(conn, series_name)
        if series is None:
            raise coded(
                StoreError(f"không có bộ truyện tên {series_name!r}"),
                "series_unknown",
                name=series_name,
            )
        lines = [
            SeriesLine(
                **estimate_volume(conn, settings, v.id).model_dump(),
                ordinal=v.ordinal,
                title=v.title,
            )
            for v in sorted(repo.list_volumes(conn, series_id=series.id), key=lambda v: v.ordinal)
        ]
        spent = repo.series_cost(conn, series.id)
    costs = [(e.phase1_usd, e.phase2_usd) for e in lines]
    priced = all(a is not None and b is not None for a, b in costs)
    return SeriesEstimate(
        series=series.name,
        volumes=lines,
        total_usd=sum((a or 0.0) + (b or 0.0) for a, b in costs) if priced else None,
        minutes=sum(e.phase1_minutes + e.phase2_minutes for e in lines),
        spent_usd=spent,
    )


def estimate(settings: Settings, volume_id: int) -> Estimate:
    """Cost/time guide for the rest of a volume (measured ratios, not a quote)."""
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        return estimate_volume(conn, settings, volume_id)


def remove_volume(settings: Settings, volume_id: int) -> repo.VolumeRow:
    """Archive a volume: hidden and locked, every row kept (ADR-0001).

    Under the volume lock: a run in another process (CLI) must not keep paying for, and
    writing into, a volume that disappeared under it; a held lock is a ``StoreError``.
    Returns the archived row.
    """
    with (
        volume_lock(settings, volume_id),
        open_db(settings.db_path) as conn,
        transaction(conn),
    ):
        repo.require_active(conn, volume_id)
        ordinal = repo.get_volume(conn, volume_id).ordinal  # archiving frees it; restore reuses it
        repo.archive_volume(conn, volume_id)
        repo.add_event(conn, volume_id=volume_id, kind="removed", payload={"ordinal": ordinal})
        return repo.get_volume(conn, volume_id)


def removed_volumes(settings: Settings) -> list[repo.VolumeRow]:
    """Archived volumes that ``restore_volume`` may bring back: removed, not replaced."""
    with open_db(settings.db_path) as conn:
        return [
            v
            for v in repo.list_volumes(conn, archived=True)
            if v.archived_at is not None
            and repo.latest_event(conn, volume_id=v.id, kind="replaced") is None
        ]


def restore_volume(settings: Settings, volume_id: int) -> repo.VolumeRow:
    """Bring a removed volume back, under its old number when that is still free.

    A volume a reimport replaced is not restored: its replacement holds the same book and
    every carried edit, so two active copies would split the work. For the same reason a
    volume whose book was imported again after it was removed stays archived.
    """
    with (
        volume_lock(settings, volume_id),
        open_db(settings.db_path) as conn,
        transaction(conn),
    ):
        vol = repo.get_volume(conn, volume_id)
        if vol.archived_at is None:
            raise coded(
                StoreError(f"tập {volume_id} không nằm trong mục Đã gỡ"),
                "volume_not_archived",
                volume=volume_id,
            )
        by = repo.latest_event(conn, volume_id=volume_id, kind="replaced")
        if by is not None:
            raise coded(
                StoreError(
                    f"tập {volume_id} đã được thay bằng tập {by['by']} (nhập lại); dùng tập đó"
                ),
                "volume_replaced",
                volume=volume_id,
                by=int(by["by"]),
            )
        active = repo.list_volumes(conn, series_id=vol.series_id)
        twin = next((v for v in active if v.source_sha256 == vol.source_sha256), None)
        if twin is not None:
            raise coded(
                StoreError(f"tập {twin.id} (T{twin.ordinal}) đã chứa đúng sách này; dùng tập đó"),
                "volume_twin",
                volume=twin.id,
                ordinal=twin.ordinal,
            )
        removed = repo.latest_event(conn, volume_id=volume_id, kind="removed") or {}
        taken = {v.ordinal for v in active}
        ordinal = int(removed.get("ordinal") or 0)
        if ordinal < 1 or ordinal in taken:
            ordinal = max(taken, default=0) + 1
        repo.unarchive_volume(conn, volume_id, ordinal=ordinal)
        repo.add_event(conn, volume_id=volume_id, kind="restored", payload={"ordinal": ordinal})
        return repo.get_volume(conn, volume_id)


@_locked
def reimport(
    settings: Settings,
    volume_id: int,
    epub: Path | None = None,
    *,
    encoding: str | None = None,
    source_name: str | None = None,
    force: bool = False,
    source_lang: SourceLang | None = None,
) -> ReimportReport:
    """Re-segment a volume (stored source or a fixed book), carry translations, run QA."""
    with open_db(settings.db_path) as conn:
        report = reimport_volume(
            conn,
            volume_id,
            epub,
            books_dir=settings.books_dir,
            session_cap=settings.session_token_cap,
            encoding=encoding,
            source_name=source_name,
            force=force,
            source_lang=source_lang,
        )
        run_qa(conn, report.volume_id)
    _carry_reference(settings, volume_id, report.volume_id)
    return report


@_locked
def fix_pronouns(
    settings: Settings,
    volume_id: int,
    *,
    standalone: bool = False,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> RunStats:
    """Redo the lines with open pronoun warnings, one targeted request per scene."""
    with open_db(settings.db_path) as conn:
        problems: dict[int, list[str]] = {}
        for issue in repo.list_qa_issues(conn, volume_id=volume_id):
            if issue.code == "pronoun" and issue.segment_id is not None:
                problems.setdefault(issue.segment_id, []).append(issue.message)
    if not problems:
        return RunStats()
    eng = translator(settings, volume_id, progress=progress, cancel=cancel)
    with _live_route(volume_id, eng):
        stats = eng.fix_pronouns(volume_id, problems, standalone=standalone)
    with open_db(settings.db_path) as conn:
        run_qa(conn, volume_id, segment_ids=list(problems))
    return stats


MAX_REDO_LINES = 2000
REDO_DEFAULT_REASON = "Người đọc muốn một bản dịch khác cho dòng này."


@_locked
def retranslate_segments(
    settings: Settings,
    volume_id: int,
    segment_ids: list[int],
    *,
    issue_code: str | None = None,
    note: str = "",
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> RunStats:
    """Translate chosen lines again inside their replayed scene (job ``segments``, redo-v1).

    The lines are ``segment_ids`` plus every line with an open QA issue ``issue_code``, worked
    out here from the volume's own rows: ids of another volume, untranslated lines and hand
    edits are dropped. Each line is sent with ``note`` or, without one, its open QA findings.
    """
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        own = {s.id for s in repo.list_segments(conn, volume_id=volume_id)}
        findings: dict[int, list[str]] = {}
        for issue in repo.list_qa_issues(conn, volume_id=volume_id):
            if issue.segment_id is not None:
                findings.setdefault(issue.segment_id, []).append(issue.message)
        wanted = [i for i in segment_ids if i in own]
        missing = len(set(segment_ids) - own)
        if issue_code:
            wanted += [
                i.segment_id
                for i in repo.list_qa_issues(conn, volume_id=volume_id)
                if i.code == issue_code and i.segment_id is not None
            ]
        wanted = list(dict.fromkeys(wanted))  # one line with two issues counts once
        trs = repo.get_translations(conn, wanted)
    problems: dict[int, list[str]] = {}
    skipped = RunStats(skipped_missing=missing)
    for sid in wanted[:MAX_REDO_LINES]:
        tr = trs.get(sid)
        if tr is None or tr.human_locked:
            # Counted, so "0 lines" says why instead of looking like a silent failure.
            if tr is None:
                skipped.skipped_untranslated += 1
            else:
                skipped.skipped_locked += 1
            continue
        reasons = [note.strip()] if note.strip() else findings.get(sid, [])
        problems[sid] = list(dict.fromkeys(reasons)) or [REDO_DEFAULT_REASON]
    if not problems:
        return skipped
    eng = translator(settings, volume_id, progress=progress, cancel=cancel)
    with _live_route(volume_id, eng):
        stats = eng.fix_lines(volume_id, problems, mode="redo")
    stats = stats.model_copy(
        update={
            "skipped_locked": skipped.skipped_locked,
            "skipped_untranslated": skipped.skipped_untranslated,
            "skipped_missing": skipped.skipped_missing,
            "segments_sent": len(problems),
        }
    )
    with open_db(settings.db_path) as conn:
        run_qa(conn, volume_id, segment_ids=list(problems))
    return stats


class ReplaceQuery(BaseModel):
    # At least one visible character: a blank search would touch every line with a space.
    find: str = Field(min_length=1, pattern=r"\S")
    replace: str = ""
    scope: Literal["volume", "series"] = "volume"
    ignore_case: bool = False
    whole_word: bool = False


class ReplacePreview(BaseModel):
    matches: list[Replacement]  # ``error`` set = cannot be applied (placeholders would break)
    truncated: bool  # more than MAX_REPLACEMENTS: narrow the search


class ReplaceApplied(BaseModel):
    applied: int
    skipped: int  # invalid, or the text changed since the preview
    preview: ReplacePreview  # what still matches afterwards


def _replace_volumes(conn: sqlite3.Connection, volume_id: int, scope: str) -> list[int]:
    vol = repo.get_volume(conn, volume_id)
    if scope != "series":
        return [vol.id]
    return [v.id for v in repo.list_volumes(conn, series_id=vol.series_id)]  # active ones only


def find_replace(settings: Settings, volume_id: int, q: ReplaceQuery) -> ReplacePreview:
    """Translations containing ``q.find`` (literal) and what a replace would make of them."""
    with open_db(settings.db_path) as conn:
        found = find_replacements(
            conn,
            _replace_volumes(conn, volume_id, q.scope),
            q.find,
            q.replace,
            ignore_case=q.ignore_case,
            whole_word=q.whole_word,
        )
    return ReplacePreview(matches=found, truncated=len(found) >= MAX_REPLACEMENTS)


def apply_replace(
    settings: Settings,
    volume_id: int,
    q: ReplaceQuery,
    segment_ids: list[int],
    *,
    lock: bool = False,
) -> ReplaceApplied:
    """Apply a previewed replace to the picked lines; ``lock`` makes them hand edits.

    The targets are recomputed from the query here; ``segment_ids`` only narrows them, so a
    stale page cannot write lines the search no longer matches.
    """
    picked = set(segment_ids)
    with open_db(settings.db_path) as conn:
        volumes = _replace_volumes(conn, volume_id, q.scope)
        for v in volumes:
            repo.require_active(conn, v)
    # Every touched volume's lock (StoreError → 409 if a run holds one): a job running there
    # would pay for lines the hand edits then lock away.
    with contextlib.ExitStack() as locks, open_db(settings.db_path) as conn:
        for v in volumes:
            locks.enter_context(volume_lock(settings, v))
        found = find_replacements(
            conn, volumes, q.find, q.replace, ignore_case=q.ignore_case, whole_word=q.whole_word
        )
        chosen = [m for m in found if m.segment_id in picked]
        applied, skipped = apply_replacements(conn, chosen, lock=lock)
        skipped += len(picked - {m.segment_id for m in found})
        for v in {m.volume_id for m in chosen}:
            run_qa(conn, v, segment_ids=[m.segment_id for m in chosen if m.volume_id == v])
    return ReplaceApplied(
        applied=applied, skipped=skipped, preview=find_replace(settings, volume_id, q)
    )


def _utcnow() -> datetime:
    return datetime.now(UTC)


def offpeak_gate(
    settings: Settings, cancel: threading.Event | None
) -> Callable[[str], None] | None:
    """Before-call hook that waits out DeepSeek's full-price hours; None when not asked.

    Naps are at most a minute and double as the stop check, so Stop is noticed quickly. Models
    of other providers have no half-price window and never wait.
    """
    if not settings.offpeak_only:
        return None
    stop = cancel or threading.Event()
    # A DeepSeek model through a gateway has no half-price window to wait for. The hook only
    # sees the model id: when map and reduce share one through different providers, wait if
    # either is DeepSeek's own API.
    vendors: dict[str, set[str | None]] = {}
    for c in (settings.prescan_map, settings.prescan_reduce):
        vendors.setdefault(c.model, set()).add(vendor_of(settings.providers.get(c.provider)))

    def gate(model: str) -> None:
        if not any(has_offpeak(model, v) for v in vendors.get(model, {None})):
            return
        while (wait := seconds_until_offpeak(_utcnow())) > 0:
            if stop.wait(min(wait, 60.0)):
                raise PrescanCancelled

    return gate


def approve_bible(settings: Settings, volume_id: int, *, confirm_edges: bool = True) -> bool:
    """Mark the bible of a volume as reviewed (the queue will not translate before this).

    A real review also confirms the volume's proposed pronoun edges, so a later volume can
    only propose changing them; the unattended queue (``--auto-approve``) passes False.
    """
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        vol = repo.get_volume(conn, volume_id)
        if confirm_edges:
            with transaction(conn):
                bible = load_bible(conn, vol.series_id)
                if confirm_volume_edges(bible, vol.ordinal):
                    save_bible(conn, vol.series_id, bible)
        return repo.approve_bible(conn, volume_id)


class QueueResult(BaseModel):
    translated: list[int] = Field(default_factory=list)  # volumes whose Phase 2 completed now
    waiting_for: int | None = None  # the volume whose bible needs your review
    failed: int | None = None  # the volume where a run stopped with an error
    error: str = ""
    # When ``failed`` stopped on failed lines (no ``cause`` then); for the app's series job,
    # not serialized so the CLI's --json stays as it was.
    segments_failed: int = Field(default=0, exclude=True)
    # The exception behind ``failed``, so the CLI can give it its own exit code (budget,
    # quota, key); not serialized.
    cause: Exception | None = Field(default=None, exclude=True)

    model_config = {"arbitrary_types_allowed": True}


def run_queue(
    settings: Settings,
    series_name: str,
    *,
    auto_approve: bool = False,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
    series_budget_usd: float | None = None,
) -> QueueResult:
    """Translate a series volume by volume: Phase 1, then your review, then Phase 2.

    Volumes go in order because each one's bible builds on the previous ones. The queue stops
    at the first volume whose bible is not approved (rerun after ``approve``), so it can run
    overnight up to that gate; ``auto_approve`` is for runs where you accept the bible as is.
    Everything resumes from checkpoints, and finished volumes cost nothing.

    ``series_budget_usd`` caps what the whole series may have cost (every run, removed volumes
    included): each volume may spend what is left of it, never more than its own cap.
    """
    with open_db(settings.db_path) as conn:
        # Typed by a person: case and composed/decomposed letters must not matter (exact wins).
        series = repo.find_series(conn, series_name)
        if series is None:
            raise coded(
                StoreError(f"không có bộ truyện tên {series_name!r}"),
                "series_unknown",
                name=series_name,
            )
    return run_series_queue(
        settings,
        series.id,
        auto_approve=auto_approve,
        progress=progress,
        cancel=cancel,
        series_budget_usd=series_budget_usd,
    )


QueueStep = Literal["prescan", "translate"]


def queue_volumes(settings: Settings, series_id: int) -> list[repo.VolumeRow]:
    """The series' active volumes the queue still has work on, in order (404: no series)."""
    with open_db(settings.db_path) as conn:
        repo.get_series(conn, series_id)
        volumes = sorted(repo.list_volumes(conn, series_id=series_id), key=lambda v: v.ordinal)
        return [v for v in volumes if not _queue_finished(conn, settings, v)]


def _queue_finished(conn: sqlite3.Connection, settings: Settings, vol: repo.VolumeRow) -> bool:
    dry = settings.translate.provider == repo.DRY_RUN_MODEL
    # A --dry-run marks a volume translated and read ahead with echo: not done for real.
    return vol.status == "translated" and (dry or not repo.has_dry_run(conn, vol.id))


def run_series_queue(
    settings: Settings,
    series_id: int,
    *,
    auto_approve: bool = False,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
    series_budget_usd: float | None = None,
    on_step: Callable[[int, QueueStep], None] | None = None,
    only: Collection[int] | None = None,
) -> QueueResult:
    """:func:`run_queue` by series id; ``on_step(volume_id, step)`` is told before each paid
    step, so the app's series job can follow the volume it is on (ADR-0021). ``only``: the
    volumes the app's job holds; one imported after it started is not its to translate."""
    with open_db(settings.db_path) as conn:
        repo.get_series(conn, series_id)
        volumes = sorted(repo.list_volumes(conn, series_id=series_id), key=lambda v: v.ordinal)
    if only is not None:
        volumes = [v for v in volumes if v.id in only]
    result = QueueResult()
    for vol in volumes:
        with open_db(settings.db_path) as conn:
            vol = repo.get_volume(conn, vol.id)
            dry = settings.translate.provider == repo.DRY_RUN_MODEL
            finished = _queue_finished(conn, settings, vol)
            have_bible = repo.prescan_done(conn, vol.id, dry_run=dry) is not None
        if finished:
            continue
        try:
            run = _within_series_budget(settings, series_id, vol.id, series_budget_usd)
            # The one-button run's rule: a chapter whose map failed is read again (only it is
            # paid), and a notebook that still misses chapters is not translated with.
            if not have_bible or prescan_map_failures(settings, vol.id):
                if on_step is not None:
                    on_step(vol.id, "prescan")
                prescan(run, vol.id, progress=progress, cancel=cancel)
                if failed_maps := prescan_map_failures(settings, vol.id):
                    chapters = ", ".join(map(str, failed_maps))
                    raise coded(
                        StoreError(
                            f"đọc trước lỗi ở chương {chapters}; chạy lại queue để thử lại các "
                            "chương đó"
                        ),
                        "prescan_failed",
                        chapters=chapters,
                    )
            with open_db(settings.db_path) as conn:
                # After reading ahead: a notebook that just changed waits for a new review.
                approved = repo.bible_approved(conn, vol.id)
            if not approved:
                if not auto_approve:
                    result.waiting_for = vol.id
                    return result
                approve_bible(run, vol.id, confirm_edges=False)
            if on_step is not None:
                on_step(vol.id, "translate")
            stats = translate(run, vol.id, progress=progress, cancel=cancel)
        except (LLMError, StoreError, PrescanCancelled, Cancelled) as exc:
            error = str(exc)
            if isinstance(exc, NotFoundError):
                error = f"không tìm thấy {error}"  # the error names only what was missing
            result.failed, result.error = vol.id, error  # cause keeps the kind
            result.cause = exc
            return result
        if stats.segments_failed == 0:
            result.translated.append(vol.id)
        else:
            result.failed = vol.id
            result.segments_failed = stats.segments_failed
            result.error = f"{stats.segments_failed} đoạn bị lỗi; chạy lại queue để thử lại"
            return result
    return result


def _within_series_budget(
    settings: Settings, series_id: int, volume_id: int, cap_usd: float | None
) -> Settings:
    """Settings whose volume cap leaves the series inside ``cap_usd`` (unchanged without one)."""
    if cap_usd is None:
        return settings
    with open_db(settings.db_path) as conn:
        left = cap_usd - repo.series_cost(conn, series_id)
        here = repo.volume_cost(conn, volume_id).cost_usd
    if left <= 0:
        raise coded(
            BudgetExceededError(
                f"đã tiêu hết ngân sách cả bộ (--series-budget {cap_usd:.2f} USD); nâng mức "
                "rồi chạy lại hàng đợi"
            ),
            "series_budget_exceeded",
            limit=f"{cap_usd:.2f}",
        )
    cap = here + left if settings.budget_usd is None else min(settings.budget_usd, here + left)
    return settings.model_copy(update={"budget_usd": cap})


def prescan_map_failures(settings: Settings, volume_id: int) -> list[int]:
    """Chapters whose map failed in the latest Phase 1 run (a rerun retries only those)."""
    with open_db(settings.db_path) as conn:
        done = repo.latest_event(conn, volume_id=volume_id, kind="prescan.done")
    return [int(c) for c in (done or {}).get("map_failed", [])]


_skipped_said: set[tuple[str, str]] = set()
_skipped_lock = threading.Lock()


def _say_skipped(msg: str, choice: ModelChoice, exc: Exception, *, chosen: bool) -> None:
    """An optional model left out for a missing key. The built-in default fallback was never
    chosen, so it is only INFO; a model the user picked is a WARNING once per process (every
    translate, fix and retranslate builds a translator)."""
    if chosen:
        with _skipped_lock:
            first = (msg, str(choice)) not in _skipped_said
            _skipped_said.add((msg, str(choice)))
        if first:
            logger.warning(msg, choice, exc)
            return
    logger.info(msg, choice, exc)


def translator(
    settings: Settings,
    volume_id: int,
    *,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> Translator:
    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
    tr = settings.translate
    fb = settings.fallback
    for choice in (tr, fb):
        if choice is not None and choice.model.endswith(":free"):
            # ADR-0008: Phase 2 must not depend on rate-limited free tiers.
            raise _free_refused(ProviderError, choice, "bước dịch")
    notice = RetryNotice(progress)
    fallback = None
    if fb is not None and model_family(fb.provider, fb.model, settings.providers) != model_family(
        tr.provider, tr.model, settings.providers
    ):
        try:
            fallback = (make_runner(fb, settings, volume_id, budget, notice), fb.model)
        except (MissingAPIKeyError, LocalServerDownError) as exc:
            # The refusal fallback is optional; a missing key must not block the main model.
            _say_skipped(
                'bỏ qua model dự phòng %s: %s (đặt fallback = "none" trong config.toml để tắt hẳn)',
                fb,
                exc,
                chosen=fb != Settings.model_fields["fallback"].default,
            )
    chain: list[RouteEntry] = []
    for choice in settings.translate_chain:
        if choice.model.endswith(":free"):
            raise _free_refused(ProviderError, choice, "bước dịch")
        try:
            runner = make_runner(choice, settings, volume_id, budget, notice)
        except (MissingAPIKeyError, LocalServerDownError) as exc:
            # Like the refusal fallback: a chain model without a key is left out, not fatal.
            _say_skipped("bỏ qua model %s trong tuyến: %s", choice, exc, chosen=True)
            continue
        family = model_family(choice.provider, choice.model, settings.providers)
        chain.append(RouteEntry(runner, choice.model, family))
    eng = Translator(
        settings.db_path,
        runner=make_runner(settings.translate, settings, volume_id, budget, notice),
        model=settings.translate.model,
        family=model_family(tr.provider, tr.model, settings.providers),
        chain=chain,
        fallback=fallback,
        concurrency=settings.concurrency,
        session_cap=settings.session_token_cap,
        thinking=settings.thinking,
        temperature=settings.temperature,
        max_output_tokens=settings.max_output_tokens,
        offpeak_only=settings.offpeak_only,
        dynamic_bible=settings.dynamic_bible,
        compact_tags=settings.compact_tags,
        progress=notice.report if progress is not None else None,
        cancel=cancel,
    )
    eng.on_switch = functools.partial(_record_switch, settings.db_path, volume_id)
    eng.retry_notice = notice
    return eng


class UncoveredDocument(BaseModel):
    """A chapter file import could not fully turn into lines: its text stays in English."""

    doc: str
    missing: int  # letters outside every line
    total: int  # letters in the file; 0 = the file is missing or cannot be read


class VolumeSummary(BaseModel):
    """What `yomiflow status` and GET /api/v1/volumes/{id} show; counted in SQL."""

    volume: repo.VolumeRow
    chapters: list[repo.ChapterRow]
    segments: int
    translated: int
    open_issues: int
    stale: int = 0  # old text after a failed re-translation: the app asks before exporting it
    dry_run: int = 0  # lines holding a --dry-run's echo (English): run through, not translated
    cost: repo.CostSummary
    jobs: list[repo.JobRow]
    running_job: int | None  # the web/sidecar job manager's running job, when known
    # Lines per chapter for the contents, so the page needs no list of every line.
    chapter_progress: list[repo.ChapterProgress] = []
    uncovered: list[UncoveredDocument] = []  # what `yomiflow import` warns about


class VolumeCard(repo.VolumeRow):
    """One book on the desktop shelf (ADR-0013): the volume plus what its cover and chip
    show, counted in SQL so the shelf needs no request per book."""

    segments: int
    translated: int
    open_issues: int
    exported: bool
    has_cover: bool


def library(settings: Settings) -> list[VolumeCard]:
    with open_db(settings.db_path) as conn:
        rows = []
        for vol in repo.list_volumes(conn):
            total, done, issues = repo.volume_progress(conn, vol.id)
            exported = repo.latest_event(conn, volume_id=vol.id, kind="export") is not None
            rows.append((vol, total, done, issues, exported))
    # Covers are looked up after the connection is closed: it reads zips, not the DB.
    return [
        VolumeCard(
            **vol.model_dump(),
            segments=total,
            translated=done,
            open_issues=issues,
            exported=exported,
            has_cover=has_cover(
                source_file(vol.source_path, settings.books_dir), vol.source_sha256
            ),
        )
        for vol, total, done, issues, exported in rows
    ]


def all_chapters(settings: Settings) -> list[repo.ChapterRow]:
    """The chapters of every volume in the library, for the app's quick search."""
    with open_db(settings.db_path) as conn:
        return repo.list_active_chapters(conn)


def duplicate_series(settings: Settings) -> list[list[repo.SeriesRow]]:
    with open_db(settings.db_path) as conn:
        return repo.duplicate_series(conn)


def volume_summary(
    settings: Settings, volume_id: int, *, running_job: int | None = None
) -> VolumeSummary:
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        total, done, issues = repo.volume_progress(conn, volume_id)
        return VolumeSummary(
            volume=vol,
            chapters=repo.list_chapters(conn, volume_id),
            segments=total,
            translated=done,
            open_issues=issues,
            stale=repo.count_stale(conn, volume_id),
            dry_run=repo.count_dry_run(conn, volume_id),
            cost=repo.volume_cost(conn, volume_id),
            jobs=repo.list_jobs(conn, volume_id=volume_id, limit=5),
            running_job=running_job,
            chapter_progress=repo.chapter_progress(conn, volume_id),
            uncovered=[
                UncoveredDocument.model_validate(doc)
                for doc in (
                    repo.latest_event(conn, volume_id=volume_id, kind="coverage") or {}
                ).get("documents", [])
            ],
        )


# ---------------------------------------------------------------- model route of a running job
# ADR-0008: the user changes models without stopping the job; it applies at the next scene.
ROUTE_EVENT = "route"
_live_lock = threading.Lock()
_live: dict[int, Translator] = {}  # volume id → translator of the running job (one per volume)


class RouteError(Exception):
    """No translating job to switch, or a model that cannot be used."""


class RouteView(BaseModel):
    running: bool  # a translate-like job of this volume runs in this process
    models: list[str]  # the running route, else the configured one
    active: str | None  # model translating now (None when no job runs)
    pending: list[str] | None  # switch queued for the next scene


def _record_switch(
    db_path: Path, volume_id: int, reason: str, model: str, route: list[str]
) -> None:
    with open_db(db_path) as conn:
        repo.add_event(
            conn,
            volume_id=volume_id,
            kind=ROUTE_EVENT,
            payload={"reason": reason, "model": model, "route": route},
        )


@contextlib.contextmanager
def _live_route(volume_id: int, eng: Translator) -> Iterator[Translator]:
    with _live_lock:
        _live[volume_id] = eng
    try:
        yield eng
    finally:
        with _live_lock:
            if _live.get(volume_id) is eng:
                del _live[volume_id]


def route_view(settings: Settings, volume_id: int) -> RouteView:
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)  # NotFoundError for an unknown id
    with _live_lock:
        eng = _live.get(volume_id)
    if eng is None:
        configured = [settings.translate, *settings.translate_chain]
        return RouteView(
            running=False, models=[str(c) for c in configured], active=None, pending=None
        )
    state = eng.route_state()
    return RouteView(
        running=True, models=state.models, active=state.models[state.active], pending=state.pending
    )


def switch_route(settings: Settings, volume_id: int, specs: list[str]) -> RouteView:
    """Queue ``specs`` (``provider:model``, first = primary) for the running job's next scene.

    The new runners spend from the job's own Budget: a fresh one from the DB would let the two
    together pass the volume cap. Raises RouteError when nothing translates this volume now.
    """
    from yomiflow.config import ConfigError

    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)  # NotFoundError for an unknown id
    with _live_lock:
        eng = _live.get(volume_id)
    if eng is None:
        raise coded(
            RouteError("tập này không có job dịch đang chạy; đổi model trong cài đặt"),
            "route_no_job",
        )
    if not specs:
        raise coded(ValueError("tuyến cần ít nhất một model"), "route_empty")
    budget = eng.route_state().budget
    entries: list[RouteEntry] = []
    for spec in specs:
        try:
            choice = ModelChoice.parse(spec)
        except ConfigError as err:
            raise ValueError(str(err)) from None
        # Bad input is 422 (ValueError); 409 (RouteError) stays for states the user fixes
        # elsewhere: no running job, a key not configured yet.
        if choice.model.endswith(":free"):
            raise _free_refused(ValueError, choice, "bước dịch")
        try:
            # The job's retry notice, so retries on the new route show in its progress too.
            runner = make_runner(choice, settings, volume_id, budget, eng.retry_notice)
        except (MissingAPIKeyError, LocalServerDownError) as err:
            # Keeps the cause's code ("api_key_missing", "ai_not_running") for the app.
            found = code_of(err)
            conflict = RouteError(f"{choice}: {err}")
            raise (coded(conflict, found[0], **found[1]) if found else conflict) from None
        except ProviderError as err:  # unknown provider or a broken profile
            raise ValueError(f"{choice}: {err}") from None
        family = model_family(choice.provider, choice.model, settings.providers)
        entries.append(RouteEntry(runner, choice.model, family))
    eng.switch_route(entries)
    with _live_lock:
        ended = _live.get(volume_id) is not eng
    if ended:
        # The job finished between the lookup and the queueing: nothing will apply it.
        raise coded(RouteError("job vừa kết thúc trước khi đổi được model"), "route_job_ended")
    logger.info("route switch queued for volume %d: %s", volume_id, specs)
    return route_view(settings, volume_id)


# A sample chapter is real prose, not a cover, contents page or credits: enough text, and lines
# longer than a list of titles.
SAMPLE_MIN_CHARS = 500
SAMPLE_MIN_AVG_CHARS = 25


class SampleChoice(BaseModel):
    chapter_id: int
    title: str  # the chapter's heading, else "#<ordinal>"
    share: float  # of the volume's source text, to price the trial


def sample_chapter(settings: Settings, volume_id: int) -> SampleChoice:
    """The chapter a trial translation uses: the first one that reads like prose (else the
    longest), so the reader judges the voice before paying for the volume."""
    with open_db(settings.db_path) as conn:
        chapters = repo.list_chapters(conn, volume_id)
        texts: dict[int, list[str]] = {c.id: [] for c in chapters}
        for s in repo.list_segments(conn, volume_id=volume_id):
            texts.setdefault(s.chapter_id, []).append(s.plain_text)
    sizes = {cid: sum(map(len, lines)) for cid, lines in texts.items() if lines}
    total = sum(sizes.values())
    if not total:
        raise coded(ValueError("tập này không có chữ để dịch"), "volume_no_text")
    prose = (
        cid  # reading order
        for cid, size in sizes.items()
        if size >= SAMPLE_MIN_CHARS and size / len(texts[cid]) >= SAMPLE_MIN_AVG_CHARS
    )
    pick = next(prose, max(sizes, key=lambda cid: sizes[cid]))
    ch = next(c for c in chapters if c.id == pick)
    return SampleChoice(
        chapter_id=pick, title=ch.title.strip() or f"#{ch.ordinal}", share=sizes[pick] / total
    )


# ------------------------------------------------------------------ blind model comparison
# ADR-0020: the sample chapter is translated by two models, each in a scratch copy of the
# database, and shown as A and B in an order drawn here; which model wrote which side is told
# only once the reader has picked. The volume's own translations are never touched.
COMPARE_RUN_EVENT = "compare.run"
COMPARE_PICK_EVENT = "compare.pick"
# llm_call.purpose prefix: a comparison's cost is counted apart from the volume's translation.
COMPARE_PURPOSE = "compare."
CompareLabel = Literal["A", "B"]
CompareChoice = Literal["A", "B", "same"]
COMPARE_LABELS: tuple[CompareLabel, CompareLabel] = ("A", "B")


class CompareSide(BaseModel):
    model: str  # provider:model
    cost_usd: float  # what this side's translation cost (0 when served from the cache)
    failed: int  # lines the model gave no usable text for


class CompareLine(BaseModel):
    segment_id: int
    source: str  # the English line as plain text (placeholder tags stay in a and b)
    a: str | None  # None: no usable line from that model
    b: str | None


class CompareVerdict(BaseModel):
    """The reader's pick and, now that it is made, which model wrote each side."""

    run_id: int
    volume_id: int
    chapter: str
    choice: CompareChoice
    winner: str | None  # model of the side picked; None for "about the same"
    A: CompareSide
    B: CompareSide
    picked_at: str


class CompareRun(BaseModel):
    """One finished comparison. Until ``verdict`` is set nothing here says which model is A:
    ``models`` is sorted by name and the per-side cost (a hint at the model) is held back."""

    run_id: int
    volume_id: int
    chapter_id: int
    chapter: str
    created_at: str
    models: list[str]
    cost_usd: float  # both sides together
    lines: list[CompareLine]
    verdict: CompareVerdict | None


class CompareState(BaseModel):
    run: CompareRun | None  # the volume's latest comparison
    series_last: CompareVerdict | None  # the latest pick on any volume of the series


def compare_routes(spec_a: str, spec_b: str) -> tuple[ModelChoice, ModelChoice]:
    """The two models of a comparison; ValueError (422) for a bad, free or repeated one."""
    from yomiflow.config import ConfigError

    choices: list[ModelChoice] = []
    for spec in (spec_a, spec_b):
        raw = spec.strip()
        if ":" not in raw or not raw.split(":", 1)[1].strip():
            raise coded(
                ValueError(f"model phải có dạng nhà cung cấp:model, không phải {spec!r}"),
                "compare_bad_model",
                model=spec,
            )
        try:
            choice = ModelChoice.parse(raw)
        except ConfigError as err:
            raise coded(ValueError(str(err)), "compare_bad_model", model=spec) from None
        if choice.model.endswith(":free"):
            raise _free_refused(ValueError, choice, "bước dịch")
        choices.append(choice)
    first, second = choices
    if first == second:
        raise coded(
            ValueError(f"hai bên phải là hai model khác nhau (cả hai đều là {first})"),
            "compare_same_model",
            model=str(first),
        )
    return first, second


def _as_translate(settings: Settings, choice: ModelChoice) -> Settings:
    return settings.model_copy(update={"translate": choice})


def compare_readiness(
    settings: Settings, choices: tuple[ModelChoice, ModelChoice]
) -> list[StageReadiness]:
    """Whether each compared model can run here (key, store, binary), like a translate step."""
    return [r for c in choices for r in stage_readiness(_as_translate(settings, c), ("translate",))]


def require_compare_ready(settings: Settings, choices: tuple[ModelChoice, ModelChoice]) -> None:
    """ModelNotReadyError (409) before the cost question, as :func:`require_ready` does."""
    for choice in choices:
        require_ready(_as_translate(settings, choice), ("translate",))


def review_readiness(settings: Settings) -> list[StageReadiness]:
    """Whether the autonomous review/editor model can run here (key, store, binary)."""
    return stage_readiness(_as_translate(settings, review_model(settings)), ("translate",))


def require_review_ready(settings: Settings) -> None:
    """ModelNotReadyError (409) when the review/editor model is not ready to run."""
    require_ready(_as_translate(settings, review_model(settings)), ("translate",))


# A comparison killed with the app (closed mid-run, power cut) leaves its scratch copy behind,
# a full copy of the database. A live run writes its copy every scene and waits at most a night
# for off-peak hours, so a copy untouched this long is such a leftover.
_STALE_SCRATCH_SECONDS = 2 * 86_400
_SCRATCH_DIR_PREFIX = "compare-"
_SCRATCH_NAME = f"copy{repo.SCRATCH_SUFFIX}"


def _sweep_stale_scratch(data_dir: Path) -> None:
    """Delete scratch copies left by a comparison that never reached its own cleanup."""
    now = time.time()
    for folder in data_dir.glob(f"{_SCRATCH_DIR_PREFIX}*"):
        try:
            entries = list(folder.iterdir()) if folder.is_dir() else None
            # Only our own folders: nothing in them but the copy and its -wal/-shm files.
            if entries is None or any(not e.name.startswith(_SCRATCH_NAME) for e in entries):
                continue
            newest = max(os.stat(x).st_mtime for x in (folder, *entries))
        except OSError:
            continue
        if now - newest > _STALE_SCRATCH_SECONDS:
            shutil.rmtree(folder, ignore_errors=True)


def _shuffled[T](pair: tuple[T, T]) -> tuple[T, T]:
    """The pair as is or swapped, by a coin the page cannot predict."""
    return pair if secrets.randbelow(2) == 0 else (pair[1], pair[0])


def _compare_translator(
    settings: Settings,
    volume_id: int,
    db_path: Path,
    choice: ModelChoice,
    budget: Budget,
    progress: Progress | None,
    cancel: threading.Event | None,
) -> Translator:
    """One model alone: no chain and no refusal fallback, whose lines would put a third model
    into a side the reader judges as this one."""
    notice = RetryNotice(progress)
    runner = make_runner(
        choice, settings, volume_id, budget, notice, purpose_prefix=COMPARE_PURPOSE
    )
    eng = Translator(
        db_path,
        runner=runner,
        model=choice.model,
        family=model_family(choice.provider, choice.model, settings.providers),
        concurrency=settings.concurrency,
        session_cap=settings.session_token_cap,
        thinking=settings.thinking,
        temperature=settings.temperature,
        max_output_tokens=settings.max_output_tokens,
        offpeak_only=settings.offpeak_only,
        dynamic_bible=settings.dynamic_bible,
        compact_tags=settings.compact_tags,
        progress=notice.report if progress is not None else None,
        cancel=cancel,
    )
    eng.retry_notice = notice
    return eng


@_locked
def compare_models(
    settings: Settings,
    volume_id: int,
    spec_a: str,
    spec_b: str,
    *,
    progress: Callable[[int], Progress | None] | None = None,
    cancel: threading.Event | None = None,
) -> CompareRun:
    """Translate the sample chapter with two models and store both versions, unnamed.

    Each side runs the normal Phase 2 engine (same prompt, same notebook) on a scratch copy of
    the database whose sample chapter is reset to untranslated, so both start from the same
    state and nothing the reader has, hand edits included, is read as an answer or overwritten.
    Calls are recorded against the volume (``compare.*``) and share one budget from
    :func:`volume_budget`. ``progress(n)`` gives the reporter for the n-th translation (0, 1).
    """
    first, second = compare_routes(spec_a, spec_b)
    sample = sample_chapter(settings, volume_id)
    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
    # Drawn here and stored with the run: the page learns the order only from a pick.
    sides = dict(zip(COMPARE_LABELS, _shuffled((first, second)), strict=True))
    # The sides also run in an order of their own: the live cost and progress of a run would
    # otherwise tell which side is the dearer model before the reader has judged.
    order = _shuffled(COMPARE_LABELS)
    texts: dict[CompareLabel, dict[int, str]] = {}
    stored: dict[str, dict[str, Any]] = {}
    _sweep_stale_scratch(settings.data_dir)
    # ignore_cleanup_errors: a copy Windows still holds open must not turn a finished comparison
    # into a failed one; the sweep above removes it on a later run.
    with tempfile.TemporaryDirectory(
        dir=settings.data_dir, prefix=_SCRATCH_DIR_PREFIX, ignore_cleanup_errors=True
    ) as tmp:
        scratch = Path(tmp) / _SCRATCH_NAME
        with open_db(settings.db_path) as conn:
            backup_db(conn, scratch)
        for n, label in enumerate(order):
            choice = sides[label]
            if cancel is not None and cancel.is_set():
                raise Cancelled
            with open_db(scratch) as conn:
                repo.reset_chapter_in_copy(conn, sample.chapter_id)
            eng = _compare_translator(
                settings,
                volume_id,
                scratch,
                choice,
                budget,
                progress(n) if progress is not None else None,
                cancel,
            )
            with open_db(settings.db_path) as conn:
                before = repo.volume_cost(conn, volume_id).cost_usd
            stats = eng.translate_volume(volume_id, chapter_ids=[sample.chapter_id])
            with open_db(settings.db_path) as conn:
                cost = repo.volume_cost(conn, volume_id).cost_usd - before
            with open_db(scratch) as conn:
                ids = [s.id for s in repo.list_segments(conn, chapter_id=sample.chapter_id)]
                texts[label] = {sid: t.text for sid, t in repo.get_translations(conn, ids).items()}
            stored[label] = CompareSide(
                model=str(choice), cost_usd=round(cost, 6), failed=stats.segments_failed
            ).model_dump()
    with open_db(settings.db_path) as conn:
        segs = repo.list_segments(conn, chapter_id=sample.chapter_id)
        payload = {
            "chapter_id": sample.chapter_id,
            "chapter": sample.title,
            "sides": stored,
            "lines": [[s.id, texts["A"].get(s.id), texts["B"].get(s.id)] for s in segs],
        }
        with transaction(conn):
            run_id = repo.add_event(
                conn, volume_id=volume_id, kind=COMPARE_RUN_EVENT, payload=payload
            )
        return _compare_run(conn, repo.get_event(conn, run_id, kind=COMPARE_RUN_EVENT))


def _verdict(row: repo.EventRow) -> CompareVerdict:
    p = row.payload
    return CompareVerdict(
        run_id=int(p["ref"]),
        volume_id=row.volume_id or 0,
        chapter=str(p.get("chapter", "")),
        choice=p["choice"],
        winner=p.get("winner"),
        A=CompareSide(**p["A"]),
        B=CompareSide(**p["B"]),
        picked_at=row.created_at,
    )


def _compare_run(conn: sqlite3.Connection, row: repo.EventRow) -> CompareRun:
    p = row.payload
    chapter_id = int(p["chapter_id"])
    source = {s.id: s.plain_text for s in repo.list_segments(conn, chapter_id=chapter_id)}
    sides = p["sides"]
    pick = repo.event_answering(conn, kind=COMPARE_PICK_EVENT, event_id=row.id)
    return CompareRun(
        run_id=row.id,
        volume_id=row.volume_id or 0,
        chapter_id=chapter_id,
        chapter=str(p["chapter"]),
        created_at=row.created_at,
        models=sorted(str(sides[k]["model"]) for k in COMPARE_LABELS),
        cost_usd=round(sum(float(sides[k]["cost_usd"]) for k in COMPARE_LABELS), 6),
        lines=[
            CompareLine(segment_id=sid, source=source.get(sid, ""), a=a, b=b)
            for sid, a, b in p["lines"]
        ],
        verdict=None if pick is None else _verdict(pick),
    )


def compare_state(settings: Settings, volume_id: int) -> CompareState:
    """The volume's latest comparison (blind until picked) and the series' latest verdict."""
    with open_db(settings.db_path) as conn:
        volume = repo.get_volume(conn, volume_id)
        row = repo.latest_event_row(conn, volume_id=volume_id, kind=COMPARE_RUN_EVENT)
        last = repo.latest_series_event(conn, series_id=volume.series_id, kind=COMPARE_PICK_EVENT)
        return CompareState(
            run=None if row is None else _compare_run(conn, row),
            series_last=None if last is None else _verdict(last),
        )


def pick_compare(
    settings: Settings, volume_id: int, run_id: int, choice: CompareChoice
) -> CompareVerdict:
    """Record the reader's pick as an event, then reveal both sides. The first pick of a run
    stands: asking again (a double click, a second window) returns it unchanged."""
    with open_db(settings.db_path) as conn, transaction(conn):
        row = repo.get_event(conn, run_id, kind=COMPARE_RUN_EVENT)
        if row.volume_id != volume_id:
            raise NotFoundError(f"lượt so sánh {run_id}")
        done = repo.event_answering(conn, kind=COMPARE_PICK_EVENT, event_id=run_id)
        if done is None:
            sides = row.payload["sides"]
            pick_id = repo.add_event(
                conn,
                volume_id=volume_id,
                kind=COMPARE_PICK_EVENT,
                payload={
                    "ref": run_id,
                    "choice": choice,
                    "winner": None if choice == "same" else sides[choice]["model"],
                    "chapter": row.payload["chapter"],
                    "A": sides["A"],
                    "B": sides["B"],
                },
            )
            done = repo.get_event(conn, pick_id, kind=COMPARE_PICK_EVENT)
        return _verdict(done)


@_locked
def translate(
    settings: Settings,
    volume_id: int,
    *,
    chapter_ids: list[int] | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> RunStats:
    eng = translator(settings, volume_id, progress=progress, cancel=cancel)
    with _live_route(volume_id, eng):
        stats = eng.translate_volume(volume_id, chapter_ids=chapter_ids)
    with open_db(settings.db_path) as conn:
        run_qa(conn, volume_id)
    return stats


@_locked
def refine(
    settings: Settings,
    volume_id: int,
    *,
    chapter_ids: list[int] | None = None,
    model: ModelChoice | None = None,
    thinking: Thinking | None = None,
    force: bool = False,
    mode: RefineMode | None = None,
    policy: Literal["all", "flagged", "dialogue"] | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> RunStats:
    """Diff-only editorial pass. ``session`` reuses the cached translation sessions with the
    Phase 2 model; ``editor`` sends EN+VI to ``model`` (default ``review`` or ``prescan_reduce``).
    Defaults to ``settings.refine_mode``."""
    effective_mode: RefineMode = mode or settings.refine_mode
    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
    # Session mode must use the translating model: the provider cache is per model.
    choice = model or (
        settings.translate if effective_mode == "session" else review_model(settings)
    )
    if choice.model.endswith(":free"):
        raise _free_refused(ProviderError, choice, "bước biên tập")
    notice = RetryNotice(progress)
    eng = Translator(
        settings.db_path,
        runner=make_runner(choice, settings, volume_id, budget, notice),
        model=choice.model,
        concurrency=settings.concurrency,
        session_cap=settings.session_token_cap,
        thinking=thinking or settings.thinking,
        # A diff-only edit at T=1.0 invited gratuitous rewrites (a tôi→tớ drift in a blind review).
        temperature=min(settings.temperature, REFINE_TEMPERATURE),
        # Diff-only replies measured ≤2.4k tokens; a lower cap stops a looping reply sooner.
        max_output_tokens=(
            settings.max_output_tokens
            if (thinking or settings.thinking) != "off"
            else min(settings.max_output_tokens, REFINE_MAX_OUTPUT)
        ),
        offpeak_only=settings.offpeak_only,
        dynamic_bible=settings.dynamic_bible,
        compact_tags=settings.compact_tags,
        progress=notice.report if progress is not None else None,
        cancel=cancel,
    )
    stats = eng.refine_volume(
        volume_id,
        chapter_ids=chapter_ids,
        force=force,
        mode=effective_mode,
        policy=policy or settings.refine_policy,
    )
    with open_db(settings.db_path) as conn:
        run_qa(conn, volume_id)
    return stats


def _review_cap(settings: Settings, answer: int, thinking: Thinking) -> int:
    """Output cap of a review call: ``answer`` tokens plus room for reasoning, which counts
    against the same cap; never above the user's own ``max_output_tokens``."""
    return min(settings.max_output_tokens, answer + REASONING_RESERVE.get(thinking, 0))


@_locked
def auto_review(
    settings: Settings,
    volume_id: int,
    *,
    run_editor: bool = True,
    resolve_issues: bool = True,
    check_consistency: bool = True,
    score_audit: bool = True,
    max_rounds: int = 2,
    model: ModelChoice | None = None,
    thinking: Thinking | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> ai_reviewer.AuditReport:
    """Autonomous AI review: optional editor refine → bounded Auto-Resolve → consistency → audit.

    Runs under ``volume_lock`` and ``volume_budget`` (ADR-0023), never overwrites ``human_locked``.
    """
    choice = model or review_model(settings)
    if choice.model.endswith(":free"):
        raise _free_refused(ProviderError, choice, "bước tổng duyệt AI")
    eff_thinking = thinking or settings.thinking
    editor_edits = 0
    if run_editor:
        if progress is not None:
            progress(0.05, "biên tập độc lập")
        with open_db(settings.db_path) as conn:
            budget = volume_budget(conn, settings, volume_id)
        notice = RetryNotice(progress)
        eng = Translator(
            settings.db_path,
            runner=make_runner(choice, settings, volume_id, budget, notice),
            model=choice.model,
            concurrency=settings.concurrency,
            session_cap=settings.session_token_cap,
            thinking=eff_thinking,
            temperature=min(settings.temperature, REFINE_TEMPERATURE),
            max_output_tokens=(
                settings.max_output_tokens
                if eff_thinking != "off"
                else min(settings.max_output_tokens, REFINE_MAX_OUTPUT)
            ),
            offpeak_only=settings.offpeak_only,
            progress=(
                (lambda f, m: notice.report(0.05 + 0.45 * f, f"biên tập: {m}"))
                if progress is not None
                else None
            ),
            cancel=cancel,
        )
        st = eng.refine_volume(volume_id, mode="editor")
        editor_edits = st.edits_accepted
        with open_db(settings.db_path) as conn:
            run_qa(conn, volume_id)

    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
    notice = RetryNotice(progress)
    runner = make_runner(choice, settings, volume_id, budget, notice)

    actions: list[ai_reviewer.ResolvedAction] = []
    rejected = rounds_run = 0
    if resolve_issues:
        if progress is not None:
            progress(0.5 if run_editor else 0.05, "tự xử lý cảnh báo QA")
        actions, rejected, rounds_run = ai_reviewer.resolve_open_issues(
            settings.db_path,
            runner,
            choice.model,
            volume_id,
            max_rounds=max_rounds,
            thinking=eff_thinking,
            max_output_tokens=_review_cap(settings, REFINE_MAX_OUTPUT, eff_thinking),
            progress=(
                (lambda f, m: progress((0.5 if run_editor else 0.05) + 0.25 * f, f"tự sửa: {m}"))
                if progress is not None
                else None
            ),
            cancel=cancel,
        )

    consistency_findings: list[ai_reviewer.ConsistencyFinding] = []
    if check_consistency:
        if progress is not None:
            progress(0.78, "rà nhất quán toàn tập")
        consistency_findings = ai_reviewer.review_volume_consistency(
            settings.db_path,
            runner,
            choice.model,
            volume_id,
            thinking=eff_thinking,
            max_output_tokens=_review_cap(settings, REVIEW_MAX_OUTPUT, eff_thinking),
        )

    if progress is not None:
        progress(0.84, "chấm điểm chất lượng")
    report = ai_reviewer.audit_volume_quality(
        settings.db_path,
        runner,
        choice.model,
        volume_id,
        thinking=eff_thinking,
        max_output_tokens=_review_cap(settings, REVIEW_MAX_OUTPUT, eff_thinking),
        rounds_run=rounds_run,
        editor_edits=editor_edits,
        actions=actions,
        rejected=rejected,
        consistency_findings=consistency_findings,
        score_with_llm=score_audit,
        progress=((lambda f, m: progress(0.84 + 0.16 * f, m)) if progress is not None else None),
        cancel=cancel,
    )
    return report


@_locked
def resolve_issues(
    settings: Settings,
    volume_id: int,
    *,
    max_rounds: int = 2,
    model: ModelChoice | None = None,
    thinking: Thinking | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> tuple[list[ai_reviewer.ResolvedAction], int, int]:
    """Run only the bounded Auto-Resolve QA loop over open findings (ADR-0023)."""
    choice = model or review_model(settings)
    if choice.model.endswith(":free"):
        raise _free_refused(ProviderError, choice, "bước tự xử lý cảnh báo QA")
    eff_thinking = thinking or settings.thinking
    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
    notice = RetryNotice(progress)
    runner = make_runner(choice, settings, volume_id, budget, notice)
    return ai_reviewer.resolve_open_issues(
        settings.db_path,
        runner,
        choice.model,
        volume_id,
        max_rounds=max_rounds,
        thinking=eff_thinking,
        max_output_tokens=_review_cap(settings, REFINE_MAX_OUTPUT, eff_thinking),
        progress=progress,
        cancel=cancel,
    )


def last_review_report(settings: Settings, volume_id: int) -> ai_reviewer.ReviewReportView:
    """Latest AI quality audit report and recent auto-fix/dismiss/escalate actions."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        return ai_reviewer.load_review_report(conn, volume_id)


def retranslate_scene(
    settings: Settings,
    scene_id: int,
    *,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> RunStats:
    with open_db(settings.db_path) as conn:
        chapter = repo.get_chapter(conn, repo.get_scene(conn, scene_id).chapter_id)
        seg_ids = [s.id for s in repo.list_segments(conn, scene_id=scene_id)]
    with volume_lock(settings, chapter.volume_id):
        eng = translator(settings, chapter.volume_id, progress=progress, cancel=cancel)
        with _live_route(chapter.volume_id, eng):
            stats = eng.retranslate_scene(scene_id)
        with open_db(settings.db_path) as conn:
            run_qa(conn, chapter.volume_id, segment_ids=seg_ids)
    return stats


@_locked
def retranslate_for_bible(
    settings: Settings,
    volume_id: int,
    character_ids: set[str],
    *,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> RunStats:
    with open_db(settings.db_path) as conn:
        upto = repo.last_event_id(conn)  # before the notebook is read: later edits stay pending
    eng = translator(settings, volume_id, progress=progress, cancel=cancel)
    with _live_route(volume_id, eng):
        stats = eng.retranslate_for_bible(volume_id, character_ids)
    with open_db(settings.db_path) as conn:
        # Lines that failed are flagged "stale" and offered by QA. An echo never replaces real
        # text, so a --dry-run over a translated volume has redone nothing.
        dry = eng.runner.provider.name == repo.DRY_RUN_MODEL
        if not (dry and repo.has_machine_text(conn, volume_id)):
            repo.close_bible_changes(conn, volume_id, character_ids, upto=upto)
        run_qa(conn, volume_id)
    return stats


def qa(settings: Settings, volume_id: int) -> list[Issue]:
    with open_db(settings.db_path) as conn:
        return run_qa(conn, volume_id)


class StaleExportError(StoreError):
    """Stale segments (a failed re-translation kept the old text) and no ``allow_stale``."""


def export(
    settings: Settings,
    volume_id: int,
    out: Path | None = None,
    *,
    title: str | None = None,
    allow_stale: bool = True,
    bilingual: bool = False,
    style: ExportStyle | None = None,
) -> ExportReport:
    """Build the Vietnamese EPUB. ``allow_stale=False`` (the app) refuses while stale text
    remains; the CLI keeps exporting and warns, so existing scripts do not break.
    ``bilingual`` keeps each English paragraph above its translation, in a file of its own.
    ``style`` defaults to ``settings.export_style`` (ADR-0022)."""
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        vol = repo.get_volume(conn, volume_id)
        stale = repo.count_stale(conn, volume_id)
        if stale and not allow_stale:
            raise coded(
                StaleExportError(
                    f"{stale} đoạn còn bản dịch cũ (chưa dịch lại xong theo sổ tay): dịch lại hoặc "
                    "xác nhận xuất kèm bản cũ"
                ),
                "export_stale",
                segments=stale,
            )
        name = export_filename(vol.series_name, vol.ordinal, bilingual=bilingual)
        # A folder given as the output gets the usual file name inside it, like cp does; a path
        # that does not exist and is not an .epub is a folder to create (`-o out/`); an existing
        # file is overwritten as before, whatever its name.
        folder = out is not None and (
            out.is_dir() or (not out.exists() and out.suffix.lower() != ".epub")
        )
        target = (out / name if folder else out) if out else settings.out_dir / name
        effective_style = settings.export_style if style is None else style
        return export_volume(
            conn,
            volume_id,
            target,
            title=title,
            books_dir=settings.books_dir,
            bilingual=bilingual,
            style=effective_style,
            fonts_dir=settings.fonts_dir,
            extra_env_names={p.api_key_env for p in settings.providers.values() if p.api_key_env},
        )


def export_style_view(settings: Settings) -> ExportStyle:
    return settings.export_style


def set_export_style(
    settings: Settings, body: ExportStyle, *, guard: AbstractContextManager[object]
) -> ExportStyle:
    """Save the default EPUB export styling in app-settings.json (ADR-0022)."""
    with guard:
        app = load_app_settings(settings.app_settings_file)
        app["export"] = body.model_dump()
        _write_app_settings(settings, app, ("export_style",))
    return settings.export_style


def fonts_list(settings: Settings) -> list[FontFamilyInfo]:
    return list_fonts(settings.fonts_dir)


def font_upload(
    settings: Settings, data: bytes, filename: str, *, family_id: str | None = None
) -> FontFamilyInfo:
    return save_custom_font(settings.fonts_dir, data, filename, family_id=family_id)


def font_delete(settings: Settings, font_id: str) -> None:
    delete_custom_font(settings.fonts_dir, font_id)


def export_filename(series: str, ordinal: int, *, bilingual: bool = False) -> str:
    """``Lantern Guild - T01 (vi).epub``; the bilingual book gets its own name so it never
    overwrites the plain Vietnamese one in the same folder."""
    # Two digits so file managers list T02 before T10.
    suffix = " (song ngữ)" if bilingual else ""
    return f"{_safe(series)} - T{ordinal:02d} (vi){suffix}.epub"


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in " -_." else "_" for c in name).strip() or "book"


class FoldersView(BaseModel):
    """Where this library keeps its files, shown in Settings."""

    data: str  # books, database, logs, exports
    config: str  # config.toml and the secret store


def folders(settings: Settings) -> FoldersView:
    from yomiflow.config import config_dir

    return FoldersView(data=str(settings.data_dir.resolve()), config=str(config_dir()))


class ExportView(BaseModel):
    report: ExportReport | None  # the latest export of this volume, CLI or web
    downloadable: bool  # its file still exists inside the library's out dir


def last_export(settings: Settings, volume_id: int) -> tuple[ExportView, Path | None]:
    """Latest export report, and its file when it may be served (inside the library's out dir).

    A CLI export can write anywhere (``-o``); serving that path over HTTP would turn the
    event log into a file-read primitive.
    """
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        raw = repo.latest_event(conn, volume_id=volume_id, kind="export")
    if raw is None:
        return ExportView(report=None, downloadable=False), None
    report = ExportReport.model_validate(raw)
    path = Path(report.output).resolve()
    if path.is_relative_to(settings.out_dir.resolve()) and path.is_file():
        return ExportView(report=report, downloadable=True), path
    return ExportView(report=report, downloadable=False), None


def downloads_dir() -> Path:
    """The user's Downloads folder (XDG user-dirs, Known Folder on Windows, ~/Downloads)."""
    return Path(platformdirs.user_downloads_dir())


class SavedExport(BaseModel):
    path: str  # where the copy landed, shown to the user


def save_export_copy(settings: Settings, volume_id: int) -> SavedExport:
    """Copy the latest servable export into Downloads, never overwriting a file there.

    The desktop shell's WebViews handle blob downloads differently (silent on some, none on
    others), so the sidecar writes the file itself. The destination is chosen here, never by
    the client: this route must not become a write-anywhere primitive.
    """
    _view, source = last_export(settings, volume_id)
    if source is None:
        raise coded(
            NotFoundError(f"bản xuất của tập {volume_id}"), "export_missing", volume=volume_id
        )
    folder = downloads_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        data = source.read_bytes()
    except OSError as err:  # macOS privacy prompt refused, a file named like the folder...
        raise coded(
            ExportSaveError(f"không ghi được vào {folder}: {err.strerror or err}"),
            "export_save_failed",
            folder=str(folder),
            reason=str(err.strerror or err),
        ) from err
    for n in range(1000):
        target = folder / (source.name if n == 0 else f"{source.stem} ({n}){source.suffix}")
        try:
            fh = target.open("xb")  # exclusive create: a file of the user's stays intact
        except FileExistsError:
            continue
        except OSError as err:
            raise coded(
                ExportSaveError(f"không ghi được {target}: {err.strerror or err}"),
                "export_write_failed",
                path=str(target),
                reason=str(err.strerror or err),
            ) from err
        try:
            with fh:
                _write_all(fh, data)
        except OSError as err:
            # A truncated EPUB under the real name would pass for the good copy.
            target.unlink(missing_ok=True)
            raise coded(
                ExportSaveError(f"không ghi được {target}: {err.strerror or err}"),
                "export_write_failed",
                path=str(target),
                reason=str(err.strerror or err),
            ) from err
        return SavedExport(path=str(target))
    raise coded(
        ExportSaveError(f"{folder}: quá nhiều bản trùng tên {source.name}"),
        "export_too_many_copies",
        folder=str(folder),
        name=source.name,
    )


class ExportSaveError(StoreError):
    """The copy into Downloads failed; the message names the folder and the OS reason."""


def _write_all(fh: BinaryIO, data: bytes) -> None:
    fh.write(data)


# ------------------------------------------------- bible, segments and QA for /api/v1
class BibleConflictError(StoreError):
    """The bible changed (a Phase 1 merge, another window) since the client read it."""


class BibleView(BaseModel):
    bible: Bible
    revision: str  # send it back with a replace: a concurrent change is refused, not lost
    approved: bool  # the queue translates this volume only once its bible is approved
    # Changed since their scenes of this volume were translated: a "bible-retranslate" job for
    # them, or dismissing, takes them off.
    pending_characters: list[str]


class BibleSaved(BaseModel):
    revision: str
    changed_characters: list[str]  # their scenes need a "bible-retranslate" job


def bible_view(settings: Settings, volume_id: int) -> BibleView:
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        bible = load_bible(conn, vol.series_id)
        return BibleView(
            bible=bible,
            revision=bible.digest(),
            approved=repo.bible_approved(conn, volume_id),
            # A character deleted since matches no scene: there is nothing to redo for it.
            pending_characters=[
                cid
                for cid in repo.pending_bible_changes(conn, volume_id)
                if bible.by_id(cid) is not None
            ],
        )


def dismiss_bible_changes(
    settings: Settings, volume_id: int, characters: Sequence[str]
) -> BibleView:
    """The reader keeps these characters' scenes as they are; the next change offers again."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        with transaction(conn):
            repo.close_bible_changes(conn, volume_id, characters, upto=repo.last_event_id(conn))
    return bible_view(settings, volume_id)


def _note_changes(conn: sqlite3.Connection, volume_id: int, old: Bible, saved: Bible) -> list[str]:
    """Characters an edit changed, remembered with the edit until their scenes are redone."""
    changed = sorted(changed_characters(old, saved))
    repo.note_bible_change(conn, volume_id, changed)
    return changed


def replace_bible(
    settings: Settings, volume_id: int, bible: Bible, *, revision: str | None
) -> BibleSaved:
    """Save an edited bible unless it changed since ``revision`` was read (BibleConflictError).

    The legacy PUT overwrote blindly, so a Phase 1 merge landing while the user edited was lost.
    ``revision=None`` is a deliberate overwrite (`bible-import` of a whole file); the structural
    checks apply either way.
    """
    if problems := bible_problems(bible):
        raise coded(
            ValueError("sổ tay không hợp lệ: " + "; ".join(problems[:5])),
            "bible_invalid",
            problems="; ".join(problems[:5]),
        )
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        with transaction(conn):
            old = load_bible(conn, vol.series_id)
            if revision is not None and old.digest() != revision:
                raise coded(
                    BibleConflictError("sổ tay đã đổi từ lúc bạn mở; tải lại rồi sửa tiếp"),
                    "bible_changed",
                )
            save_bible(conn, vol.series_id, bible)
            # Read back under the write lock: a Phase 1 merge waiting on it would otherwise be
            # read here, and its revision handed out would let the next PUT overwrite it.
            saved = load_bible(conn, vol.series_id)  # codes are assigned on save
            changed = _note_changes(conn, volume_id, old, saved)
    return BibleSaved(revision=saved.digest(), changed_characters=changed)


class EntryUsageView(BaseModel):
    kind: Literal["character", "term"]
    key: str
    label: str
    target: str
    hits: int
    missing: int | None


class NestedNameView(BaseModel):
    inner: str
    outer: str
    inner_entry: str
    outer_entry: str


class NotebookUsage(BaseModel):
    """Per-entry line counts for one volume, plus names nested inside other entries' names."""

    entries: list[EntryUsageView]
    nested: list[NestedNameView]


class EntryLine(BaseModel):
    segment_id: int
    chapter_id: int
    ordinal: int
    source: str
    text: str | None  # None = not translated yet


def notebook_usage(settings: Settings, volume_id: int) -> NotebookUsage:
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        bible = load_bible(conn, vol.series_id)
        segs = repo.list_segments(conn, volume_id=volume_id)
        trs = repo.get_translations(conn, [s.id for s in segs])
    return NotebookUsage(
        entries=[EntryUsageView(**vars(u)) for u in bible_usage.usage(bible, segs, trs)],
        nested=[NestedNameView(**vars(n)) for n in bible_usage.nested_names(bible)],
    )


def notebook_lines(
    settings: Settings, volume_id: int, kind: Literal["character", "term"], key: str, *, limit: int
) -> list[EntryLine]:
    """The volume's lines mentioning one notebook entry (NotFoundError if it is not there)."""
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        bible = load_bible(conn, vol.series_id)
        segs = bible_usage.lines_with(
            bible, kind, key, repo.list_segments(conn, volume_id=volume_id)
        )
        if segs is None:
            raise coded(
                NotFoundError(f"mục sổ tay {kind} {key!r}"),
                "notebook_entry_missing",
                kind=kind,
                key=key,
            )
        segs = segs[:limit]
        trs = repo.get_translations(conn, [s.id for s in segs])
    return [
        EntryLine(
            segment_id=s.id,
            chapter_id=s.chapter_id,
            ordinal=s.ordinal,
            source=s.plain_text,
            text=tr.text if (tr := trs.get(s.id)) else None,
        )
        for s in segs
    ]


class TermsetView(BaseModel):
    name: str
    entries: int  # -1 = the file cannot be read (shown so the user can fix it)


class TermsetImported(BaseModel):
    added: list[str]
    skipped: list[str]  # already in the notebook: kept as reviewed
    revision: str


def list_termsets(settings: Settings) -> list[TermsetView]:
    found = termsets.list_termsets(settings.data_dir)
    return [TermsetView(name=t.name, entries=t.entries) for t in found]


def import_termset(settings: Settings, volume_id: int, name: str) -> TermsetImported:
    """Add a shared set's entries the series glossary lacks; existing entries are never changed.

    Add-only, so it merges under the write lock instead of asking for a revision: a concurrent
    edit or Phase 1 merge is kept, never overwritten.
    """
    path = termsets.termset_path(settings.data_dir, name)
    if not path.is_file():
        raise coded(NotFoundError(f"bộ thuật ngữ {path.stem!r}"), "termset_missing", name=path.stem)
    entries = termsets.read_termset(path)
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        with transaction(conn):
            bible = load_bible(conn, vol.series_id)
            merged = termsets.merge_terms(bible, entries)
            if merged.added:
                save_bible(conn, vol.series_id, bible)
            revision = load_bible(conn, vol.series_id).digest()
    logger.info("termset %s → series %d: +%d", name, vol.series_id, len(merged.added))
    return TermsetImported(added=merged.added, skipped=merged.skipped, revision=revision)


def export_termset(
    settings: Settings, volume_id: int, name: str, *, overwrite: bool = False
) -> TermsetView:
    """Save the series glossary as a shared set (FileExistsError unless ``overwrite``)."""
    path = termsets.termset_path(settings.data_dir, name)
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, repo.get_volume(conn, volume_id).series_id)
    if path.exists() and not overwrite:
        raise coded(
            FileExistsError(f"bộ thuật ngữ {path.stem!r} đã có; chọn tên khác hoặc ghi đè"),
            "termset_exists",
            name=path.stem,
        )
    entries = [g for g in bible.glossary if g.target]
    termsets.write_termset(path, entries)
    return TermsetView(name=path.stem, entries=len(entries))


PROBE_BUDGET_USD = 0.05  # one short line; a cap in case a model rambles to its token limit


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


def probe_model(settings: Settings, model: str | None = None) -> ProbeView:
    """Translate :data:`probe.PROBE_SOURCE` once with ``model`` (default: the translate model).

    Paid (one call, capped at PROBE_BUDGET_USD): callers ask first. Logged in ``llm_call``
    without a volume, so it shows in spending totals. Provider errors come back as ``problem``
    (no key, wrong key, unknown model…) so the page can say what to fix.
    """
    choice = ModelChoice.parse(model) if model else settings.translate
    budget = Budget(PROBE_BUDGET_USD)
    started = datetime.now(UTC)
    try:
        runner = make_runner(choice, settings, None, budget)
        res = model_probe.probe(runner, choice.model)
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


class StylePresetView(BaseModel):
    name: str
    label: str
    text: str
    builtin: bool


def list_style_presets(settings: Settings) -> list[StylePresetView]:
    return [StylePresetView(**vars(p)) for p in style_presets.list_presets(settings.data_dir)]


def save_style_preset(settings: Settings, name: str, text: str) -> StylePresetView:
    return StylePresetView(**vars(style_presets.save_preset(settings.data_dir, name, text)))


def delete_style_preset(settings: Settings, name: str) -> None:
    if not style_presets.delete_preset(settings.data_dir, name):
        raise coded(NotFoundError(f"mẫu văn phong {name!r}"), "preset_missing", name=name)


def apply_style_preset(
    settings: Settings,
    volume_id: int,
    name: str,
    *,
    revision: str,
    mode: Literal["replace", "append"] = "replace",
) -> BibleSaved:
    """Fill the series' style notes from a preset (the reviewer edits them further).

    Same revision check as a notebook save: notes typed since ``revision`` are not lost.
    """
    preset = style_presets.get_preset(settings.data_dir, name)
    if preset is None:
        raise coded(NotFoundError(f"mẫu văn phong {name!r}"), "preset_missing", name=name)
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, repo.get_volume(conn, volume_id).series_id)
    old = bible.style_notes.strip()
    bible.style_notes = f"{old}\n\n{preset.text}" if mode == "append" and old else preset.text
    return replace_bible(settings, volume_id, bible, revision=revision)


def address_rules() -> list[Rule]:
    """The shipped address-term rules with the user's ``<config>/xungho.toml`` applied."""
    return load_rules(config_dir() / "xungho.toml")


class AddressRow(BaseModel):
    """One address edge in the review list (ADR-0004)."""

    key: str  # send it back to change this edge's relation
    src: str
    dst: str
    src_name: str
    dst_name: str
    self_term: str
    other_term: str
    call_name: str
    chapter: int | None  # where this way of talking starts; None = from the beginning
    relation: Relation | None
    relation_label: str  # the relation in plain Vietnamese, "" when unknown
    terms_from: str
    source: str  # where the words come from, in plain Vietnamese
    status: Status
    lines: int  # how much the pair talks (Phase 1 map), to rank pairs
    needs_review: bool  # unreviewed and not decided by a rule, or doubted: look at these first
    doubt: str  # why this pair is doubted (honorific vs model…), "" when nothing is


class AddressReview(BaseModel):
    revision: str  # the bible's digest: a change is refused if the bible moved on
    rows: list[AddressRow]


class RelationSaved(BaseModel):
    revision: str
    changed_characters: list[str]  # their scenes need a "bible-retranslate" job
    row: AddressRow


def _relation_label(rel: Relation | None) -> str:
    if rel is None:
        return ""
    return " · ".join((BOND_LABELS[rel.bond], AGE_LABELS[rel.age], TONE_LABELS[rel.tone]))


def _terms_source(edge: Edge, labels: dict[str, str]) -> str:
    if edge.terms_from.startswith("rule:"):
        rid = edge.terms_from.removeprefix("rule:")
        return f"Quy tắc: {labels.get(rid, rid)}"
    if edge.terms_from == "user":
        return "Bạn chọn"
    if edge.terms_from == "llm":
        return "Model đoán"
    if edge.terms_from == REFERENCE:
        return "Bản dịch tham khảo"
    return "Chưa có quan hệ"  # a bible from before relations existed


def address_rows(
    conn: sqlite3.Connection, volume_id: int, bible: Bible, rules: list[Rule]
) -> list[AddressRow]:
    """Edges to review first (unreviewed and not rule-made), then the pairs that talk most."""
    done = repo.latest_event(conn, volume_id=volume_id, kind="prescan.done") or {}
    lines: dict[str, int] = done.get("pair_lines") or {}
    labels = {r.id: r.label for r in rules}
    # The editor's refused edits are a second voice against an edge (ADR-0004).
    pushback = {k: p.reason() for k, p in refine_pushback(conn, volume_id, bible).items()}

    def doubt(e: Edge) -> str:
        if e.status == "pinned" or e.terms_from == "user":
            return ""
        return " · ".join(r for r in (e.doubt, pushback.get(edge_key(e), "")) if r)

    def name(ref: str) -> str:
        if ref == GROUP:
            return "*group"
        c = bible.by_id(ref)
        return (c.name_vi or c.name) if c else ref

    rows = [
        AddressRow(
            key=edge_key(e),
            src=e.src,
            dst=e.dst,
            src_name=name(e.src),
            dst_name=name(e.dst),
            self_term=e.self_term,
            other_term=e.other_term,
            call_name=e.call_name,
            chapter=e.anchor.chapter if e.anchor else None,
            relation=e.relation,
            relation_label=_relation_label(e.relation),
            terms_from=e.terms_from,
            source=_terms_source(e, labels),
            status=e.status,
            lines=int(lines.get(f"{e.src}>{e.dst}", 0)),
            # Pinned or typed by the user = decided; rule-made words follow their facts unless
            # those facts are doubted (an honorific overrode the model's reading).
            needs_review=e.status != "pinned"
            and e.terms_from != "user"
            and (not e.terms_from.startswith("rule:") or bool(doubt(e))),
            doubt=doubt(e),
        )
        for e in bible.edges
    ]
    rows.sort(key=lambda r: (not r.needs_review, -r.lines, r.src_name, r.dst_name, r.key))
    return rows


def address_review(settings: Settings, volume_id: int) -> AddressReview:
    rules = address_rules()
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, repo.get_volume(conn, volume_id).series_id)
        return AddressReview(
            revision=bible.digest(), rows=address_rows(conn, volume_id, bible, rules)
        )


def flagged_pairs(settings: Settings, volume_id: int) -> int:
    """This volume's address pairs carrying a doubt the user has not settled; the pipeline waits
    on them. An earlier volume's doubts do not stop every later run: that volume's own review
    (approve) settles them, and its pushback is counted against its own attempts."""
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        bible = load_bible(conn, vol.series_id)
        pushback = refine_pushback(conn, volume_id, bible)
    return sum(
        1
        for e in bible.edges
        if e.status != "pinned"
        and e.terms_from != "user"
        and ((e.doubt and e.source_volume == vol.ordinal) or edge_key(e) in pushback)
    )


def set_edge_relation(
    settings: Settings,
    volume_id: int,
    key: str,
    relation: Relation,
    *,
    revision: str | None,
) -> RelationSaved:
    """Set what A is to B on one edge; the rule table then picks the words and the edge is
    pinned (the user decided). With no matching rule the words stay, the edge is confirmed
    (Phase 1 may then only propose) and stays in the "to review" group for the user to type the
    words. ``revision=None`` skips the stale check (the web form, which saves inside one
    transaction anyway)."""
    rules = address_rules()
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        with transaction(conn):
            old = load_bible(conn, vol.series_id)
            if revision is not None and old.digest() != revision:
                raise coded(
                    BibleConflictError("sổ tay đã đổi từ lúc bạn mở; tải lại rồi sửa tiếp"),
                    "bible_changed",
                )
            new = old.model_copy(deep=True)
            found = [e for e in new.edges if edge_key(e) == key]
            if not found:
                raise coded(
                    ValueError(f"không có cặp xưng hô {key!r} trong sổ tay"),
                    "edge_missing",
                    key=key,
                )
            if len(found) > 1:
                # Editing "the first" of two edges on one pair and anchor would be a guess.
                raise coded(
                    ValueError(
                        f"cặp xưng hô {key!r} bị trùng trong sổ tay; sửa ở bảng xưng hô trước"
                    ),
                    "edge_duplicate",
                    key=key,
                )
            edge = found[0]
            edge.relation = relation
            edge.doubt = ""  # the user looked and decided
            if (ruled := derive_terms(new, edge, rules)) is not None:
                take_rule(edge, ruled)  # keeps the model's own pair in ``suggested``
                edge.status = "pinned"
            else:
                # The words are not the rule's any more (if they ever were); the relation is
                # still the user's decision, so a Phase 1 rerun may only propose a change.
                if edge.terms_from.startswith("rule:"):
                    edge.terms_from = "llm"
                if edge.status == "proposed":
                    edge.status = "confirmed"
            save_bible(conn, vol.series_id, new)
            saved = load_bible(conn, vol.series_id)
            changed = _note_changes(conn, volume_id, old, saved)
        row = next(r for r in address_rows(conn, volume_id, saved, rules) if r.key == key)
    return RelationSaved(
        revision=saved.digest(),
        changed_characters=changed,
        row=row,
    )


class StyleSaved(BaseModel):
    revision: str
    address_style: AddressStyle
    changed_edges: int  # rule-decided pairs whose words changed
    changed_characters: list[str]  # their scenes need a "bible-retranslate" job


def set_address_style(
    settings: Settings, volume_id: int, style: AddressStyle, *, revision: str | None
) -> StyleSaved:
    """Switch the series' address convention (modern light novel / classic novel) and re-derive
    every pair the rule table decided; words a person typed stay (ADR-0004)."""
    rules = address_rules()
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        with transaction(conn):
            old = load_bible(conn, vol.series_id)
            if revision is not None and old.digest() != revision:
                raise coded(
                    BibleConflictError("sổ tay đã đổi từ lúc bạn mở; tải lại rồi sửa tiếp"),
                    "bible_changed",
                )
            new = old.model_copy(deep=True)
            edges = apply_style(new, style, rules)
            save_bible(conn, vol.series_id, new)
            saved = load_bible(conn, vol.series_id)
            changed = _note_changes(conn, volume_id, old, saved)
    return StyleSaved(
        revision=saved.digest(),
        address_style=saved.address_style,
        changed_edges=len(edges),
        changed_characters=changed,
    )


class TranslatorNotesSaved(BaseModel):
    revision: str
    translator_notes: bool


def set_translator_notes(
    settings: Settings, volume_id: int, enabled: bool, *, revision: str | None
) -> TranslatorNotesSaved:
    """Turn translator's notes on or off for the series (ADR-0019).

    Only what is translated from now on changes: lines already translated keep their text and
    notes (re-translate scenes to get notes there). Off also leaves notes out of the export.
    """
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        with transaction(conn):
            old = load_bible(conn, vol.series_id)
            if revision is not None and old.digest() != revision:
                raise coded(
                    BibleConflictError("sổ tay đã đổi từ lúc bạn mở; tải lại rồi sửa tiếp"),
                    "bible_changed",
                )
            if old.translator_notes != enabled:
                save_bible(
                    conn, vol.series_id, old.model_copy(update={"translator_notes": enabled})
                )
            saved = load_bible(conn, vol.series_id)
    return TranslatorNotesSaved(revision=saved.digest(), translator_notes=saved.translator_notes)


def count_translator_notes(settings: Settings, volume_id: int) -> int:
    """Lines of a volume that carry a translator's note."""
    with open_db(settings.db_path) as conn:
        return len(_noted_segments(conn, volume_id))


def _noted_segments(conn: sqlite3.Connection, volume_id: int) -> list[int]:
    segs = repo.list_segments(conn, volume_id=volume_id)
    trs = repo.get_translations(conn, [s.id for s in segs])
    return [sid for sid, t in trs.items() if translator_note_of(t.notes) is not None]


def set_translator_note(settings: Settings, segment_id: int, text: str | None) -> SegmentView:
    """Write, change or (empty text) delete a line's translator's note by hand.

    The line is not locked: a note is not a hand edit of the text. A later machine run of an
    unlocked line may replace the note with its own; a locked line keeps it (ADR-0019).
    """
    if note_has_placeholder(text or ""):
        raise coded(
            ValueError("chú thích không được chứa thẻ định dạng như <t1>"),
            "translator_note_placeholder",
        )
    clean = clean_note_text(text or "")
    if len(clean) > TN_MAX_CHARS:
        raise coded(
            ValueError(f"chú thích quá dài (tối đa {TN_MAX_CHARS} ký tự)"),
            "translator_note_too_long",
            max=TN_MAX_CHARS,
        )
    with open_db(settings.db_path) as conn:
        seg = repo.get_segment(conn, segment_id)
        # Read and write in one transaction: a run writing this line meanwhile must not have its
        # utterance notes replaced by the ones read before it.
        with transaction(conn):
            repo.require_active(conn, seg.volume_id)
            tr = repo.get_translations(conn, [seg.id]).get(seg.id)
            if tr is None:
                raise coded(
                    ValueError("đoạn này chưa có bản dịch; dịch xong mới thêm được chú thích"),
                    "translator_note_untranslated",
                )
            repo.set_translation_notes(
                conn, segment_id=seg.id, notes=with_translator_note(tr.notes, seg.ordinal, clean)
            )
            # Duplicate notes are judged across the volume: recheck every noted line, not
            # only this one, so a removed duplicate clears its twin's finding too.
            noted = {seg.id, *_noted_segments(conn, seg.volume_id)}
            run_qa(conn, seg.volume_id, segment_ids=sorted(noted))
        return _one_view(conn, seg)


class SegmentEditError(ValueError):
    """The text breaks the segment's placeholders, so it could not be written into the book."""


class SegmentView(BaseModel):
    segment: repo.SegmentRow
    translation: repo.TranslationRow | None
    issues: list[repo.QaIssueRow]  # open ones
    translator_note: str | None = None  # read out of translation.notes (ADR-0019)


def _segment_views(
    conn: sqlite3.Connection, volume_id: int, segs: list[repo.SegmentRow]
) -> list[SegmentView]:
    trs = repo.get_translations(conn, [s.id for s in segs])
    issues: dict[int, list[repo.QaIssueRow]] = {}
    # A few lines (one edit, a page of issues) read only their own issues.
    few = [s.id for s in segs] if len(segs) <= 500 else None
    for i in repo.list_qa_issues(conn, volume_id=volume_id, segment_ids=few):
        if i.segment_id is not None:
            issues.setdefault(i.segment_id, []).append(i)
    return [
        SegmentView(
            segment=s,
            translation=(tr := trs.get(s.id)),
            issues=issues.get(s.id, []),
            translator_note=translator_note_of(tr.notes) if tr is not None else None,
        )
        for s in segs
    ]


LineStatus = Literal["untranslated", "machine", "hand"]


def _status_of(view: SegmentView) -> LineStatus:
    tr = view.translation
    return "untranslated" if tr is None else "hand" if tr.human_locked else "machine"


def list_segment_views(
    settings: Settings,
    volume_id: int,
    *,
    chapter_id: int | None = None,
    issue_code: str | None = None,
    status: LineStatus | None = None,
) -> list[SegmentView]:
    """A volume's (or chapter's) lines; ``issue_code`` keeps lines with that open QA issue,
    ``status`` lines not yet translated, machine-translated or edited by hand."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        if chapter_id is not None and repo.get_chapter(conn, chapter_id).volume_id != volume_id:
            raise NotFoundError(f"chương {chapter_id} của tập {volume_id}")
        segs = (
            repo.list_segments(conn, chapter_id=chapter_id)
            if chapter_id is not None
            else repo.list_segments(conn, volume_id=volume_id)
        )
        views = _segment_views(conn, volume_id, segs)
    if issue_code:
        views = [v for v in views if any(i.code == issue_code for i in v.issues)]
    if status:
        views = [v for v in views if _status_of(v) == status]
    return views


def _one_view(conn: sqlite3.Connection, seg: repo.SegmentRow) -> SegmentView:
    return _segment_views(conn, seg.volume_id, [seg])[0]


def _write_by_hand(conn: sqlite3.Connection, seg: repo.SegmentRow, text: str) -> None:
    error = preview_apply(seg.source_text, text)
    if error is not None:
        raise SegmentEditError(error)
    # One transaction: a reimport archiving the volume between the check and the write would
    # let an old window seed a series override from a replaced volume.
    with transaction(conn):
        repo.require_active(conn, seg.volume_id)
        repo.set_human_translation(conn, segment_id=seg.id, text=text)
        run_qa(conn, seg.volume_id, segment_ids=[seg.id])


def edit_segment(settings: Settings, segment_id: int, text: str) -> SegmentView:
    """A hand edit: validated against the placeholders, then locked against machine writes."""
    with open_db(settings.db_path) as conn:
        seg = repo.get_segment(conn, segment_id)
        _write_by_hand(conn, seg, text.strip())
        return _one_view(conn, seg)


def restore_attempt(settings: Settings, segment_id: int, attempt_id: int) -> SegmentView:
    """A restore is a hand edit: it locks the segment like any other choice of yours."""
    with open_db(settings.db_path) as conn:
        seg = repo.get_segment(conn, segment_id)
        _write_by_hand(conn, seg, repo.get_attempt(conn, segment_id, attempt_id).text)
        return _one_view(conn, seg)


def unlock_segment(settings: Settings, segment_id: int) -> SegmentView:
    with open_db(settings.db_path) as conn:
        seg = repo.get_segment(conn, segment_id)
        # Unlocking drops the series-wide override that later volumes rely on: only from the
        # active volume, not from an old window on a replaced one.
        with transaction(conn):
            repo.require_active(conn, seg.volume_id)
            repo.unlock_translation(conn, segment_id=segment_id)
        return _one_view(conn, seg)


def segment_attempts(settings: Settings, segment_id: int) -> list[repo.AttemptRow]:
    with open_db(settings.db_path) as conn:
        repo.get_segment(conn, segment_id)
        return repo.list_attempts(conn, segment_id)


def list_issues(
    settings: Settings, volume_id: int, *, include_resolved: bool = False
) -> list[repo.QaIssueRow]:
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        return repo.list_qa_issues(conn, volume_id=volume_id, include_resolved=include_resolved)


IssueGroup = Literal["certain", "notebook", "guess"]
# Findings the notebook decides (an address pair, a confirmed term): "check the notebook".
NOTEBOOK_CODES = frozenset({"pronoun", "glossary"})


def issue_group(issue: repo.QaIssueRow) -> IssueGroup:
    """How sure a finding is, as the finished volume page groups them."""
    if issue.severity == "error":
        return "certain"
    return "notebook" if issue.code in NOTEBOOK_CODES else "guess"


class IssueKind(BaseModel):
    code: str
    issues: int
    lines: int  # distinct lines carrying it


class IssueItem(BaseModel):
    issue: repo.QaIssueRow
    line: SegmentView | None  # the flagged line (None for a volume-level finding)
    before: str | None  # the lines around it, as shown (translation, else the source)
    after: str | None


class IssuePage(BaseModel):
    """One page of a volume's open issues, with the counts the inbox needs for all of them."""

    total: int  # issues matching the filter
    kinds: list[IssueKind]  # every open issue of the volume, by code (filter ignored)
    segment_ids: list[int]  # distinct lines of the matching issues, in issue order
    items: list[IssueItem]


def issue_page(
    settings: Settings,
    volume_id: int,
    *,
    code: str | None = None,
    group: IssueGroup | None = None,
    offset: int = 0,
    limit: int = 50,
) -> IssuePage:
    """Open issues filtered by code or group, ``limit`` of them from ``offset`` with their
    lines; instead of every issue and every line of the book."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        every = repo.list_qa_issues(conn, volume_id=volume_id)
        kinds: dict[str, tuple[int, set[int]]] = {}
        for i in every:
            n, lines = kinds.get(i.code, (0, set()))
            if i.segment_id is not None:
                lines.add(i.segment_id)
            kinds[i.code] = (n + 1, lines)
        chosen = [
            i
            for i in every
            if (code is None or i.code == code) and (group is None or issue_group(i) == group)
        ]
        page = chosen[offset : offset + limit]
        wanted = {i.segment_id for i in page if i.segment_id is not None}
        order: list[int] = []
        if wanted:
            order = [
                r[0]
                for r in conn.execute(
                    "SELECT id FROM segment WHERE volume_id = ? ORDER BY chapter_id, ordinal",
                    (volume_id,),
                )
            ]
        at = {sid: n for n, sid in enumerate(order)}
        near = {
            order[n + d] for sid in wanted for d in (-1, 1) if 0 <= (n := at[sid]) + d < len(order)
        }
        segs = {s.id: s for s in repo.get_segments(conn, sorted(wanted | near))}
        views = {
            v.segment.id: v
            for v in _segment_views(conn, volume_id, [segs[s] for s in sorted(wanted)])
        }
        shown = repo.get_translations(conn, sorted(near))

    def text(n: int) -> str | None:
        if not 0 <= n < len(order):
            return None
        sid = order[n]
        tr = shown.get(sid) or (views[sid].translation if sid in views else None)
        return tr.text if tr else segs[sid].plain_text

    items = [
        IssueItem(
            issue=i,
            line=views.get(i.segment_id) if i.segment_id is not None else None,
            before=text(at[i.segment_id] - 1) if i.segment_id is not None else None,
            after=text(at[i.segment_id] + 1) if i.segment_id is not None else None,
        )
        for i in page
    ]
    return IssuePage(
        total=len(chosen),
        kinds=[IssueKind(code=c, issues=n, lines=len(s)) for c, (n, s) in sorted(kinds.items())],
        segment_ids=list(dict.fromkeys(i.segment_id for i in chosen if i.segment_id is not None)),
        items=items,
    )


def rerun_qa(settings: Settings, volume_id: int) -> list[repo.QaIssueRow]:
    """Run the offline checks again and return the open issues (no LLM call)."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        run_qa(conn, volume_id)
        return repo.list_qa_issues(conn, volume_id=volume_id)


class KeptPhrase(BaseModel):
    added: bool  # False when the notebook already kept it
    issues: list[repo.QaIssueRow]  # the volume's open issues after the checks ran again


def keep_phrase(settings: Settings, volume_id: int, phrase: str) -> KeptPhrase:
    """Teach the notebook a phrase to leave untranslated (a title, a name, a sound effect).

    Saved as a confirmed glossary entry with source == target, so translation keeps it too, and the
    English checks skip it as a whole phrase (qa.checks.keep_phrases). The checks run again, so
    every other line flagged only for it clears at once.
    """
    from yomiflow.bible.model import GlossaryEntry

    phrase = phrase.strip()
    if not phrase or phrase.casefold() in EN_STOPWORDS:
        # "the" kept as is would hide every English leftover and go into every prompt.
        raise coded(
            ValueError(f"“{phrase}” là tiếng Anh thường, không phải tên hay danh xưng cần giữ"),
            "keep_plain_english",
            phrase=phrase,
        )
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        vol = repo.get_volume(conn, volume_id)
        with transaction(conn):
            bible = load_bible(conn, vol.series_id)
            same = [g for g in bible.glossary if g.source.strip().casefold() == phrase.casefold()]
            added = not any(g.category == KEEP_CATEGORY for g in same)
            if added:
                # The user's choice wins over a term the notebook translated: it becomes kept.
                bible.glossary = [g for g in bible.glossary if g not in same]
                source = same[0].source.strip() if same else phrase
                bible.glossary.append(
                    GlossaryEntry(
                        source=source, target=source, category=KEEP_CATEGORY, status="confirmed"
                    )
                )
                save_bible(conn, vol.series_id, bible)
        run_qa(conn, volume_id)
        return KeptPhrase(added=added, issues=repo.list_qa_issues(conn, volume_id=volume_id))


class QaRule(BaseModel):
    code: str
    on: bool


def qa_rules(settings: Settings, volume_id: int) -> list[QaRule]:
    """The style checks of this volume's series and whether each runs (all on by default)."""
    with open_db(settings.db_path) as conn:
        off = repo.qa_rules_off(conn, repo.get_volume(conn, volume_id).series_id)
    return [QaRule(code=c, on=c not in off) for c in sorted(SWITCHABLE_CODES)]


def set_qa_rule(settings: Settings, volume_id: int, code: str, on: bool) -> list[QaRule]:
    """Switch one style check on or off for the whole series, then re-check every active volume
    of it (free): open findings drive paid steps (fix_pronouns, refine hints), so a volume left
    with findings of a check switched off would still pay to act on them."""
    if code not in SWITCHABLE_CODES:
        raise coded(ValueError(f"không tắt được mục soát {code!r}"), "check_required", check=code)
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        series_id = repo.get_volume(conn, volume_id).series_id
        with transaction(conn):
            repo.set_qa_rule(conn, series_id, code, on=on)
        for vol in repo.list_volumes(conn, series_id=series_id):
            run_qa(conn, vol.id)
    return qa_rules(settings, volume_id)


def resolve_issue(settings: Settings, issue_id: int) -> repo.QaIssueRow:
    with open_db(settings.db_path) as conn:
        repo.get_qa_issue(conn, issue_id)
        repo.resolve_qa_issue(conn, issue_id)
        return repo.get_qa_issue(conn, issue_id)


# ------------------------------------------------------------------ replacement rules
class RuleInput(BaseModel):
    """Editable fields of a post-translation replacement rule."""

    pattern: str = Field(max_length=replace_rules.MAX_PATTERN_LEN)
    replacement: str = Field(default="", max_length=replace_rules.MAX_REPLACEMENT_LEN)
    is_regex: bool = False
    case_sensitive: bool = False
    enabled: bool = True
    note: str = ""


class RulesView(BaseModel):
    series_id: int
    rules: list[repo.RuleRow]  # global (series_id None) first, then this series', each in order


class RuleChangeView(BaseModel):
    segment_id: int
    before: str
    after: str
    rule_ids: list[int]


class RulesApplied(BaseModel):
    written: bool  # False = preview only
    changes: list[RuleChangeView]


def list_rules(settings: Settings, volume_id: int) -> RulesView:
    with open_db(settings.db_path) as conn:
        series_id = repo.get_volume(conn, volume_id).series_id
        return RulesView(series_id=series_id, rules=repo.list_rules(conn, series_id=series_id))


def add_rule(
    settings: Settings, volume_id: int, body: RuleInput, *, scope: Literal["global", "series"]
) -> repo.RuleRow:
    """Append a rule; ``global`` applies to every series. ``RuleError`` (a ValueError) if broken."""
    with open_db(settings.db_path) as conn:
        series_id = repo.get_volume(conn, volume_id).series_id if scope == "series" else None
        rule_id = replace_rules.add_rule(conn, series_id=series_id, **body.model_dump())
        return repo.get_rule(conn, rule_id)


def edit_rule(
    settings: Settings, rule_id: int, body: RuleInput, *, ordinal: int | None = None
) -> repo.RuleRow:
    with open_db(settings.db_path) as conn:
        old = repo.get_rule(conn, rule_id)
        new = old.model_copy(
            update={**body.model_dump(), "ordinal": old.ordinal if ordinal is None else ordinal}
        )
        replace_rules.edit_rule(conn, new)
        return repo.get_rule(conn, rule_id)


def delete_rule(settings: Settings, rule_id: int) -> None:
    with open_db(settings.db_path) as conn:
        repo.delete_rule(conn, rule_id)


def apply_rules(settings: Settings, volume_id: int, *, write: bool) -> RulesApplied:
    """Preview (``write=False``) or apply the current rules to the volume's machine text.

    Writing runs under the volume lock (a CLI job in another process must not interleave with
    it) and re-runs QA on the changed lines; hand edits are never in the list.
    """

    def run(conn: sqlite3.Connection) -> RulesApplied:
        changes = replace_rules.apply_rules_to_volume(conn, volume_id, write=write)
        if write and changes:
            run_qa(conn, volume_id, segment_ids=[c.segment_id for c in changes])
        return RulesApplied(
            written=write,
            changes=[
                RuleChangeView(
                    segment_id=c.segment_id,
                    before=c.before,
                    after=c.after,
                    rule_ids=list(c.rule_ids),
                )
                for c in changes
            ],
        )

    if not write:
        with open_db(settings.db_path) as conn:
            repo.get_volume(conn, volume_id)
            return run(conn)
    with volume_lock(settings, volume_id), open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        return run(conn)


# ------------------------------------------------------------------ reference translation
# ADR-0017: a Vietnamese translation the user owns, read from their disk and aligned with the
# English volume; its excerpts reach a model only through ``learn_from_reference`` (paid, asked
# first) and the style examples the user keeps.


class ReferenceView(BaseModel):
    file_name: str
    added_at: str
    stats: ReferenceStats
    stale: bool  # the English volume changed since (reimport): add the file again
    learn_calls: int  # what learning would send: calls and tokens, priced when known
    learn_input_tokens: int
    learn_usd: float | None
    learned_at: str | None  # the last learn run, if any
    examples: int  # style examples the series has now


def _reference_view(
    conn: sqlite3.Connection, settings: Settings, volume_id: int, alignment: ReferenceAlignment
) -> ReferenceView:
    vol = repo.get_volume(conn, volume_id)
    calls, tokens_in, tokens_out = ref_learn.estimate_tokens(ref_learn.learn_pairs(conn, alignment))
    choice = settings.prescan_map
    profile = settings.providers.get(choice.provider)
    extra, vendor = (profile.prices if profile else None), vendor_of(profile)
    usd = (
        None
        if price_for(choice.model, extra=extra, vendor=vendor) is None
        else round(estimate_cost(choice.model, tokens_in, tokens_out, extra, vendor), 4)
    )
    learned = repo.latest_event(conn, volume_id=vol.id, kind=REFERENCE_EVENT)
    return ReferenceView(
        file_name=alignment.file_name,
        added_at=alignment.added_at,
        stats=alignment.stats,
        stale=_stale(alignment, vol),
        learn_calls=calls,
        learn_input_tokens=tokens_in,
        learn_usd=usd,
        learned_at=(learned or {}).get("at"),
        examples=len(load_bible(conn, vol.series_id).style_examples),
    )


REFERENCE_EVENT = "reference.learned"


class ReferenceMismatchError(FormatError):
    """The file does not read as a translation of this volume."""


def add_reference(
    settings: Settings, volume_id: int, path: Path, *, name: str | None = None
) -> ReferenceView:
    """Read the user's Vietnamese translation of this volume and align it (no model, no cost).

    Replaces an earlier file of the same volume. Refuses a file that is not Vietnamese or does
    not line up with the volume (another volume of the series, another book).
    """
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
    chapters = read_reference(path, name=name)
    display_name = Path(name).name if name else path.name
    with open_db(settings.db_path) as conn:
        alignment = build_alignment(conn, volume_id, chapters, file_name=display_name)
        if alignment.stats.share < MIN_ALIGNED_SHARE:
            pct = round(alignment.stats.share * 100)
            raise coded(
                ReferenceMismatchError(
                    f"bản dịch chỉ khớp {pct}% đoạn của tập này: có phải bản dịch của tập khác?"
                ),
                "reference_mismatch",
                percent=pct,
            )
        save_alignment(settings.data_dir, alignment)
        return _reference_view(conn, settings, volume_id, alignment)


def _alignment(settings: Settings, volume_id: int) -> ReferenceAlignment:
    found = load_alignment(settings.data_dir, volume_id)
    if found is None:
        raise coded(
            StoreError(f"tập {volume_id} chưa có bản dịch tham khảo; thêm tệp trước"),
            "reference_missing",
        )
    return found


def _stale(alignment: ReferenceAlignment, vol: repo.VolumeRow) -> bool:
    # Its segment ids belong to the volume it was aligned with: a reimport makes a new volume
    # (the pairing follows it, see ``_carry_reference``) even when the book is the same.
    return alignment.volume_id != vol.id or alignment.volume_sha256 != vol.source_sha256


def _refuse_stale(alignment: ReferenceAlignment, vol: repo.VolumeRow) -> None:
    if _stale(alignment, vol):
        raise coded(
            StoreError("tập đã được nhập lại từ lúc thêm bản dịch; thêm lại tệp bản dịch"),
            "reference_stale",
        )


def _carry_reference(settings: Settings, old_id: int, new_id: int) -> None:
    """A reimport replaces the volume: move its pairing along, where it reads as stale (the
    panel asks for the file again) instead of staying behind as a copy nobody can see."""
    old, new = reference_path(settings.data_dir, old_id), reference_path(settings.data_dir, new_id)
    if old.is_file() and not new.exists():
        old.replace(new)


def reference_view(settings: Settings, volume_id: int) -> ReferenceView | None:
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)  # NotFoundError for an unknown id
        alignment = load_alignment(settings.data_dir, volume_id)
        if alignment is None:
            return None
        return _reference_view(conn, settings, volume_id, alignment)


def remove_reference(settings: Settings, volume_id: int) -> bool:
    """Delete the stored alignment (the user's copy of the text). The notebook keeps what was
    learnt, and the style examples stay until the user clears them."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
    return delete_alignment(settings.data_dir, volume_id)


class LearnResult(BaseModel):
    batches: int
    failed_batches: int
    dropped: int  # answers that did not match the text they quoted
    added: int
    updated: int
    confirmed: int
    proposals: int
    kept: list[str]  # where the translation differs from what you chose (nothing changed)
    dry_run: bool


@_locked
def learn_from_reference(
    settings: Settings,
    volume_id: int,
    *,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> LearnResult:
    """Paid: read names, terms and address words from the aligned pairs into the notebook as
    proposals (ADR-0017). Uses the Phase 1 map model, the volume budget and the volume lock."""
    if settings.prescan_map.model.endswith(":free"):
        raise _free_refused(ProviderError, settings.prescan_map, "bước học từ bản dịch tham khảo")
    alignment = _alignment(settings, volume_id)
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        vol = repo.get_volume(conn, volume_id)
        _refuse_stale(alignment, vol)
        budget = volume_budget(conn, settings, volume_id)
        groups = ref_learn.batches(ref_learn.learn_pairs(conn, alignment))
        known = [c.name for c in load_bible(conn, vol.series_id).characters]
    notice = RetryNotice(progress)
    runner = make_runner(settings.prescan_map, settings, volume_id, budget, notice)
    report = notice.report if progress is not None else (lambda _f, _m: None)
    report(0.02, "bắt đầu")
    tally, failed = ref_learn.ask_batches(
        runner,
        settings.prescan_map.model,
        groups,
        known,
        concurrency=settings.concurrency,
        progress=report,
        cancel=cancel or threading.Event(),
        before_call=offpeak_gate(settings, cancel) or (lambda _m: None),
    )
    dry = runner.provider.name == repo.DRY_RUN_MODEL
    merged = ref_learn.MergeReport()
    if not dry:  # a --dry-run reads nothing: it must not touch the notebook
        with open_db(settings.db_path) as conn, transaction(conn):
            bible = load_bible(conn, vol.series_id)
            merged = ref_learn.merge_learned(bible, tally, volume=vol.ordinal)
            save_bible(conn, vol.series_id, bible)
            repo.add_event(
                conn,
                volume_id=volume_id,
                kind=REFERENCE_EVENT,
                payload={
                    "at": _utcnow().isoformat(timespec="seconds"),
                    "version": ref_learn.LEARN_VERSION,
                    "batches": len(groups),
                    "failed_batches": failed,
                    **merged.model_dump(exclude={"kept"}),
                },
            )
            if merged.added or merged.updated or merged.proposals:
                # New or changed suggestions need the same review as Phase 1's: an approved
                # volume goes back to waiting for approval before it is translated.
                repo.add_event(conn, volume_id=volume_id, kind="bible.review_needed", payload={})
    report(1.0, "xong")
    return LearnResult(
        batches=len(groups),
        failed_batches=failed,
        dropped=tally.dropped,
        added=merged.added,
        updated=merged.updated,
        confirmed=merged.confirmed,
        proposals=merged.proposals,
        kept=merged.kept,
        dry_run=dry,
    )


class ExamplesView(BaseModel):
    candidates: list[ref_learn.ExampleCandidate]  # best first; at most MAX_CANDIDATES
    chosen: list[StyleExample]  # what the series' translate prompt shows now
    revision: str  # the bible's digest: a change is refused if the bible moved on


MAX_CANDIDATES = 30


def style_examples(settings: Settings, volume_id: int) -> ExamplesView:
    alignment = _alignment(settings, volume_id)
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        _refuse_stale(alignment, vol)
        bible = load_bible(conn, vol.series_id)
        candidates = ref_learn.example_candidates(conn, alignment)
    top = candidates[:MAX_CANDIDATES]
    # Keep chosen examples from this volume's alignment in the list even past MAX_CANDIDATES,
    # so saving another tick never drops them silently.
    shown_keys = {(c.source, c.target) for c in top}
    chosen_keys = {(e.source, e.target) for e in bible.style_examples}
    extras = [
        c
        for c in candidates[MAX_CANDIDATES:]
        if (c.source, c.target) in chosen_keys and (c.source, c.target) not in shown_keys
    ]
    return ExamplesView(
        candidates=[*top, *extras],
        chosen=bible.style_examples,
        revision=bible.digest(),
    )


def set_style_examples(
    settings: Settings,
    volume_id: int,
    *,
    ids: list[str] | None,
    revision: str | None,
) -> BibleSaved:
    """Set the series' style examples: the candidates ``ids`` in that order, ``None`` = pick
    automatically, ``[]`` = none (the translate prompt is then exactly as without the feature).
    """
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        chosen: list[StyleExample] = []
        if ids is None or ids:
            alignment = _alignment(settings, volume_id)
            _refuse_stale(alignment, vol)
            candidates = ref_learn.example_candidates(conn, alignment)
            if ids is None:
                picked = ref_learn.auto_examples(candidates)
            else:
                by_id = {c.id: c for c in candidates}
                missing = [i for i in ids if i not in by_id]
                if missing:
                    raise coded(
                        ValueError(f"không có đoạn mẫu: {', '.join(missing)}"),
                        "example_unknown",
                        ids=", ".join(missing),
                    )
                if len(ids) > MAX_STYLE_EXAMPLES:
                    raise coded(
                        ValueError(f"chọn tối đa {MAX_STYLE_EXAMPLES} đoạn văn mẫu"),
                        "examples_too_many",
                        max=MAX_STYLE_EXAMPLES,
                    )
                picked = [by_id[i] for i in dict.fromkeys(ids)]
            chosen = ref_learn.as_examples(picked)
        with transaction(conn):
            bible = load_bible(conn, vol.series_id)
            if revision is not None and bible.digest() != revision:
                raise coded(
                    BibleConflictError("sổ tay đã đổi từ lúc bạn mở; tải lại rồi sửa tiếp"),
                    "bible_changed",
                )
            bible.style_examples = chosen
            save_bible(conn, vol.series_id, bible)
            saved = load_bible(conn, vol.series_id)
    # Examples change how every scene reads, not one character: nothing to list for redoing.
    return BibleSaved(revision=saved.digest(), changed_characters=[])


# ------------------------------------------------------------------ suggestions from hand edits
SUGGESTION_LIMIT = 50


class SuggestionsView(BaseModel):
    series_id: int
    edited_lines: int  # hand-edited lines compared (with the machine text they replaced)
    min_count: int
    suggestions: list[edit_suggest.Suggestion]


class SuggestionKey(BaseModel):
    """One suggestion, named by its change; the server finds it again, never trusting a rule
    or term sent by the page."""

    old: Annotated[str, Field(min_length=1, max_length=500)]
    new: Annotated[str, Field(max_length=500)]


def _suggestions(
    conn: sqlite3.Connection,
    series_id: int,
    *,
    min_count: int,
    only: tuple[str, str] | None = None,
) -> tuple[int, list[edit_suggest.Suggestion]]:
    edits = [
        edit_suggest.EditedLine(
            segment_id=e.segment_id,
            volume_id=e.volume_id,
            source_key=e.source_hash,
            source=e.plain_text,
            machine=e.machine_text,
            edited=e.text,
        )
        for e in repo.hand_edits(conn, series_id)
        if e.machine_text is not None
    ]
    machine = [
        edit_suggest.MachineLine(segment_id=m.segment_id, source=m.plain_text, text=m.text)
        for m in repo.machine_lines(conn, series_id)
    ]
    found = edit_suggest.suggest(
        edits,
        machine,
        rules=repo.list_rules(conn, series_id=series_id),
        glossary=load_bible(conn, series_id).glossary,
        dismissed=repo.dismissed_suggestions(conn, series_id),
        min_count=min_count,
        only=only,
    )
    return len(edits), found


def rule_suggestions(
    settings: Settings, volume_id: int, *, min_count: int = 2, limit: int = SUGGESTION_LIMIT
) -> SuggestionsView:
    """Corrections the reader made by hand again and again in the volume's series, as rules or
    notebook terms to add (free: no model call)."""
    with open_db(settings.db_path) as conn:
        series_id = repo.get_volume(conn, volume_id).series_id
        edited, found = _suggestions(conn, series_id, min_count=max(1, min_count))
    return SuggestionsView(
        series_id=series_id,
        edited_lines=edited,
        min_count=max(1, min_count),
        suggestions=found[:limit],
    )


def _find_suggestion(
    conn: sqlite3.Connection, series_id: int, key: SuggestionKey
) -> edit_suggest.Suggestion:
    # Count 1: a suggestion the page showed stays usable if a line was edited again meanwhile.
    # Only this change is computed: at count 1 every single edit of the series is a candidate.
    old, new = repo.nfc(key.old), repo.nfc(key.new)
    _edited, found = _suggestions(conn, series_id, min_count=1, only=(old, new))
    match = next((s for s in found if (s.old, s.new) == (old, new)), None)
    if match is None:
        raise coded(
            ValueError(f"không còn gợi ý “{key.old}” → “{key.new}” (đã có quy tắc hoặc đã bỏ qua)"),
            "suggestion_gone",
            old=key.old,
            new=key.new,
        )
    return match


def suggestion_to_rule(settings: Settings, volume_id: int, key: SuggestionKey) -> repo.RuleRow:
    """Add the suggestion as a series rule (whole word, case-sensitive). Like any rule it only
    rewrites machine text; the existing preview (``apply_rules``) shows what it changes."""
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        series_id = repo.get_volume(conn, volume_id).series_id
        # One transaction: a double click cannot add the rule twice (the second finds it gone).
        with transaction(conn):
            found = _find_suggestion(conn, series_id, key)
            rule_id = replace_rules.add_rule(
                conn,
                series_id=series_id,
                **found.rule.model_dump(),
                note=f"gợi ý từ {found.count} bản sửa tay: “{found.old}” → “{found.new}”",
            )
        return repo.get_rule(conn, rule_id)


def suggestion_to_glossary(settings: Settings, volume_id: int, key: SuggestionKey) -> GlossaryEntry:
    """Put the suggestion in the series notebook as ``source_term`` → ``new`` (confirmed: the
    reader chose it). Only when the English term was found; the notebook steers new
    translations, it does not rewrite existing text (a rule does)."""
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        series_id = repo.get_volume(conn, volume_id).series_id
        with transaction(conn):
            found = _find_suggestion(conn, series_id, key)
            if found.source_term is None:
                raise coded(
                    ValueError(
                        f"không rõ từ tiếng Anh nào ứng với “{found.new}”; hãy thêm quy tắc"
                    ),
                    "suggestion_no_term",
                    new=found.new,
                )
            bible = load_bible(conn, series_id)
            term = found.source_term
            # The reader's choice replaces what the notebook said for the same English term.
            same = [g for g in bible.glossary if g.source.strip().casefold() == term.casefold()]
            entry = GlossaryEntry(
                source=same[0].source.strip() if same else term,
                target=found.new,
                category=same[0].category if same else "term",
                status="confirmed",
                note=same[0].note if same else "",
            )
            bible.glossary = [g for g in bible.glossary if g not in same] + [entry]
            save_bible(conn, series_id, bible)
    return entry


def dismiss_suggestion(settings: Settings, volume_id: int, key: SuggestionKey) -> None:
    """Never suggest this change again for the volume's series."""
    with open_db(settings.db_path) as conn:
        series_id = repo.get_volume(conn, volume_id).series_id
        repo.dismiss_suggestion(
            conn, volume_id=volume_id, series_id=series_id, old=key.old, new=key.new
        )
