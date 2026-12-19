"""Tests for passkey login gate (public / remote access)."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("fastapi", reason="openjarvis[server] not installed")

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ultron.server import passkey as pk

PASSKEY = "correct-horse-battery"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    pk.login_rate_limiter.reset()
    yield tmp_path
    pk.login_rate_limiter.reset()


def _build_app() -> FastAPI:
    app = FastAPI()
    app.include_router(pk.router)

    @app.get("/v1/ping")
    async def ping():
        return {"pong": True}

    @app.get("/", response_class=HTMLResponse)
    async def home():
        return "<html><body>ULTRON APP</body></html>"

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_text("hello")
        await websocket.close()

    app.add_middleware(pk.PasskeyGateMiddleware)
    return app


def _remote(app: FastAPI | None = None, **kwargs) -> TestClient:
    # Default TestClient client host is "testclient" (non-loopback), which
    # models a public/tailnet visitor.
    return TestClient(app or _build_app(), **kwargs)


def _local(app: FastAPI | None = None, **kwargs) -> TestClient:
    return TestClient(
        app or _build_app(),
        base_url="http://localhost:8000",
        client=("127.0.0.1", 53000),
        **kwargs,
    )


def _html_headers() -> dict[str, str]:
    return {"Accept": "text/html,application/xhtml+xml"}


class TestPasskeyStorage:
    def test_no_passkey_disables_gate(self):
        client = _remote()
        assert client.get("/v1/ping").status_code == 200

    def test_hash_is_not_plaintext(self, isolated_home):
        pk.set_passkey(PASSKEY)
        raw = pk.passkey_path().read_text(encoding="utf-8")
        assert PASSKEY not in raw
        record = json.loads(raw)
        assert record["algorithm"] == "pbkdf2_sha256"
        assert pk.verify_passkey(PASSKEY)
        assert not pk.verify_passkey("wrong-passkey")

    def test_short_passkey_rejected(self):
        with pytest.raises(ValueError):
            pk.set_passkey("short")

    def test_clear_passkey(self):
        pk.set_passkey(PASSKEY)
        assert pk.clear_passkey() is True
        assert pk.clear_passkey() is False
        assert not pk.is_passkey_configured()


class TestRemoteGate:
    def test_api_requires_login(self):
        pk.set_passkey(PASSKEY)
        client = _remote()
        resp = client.get("/v1/ping")
        assert resp.status_code == 401
        assert resp.headers.get("x-ultron-auth") == "required"
        assert "passkey" in resp.json()["detail"].lower()

    def test_browser_navigation_serves_login_page(self):
        pk.set_passkey(PASSKEY)
        client = _remote()
        resp = client.get("/", headers=_html_headers())
        assert resp.status_code == 200
        assert 'action="/auth/login"' in resp.text
        assert "ULTRON APP" not in resp.text
        assert resp.headers["cache-control"] == "no-store"
        assert "default-src 'none'" in resp.headers["content-security-policy"]

    def test_health_stays_open(self):
        pk.set_passkey(PASSKEY)
        app = _build_app()

        @app.get("/health")
        async def health():
            return {"status": "ok"}

        client = TestClient(app)
        assert client.get("/health").status_code == 200

    def test_wrong_passkey_rejected_and_returns_login_page(self):
        pk.set_passkey(PASSKEY)
        client = _remote()
        resp = client.post(
            "/auth/login",
            data={"passkey": "nope", "next": "/"},
            headers=_html_headers(),
            follow_redirects=False,
        )
        assert resp.status_code == 401
        assert "Incorrect passkey" in resp.text

    def test_login_sets_cookie_and_unlocks_api(self):
        pk.set_passkey(PASSKEY)
        app = _build_app()
        client = _remote(app)
        resp = client.post(
            "/auth/login",
            data={"passkey": PASSKEY, "next": "/v1/ping"},
            headers=_html_headers(),
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/v1/ping"
        cookie = resp.headers["set-cookie"]
        assert pk.COOKIE_NAME in cookie
        assert "HttpOnly" in cookie
        assert "SameSite=Lax" in cookie
        # TestClient keeps the cookie in its jar.
        assert client.get("/v1/ping").status_code == 200

    def test_json_login_works(self):
        pk.set_passkey(PASSKEY)
        client = _remote()
        resp = client.post("/auth/login", json={"passkey": PASSKEY})
        assert resp.status_code == 200
        assert resp.json() == {"ok": True}
        assert client.get("/v1/ping").status_code == 200

    def test_secure_cookie_on_tailnet_https(self):
        pk.set_passkey(PASSKEY)
        app = _build_app()
        client = TestClient(app, base_url="https://desktop-crvligc.tailddea2d.ts.net")
        resp = client.post(
            "/auth/login",
            data={"passkey": PASSKEY},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert "Secure" in resp.headers["set-cookie"]

    def test_open_redirect_is_blocked(self):
        pk.set_passkey(PASSKEY)
        client = _remote()
        resp = client.post(
            "/auth/login",
            data={"passkey": PASSKEY, "next": "//evil.example/steal"},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/"

    def test_changing_passkey_invalidates_sessions(self):
        pk.set_passkey(PASSKEY)
        app = _build_app()
        client = _remote(app)
        resp = client.post("/auth/login", json={"passkey": PASSKEY})
        token = resp.cookies[pk.COOKIE_NAME]
        pk.set_passkey("brand-new-passphrase")
        fresh = _remote(app)
        resp = fresh.get(
            "/v1/ping",
            headers={"Cookie": f"{pk.COOKIE_NAME}={token}"},
        )
        assert resp.status_code == 401
        assert (
            fresh.post(
                "/auth/login", json={"passkey": "brand-new-passphrase"}
            ).status_code
            == 200
        )

    def test_logout_clears_cookie(self):
        pk.set_passkey(PASSKEY)
        client = _remote()
        client.post("/auth/login", json={"passkey": PASSKEY})
        resp = client.post("/auth/logout", json={})
        assert resp.status_code == 200
        assert "Max-Age=0" in resp.headers["set-cookie"]

    def test_rate_limit_blocks_bruteforce(self):
        pk.set_passkey(PASSKEY)
        client = _remote()
        for _ in range(pk.login_rate_limiter._max_attempts):
            assert (
                client.post("/auth/login", json={"passkey": "wrong"}).status_code == 401
            )
        locked = client.post("/auth/login", json={"passkey": PASSKEY})
        assert locked.status_code == 429
        assert "retry-after" in locked.headers


class TestLocalBypass:
    def test_direct_loopback_stays_keyless(self):
        pk.set_passkey(PASSKEY)
        app = _build_app()
        local = _local(app)
        assert local.get("/v1/ping").status_code == 200
        page = local.get("/", headers=_html_headers())
        assert page.status_code == 200
        assert "ULTRON APP" in page.text

    def test_forwarded_request_from_loopback_requires_login(self):
        pk.set_passkey(PASSKEY)
        local = _local()
        resp = local.get("/v1/ping", headers={"X-Forwarded-For": "203.0.113.9"})
        assert resp.status_code == 401

    def test_tailnet_host_from_loopback_requires_login(self):
        pk.set_passkey(PASSKEY)
        app = _build_app()
        # A proxy connecting over loopback keeps the public Host header.
        client = TestClient(
            app,
            base_url="https://desktop-crvligc.tailddea2d.ts.net",
            client=("127.0.0.1", 53001),
        )
        assert client.get("/v1/ping").status_code == 401


class TestUltronRemoteGuard:
    """Ultron's own CSRF/DNS-rebinding guard must accept signed-in remote UI."""

    def _app(self) -> FastAPI:
        from ultron.server.ultron_brain import _check

        app = FastAPI()
        app.include_router(pk.router)

        @app.post("/v1/ultron/test")
        async def ultron_test(request: Request):
            _check(request, json_body=True)
            return {"ok": True}

        app.add_middleware(pk.PasskeyGateMiddleware)
        return app

    def test_same_origin_remote_session_allowed_foreign_origin_blocked(self):
        pk.set_passkey(PASSKEY)
        app = self._app()
        client = TestClient(app, base_url="https://desktop-crvligc.tailddea2d.ts.net")
        assert client.post("/auth/login", json={"passkey": PASSKEY}).status_code == 200
        same = client.post(
            "/v1/ultron/test",
            json={"x": 1},
            headers={"Origin": "https://desktop-crvligc.tailddea2d.ts.net"},
        )
        assert same.status_code == 200
        foreign = client.post(
            "/v1/ultron/test",
            json={"x": 1},
            headers={"Origin": "https://evil.example"},
        )
        assert foreign.status_code == 403

    def test_remote_host_rejected_without_session_even_without_gate(self):
        from ultron.server.ultron_brain import _check

        app = FastAPI()

        @app.post("/v1/ultron/test")
        async def ultron_test(request: Request):
            _check(request, json_body=True)
            return {"ok": True}

        # No passkey gate installed: _check alone must reject a non-local Host.
        client = TestClient(app, base_url="https://desktop-crvligc.tailddea2d.ts.net")
        resp = client.post("/v1/ultron/test", json={"x": 1})
        assert resp.status_code == 403
        assert "host not allowed" in resp.json()["detail"].lower()


class TestWebSocketGate:
    def test_websocket_requires_session(self):
        pk.set_passkey(PASSKEY)
        client = _remote()
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws"):
                pass

    def test_websocket_allowed_after_login(self):
        pk.set_passkey(PASSKEY)
        app = _build_app()
        client = _remote(app)
        assert client.post("/auth/login", json={"passkey": PASSKEY}).status_code == 200
        with client.websocket_connect("/ws") as ws:
            assert ws.receive_text() == "hello"

    def test_local_websocket_stays_keyless(self):
        pk.set_passkey(PASSKEY)
        app = _build_app()
        local = TestClient(
            app,
            base_url="http://localhost:8000",
            client=("127.0.0.1", 53002),
        )
        with local.websocket_connect("/ws", headers={"host": "localhost:8000"}) as ws:
            assert ws.receive_text() == "hello"


class TestPasskeyEnvSeeding:
    """Ephemeral cloud hosts seed the passkey from environment variables."""

    def test_env_passkey_is_seeded_and_hashed(self, isolated_home, monkeypatch):
        monkeypatch.setenv("ULTRON_PASSKEY", PASSKEY)
        assert pk.ensure_passkey_from_env() is True
        assert pk.is_passkey_configured()
        raw = pk.passkey_path().read_text(encoding="utf-8")
        assert PASSKEY not in raw
        assert pk.verify_passkey(PASSKEY)

    def test_env_json_seeds_exact_record(self, isolated_home, monkeypatch):
        pk.set_passkey(PASSKEY)
        record = pk.passkey_path().read_text(encoding="utf-8")
        pk.clear_passkey()
        monkeypatch.setenv("ULTRON_PASSKEY_JSON", record)
        assert pk.ensure_passkey_from_env() is True
        assert pk.verify_passkey(PASSKEY)

    def test_existing_file_wins_over_env(self, isolated_home, monkeypatch):
        pk.set_passkey(PASSKEY)
        monkeypatch.setenv("ULTRON_PASSKEY", "a-different-passkey")
        assert pk.ensure_passkey_from_env() is False
        assert pk.verify_passkey(PASSKEY)
        assert not pk.verify_passkey("a-different-passkey")

    def test_short_env_passkey_is_ignored(self, isolated_home, monkeypatch):
        monkeypatch.setenv("ULTRON_PASSKEY", "short")
        assert pk.ensure_passkey_from_env() is False
        assert not pk.is_passkey_configured()

    def test_invalid_json_is_ignored(self, isolated_home, monkeypatch):
        monkeypatch.setenv("ULTRON_PASSKEY_JSON", "{not json")
        assert pk.ensure_passkey_from_env() is False
        assert not pk.is_passkey_configured()

    def test_env_passkey_activates_gate(self, isolated_home, monkeypatch):
        monkeypatch.setenv("ULTRON_PASSKEY", PASSKEY)
        assert pk.ensure_passkey_from_env() is True
        client = _remote()
        assert client.get("/v1/ping").status_code == 401
        assert client.post("/auth/login", json={"passkey": PASSKEY}).status_code == 200
        assert client.get("/v1/ping").status_code == 200
