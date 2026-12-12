"""ULTRON hybrid intelligence router.

Chooses a provider/model per request from the configured inventory, enforces
local-only/cloud-only boundaries, falls back across providers, and records
latency/usage. It never silently sends a request to the cloud while in private
or local-only mode.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from ultron.core.config import load_config
from ultron.hybrid.modes import ModeSpec, resolve_mode
from ultron.hybrid.providers import (
    PROVIDERS,
    Provider,
    configured_providers,
    provider_for_model,
)
from ultron.hybrid.store import HybridStore


@dataclass(frozen=True, slots=True)
class Candidate:
    provider: str
    engine: str
    model: str
    local: bool

    def to_dict(self) -> dict:
        return {
            "engine": self.engine,
            "model": self.model,
            "provider": self.provider,
            "local": self.local,
        }


def _complexity(text: str) -> tuple[str, float]:
    try:
        from ultron.learning.routing.complexity import score_complexity

        result = score_complexity(text)
        return result.tier, float(result.score)
    except Exception:
        words = len(text.split())
        score = min(1.0, words / 120.0)
        if words > 120:
            return "complex", score
        if words > 40:
            return "moderate", score
        return "simple", score


class HybridRouter:
    """Plan and execute model calls with fallback."""

    def __init__(
        self,
        config: Any | None = None,
        *,
        env: dict[str, str] | None = None,
        store: HybridStore | None = None,
        engine_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self._config = config
        self._env = env if env is not None else os.environ
        self._store = store
        self._engine_factory = engine_factory

    # -- config helpers --------------------------------------------------

    def _cfg(self) -> Any:
        if self._config is None:
            try:
                self._config = load_config()
            except Exception:
                self._config = None
        return self._config

    def _bool(self, name: str, attr: str) -> bool:
        value = (self._env.get(name) or "").strip().lower()
        if value in {"1", "true", "yes", "on"}:
            return True
        cfg = self._cfg()
        return bool(getattr(cfg.intelligence, attr, False)) if cfg else False

    def local_only(self) -> bool:
        return self._bool("ULTRON_LOCAL_ONLY", "local_only")

    def cloud_only(self) -> bool:
        return self._bool("ULTRON_CLOUD_ONLY", "cloud_only")

    # -- planning --------------------------------------------------------

    def plan(
        self,
        text: str,
        *,
        mode: str | None = None,
        task_kind: str | None = None,
        sensitive: bool = False,
    ) -> dict:
        cfg = self._cfg()
        configured_default = (
            getattr(cfg.intelligence, "default_mode", "") if cfg else ""
        )
        spec: ModeSpec = resolve_mode(mode or task_kind or configured_default)
        tier, score = _complexity(text or "")
        local_only = self.local_only() or spec.local_only or sensitive
        cloud_only = self.cloud_only() and not local_only

        candidates, rationale = self._candidates(
            spec,
            tier,
            local_only=local_only,
            cloud_only=cloud_only,
            sensitive=sensitive,
        )
        if local_only:
            distribution = "local"
            rationale.append("Private/local-only boundary enforced: no cloud calls.")
        elif spec.agent:
            distribution = f"agent:{spec.agent}"
            rationale.append(f"Mode {spec.label} hands off to the {spec.agent} agent.")
        elif candidates and candidates[0].local:
            distribution = "local"
        else:
            distribution = "cloud"
        if cloud_only:
            rationale.append("Cloud-only mode: local fallback disabled.")
        return {
            "mode": spec.id,
            "mode_label": spec.label,
            "distribution": distribution,
            "tier": tier,
            "complexity_score": round(score, 3),
            "private": local_only,
            "cloud_only": cloud_only,
            "candidates": [c.to_dict() for c in candidates],
            "rationale": rationale,
        }

    def _candidates(
        self,
        spec: ModeSpec,
        tier: str,
        *,
        local_only: bool,
        cloud_only: bool,
        sensitive: bool,
    ) -> tuple[list[Candidate], list[str]]:
        rationale: list[str] = []
        available = configured_providers(self._env)
        by_id = {p.id: p for p in available}

        if local_only:
            order = ["ollama", "omniroute"]
            rationale.append(
                "Local-only: using on-device Ollama, then the local OmniRoute gateway."
            )
        elif cloud_only:
            order = self._cloud_order(spec, tier)
            rationale.append("Cloud-only: local models excluded.")
        else:
            order = self._cloud_order(spec, tier) + ["omniroute", "ollama"]
            rationale.append(
                f"Complexity tier '{tier}' selects {spec.label} provider ordering; "
                "local models are the last fallback."
            )

        candidates: list[Candidate] = []
        for provider_id in order:
            provider = by_id.get(provider_id)
            if provider is None:
                continue
            model = self._pick_model(provider, spec, tier)
            if model:
                candidates.append(
                    Candidate(provider.id, provider.engine, model, provider.local)
                )
        if not candidates:
            rationale.append(
                "No configured provider matched; set an API key or start Ollama."
            )
        return candidates, rationale

    @staticmethod
    def _cloud_order(spec: ModeSpec, tier: str) -> list[str]:
        if spec.id == "coding":
            return ["openai", "deepseek", "gemini", "openrouter", "groq"]
        if spec.id == "research":
            return ["openai", "gemini", "openrouter", "deepseek"]
        if spec.id == "autonomous":
            return ["openai", "gemini", "deepseek", "openrouter"]
        if spec.id == "reasoning" or tier in {"complex", "very_complex"}:
            return ["openai", "gemini", "deepseek", "openrouter", "nvidia", "groq"]
        return ["groq", "cerebras", "gemini", "openai", "openrouter", "nvidia"]

    @staticmethod
    def _pick_model(provider: Provider, spec: ModeSpec, tier: str) -> str | None:
        models = list(provider.models)
        if not models:
            return None
        if provider.id == "ollama":
            return os.environ.get("OMNIROUTE_LOCAL_FALLBACK", "qwen3.5:2b")
        if spec.id == "coding" and provider.id in {"openai", "deepseek"}:
            return models[0]
        if tier in {"complex", "very_complex"}:
            return models[-1] if len(models) > 1 else models[0]
        return models[0]

    # -- execution -------------------------------------------------------

    def _make_engine(self, candidate: Candidate) -> Any:
        if self._engine_factory is not None:
            return self._engine_factory(candidate.engine)
        if candidate.engine == "ollama":
            from ultron.engine.ollama import OllamaEngine

            return OllamaEngine()
        if candidate.engine == "omniroute":
            from ultron.engine.openai_compat_engines import OmniRouteEngine

            return OmniRouteEngine()
        if candidate.engine == "nim":
            from ultron.engine.nim import NIMEngine

            return NIMEngine()
        from ultron.engine.cloud import CloudEngine

        return CloudEngine()

    def complete(
        self,
        messages: Sequence[Any],
        *,
        mode: str | None = None,
        sensitive: bool = False,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        **kwargs: Any,
    ) -> dict:
        plan = self.plan(
            getattr(messages[-1], "content", "") if messages else "",
            mode=mode,
            sensitive=sensitive,
        )
        spec = resolve_mode(plan["mode"])
        budget = max_tokens or spec.token_budget
        attempts: list[dict] = []
        for raw in plan["candidates"]:
            candidate = Candidate(**raw)
            engine = None
            started = time.monotonic()
            try:
                engine = self._make_engine(candidate)
                result = engine.generate(
                    messages,
                    model=candidate.model,
                    temperature=temperature,
                    max_tokens=budget,
                    **kwargs,
                )
                latency = (time.monotonic() - started) * 1000
                self._record(candidate, spec.id, True, latency)
                attempts.append(
                    {
                        "provider": candidate.provider,
                        "model": candidate.model,
                        "ok": True,
                    }
                )
                return {
                    **result,
                    "provider": candidate.provider,
                    "model": candidate.model,
                    "engine": candidate.engine,
                    "local": candidate.local,
                    "mode": spec.id,
                    "attempts": attempts,
                }
            except Exception as exc:
                latency = (time.monotonic() - started) * 1000
                self._record(candidate, spec.id, False, latency)
                attempts.append(
                    {
                        "provider": candidate.provider,
                        "model": candidate.model,
                        "ok": False,
                        "error": str(exc)[:200],
                    }
                )
            finally:
                if engine is not None:
                    try:
                        engine.close()
                    except Exception:
                        pass
        raise RuntimeError(
            "No provider could answer. Attempts: "
            + "; ".join(f"{a['provider']}:{a.get('error', 'ok')}" for a in attempts)
        )

    def _record(
        self, candidate: Candidate, mode: str, ok: bool, latency: float
    ) -> None:
        if self._store is None:
            return
        try:
            self._store.record_routing(
                provider=candidate.provider,
                model=candidate.model,
                mode=mode,
                ok=ok,
                latency_ms=latency,
            )
        except Exception:
            pass

    # -- introspection ---------------------------------------------------

    def providers(self) -> dict:
        stats = self._store.provider_stats() if self._store else {}
        out = []
        for provider in PROVIDERS:
            entry = provider.to_dict()
            entry["configured"] = provider.configured(self._env)
            entry["stats"] = stats.get(
                provider.id,
                {
                    "calls": 0,
                    "successes": 0,
                    "failures": 0,
                    "avg_latency_ms": 0.0,
                },
            )
            out.append(entry)
        return {
            "providers": out,
            "local_only": self.local_only(),
            "cloud_only": self.cloud_only(),
        }


def provider_display(model: str) -> str:
    return provider_for_model(model) or "local"


__all__ = ["Candidate", "HybridRouter", "provider_display"]
