"""Provider interface, key loading and the provider factory."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol

from yomiflow.infra.llm.errors import NotEnabledError
from yomiflow.infra.llm.keys import resolve_key
from yomiflow.infra.llm.profiles import ModelReasoning, ProviderProfile, get_profile
from yomiflow.infra.llm.types import LLMRequest, LLMResult
from yomiflow.shared.errors import coded


class Provider(Protocol):
    name: str

    def complete(self, request: LLMRequest) -> LLMResult: ...


def read_api_key(env_var: str) -> str:
    """Key from the environment or ``.env``; errors name the variable, never the value."""
    return resolve_key(env_var, who=env_var)


# Router vendor prefixes (OpenRouter, Together) mapped to the family names of our presets.
VENDOR_FAMILY = {
    "google": "gemini",
    "x-ai": "grok",
    "xai": "grok",
    "moonshotai": "kimi",
    "z-ai": "glm",
    "zai-org": "glm",
    "thudm": "glm",
    "deepseek-ai": "deepseek",
    "mistralai": "mistral",
    "meta-llama": "llama",
}


def model_family(provider: str, model: str, profiles: dict[str, ProviderProfile] | None) -> str:
    """Family used to pick a refusal fallback from a *different* family.

    Routers name the vendor in the model id ("deepseek/deepseek-chat"), so that prefix wins.
    """
    if "/" in model:
        vendor = model.split("/", 1)[0].lower()
        return VENDOR_FAMILY.get(vendor, vendor.removesuffix("-ai"))
    try:
        return get_profile(provider, profiles).model_family
    except Exception:
        return provider


def make_provider(
    name: str,
    profiles: dict[str, ProviderProfile] | None = None,
    *,
    echo: Callable[[LLMRequest], str] | None = None,
    model_reasoning: Mapping[str, ModelReasoning] | None = None,
) -> Provider:
    """Build a provider by profile name; SDK imports happen here so importing llm stays cheap.

    ``echo`` writes the replies of the offline provider: only the engines know their formats.
    ``model_reasoning`` is the cached ``GET /models`` reasoning metadata for gateway models."""
    profile = get_profile(name, profiles)
    if not profile.enabled:
        raise coded(
            NotEnabledError(
                f"{profile.name}: chưa bật; đọc cảnh báo rồi bật trong Cài đặt, mục Kết nối"
            ),
            "plan_not_enabled",
            name=profile.name,
        )
    if profile.kind == "echo":
        if echo is None:
            raise ValueError("the echo provider needs a reply function")
        from yomiflow.infra.llm.mock import EchoProvider

        return EchoProvider(echo)
    if profile.kind == "gemini":
        from yomiflow.infra.llm.gemini import GeminiProvider

        return GeminiProvider(profile=profile)
    if profile.kind == "anthropic":
        from yomiflow.infra.llm.anthropic import AnthropicNativeProvider

        return AnthropicNativeProvider(profile=profile)
    if profile.kind == "cli":
        from yomiflow.infra.llm.cli import CLIProvider

        return CLIProvider(profile)
    if profile.kind == "acp":
        from yomiflow.infra.llm.acp import ACPProvider

        return ACPProvider(profile)
    from yomiflow.infra.llm.openai_compat import OpenAICompatProvider

    return OpenAICompatProvider(profile, model_reasoning=model_reasoning)
