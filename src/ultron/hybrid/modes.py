"""ULTRON intelligence modes.

A mode is a named execution profile: it decides which specialist agent (if
any) should handle a request, how much token budget to give it, whether tools
are allowed, and whether the request may leave the device at all.

Modes are additive metadata — they do not replace the existing engine or agent
configuration, they only inform :class:`ultron.hybrid.router.HybridRouter`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True, slots=True)
class ModeSpec:
    """One intelligence mode."""

    id: str
    label: str
    description: str
    tier: str  # trivial | simple | moderate | complex | very_complex
    agent: str  # agent registry key, or "" for a direct engine call
    local_only: bool = False
    cloud_only: bool = False
    uses_tools: bool = False
    token_budget: int = 2048

    def to_dict(self) -> dict:
        return asdict(self)


MODES: dict[str, ModeSpec] = {
    "fast": ModeSpec(
        id="fast",
        label="Fast",
        description=(
            "Lowest-latency answer for short questions. Prefers fast hosted "
            "models (Groq/Cerebras) and falls back to the smallest local model."
        ),
        tier="simple",
        agent="",
        token_budget=1024,
    ),
    "reasoning": ModeSpec(
        id="reasoning",
        label="Reasoning",
        description=(
            "Deliberate multi-step answers for maths, analysis and hard "
            "problems. Prefers strong reasoning models."
        ),
        tier="complex",
        agent="",
        token_budget=8192,
    ),
    "research": ModeSpec(
        id="research",
        label="Research",
        description=(
            "Multi-source web and vault research with citations, confidence "
            "labels and contradiction checks, saved to the Knowledge Vault."
        ),
        tier="very_complex",
        agent="deep_research",
        uses_tools=True,
        token_budget=12288,
    ),
    "coding": ModeSpec(
        id="coding",
        label="Coding",
        description=(
            "Repository-aware coding with file, shell and test tools through "
            "the existing orchestrator agent."
        ),
        tier="complex",
        agent="orchestrator",
        uses_tools=True,
        token_budget=8192,
    ),
    "private": ModeSpec(
        id="private",
        label="Private",
        description=(
            "Local-only. Nothing is sent to any cloud provider; runs on "
            "Ollama models and local tools only."
        ),
        tier="simple",
        agent="",
        local_only=True,
        token_budget=4096,
    ),
    "autonomous": ModeSpec(
        id="autonomous",
        label="Autonomous Planning",
        description=(
            "Plans and runs multi-step work through the operative agent with "
            "approval gates for consequential actions."
        ),
        tier="very_complex",
        agent="operative",
        uses_tools=True,
        token_budget=12288,
    ),
}

# Aliases accepted from config/CLI.
_ALIASES = {
    "plan": "autonomous",
    "planning": "autonomous",
    "autopilot": "autonomous",
    "think": "reasoning",
    "deep": "reasoning",
    "code": "coding",
    "research_agent": "research",
    "local": "private",
    "offline": "private",
}


def resolve_mode(value: str | None) -> ModeSpec:
    """Resolve a mode name (or alias) to a :class:`ModeSpec`.

    Unknown or empty values fall back to ``fast`` rather than raising: a typo
    in config must not make the assistant unusable.
    """
    key = (value or "").strip().lower()
    key = _ALIASES.get(key, key)
    return MODES.get(key, MODES["fast"])


def list_modes() -> list[dict]:
    return [spec.to_dict() for spec in MODES.values()]


__all__ = ["MODES", "ModeSpec", "list_modes", "resolve_mode"]
