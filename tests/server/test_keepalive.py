"""Tests for the optional self keep-alive thread (free-host spin-down)."""

from __future__ import annotations

import pytest

from ultron.server import keepalive as ka


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (*ka._URL_ENV, *ka._INTERVAL_ENV, "RENDER_EXTERNAL_URL"):
        monkeypatch.delenv(name, raising=False)
    ka.reset_for_tests()
    yield
    ka.reset_for_tests()


def test_disabled_without_url():
    assert ka.keepalive_url() == ""
    assert ka.start_keepalive() is None


def test_render_external_url_enables_keepalive(monkeypatch):
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://ultron-demo.onrender.com")
    assert ka.keepalive_url() == "https://ultron-demo.onrender.com"
    monkeypatch.setenv("ULTRON_KEEPALIVE_URL", "https://custom.example.com")
    assert ka.keepalive_url() == "https://custom.example.com"


def test_url_adds_https_scheme(monkeypatch):
    monkeypatch.setenv("ULTRON_KEEPALIVE_URL", "my-ultron.onrender.com")
    assert ka.keepalive_url() == "https://my-ultron.onrender.com"


def test_interval_default_and_floor(monkeypatch):
    assert ka.keepalive_interval() == ka.DEFAULT_INTERVAL_S
    monkeypatch.setenv("ULTRON_KEEPALIVE_INTERVAL", "5")
    assert ka.keepalive_interval() == ka.MIN_INTERVAL_S
    monkeypatch.setenv("ULTRON_KEEPALIVE_INTERVAL", "120")
    assert ka.keepalive_interval() == 120.0
    monkeypatch.setenv("ULTRON_KEEPALIVE_INTERVAL", "nonsense")
    assert ka.keepalive_interval() == ka.DEFAULT_INTERVAL_S


def test_health_url_normalization():
    assert ka._health_url("https://ultron.example.com/") == "https://ultron.example.com/health"
    assert ka._health_url("https://ultron.example.com/health") == "https://ultron.example.com/health"


def test_ping_keepalive_success_and_failure(monkeypatch):
    seen = {}

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(req, timeout=20.0):
        seen["url"] = req.full_url
        return _Resp()

    monkeypatch.setattr(ka.urllib.request, "urlopen", fake_urlopen)
    assert ka.ping_keepalive("https://ultron.example.com") is True
    assert seen["url"] == "https://ultron.example.com/health"

    def boom(req, timeout=20.0):
        raise OSError("offline")

    monkeypatch.setattr(ka.urllib.request, "urlopen", boom)
    assert ka.ping_keepalive("https://ultron.example.com") is False


def test_start_keepalive_spawns_daemon_once(monkeypatch):
    monkeypatch.setenv("ULTRON_KEEPALIVE_URL", "https://ultron.example.com")
    started = []

    class _FakeThread:
        def __init__(self, *args, **kwargs):
            started.append(kwargs.get("name"))

        def start(self):
            pass

    monkeypatch.setattr(ka.threading, "Thread", _FakeThread)
    thread = ka.start_keepalive()
    assert thread is not None
    assert started == ["ultron-keepalive"]
    assert ka.start_keepalive() is None
