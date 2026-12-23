"""Local cache of per-model prices advertised by a provider's own ``GET /models``.

Kept in ``price-cache.json`` beside ``config.toml`` (separate from user-edited config files).
Never contains credentials; a missing or corrupt file simply falls back to an empty dict.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from yomiflow.infra.llm.profiles import ModelPrice

logger = logging.getLogger(__name__)

PRICE_CACHE_NAME = "price-cache.json"


def load_price_cache(path: Path) -> dict[str, dict[str, ModelPrice]]:
    """Return ``{provider: {model_id: ModelPrice}}`` from disk (empty on missing/bad JSON)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("không đọc được cache giá %s: %s", path, exc)
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, ModelPrice]] = {}
    for provider, entry in raw.items():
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


def cached_prices_for(path: Path, provider: str) -> dict[str, ModelPrice]:
    """Cached prices for one provider (empty dict when none are cached)."""
    return load_price_cache(path).get(provider, {})


def save_provider_prices(path: Path, provider: str, prices: Mapping[str, ModelPrice]) -> None:
    """Atomically store a provider's advertised prices (mode 0600, preserving other providers)."""
    if not prices:
        return
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        data: dict[str, object] = raw if isinstance(raw, dict) else {}
    except FileNotFoundError, OSError, UnicodeDecodeError, json.JSONDecodeError:
        data = {}
    data[provider] = {
        "fetched_at": datetime.now(UTC).isoformat(),
        "models": {
            model_id: mp.model_dump(exclude_none=True) for model_id, mp in sorted(prices.items())
        },
    }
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
