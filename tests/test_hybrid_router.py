"""Tests for the ULTRON hybrid router, modes and device store (no network)."""

from __future__ import annotations

import pytest

from ultron.hybrid.modes import list_modes, resolve_mode
from ultron.hybrid.providers import PROVIDERS, provider_for_model
from ultron.hybrid.router import HybridRouter
from ultron.hybrid.store import HybridStore


def test_all_modes_have_required_fields() -> None:
    modes = list_modes()
    ids = {m["id"] for m in modes}
    assert {"fast", "reasoning", "research", "coding", "private", "autonomous"} <= ids
    for mode in modes:
        assert mode["label"]
        assert mode["description"]
        assert mode["tier"]
        assert mode["token_budget"] > 0


def test_mode_aliases_and_unknown_fallback() -> None:
    assert resolve_mode("plan").id == "autonomous"
    assert resolve_mode("offline").id == "private"
    assert resolve_mode("nonsense").id == "fast"
    assert resolve_mode(None).id == "fast"


def test_provider_for_model() -> None:
    assert provider_for_model("groq/llama-3.3-70b-versatile") == "groq"
    assert provider_for_model("cerebras/llama-3.3-70b") == "cerebras"
    assert provider_for_model("gpt-5-mini") == "openai"
    assert provider_for_model("ultron-free") == "omniroute"
    assert provider_for_model("qwen3.5:2b") == "ollama"


def test_private_mode_never_returns_cloud_candidates() -> None:
    env = {"OPENAI_API_KEY": "sk-test", "GROQ_API_KEY": "g-test"}
    router = HybridRouter(env=env)
    plan = router.plan("Summarise my private notes", mode="private")
    assert plan["mode"] == "private"
    assert plan["private"] is True
    assert plan["candidates"]
    assert all(c["local"] for c in plan["candidates"])


def test_sensitive_request_forces_local() -> None:
    router = HybridRouter(env={"OPENAI_API_KEY": "sk-test"})
    plan = router.plan("my api key is sk-live", sensitive=True)
    assert plan["private"] is True
    assert all(c["local"] for c in plan["candidates"])


def test_cloud_only_excludes_local() -> None:
    class _Intelligence:
        local_only = False
        cloud_only = True
        default_mode = "fast"

    class _Config:
        intelligence = _Intelligence()

    router = HybridRouter(config=_Config(), env={"GROQ_API_KEY": "g-test"})
    plan = router.plan("hello", mode="fast")
    assert plan["cloud_only"] is True
    assert plan["candidates"]
    assert all(not c["local"] for c in plan["candidates"])


def test_providers_report_configuration() -> None:
    router = HybridRouter(env={"GROQ_API_KEY": "g-test"})
    data = router.providers()
    by_id = {p["id"]: p for p in data["providers"]}
    assert by_id["groq"]["configured"] is True
    assert by_id["openai"]["configured"] is False
    assert by_id["ollama"]["configured"] is True
    assert len(data["providers"]) == len(PROVIDERS)


def test_store_device_lifecycle(tmp_path) -> None:
    store = HybridStore(tmp_path / "hybrid.db")
    device, token = store.register_device("Pixel", "android")
    assert device["name"] == "Pixel"
    assert token
    assert len(store.list_devices()) == 1
    assert store.authenticate_device(token)["id"] == device["id"]
    assert store.authenticate_device("wrong") is None
    assert store.revoke_device(device["id"]) is True
    assert store.authenticate_device(token) is None
    assert store.revoke_device("missing") is False
    store.close()


def test_store_routing_stats(tmp_path) -> None:
    store = HybridStore(tmp_path / "hybrid.db")
    store.record_routing(
        provider="groq", model="m", mode="fast", ok=True, latency_ms=120
    )
    store.record_routing(
        provider="groq", model="m", mode="fast", ok=False, latency_ms=80
    )
    stats = store.provider_stats()["groq"]
    assert stats == {
        "calls": 2,
        "successes": 1,
        "failures": 1,
        "avg_latency_ms": 100.0,
    }
    store.close()


def test_register_device_requires_name(tmp_path) -> None:
    store = HybridStore(tmp_path / "hybrid.db")
    with pytest.raises(ValueError):
        store.register_device("   ")
    store.close()


def test_router_falls_back_through_candidates(monkeypatch) -> None:
    class FailingEngine:
        def generate(self, *args, **kwargs):
            raise RuntimeError("provider down")

        def close(self):
            pass

    router = HybridRouter(env={"GROQ_API_KEY": "g-test"})
    calls: list[str] = []

    def factory(engine_name: str):
        calls.append(engine_name)
        return FailingEngine()

    router._engine_factory = factory
    router._config = None
    with pytest.raises(RuntimeError):
        router.complete([{"role": "user", "content": "hi"}], mode="fast")
    assert len(calls) >= 2  # tried multiple providers before giving up
