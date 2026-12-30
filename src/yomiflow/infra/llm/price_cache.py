"""Local cache of per-model metadata advertised by a provider's own ``GET /models``.

Prices and reasoning capabilities (OpenRouter) are kept in ``price-cache.json`` beside
``config.toml`` (separate from user-edited config files). Never contains credentials; a missing
or corrupt file simply falls back to an empty dict.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from pydantic import ValidationError

from yomiflow.infra.llm.profiles import ModelPrice, ModelReasoning

logger = logging.getLogger(__name__)

PRICE_CACHE_NAME = "price-cache.json"


def _read_cache(path: Path) -> dict[str, object]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("không đọc được cache model %s: %s", path, exc)
        return {}
    return raw if isinstance(raw, dict) else {}


def load_price_cache(path: Path) -> Mapping[str, Mapping[str, ModelPrice]]:
    """Return ``{provider: {model_id: ModelPrice}}`` from disk (empty on missing/bad JSON)."""
    try:
        now = path.stat()
    except OSError:
        return {}
    return _parsed_prices(path, now.st_ino, now.st_mtime_ns, now.st_size)


@lru_cache(maxsize=1)  # one plan asks a dozen times
def _parsed_prices(
    path: Path, _file: int, _changed: int, _size: int
) -> Mapping[str, Mapping[str, ModelPrice]]:
    out: dict[str, dict[str, ModelPrice]] = {}
    for provider, entry in _read_cache(path).items():
        if not isinstance(provider, str) or not isinstance(entry, dict):
            continue
        models = entry.get("models")
        if not isinstance(models, dict):
            continue
        parsed: dict[str, ModelPrice] = {}
        for model_id, price in models.items():
            if not isinstance(model_id, str) or not isinstance(price, dict):
                continue
            try:
                parsed[model_id] = ModelPrice.model_validate(price)
            except ValidationError:
                continue
        if parsed:
            out[provider] = parsed
    return out


def load_reasoning_cache(path: Path) -> dict[str, dict[str, ModelReasoning]]:
    """Return ``{provider: {model_id: ModelReasoning}}`` from disk (empty on bad/missing JSON)."""
    out: dict[str, dict[str, ModelReasoning]] = {}
    for provider, entry in _read_cache(path).items():
        if not isinstance(provider, str) or not isinstance(entry, dict):
            continue
        models = entry.get("reasoning")
        if not isinstance(models, dict):
            continue
        parsed: dict[str, ModelReasoning] = {}
        for model_id, reasoning in models.items():
            if not isinstance(model_id, str) or not isinstance(reasoning, dict):
                continue
            try:
                parsed[model_id] = ModelReasoning.model_validate(reasoning)
            except ValidationError:
                continue
        if parsed:
            out[provider] = parsed
    return out


def cached_prices_for(path: Path, provider: str) -> Mapping[str, ModelPrice]:
    """Cached prices for one provider (empty dict when none are cached)."""
    return load_price_cache(path).get(provider, {})


def cached_reasoning_for(path: Path, provider: str) -> dict[str, ModelReasoning]:
    """Cached reasoning metadata for one provider (empty dict when none are cached)."""
    return load_reasoning_cache(path).get(provider, {})


def save_provider_prices(
    path: Path,
    provider: str,
    prices: Mapping[str, ModelPrice],
    reasoning: Mapping[str, ModelReasoning] | None = None,
) -> None:
    """Atomically store a provider's advertised prices and reasoning metadata (mode 0600).

    Other providers are preserved, and a half saved alone keeps the other half already cached.
    An entirely empty update is a no-op so a failed listing never erases what is stored.
    """
    if not prices and not reasoning:
        return
    data = dict(_read_cache(path))
    old = data.get(provider)
    old_models = old.get("models") if isinstance(old, dict) else None
    old_reasoning = old.get("reasoning") if isinstance(old, dict) else None
    models_payload: object | None = None
    if prices:
        models_payload = {
            model_id: mp.model_dump(exclude_none=True) for model_id, mp in sorted(prices.items())
        }
    elif isinstance(old_models, dict):
        models_payload = old_models
    reasoning_payload: object | None = None
    if reasoning:
        reasoning_payload = {
            model_id: info.model_dump(exclude_none=True)
            for model_id, info in sorted(reasoning.items())
        }
    elif isinstance(old_reasoning, dict):
        reasoning_payload = old_reasoning
    if models_payload is None and reasoning_payload is None:
        return
    entry: dict[str, object] = {"fetched_at": datetime.now(UTC).isoformat()}
    if models_payload is not None:
        entry["models"] = models_payload
    if reasoning_payload is not None:
        entry["reasoning"] = reasoning_payload
    data[provider] = entry
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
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
