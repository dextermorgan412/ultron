"""Provider inventory for hybrid routing.

Mirrors the providers ULTRON can actually call today. ``env_key`` is the
credential the engine layer reads; ``local`` means the endpoint runs on this
machine (Ollama, OmniRoute gateway). A provider is ``configured`` only when the
credential is present (cloud) — local providers are probed separately.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass


@dataclass(frozen=True, slots=True)
class Provider:
    id: str
    label: str
    env_key: str | None
    local: bool
    models: tuple[str, ...]
    engine: str

    def to_dict(self) -> dict:
        data = asdict(self)
        data["models"] = list(self.models)
        data["configured"] = self.configured()
        return data

    def configured(self, env: dict[str, str] | None = None) -> bool:
        if self.local:
            return True
        source = env if env is not None else os.environ
        return bool((source.get(self.env_key or "") or "").strip())


PROVIDERS: tuple[Provider, ...] = (
    Provider(
        id="ollama",
        label="Ollama (local)",
        env_key=None,
        local=True,
        engine="ollama",
        models=("qwen3.5:2b", "qwen2.5:3b", "qwen3:0.6b", "llama3.2"),
    ),
    Provider(
        id="omniroute",
        label="OmniRoute (local gateway)",
        env_key=None,
        local=True,
        engine="omniroute",
        models=("ultron-free",),
    ),
    Provider(
        id="nvidia",
        label="NVIDIA NIM",
        env_key="NVIDIA_API_KEY",
        local=False,
        engine="nim",
        models=("nvidia/llama-3.3-nemotron-super-49b-v1",),
    ),
    Provider(
        id="openai",
        label="OpenAI",
        env_key="OPENAI_API_KEY",
        local=False,
        engine="cloud",
        models=("gpt-5-mini", "gpt-4o-mini", "gpt-4o"),
    ),
    Provider(
        id="gemini",
        label="Google Gemini",
        env_key="GEMINI_API_KEY",
        local=False,
        engine="cloud",
        models=("gemini-3.8-flash", "gemini-3.5-flash", "gemini-pro-latest"),
    ),
    Provider(
        id="groq",
        label="Groq",
        env_key="GROQ_API_KEY",
        local=False,
        engine="cloud",
        models=(
            "groq/openai/gpt-oss-120b",
            "groq/openai/gpt-oss-20b",
            "groq/qwen/qwen3.8-27b",
        ),
    ),
    Provider(
        id="cerebras",
        label="Cerebras",
        env_key="CEREBRAS_API_KEY",
        local=False,
        engine="cloud",
        models=("cerebras/llama-3.3-70b", "cerebras/llama3.1-8b"),
    ),
    Provider(
        id="openrouter",
        label="OpenRouter",
        env_key="OPENROUTER_API_KEY",
        local=False,
        engine="cloud",
        models=("openrouter/auto",),
    ),
    Provider(
        id="deepseek",
        label="DeepSeek",
        env_key="DEEPSEEK_API_KEY",
        local=False,
        engine="cloud",
        models=("deepseek-v4-flash",),
    ),
    Provider(
        id="minimax",
        label="MiniMax",
        env_key="MINIMAX_API_KEY",
        local=False,
        engine="cloud",
        models=("MiniMax-M2.5",),
    ),
    Provider(
        id="atlascloud",
        label="Atlas Cloud",
        env_key="ATLASCLOUD_API_KEY",
        local=False,
        engine="cloud",
        models=("atlascloud/openai/gpt-4.1-mini",),
    ),
    Provider(
        id="anthropic",
        label="Anthropic",
        env_key="ANTHROPIC_API_KEY",
        local=False,
        engine="cloud",
        models=("claude-haiku-5-5",),
    ),
)

_PROVIDER_MAP = {p.id: p for p in PROVIDERS}


def get_provider(provider_id: str) -> Provider | None:
    return _PROVIDER_MAP.get(provider_id)


def configured_providers(env: dict[str, str] | None = None) -> list[Provider]:
    return [p for p in PROVIDERS if p.configured(env)]


def provider_for_model(model: str) -> str | None:
    """Best-effort provider id for a model id (used for display/stats)."""
    for provider in PROVIDERS:
        if model in provider.models:
            return provider.id
    if model.startswith("groq/"):
        return "groq"
    if model.startswith("cerebras/"):
        return "cerebras"
    if model.startswith("openrouter/"):
        return "openrouter"
    if model.startswith("atlascloud/"):
        return "atlascloud"
    if model.startswith("codex/"):
        return "openai"
    if model.startswith("gemini"):
        return "gemini"
    if model.startswith(("gpt-", "o1", "o3", "o4")):
        return "openai"
    if model.startswith("claude"):
        return "anthropic"
    if model.startswith("deepseek"):
        return "deepseek"
    if model.startswith("MiniMax"):
        return "minimax"
    if model == "ultron-free":
        return "omniroute"
    return None


__all__ = [
    "PROVIDERS",
    "Provider",
    "configured_providers",
    "get_provider",
    "provider_for_model",
]
