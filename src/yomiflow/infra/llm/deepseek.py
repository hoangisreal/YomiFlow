"""DeepSeek over its official OpenAI-compatible endpoint: the ``deepseek`` preset."""

from __future__ import annotations

from typing import Any

from yomiflow.infra.llm.openai_compat import OpenAICompatProvider
from yomiflow.infra.llm.profiles import PRESETS


class DeepSeekProvider(OpenAICompatProvider):
    def __init__(self, *, client: Any | None = None) -> None:
        super().__init__(PRESETS["deepseek"], client=client)
