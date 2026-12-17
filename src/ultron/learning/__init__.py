"""Learning primitive -- router policies, reward functions, learning.

Imports are lazy on purpose. This package re-exports training stacks (LoRA,
torch, optimizers) that take tens of seconds to import on a cold start, yet the
hottest call path in the app — ``ultron.hybrid.router`` complexity scoring —
touches this package. PEP 562 module attributes keep ``from ultron.learning
import LoRATrainer`` working while making a plain
``import ultron.learning.routing.complexity`` cheap.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - type checkers only
    from ultron.learning._stubs import (
        QueryAnalyzer,
        RewardFunction,
        RouterPolicy,
        RoutingContext,
    )
    from ultron.learning.agents.agent_evolver import AgentConfigEvolver
    from ultron.learning.learning_orchestrator import LearningOrchestrator
    from ultron.learning.optimize.llm_optimizer import LLMOptimizer
    from ultron.learning.optimize.optimizer import OptimizationEngine
    from ultron.learning.optimize.store import OptimizationStore
    from ultron.learning.routing.complexity import (
        ComplexityQueryAnalyzer,
        score_complexity,
    )
    from ultron.learning.routing.heuristic_reward import HeuristicRewardFunction
    from ultron.learning.routing.router import HeuristicRouter, build_routing_context
    from ultron.learning.training.data import TrainingDataMiner
    from ultron.learning.training.lora import (
        HAS_TORCH,
        LoRATrainer,
        LoRATrainingConfig,
    )

_EXPORTS: dict[str, str] = {
    # core stubs
    "QueryAnalyzer": "ultron.learning._stubs",
    "RewardFunction": "ultron.learning._stubs",
    "RouterPolicy": "ultron.learning._stubs",
    "RoutingContext": "ultron.learning._stubs",
    # agents / orchestration
    "AgentConfigEvolver": "ultron.learning.agents.agent_evolver",
    "LearningOrchestrator": "ultron.learning.learning_orchestrator",
    # optimization
    "LLMOptimizer": "ultron.learning.optimize.llm_optimizer",
    "OptimizationEngine": "ultron.learning.optimize.optimizer",
    "OptimizationStore": "ultron.learning.optimize.store",
    # routing
    "ComplexityQueryAnalyzer": "ultron.learning.routing.complexity",
    "score_complexity": "ultron.learning.routing.complexity",
    "HeuristicRewardFunction": "ultron.learning.routing.heuristic_reward",
    "HeuristicRouter": "ultron.learning.routing.router",
    "build_routing_context": "ultron.learning.routing.router",
    # training
    "TrainingDataMiner": "ultron.learning.training.data",
    "HAS_TORCH": "ultron.learning.training.lora",
    "LoRATrainer": "ultron.learning.training.lora",
    "LoRATrainingConfig": "ultron.learning.training.lora",
}


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module_name), name)
    globals()[name] = value  # cache for later lookups
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *_EXPORTS})


def ensure_registered() -> None:
    """Ensure all learning policies are registered in RouterPolicyRegistry."""
    from ultron.learning.routing.heuristic_policy import (
        ensure_registered as _reg_heuristic,
    )

    _reg_heuristic()

    from ultron.learning.routing.learned_router import (
        ensure_registered as _reg_learned,
    )

    _reg_learned()

    # Intelligence training (optional deps)
    try:
        import ultron.learning.intelligence  # noqa: F401
    except ImportError:
        pass

    # Orchestrator-specific training (optional deps)
    try:
        import ultron.learning.intelligence.orchestrator  # noqa: F401
    except ImportError:
        pass

    # Agent optimizers (optional deps)
    try:
        import ultron.learning.agents.dspy_optimizer  # noqa: F401
    except ImportError:
        pass
    try:
        import ultron.learning.agents.gepa_optimizer  # noqa: F401
    except ImportError:
        pass
    try:
        import ultron.learning.agents.ace_optimizer  # noqa: F401
    except ImportError:
        pass


__all__ = [
    "AgentConfigEvolver",
    "ComplexityQueryAnalyzer",
    "HAS_TORCH",
    "HeuristicRewardFunction",
    "HeuristicRouter",
    "LLMOptimizer",
    "LearningOrchestrator",
    "LoRATrainer",
    "LoRATrainingConfig",
    "OptimizationEngine",
    "OptimizationStore",
    "QueryAnalyzer",
    "RewardFunction",
    "RouterPolicy",
    "RoutingContext",
    "TrainingDataMiner",
    "build_routing_context",
    "ensure_registered",
    "score_complexity",
]
