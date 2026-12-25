"""Can a paid stage start: does its model have a key or a signed-in tool."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel

from yomiflow.infra.store.errors import StoreError
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.services.app_settings import review_model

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
    "store_unavailable": "kho bí mật đang khóa hoặc lỗi",
    "not_installed": "chưa cài chương trình",
    "disabled": "chưa bật trong Cài đặt",
    "unknown_provider": "không có nhà cung cấp này",
}
# What the app says for each status (errors.<code>), so it names the cause in its own language.
_NOT_READY_CODES = {
    "missing_key": "ai_missing_key",
    "not_running": "ai_not_running",
    "store_unavailable": "ai_store_unavailable",
    "not_installed": "ai_not_installed",
    "disabled": "ai_disabled",
    "unknown_provider": "ai_unknown_provider",
}


class ModelNotReadyError(StoreError):
    """A step's model cannot run on this machine (no key, store locked, binary missing).

    A StoreError like :class:`yomiflow.usecases.pipeline.PipelineError`, so every start path answers
    409 with this message instead of a job that fails after the cost question."""


class StageReadiness(BaseModel):
    """Whether the model a paid step is routed to can run here; computed without the network."""

    stage: PaidStage
    model: str  # provider:model
    connection: str  # the connection id on the Settings page (= the provider name)
    label: str = ""  # the program/service it names ("Ollama"), for "Ollama is not running"
    status: str
    """A connection status (llm/connections.py), "unknown_provider" or "removed"; "ready" runs."""


def stage_readiness(
    settings: Settings, stages: tuple[PaidStage, ...] = PAID_STAGES
) -> list[StageReadiness]:
    """Key present, store open, binary on PATH: the readiness check before any cost question."""
    from yomiflow.infra.llm.connections import app_name, connection_for
    from yomiflow.infra.llm.profiles import REMOVED_PROVIDERS

    out: list[StageReadiness] = []
    for stage in stages:
        choice: ModelChoice = getattr(settings, stage)
        profile = settings.providers.get(choice.provider)
        conn = connection_for(profile) if profile is not None else None
        # The echo test double has no connection and needs nothing.
        if profile is None:
            gone = choice.provider in REMOVED_PROVIDERS
            status = "removed" if gone else "unknown_provider"
        else:
            status = conn.status if conn else "ready"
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
    from yomiflow.infra.llm.profiles import removed_provider

    missing = [r for r in stage_readiness(settings, stages) if r.status != "ready"]
    if missing:
        why = "; ".join(
            f"{_STAGE_VI[r.stage]} ({r.model}): {_NOT_READY_VI.get(r.status, r.status)}"
            for r in missing
        )
        first = missing[0]
        models = ", ".join(r.model for r in missing if r.status == first.status)
        if first.status == "removed":
            raise removed_provider(ModelNotReadyError, models)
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


def _as_translate(settings: Settings, choice: ModelChoice) -> Settings:
    return settings.model_copy(update={"translate": choice})


def can_start(settings: Settings, choice: ModelChoice) -> bool:
    """Whether this model could answer here at all: key present, program installed or running."""
    return stage_readiness(_as_translate(settings, choice), ("translate",))[0].status == "ready"


def compare_readiness(settings: Settings, choices: Sequence[ModelChoice]) -> list[StageReadiness]:
    """Whether each compared model can run here (key, store, binary), like a translate step."""
    return [r for c in choices for r in stage_readiness(_as_translate(settings, c), ("translate",))]


def require_compare_ready(settings: Settings, choices: Sequence[ModelChoice]) -> None:
    """ModelNotReadyError (409) before the cost question, as :func:`require_ready` does."""
    for choice in choices:
        require_ready(_as_translate(settings, choice), ("translate",))


def review_readiness(settings: Settings) -> list[StageReadiness]:
    """Whether the autonomous review/editor model can run here (key, store, binary)."""
    return stage_readiness(_as_translate(settings, review_model(settings)), ("translate",))


def require_review_ready(settings: Settings) -> None:
    """ModelNotReadyError (409) when the review/editor model is not ready to run."""
    require_ready(_as_translate(settings, review_model(settings)), ("translate",))
