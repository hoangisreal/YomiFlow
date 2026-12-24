"""What the Settings page shows for each built-in provider (ADR-0008).

Transport lives in ``llm/profiles.py``; this is the human side: a label, which group it sits in,
where to get a key, the vendor's docs, a few model ids to start from and the terms worth reading
first. Model lists otherwise come from the provider's ``GET /models`` or are typed by the user,
so a vendor launching a model never needs a code change here. Links were checked 2026-12-12;
a vendor that is too new for this table is added as a custom provider from the UI.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

# official: the model vendor's own API. gateway: one key, many vendors' models.
# local: a server on this machine. plan: a subscription driven through the vendor's own tool.
Group = Literal["official", "gateway", "local", "plan"]
Safety = Literal["official", "conditional", "blocked"]


class CatalogEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    label: str
    group: Group
    key_url: str = ""
    docs_url: str = ""
    models: tuple[str, ...] = ()
    note: str = ""
    # "conditional": usable, but the vendor's terms or data policy need the user's eyes first.
    safety: Safety = "official"


def _api(label: str, key_url: str = "", docs_url: str = "", **kw: object) -> CatalogEntry:
    return CatalogEntry.model_validate(
        {"label": label, "group": "official", "key_url": key_url, "docs_url": docs_url, **kw}
    )


_GATEWAY_TERMS = "Cổng trung gian: điều khoản và chính sách dữ liệu của cổng áp lên mọi model."

CATALOG: dict[str, CatalogEntry] = {
    "deepseek": _api(
        "DeepSeek API",
        "https://platform.deepseek.com/api_keys",
        "https://api-docs.deepseek.com/",
        models=("deepseek-flash", "deepseek-v4-pro"),
        note="Mặc định của YomiFlow: rẻ, có prompt cache, nửa giá giờ thấp điểm.",
    ),
    "gemini": _api(
        "Google Gemini API",
        "https://aistudio.google.com/apikey",
        "https://ai.google.dev/gemini-api/docs",
        models=("gemini-3.8-flash",),
    ),
    "openai": _api("OpenAI API", "https://platform.openai.com/api-keys"),
    "anthropic": _api("Anthropic API", "https://console.anthropic.com/settings/keys"),
    "xai": _api("xAI (Grok)", "https://console.x.ai/team/default/api-keys"),
    "mistral": _api("Mistral", "https://console.mistral.ai/api-keys"),
    "moonshot": _api(
        "Moonshot (Kimi)",
        "https://platform.kimi.ai/console/api-keys",
        "https://platform.kimi.ai/docs/guide/start-using-kimi-api",
    ),
    "zai": _api(
        "Z.ai (GLM)",
        "https://z.ai/manage-apikey/apikey-list",
        "https://docs.z.ai/guides/overview/quick-start",
        note="Khóa trả theo lượt; GLM Coding Plan dùng endpoint riêng, không dùng ở đây.",
    ),
    "minimax": _api(
        "MiniMax", docs_url="https://platform.minimax.io/docs/api-reference/text-openai-api"
    ),
    "stepfun": _api("StepFun", docs_url="https://platform.stepfun.ai/docs/en/quickstart/overview"),
    "groq": _api("Groq", "https://console.groq.com/keys", "https://console.groq.com/docs/openai"),
    "cerebras": _api("Cerebras", docs_url="https://inference-docs.cerebras.ai/resources/openai"),
    "together": CatalogEntry(
        label="Together AI",
        group="gateway",
        key_url="https://api.together.ai/settings/projects/~current/api-keys",
        docs_url="https://docs.together.ai/docs/openai-api-compatibility",
    ),
    "openrouter": CatalogEntry(
        label="OpenRouter",
        group="gateway",
        key_url="https://openrouter.ai/keys",
        docs_url="https://openrouter.ai/docs/quickstart",
        note="Không dùng model đuôi :free (dữ liệu có thể bị dùng để huấn luyện).",
    ),
    "siliconflow": CatalogEntry(
        label="SiliconFlow",
        group="gateway",
        key_url="https://cloud.siliconflow.com/account/ak",
        docs_url="https://docs.siliconflow.com/en/userguide/quickstart",
    ),
    "fireworks": CatalogEntry(
        label="Fireworks AI",
        group="gateway",
        docs_url="https://docs.fireworks.ai/tools-sdks/openai-compatibility",
    ),
    "nvidia": CatalogEntry(
        label="NVIDIA NIM",
        group="gateway",
        docs_url="https://docs.api.nvidia.com/nim/reference/llm-apis",
    ),
    "nebius": CatalogEntry(
        label="Nebius Token Factory",
        group="gateway",
        docs_url="https://docs.tokenfactory.nebius.com/quickstart",
    ),
    "deepinfra": CatalogEntry(
        label="DeepInfra", group="gateway", docs_url="https://docs.deepinfra.com/chat/overview"
    ),
    "baseten": CatalogEntry(
        label="Baseten",
        group="gateway",
        docs_url="https://docs.baseten.co/development/model-apis/overview",
    ),
    "tencent": CatalogEntry(
        label="Tencent TokenHub (quốc tế)",
        group="gateway",
        docs_url="https://www.tencentcloud.com/document/product/1300/78939",
        note="Máy chủ Singapore; khóa Token Plan dùng endpoint riêng, không dùng ở đây.",
    ),
    "opencode-go": CatalogEntry(
        label="OpenCode Go",
        group="gateway",
        docs_url="https://opencode.ai/docs/go/",
        safety="conditional",
        note="Điều khoản ghi gói dành cho OpenCode và coding agent tương tự, lưu lượng bị giám "
        "sát: dịch sách không phải lưu lượng coding agent nên có thể bị chặn. Model DeepSeek "
        "cần bật vùng Global trong Settings > Privacy của workspace.",
    ),
    "bai": CatalogEntry(
        label="B.AI",
        group="gateway",
        docs_url="https://docs.b.ai/",
        safety="conditional",
        note=f"{_GATEWAY_TERMS} Điều khoản B.AI giữ quyền lâu dài với nội dung gửi lên và có thể "
        "bán dữ liệu đã ẩn danh: đọc kỹ trước khi gửi sách.",
    ),
    "ollama": CatalogEntry(label="Ollama (máy này)", group="local", docs_url="https://ollama.com"),
    "lmstudio": CatalogEntry(
        label="LM Studio (máy này)", group="local", docs_url="https://lmstudio.ai"
    ),
    "codex-cli": CatalogEntry(
        label="ChatGPT qua Codex CLI",
        group="plan",
        safety="conditional",
        note="Chạy chính Codex CLI đã đăng nhập trên máy này; tính vào hạn mức gói ChatGPT.",
    ),
    "claude-cli": CatalogEntry(
        label="Claude qua Claude Code (thử nghiệm)",
        group="plan",
        safety="conditional",
        docs_url="https://code.claude.com/docs/en/legal-and-compliance",
        models=(
            "claude-sonnet-5-6",
            "claude-opus-5-6",
            "claude-haiku-5-5",
            "claude-fable-5-2",
        ),
        note="Chạy chính Claude Code đã đăng nhập trên máy này; tính vào hạn mức gói Claude. "
        "Anthropic không cho app khác chuyển yêu cầu qua gói cá nhân nếu chưa được duyệt, nên "
        "tài khoản có thể bị hạn chế. Muốn chắc chắn, hãy dùng khóa API Anthropic.",
    ),
    "agy": CatalogEntry(
        label="Antigravity (agy) qua ACP",
        group="plan",
        safety="conditional",
        note="Điều khoản Antigravity §6 cho phép chạy qua ACP; cấm 'raw model proxy'. Một luồng, "
        "chỉ chạy khi bạn bấm; khóa tự động có thể báo nhầm.",
    ),
}


def entry_for(name: str) -> CatalogEntry | None:
    return CATALOG.get(name)
