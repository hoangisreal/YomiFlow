"""Settings the app edits: models per stage, budget, thinking, AI review."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from yomiflow.engines.translate.core_v2 import available
from yomiflow.engines.translate.reading import ReviewDepth
from yomiflow.engines.translate.state import EditMode
from yomiflow.infra.llm.types import Thinking
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import (
    STAGES,
    ModelChoice,
    Settings,
    StepEffort,
    load_app_settings,
    save_app_settings,
)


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
    # None: the model that merges the notebook reviews too. Left out of a request, this and
    # ``effort`` stay as they are.
    review: str | None = Field(default=None, max_length=200)
    effort: StepEffort = Field(default_factory=StepEffort)


class BudgetView(BaseModel):
    """The spending cap per volume in USD; ``None`` turns the cap off."""

    model_config = ConfigDict(extra="forbid")
    budget_usd: Annotated[float, Field(gt=0, le=100_000, allow_inf_nan=False)] | None


class SettingsBusyError(Exception):
    """A job is running and reads these settings: change them after it ends."""


class ModelsPinnedError(SettingsBusyError):
    """This process runs with models fixed on the command line (--model, --dry-run...)."""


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
        review=str(saved.review) if saved.review else None,
        effort=saved.effort,
    )


def _put_review(app: dict[str, Any], settings: Settings, review: str | None) -> None:
    """``app["models"]`` has no review yet. Written only over another one in config.toml: the
    app sends the field with every change, and must not hide a line added there later."""
    by_hand = settings.with_app_settings(app).review
    if (review or None) != (str(by_hand) if by_hand else None):
        app["models"]["review"] = review or "none"


def _put_effort(app: dict[str, Any], settings: Settings, effort: StepEffort) -> bool:
    """True when that changed the saved levels. Every level by name, None included: it has to
    win over one in config.toml. No section when config.toml says the same: YomiFlow 0.5.0
    refuses to load it."""
    before = app.pop("effort", None)
    if effort != settings.with_app_settings(app).effort:
        app["effort"] = effort.model_dump()
    return bool(app.get("effort") != before)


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
        before = app.get("models") or {}
        app["models"] = {
            "translate": [body.translate, *body.translate_chain]
            if body.translate_chain
            else body.translate,
            "prescan_map": body.prescan_map,
            "prescan_reduce": body.prescan_reduce,
            "fallback": body.fallback or "none",
        }
        if "review" not in body.model_fields_set:
            app["models"] |= {k: v for k, v in before.items() if k == "review"}
        else:
            _put_review(app, settings, body.review)
        fields: tuple[str, ...] = (*STAGES, "translate_chain")
        # Unchanged levels stay out of the live settings: ``serve --thinking`` set those.
        if "effort" in body.model_fields_set and _put_effort(app, settings, body.effort):
            fields = (*fields, "effort")
        _write_app_settings(settings, app, fields)
    return stage_models(settings)


class BudgetNow(BaseModel):
    """The cap in force: what config.toml allows (0 included), not only what the app may set."""

    budget_usd: float


def budget_view(settings: Settings) -> BudgetNow | None:
    """None when the cap is off (app settings or config.toml): nothing to show."""
    return None if settings.budget_usd is None else BudgetNow(budget_usd=settings.budget_usd)


def set_budget(
    settings: Settings, body: BudgetView, *, guard: AbstractContextManager[object]
) -> BudgetView:
    """Save the cap in app-settings.json; ``None`` turns it off. Allowed while jobs run: a
    running step keeps the budget it built, and a pipeline's later steps (each builds its own)
    use the new cap."""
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
    refine_mode: EditMode = "session"
    auto_review: bool = False
    review_depth: ReviewDepth = "sample"
    core_v2: bool = False
    core_v2_available: bool = False


def review_settings_view(settings: Settings) -> ReviewSettingsView:
    return ReviewSettingsView(
        refine_mode=settings.refine_mode,
        auto_review=settings.auto_review,
        review_depth=settings.review_depth,
        core_v2=settings.core_v2,
        core_v2_available=available(),
    )


def set_review_settings(
    settings: Settings, body: ReviewSettingsView, *, guard: AbstractContextManager[object]
) -> ReviewSettingsView:
    """Save who edits, and when and how far the AI review reads, in app-settings.json."""
    with guard:
        app = load_app_settings(settings.app_settings_file)
        run = app.get("run")
        # Older clients do not send this key; editing review must not switch engines.
        enabled = body.core_v2 if "core_v2" in body.model_fields_set else settings.core_v2
        if enabled and not settings.core_v2 and not available():
            raise coded(ValueError("Thiếu mô-đun Rust cho Core v2."), "core_v2_unavailable")
        app["run"] = {
            **(run if isinstance(run, dict) else {}),
            "core_v2": enabled,
            "refine_mode": body.refine_mode,
            "auto_review": body.auto_review,
            "review_depth": body.review_depth,
        }
        _write_app_settings(
            settings, app, ("refine_mode", "auto_review", "review_depth", "core_v2")
        )
    return review_settings_view(settings)


def review_model(settings: Settings) -> ModelChoice:
    """Model used for independent editor refine and autonomous AI review (ADR-0023)."""
    return settings.review or settings.prescan_reduce
