"""Inference Engine primitive — LLM runtime management."""

from __future__ import annotations

import importlib
import logging

# Import engine modules to trigger @EngineRegistry.register() decorators
import ultron.engine.nim  # noqa: F401
import ultron.engine.ollama  # noqa: F401
import ultron.engine.openai_compat_engines  # noqa: F401
from ultron.engine._base import (
    EngineConnectionError,
    EngineContextLengthError,
    InferenceEngine,
    looks_like_context_length_error,
    messages_to_dicts,
)
from ultron.engine._discovery import discover_engines, discover_models, get_engine

logger = logging.getLogger(__name__)


def _register_optional_engines() -> None:
    """Register available optional engines and retain import diagnostics."""

    # OSError is caught alongside ImportError for apple_fm: its Swift bindings
    # load at import time and raise OSError, not ImportError, on a host whose
    # macOS or Xcode is too old. Letting that escape would take down every
    # other engine too.
    for optional in ("cloud", "litellm", "gemma_cpp", "apple_fm"):
        try:
            importlib.import_module(f".{optional}", __name__)
        except (ImportError, OSError) as exc:
            logger.debug("Optional engine %r unavailable: %s", optional, exc)


def register_builtin_engines() -> None:
    """(Re)register the built-in engines.

    Registration normally happens as an import side effect, exactly once per
    process. Tests and long-lived tools that clear the engine registry need a
    documented way to restore it without a restart; this is that way, and it is
    idempotent.
    """
    from ultron.core.registry import EngineRegistry

    if EngineRegistry.contains("ollama"):
        return

    for key, module_name, class_name in (
        ("nim", "ultron.engine.nim", "NIMEngine"),
        ("ollama", "ultron.engine.ollama", "OllamaEngine"),
        ("cloud", "ultron.engine.cloud", "CloudEngine"),
        ("litellm", "ultron.engine.litellm", "LiteLLMEngine"),
        ("gemma_cpp", "ultron.engine.gemma_cpp", "GemmaCppEngine"),
        ("afm", "ultron.engine.apple_fm", "AppleFMEngine"),
        ("omniroute", "ultron.engine.openai_compat_engines", "OmniRouteEngine"),
    ):
        try:
            module = importlib.import_module(module_name)
            engine_cls = getattr(module, class_name)
        except (ImportError, AttributeError, OSError) as exc:
            logger.debug("Engine %r unavailable: %s", key, exc)
            continue
        if not EngineRegistry.contains(key):
            EngineRegistry.register_value(key, engine_cls)

    # vLLM/SGLang/LM Studio/etc. classes are generated from a table.
    try:
        compat = importlib.import_module("ultron.engine.openai_compat_engines")
    except ImportError as exc:
        logger.debug("OpenAI-compatible engines unavailable: %s", exc)
        return
    for key, spec in compat._ENGINES.items():
        engine_cls = getattr(compat, spec[0], None)
        if engine_cls is not None and not EngineRegistry.contains(key):
            EngineRegistry.register_value(key, engine_cls)


# Optional engines — only register if their SDK deps are present
_register_optional_engines()

__all__ = [
    "EngineConnectionError",
    "EngineContextLengthError",
    "InferenceEngine",
    "discover_engines",
    "discover_models",
    "get_engine",
    "looks_like_context_length_error",
    "messages_to_dicts",
    "register_builtin_engines",
]
