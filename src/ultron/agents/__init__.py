"""Agents primitive — multi-turn reasoning and tool use."""

from __future__ import annotations

import logging
from importlib import import_module

from ultron.agents._stubs import (
    AgentContext,
    AgentResult,
    BaseAgent,
    ToolUsingAgent,
)

logger = logging.getLogger(__name__)

# Import agent modules to trigger @AgentRegistry.register() decorators
try:
    import ultron.agents.simple  # noqa: F401
except ImportError:
    pass

try:
    import ultron.agents.ultron  # noqa: F401
except ImportError:
    pass

try:
    import ultron.agents.orchestrator  # noqa: F401
except ImportError:
    pass

try:
    import ultron.agents.native_react  # noqa: F401
except ImportError:
    pass

try:
    import ultron.agents.native_openhands  # noqa: F401
except ImportError:
    pass

try:
    import ultron.agents.react  # noqa: F401 -- backward-compat shim
except ImportError:
    pass

try:
    import ultron.agents.openhands  # noqa: F401
except ImportError:
    pass

try:
    import ultron.agents.rlm  # noqa: F401
except ImportError:
    pass

try:
    import ultron.agents.claude_code  # noqa: F401
except ImportError:
    pass

try:
    import ultron.agents.opencode  # noqa: F401
except ImportError:
    pass

try:
    import ultron.agents.operative  # noqa: F401
except ImportError:
    pass

try:
    import ultron.agents.monitor  # noqa: F401
except ImportError:
    pass

try:
    import ultron.agents.monitor_operative  # noqa: F401
except ImportError:
    pass

try:
    import ultron.agents.deep_research  # noqa: F401
except ImportError:
    pass

try:
    import ultron.agents.morning_digest  # noqa: F401
except ImportError:
    pass

# Hybrid local+cloud paradigm agents (Minions, Conductor, Archon, Advisors,
# SkillOrchestra, ToolOrchestra). Each module registers under its own name
# via @AgentRegistry.register(). Optional deps may make some unavailable.
try:
    import ultron.agents.hybrid  # noqa: F401
except ImportError:
    pass

# Registry alias: "react" -> NativeReActAgent (for backward compat)
try:
    from ultron.core.registry import AgentRegistry

    if AgentRegistry.contains("native_react") and not AgentRegistry.contains("react"):
        AgentRegistry.register_value("react", AgentRegistry.get("native_react"))
except Exception as exc:
    logger.debug("Registry alias 'react' creation skipped: %s", exc)


def register_builtin_agents() -> None:
    """(Re)register the built-in agents.

    Registration happens as an import side effect, once per process. Tests and
    hot-reload paths that clear ``AgentRegistry`` call this to restore the
    basics; it is idempotent and leaves unknown/optional agents untouched.
    """
    from ultron.core.registry import AgentRegistry

    for key, module_name, class_name in (
        ("simple", "ultron.agents.simple", "SimpleAgent"),
        ("ultron", "ultron.agents.ultron", "UltronAgent"),
        ("orchestrator", "ultron.agents.orchestrator", "OrchestratorAgent"),
        ("native_react", "ultron.agents.native_react", "NativeReActAgent"),
        (
            "native_openhands",
            "ultron.agents.native_openhands",
            "NativeOpenHandsAgent",
        ),
    ):
        if AgentRegistry.contains(key):
            continue
        try:
            module = import_module(module_name)
            AgentRegistry.register_value(key, getattr(module, class_name))
        except (ImportError, AttributeError, OSError) as exc:
            logger.debug("Agent %r unavailable: %s", key, exc)

    if AgentRegistry.contains("native_react") and not AgentRegistry.contains("react"):
        AgentRegistry.register_value("react", AgentRegistry.get("native_react"))


__all__ = ["AgentContext", "AgentResult", "BaseAgent", "ToolUsingAgent"]
