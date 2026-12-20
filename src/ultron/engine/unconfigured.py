"""Placeholder engine for a cloud deployment that has no provider key yet.

A managed host such as Render runs the container with ``ULTRON_CLOUD=1``.
Previously, booting without ``GROQ_API_KEY``/``GEMINI_API_KEY`` exited with
status 1 (``No inference engine available``), which the platform reports only
as a failed deploy -- leaving no way to reach the login page or see what is
missing.

Instead, the server now stays up when no provider credential is configured:
the passkey login works, ``/health`` succeeds (the HTTP process is alive), and
every inference request raises an actionable configuration error naming the
environment variable to add. As soon as a provider key is present, the normal
cloud engine is selected and this class is never used.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Dict, List, Sequence

from ultron.core.types import Message
from ultron.engine._stubs import InferenceEngine

DEFAULT_CLOUD_MODEL = "groq/openai/gpt-oss-120b"

CONFIG_ERROR_MESSAGE = (
    "ULTRON cloud has no AI provider key configured. In your hosting "
    "provider's Environment settings (Render: your service -> Environment) "
    "add GROQ_API_KEY with your free key from console.groq.com, then "
    "redeploy. GEMINI_API_KEY is optional as a backup provider."
)


class UnconfiguredEngine(InferenceEngine):
    """Liveness-only engine used until a cloud provider key is configured."""

    engine_id = "cloud-unconfigured"
    is_cloud = True

    def __init__(self, model: str = DEFAULT_CLOUD_MODEL) -> None:
        self.model = model or DEFAULT_CLOUD_MODEL

    def generate(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        raise RuntimeError(CONFIG_ERROR_MESSAGE)

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        raise RuntimeError(CONFIG_ERROR_MESSAGE)
        yield ""  # pragma: no cover - makes this an async generator

    def list_models(self) -> List[str]:
        # Advertise the configured model so model resolution keeps the
        # deployment's intended model name instead of exiting with
        # "No model available".
        return [self.model]

    def health(self) -> bool:
        # Liveness of the HTTP process; provider readiness is reported by the
        # error raised on any inference call.
        return True

    def can_serve(self, model: str) -> bool:
        return True


__all__ = ["CONFIG_ERROR_MESSAGE", "DEFAULT_CLOUD_MODEL", "UnconfiguredEngine"]
