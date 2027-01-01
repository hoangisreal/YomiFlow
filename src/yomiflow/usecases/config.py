"""Run settings: data paths, model choices and provider profiles.

Sources, later wins: built-in defaults → ``config.toml`` (``$YOMIFLOW_CONFIG`` or
``config_dir()/config.toml``) → ``app-settings.json`` beside it (written by the Settings
page) → env vars → CLI/UI overrides. Neither file ever holds keys.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import tempfile
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError

from yomiflow.content.epub.style import ExportStyle
from yomiflow.infra.llm.errors import ProviderError
from yomiflow.infra.llm.profiles import (
    PRESETS,
    REMOVED_PROVIDERS,
    ProviderProfile,
    build_profiles,
    get_profile,
)
from yomiflow.infra.llm.types import Thinking
from yomiflow.shared.paths import config_dir, default_data_dir

logger = logging.getLogger(__name__)

STAGES = ("translate", "prescan_map", "prescan_reduce", "fallback", "review")


class ConfigError(ValueError):
    """config.toml is unreadable or has unknown/invalid entries."""


def config_path() -> Path:
    override = os.environ.get("YOMIFLOW_CONFIG")
    return Path(override) if override else config_dir() / "config.toml"


class ModelChoice(BaseModel):
    model_config = ConfigDict(frozen=True)
    provider: str
    model: str

    @classmethod
    def parse(cls, spec: str) -> ModelChoice:
        """``provider:model``; the model id may itself contain ``:`` or ``/`` (OpenRouter)."""
        provider, _, model = spec.strip().partition(":")
        if not provider:
            raise ConfigError(f"model phải có dạng provider:model, không phải {spec!r}")
        return cls(provider=provider, model=model or provider)

    def __str__(self) -> str:
        return f"{self.provider}:{self.model}"


# Parallel chapters: more only trips the provider's rate limits and holds more memory.
MAX_CONCURRENCY = 16

RUN_KEYS = (
    "budget_usd",
    "concurrency",
    "thinking",
    "temperature",
    "session_token_cap",
    "max_output_tokens",
    "offpeak_only",
    "opds_port",
    "refine_mode",
    "refine_policy",
    "core_v2",
    "dynamic_bible",
    "compact_tags",
    "auto_review",
    "review_depth",
    "claude_plan",
)


class StepEffort(BaseModel):
    """Reasoning effort per step (``[effort]``); None follows what :func:`effort_for` says."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    translate: Thinking | None = None
    prescan_map: Thinking | None = None
    prescan_reduce: Thinking | None = None
    refine: Thinking | None = None
    review: Thinking | None = None
    fallback: Thinking | None = None
    # By ``provider:model``, so removing or reordering spare models never shifts a level.
    spares: dict[str, Thinking] = Field(default_factory=dict)


EffortStep = Literal["translate", "prescan_map", "prescan_reduce", "refine", "review", "fallback"]


class Settings(BaseModel):
    """Data folder, model per step (ADR-0008) and run limits; config files override defaults."""

    data_dir: Path = Field(default_factory=default_data_dir)
    translate: ModelChoice = ModelChoice(provider="deepseek", model="deepseek-flash")
    prescan_map: ModelChoice = ModelChoice(provider="deepseek", model="deepseek-flash")
    prescan_reduce: ModelChoice = ModelChoice(provider="deepseek", model="deepseek-v4-pro")
    # Refusal-only fallback (content filter): never used for account errors.
    fallback: ModelChoice | None = ModelChoice(provider="gemini", model="gemini-3.8-flash")
    # Independent editor/reviewer model (ADR-0023); None uses prescan_reduce.
    review: ModelChoice | None = None
    # Ordered models after ``translate`` that a job may switch to (quota/auth) or use for a
    # refused scene; listed by the user, so switching spends where they agreed to.
    translate_chain: tuple[ModelChoice, ...] = ()
    concurrency: int = Field(default=4, ge=1, le=MAX_CONCURRENCY)
    budget_usd: float | None = Field(default=5.0, ge=0, allow_inf_nan=False)
    session_token_cap: int = Field(default=11_000, ge=1_000)
    # Phase 2 call parameters (config.toml [run]); defaults are what was hard-coded before.
    # ``thinking`` is what translate, refine and review follow while ``effort`` sets no level.
    thinking: Thinking = "off"
    effort: StepEffort = Field(default_factory=StepEffort)
    temperature: float = Field(default=1.0, ge=0, le=2)
    max_output_tokens: int = Field(default=16_000, ge=1_000)
    # Pause DeepSeek calls in its full-price hours (half price off-peak); other models ignore it.
    offpeak_only: bool = False
    # "Send books to your reader" (ADR-0016): the LAN port of the OPDS listener when it is on.
    opds_port: int = Field(default=8789, ge=1024, le=65535)
    # Default refine mode and whether pipeline.run triggers autonomous AI review (ADR-0023).
    refine_mode: Literal["session", "editor", "both"] = "session"
    # Which scenes refine checks: all (default), flagged (QA warnings or >=3 characters), or
    # dialogue (QA warnings or dialogue utterances). Keeps "all" until blind A/B approves gating.
    refine_policy: Literal["all", "flagged", "dialogue"] = "all"
    core_v2: bool = False
    # Opt-in NoBAT-style split: core noun bank in Tier 1, rare entries matched per scene in Tier 3.
    dynamic_bible: bool = False
    # Opt-in compact utterance-tag prompt (p2-v8-compact) for blind A/B cost testing.
    compact_tags: bool = False
    auto_review: bool = False
    # What the AI review reads: a few lines of each chapter, scored, or every line (ADR-0023).
    review_depth: Literal["sample", "whole"] = "sample"
    # The user read the warning and wants Claude Code on their Claude plan (ADR-0009).
    claude_plan: bool = False
    # Default EPUB export typography & embedded font (ADR-0022).
    export_style: ExportStyle = Field(default_factory=ExportStyle)
    providers: dict[str, ProviderProfile] = Field(default_factory=lambda: dict(PRESETS))
    # Where config.toml was read from (``serve --config``), so the Settings page writes its
    # app-settings.json beside that file and not beside the default one.
    _config_file: Path | None = PrivateAttr(default=None)
    # Models fixed for this run by the command line (--model, --all-models, --dry-run): the
    # Settings page must not save them as the user's choice, nor swap a dry run onto paid models.
    _models_pinned: bool = PrivateAttr(default=False)

    @property
    def config_file(self) -> Path:
        return self._config_file or config_path()

    @property
    def models_pinned(self) -> bool:
        return self._models_pinned

    def pin_models(self) -> Settings:
        pinned = self.model_copy()
        pinned._models_pinned = True
        return pinned

    @property
    def app_settings_file(self) -> Path:
        return self.config_file.with_name(APP_SETTINGS_NAME)

    @property
    def price_cache_file(self) -> Path:
        from yomiflow.infra.llm.price_cache import PRICE_CACHE_NAME

        return self.config_file.with_name(PRICE_CACHE_NAME)

    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        """Defaults, then config.toml, then the app's own ``app-settings.json`` beside it."""
        path = path or config_path()
        data = _read_toml(path)
        app_path = path.with_name(APP_SETTINGS_NAME)
        app = load_app_settings(app_path)
        if not data and not app:
            settings = cls()
        else:
            source = f"{path} + {app_path.name}" if app else str(path)
            settings = cls.from_config(merge_app_settings(data, app, app_path.name), source=source)
        settings._config_file = path
        return settings

    def with_app_settings(self, app: dict[str, Any]) -> Settings:
        """Settings as config.toml + ``app`` would load them; raises ConfigError if invalid.

        The Settings page checks a change with this before writing the file.
        """
        data = merge_app_settings(_read_toml(self.config_file), app, APP_SETTINGS_NAME)
        settings = Settings.from_config(data, source=f"{self.config_file} + {APP_SETTINGS_NAME}")
        settings._config_file = self._config_file
        return settings

    @classmethod
    def from_config(cls, data: dict[str, Any], *, source: str = "config.toml") -> Settings:
        unknown = set(data) - {"models", "providers", "run", "effort", "export"}
        if unknown:
            raise ConfigError(f"{source}: mục không hợp lệ {sorted(unknown)}")
        try:
            update: dict[str, Any] = {"providers": build_profiles(data.get("providers"))}
        except ProviderError as exc:
            raise ConfigError(f"{source}: {exc}") from None
        models = data.get("models", {})
        if set(models) - set(STAGES):
            raise ConfigError(f"{source}: [models] chỉ nhận {', '.join(STAGES)}")
        for stage, spec in models.items():
            if isinstance(spec, list):
                # An ordered route: primary first, then the models to switch to (M1b, translate).
                if stage != "translate" or not spec:
                    raise ConfigError(
                        f"{source}: [models] {stage}: danh sách (model chính + các model dự "
                        "phòng) chỉ dùng được cho translate và không được để trống"
                    )
                update[stage] = ModelChoice.parse(str(spec[0]))
                update["translate_chain"] = tuple(ModelChoice.parse(str(s)) for s in spec[1:])
            elif stage in ("fallback", "review") and str(spec).strip().lower() in {"", "none"}:
                update[stage] = None
            else:
                update[stage] = ModelChoice.parse(str(spec))
        _drop_removed_spares(update, source)
        run = data.get("run", {})
        allowed = set(RUN_KEYS)
        if set(run) - allowed:
            raise ConfigError(f"{source}: [run] chỉ nhận {', '.join(RUN_KEYS)}")
        update.update(run)
        # One switch for every way to run Claude Code, a [providers] table of the user's included.
        for name, profile in update["providers"].items():
            if profile.cli == "claude":
                on = {"enabled": run.get("claude_plan") is True}
                update["providers"][name] = profile.model_copy(update=on)
        if "effort" in data:
            update["effort"] = data["effort"]
        if "export" in data:
            export_raw = data["export"]
            if not isinstance(export_raw, dict):
                raise ConfigError(f"{source}: [export] phải là một đối tượng")
            update["export_style"] = export_raw
        try:
            settings = cls(**update)
        except ValidationError as exc:
            raise ConfigError(
                f"{source}: {exc.errors()[0]['loc']}: {exc.errors()[0]['msg']}"
            ) from None
        settings.check_models()
        return settings

    def check_models(self) -> None:
        """Every chosen provider must exist, so a typo fails before any paid call. A preset that an
        older version had is let through: the step says so when it is asked to run."""
        chosen = [(stage, getattr(self, stage)) for stage in STAGES]
        chosen += [("translate chain", c) for c in self.translate_chain]
        for stage, choice in chosen:
            if choice is not None and (
                choice.provider in self.providers or choice.provider not in REMOVED_PROVIDERS
            ):
                try:
                    get_profile(choice.provider, self.providers)
                except ProviderError as exc:
                    raise ConfigError(f"{stage}: {exc}") from None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "yomiflow.db"

    @property
    def books_dir(self) -> Path:
        return self.data_dir / "books"

    @property
    def out_dir(self) -> Path:
        return self.data_dir / "out"

    @property
    def fonts_dir(self) -> Path:
        return self.data_dir / "fonts"

    def ensure_dirs(self) -> None:
        # Private: the library holds bought books, translations and the spending log. A folder
        # that already exists keeps its mode (the user chose it, maybe shared on purpose).
        for d in (self.data_dir, self.books_dir, self.out_dir, self.fonts_dir):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)

    def all_on(self, provider: str, model: str | None = None) -> Settings:
        """Same settings with every stage on one provider (e.g. ``echo`` for a dry run)."""
        mc = ModelChoice(provider=provider, model=model or provider)
        return self.model_copy(
            update={
                "translate": mc,
                "prescan_map": mc,
                "prescan_reduce": mc,
                "fallback": None,
                "review": None,
                "translate_chain": (),
            }
        )


def effort_for(settings: Settings, step: EffortStep) -> Thinking:
    """The reasoning effort of ``step``: its own level, else the one it follows.

    Reading ahead never followed ``[run] thinking``: a level someone set there for translating
    must not start to cost more in another step."""
    own: Thinking | None = getattr(settings.effort, step)
    if own is not None:
        return own
    if step in {"prescan_map", "prescan_reduce"}:
        return "off"
    return effort_for(settings, "translate") if step == "fallback" else settings.thinking


def spare_effort(settings: Settings, choice: ModelChoice) -> Thinking:
    """The effort of a model that takes over translating; the translate step's when not set.

    Levels stay saved when a model leaves the list: one that became the translate model since
    follows its step."""
    own = settings.effort.spares.get(str(choice)) if choice != settings.translate else None
    return own or effort_for(settings, "translate")


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ConfigError(f"không đọc được {path}: {exc.strerror}") from None
    _warn_if_writable_by_others(path)
    try:
        return tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from None


# --- app-settings.json: what the Settings page writes (ADR-0008) ----------------------------
# config.toml stays the user's hand-edited file; the app never rewrites it (comments, order).
# This file holds custom providers and the model per stage, and nothing that runs a command:
# custom providers get key entries no other provider or common env var uses, so whoever can
# write it can at most point a custom provider's own key somewhere.

APP_SETTINGS_NAME = "app-settings.json"
APP_SECTIONS = frozenset({"providers", "models", "run", "effort", "export"})
# Run settings the app may set (the rest stays in config.toml).
APP_RUN_KEYS = frozenset(
    {
        "budget_usd",
        "thinking",
        "refine_mode",
        "auto_review",
        "review_depth",
        "claude_plan",
        "core_v2",
    }
)
# Transport and pricing only. kind is always "openai"; the key's secret-store entry is derived
# from the name, so a file edit cannot make us read another variable (``HOME``, a cloud key).
APP_PROVIDER_FIELDS = frozenset(
    {
        "base_url",
        "family",
        "thinking",
        "caps",
        "model_caps",
        "prices",
        "headers",
        "session_header",
        "requires_key",
        "max_parallel",
        "timeout_s",
    }
)
CUSTOM_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


def app_settings_path() -> Path:
    """Beside the default config.toml; a loaded Settings knows its own: ``app_settings_file``."""
    return config_path().with_name(APP_SETTINGS_NAME)


def custom_key_env(name: str) -> str:
    """Secret-store entry of a custom provider: ``my-gw`` → ``YOMIFLOW_CUSTOM_MY_GW_API_KEY``.

    A namespace of its own: ``opencode`` → ``OPENCODE_API_KEY`` would read opencode-go's key
    (and ``google`` the GOOGLE_API_KEY many tools set) and send it to this provider's URL.
    """
    return f"YOMIFLOW_CUSTOM_{name.upper().replace('-', '_')}_API_KEY"


def load_app_settings(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"không đọc được {path}: {exc}") from None
    # It decides which URL a custom provider's key goes to: same ownership checks as config.toml.
    _warn_if_writable_by_others(path)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: phải là một đối tượng JSON")
    return data


def save_app_settings(data: dict[str, Any], path: Path | None = None) -> None:
    """Write atomically, readable by this user only (it names endpoints we send keys to)."""
    path = path or app_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # mkstemp: a fresh 0600 file per call (O_EXCL), so two saves from the API's thread pool
    # never write into the same temp file; fsync so a crash leaves the old or the new file.
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def merge_app_settings(
    toml: dict[str, Any], app: dict[str, Any], source: str = APP_SETTINGS_NAME
) -> dict[str, Any]:
    """config.toml data with app-settings.json laid over it, after checking what it may set."""
    if not app:
        return toml
    unknown = set(app) - APP_SECTIONS
    if unknown:
        raise ConfigError(f"{source}: mục không hợp lệ {sorted(unknown)}")
    merged = dict(toml)
    hand_made = toml.get("providers", {})
    providers = dict(hand_made)
    raw_providers = app.get("providers", {})
    if not isinstance(raw_providers, dict):
        raise ConfigError(f"{source}: providers phải là một đối tượng")
    # Key entries already owned by someone: a custom provider must never share one.
    taken = {p.api_key_env for p in PRESETS.values() if p.api_key_env}
    # Non-strings are left to build_profiles, which reports them as a config error.
    taken |= {
        f["api_key_env"]
        for f in hand_made.values()
        if isinstance(f, dict) and isinstance(f.get("api_key_env"), str)
    }
    for name, fields in raw_providers.items():
        providers[name] = _custom_provider(name, fields, hand_made, source)
        if providers[name]["api_key_env"] in taken:
            raise ConfigError(
                f"{source}: provider {name!r}: mục khóa (key entry) "
                f"{providers[name]['api_key_env']} đã thuộc về nhà cung cấp khác"
            )
    if providers:
        merged["providers"] = providers
    models = app.get("models", {})
    if not isinstance(models, dict):
        raise ConfigError(f"{source}: models phải là một đối tượng")
    if models:
        # The app's file wins per stage: it holds what the user last picked in the UI.
        merged["models"] = {**toml.get("models", {}), **models}
    run = app.get("run", {})
    if not isinstance(run, dict) or set(run) - APP_RUN_KEYS:
        raise ConfigError(f"{source}: run chỉ nhận {', '.join(sorted(APP_RUN_KEYS))}")
    if run:
        merged["run"] = {**toml.get("run", {}), **run}
    effort = app.get("effort")
    if effort is not None:
        if not isinstance(effort, dict):
            raise ConfigError(f"{source}: effort phải là một đối tượng")
        base = toml.get("effort")
        merged["effort"] = {**(base if isinstance(base, dict) else {}), **effort}
    export_cfg = app.get("export")
    if export_cfg is not None:
        if not isinstance(export_cfg, dict):
            raise ConfigError(f"{source}: export phải là một đối tượng")
        base_export = toml.get("export")
        merged["export"] = {**(base_export if isinstance(base_export, dict) else {}), **export_cfg}
    return merged


def _drop_removed_spares(update: dict[str, Any], source: str) -> None:
    """A spare model on a removed preset is left out; the model of a step stays and is reported."""
    gone = REMOVED_PROVIDERS - set(update["providers"])
    chain = update.get("translate_chain", ())
    kept = tuple(c for c in chain if c.provider not in gone)
    if len(kept) != len(chain):
        update["translate_chain"] = kept
        logger.warning("%s: bỏ model dự phòng của kết nối đã gỡ khỏi app", source)
    fallback = update.get("fallback")
    if fallback is not None and fallback.provider in gone:
        update["fallback"] = None
        logger.warning("%s: bỏ model dự phòng %s: kết nối đã gỡ khỏi app", source, fallback)


def _custom_provider(
    name: str, fields: Any, hand_made: dict[str, Any], source: str
) -> dict[str, Any]:
    where = f"{source}: provider {name!r}"
    if not CUSTOM_NAME.fullmatch(name):
        raise ConfigError(f"{where}: tên chỉ gồm chữ thường, số và '-' (≤ 32 ký tự)")
    if name in PRESETS or name in REMOVED_PROVIDERS:
        raise ConfigError(f"{where}: là nhà cung cấp có sẵn; hãy chọn tên khác")
    if name in hand_made:
        raise ConfigError(f"{where}: đã khai báo trong config.toml; hãy sửa ở đó")
    if not isinstance(fields, dict):
        raise ConfigError(f"{where}: phải là một đối tượng")
    refused = set(fields) - APP_PROVIDER_FIELDS
    if refused:
        raise ConfigError(f"{where}: không cho phép các trường {sorted(refused)} ở đây")
    if not fields.get("base_url"):
        raise ConfigError(f"{where}: cần có base_url")
    return {**fields, "kind": "openai", "api_key_env": custom_key_env(name)}


def _warn_if_writable_by_others(path: Path) -> None:
    # api_key_cmd runs a command from this file: anyone who can edit it can run code as you.
    if os.name != "posix":
        return
    try:
        st, parent = path.stat(), path.parent.stat()
    except OSError:
        return
    if st.st_uid != os.getuid():
        logger.warning(
            "%s thuộc về người dùng khác; api_key_cmd trong đó có thể chạy dưới quyền của bạn",
            path,
        )
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        logger.warning("người dùng khác ghi được vào %s; hãy chạy: chmod 600 %s", path, path)
    sticky = parent.st_mode & stat.S_ISVTX
    if parent.st_mode & (stat.S_IWGRP | stat.S_IWOTH) and not sticky:
        logger.warning("người dùng khác ghi được vào %s và có thể thay tệp cấu hình", path.parent)
