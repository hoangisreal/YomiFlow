"""Token estimates, and scenes grouped into requests and sessions by them."""

from __future__ import annotations

from collections.abc import Sequence

from yomiflow.infra.store import repo

# Measured on benchmark v0: Vietnamese output ≈ 2.37x source tokens (chars/4), plus "[n] "
# and the utterance notes. Batches stay under 80% of max_output_tokens to leave headroom.
OUTPUT_PER_SOURCE_TOKEN = 2.4
OUTPUT_BUDGET = 0.8
# Output tokens kept free for reasoning when thinking is on (measured 6-10k per scene at "low").
REASONING_RESERVE = {"low": 8_000, "medium": 10_000, "high": 12_000}
MIN_BATCH_BUDGET = 2_000.0


# Japanese: Vietnamese runs ~3.2 characters per source character (ADR-0018), so a Japanese
# character costs about as much output as 3.2 English ones.
JA_SOURCE_CHAR_WEIGHT = 3.2


def estimate_source_tokens(source_text: str, lang: str = "en") -> int:
    from yomiflow.shared.source_lang import strip_ruby

    chars = (
        len(strip_ruby(source_text)) * JA_SOURCE_CHAR_WEIGHT if lang == "ja" else len(source_text)
    )
    return max(1, int(chars // 4))


def estimate_output_tokens(source_text: str, notes: int = 0, lang: str = "en") -> float:
    from yomiflow.shared.source_lang import strip_ruby

    if lang == "ja":
        # Furigana is shown to the model but not translated twice (matches parse/qa guards).
        chars = len(strip_ruby(source_text)) * JA_SOURCE_CHAR_WEIGHT
    else:
        chars = len(source_text)
    return OUTPUT_PER_SOURCE_TOKEN * chars / 4 + 4 + 8 * notes


# Gemini 4 implicit cache recomputes the trailing 2,050 tokens when a new turn adds fewer
# tokens than that floor. Pack adjacent short scenes together up to this minimum.
GEMINI4_CACHE_FLOOR = 2_050


def pack_short_scenes_for_cache(
    scenes: Sequence[repo.SceneRow],
    *,
    model: str,
    min_tokens: int = GEMINI4_CACHE_FLOOR,
) -> list[list[repo.SceneRow]]:
    """Group adjacent short scenes for ``gemini-4-*`` models so each turn meets the cache floor."""
    if not scenes:
        return []
    if not model.startswith("gemini-4"):
        return [[sc] for sc in scenes]
    groups: list[list[repo.SceneRow]] = []
    cur: list[repo.SceneRow] = []
    tok = 0
    for sc in scenes:
        cur.append(sc)
        tok += sc.token_estimate
        if tok >= min_tokens:
            groups.append(cur)
            cur, tok = [], 0
    if cur:
        if groups:
            groups[-1].extend(cur)
        else:
            groups.append(cur)
    return groups


def group_parts(scenes: Sequence[repo.SceneRow], cap: int) -> list[list[repo.SceneRow]]:
    parts: list[list[repo.SceneRow]] = [[]]
    used = 0
    for sc in scenes:
        if parts[-1] and used + sc.token_estimate > cap:
            parts.append([])
            used = 0
        parts[-1].append(sc)
        used += sc.token_estimate
    return [p for p in parts if p]
