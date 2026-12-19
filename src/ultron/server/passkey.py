"""Passkey login gate for exposing ULTRON beyond localhost.

Local requests (loopback client, local Host header, no proxy headers) keep the
one-click keyless experience for the desktop app and the local HUD. Requests
arriving through Tailscale Serve/Funnel (or any other reverse proxy) must log
in with the passkey. A successful login sets a signed, HttpOnly session cookie
that the UI, API calls and WebSockets all reuse.

Security model
--------------
* The passkey itself is never stored. Only a salted PBKDF2-HMAC-SHA256 hash is
  written to ``<config>/passkey.json`` (owner-only permissions).
* Session cookies are HMAC-signed with a key derived from the stored hash, so
  changing the passkey immediately invalidates every existing session.
* Failed logins are rate limited per client address.
* Passkey login is disabled entirely until a passkey is set, and the local
  bypass requires a genuine loopback connection with a loopback ``Host`` and no
  forwarding headers (Tailscale always adds its own headers/Host).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import threading
import time
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Any, Mapping

from ultron.core.paths import get_config_dir
from ultron.security.file_utils import secure_write_json

logger = logging.getLogger(__name__)

COOKIE_NAME = "ultron_session"
SESSION_TTL_SECONDS = 30 * 24 * 60 * 60  # 30 days
_MIN_PASSPHRASE_LEN = 8
_PBKDF2_ITERATIONS = 600_000
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_LOOPBACK_CLIENTS = frozenset({"127.0.0.1", "::1", "localhost"})
_PROXY_HEADERS = (
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "forwarded",
    "via",
)


# ---------------------------------------------------------------------------
# Passkey storage
# ---------------------------------------------------------------------------


def passkey_path() -> Path:
    """Location of the stored passkey hash (never the passphrase itself)."""
    return get_config_dir() / "passkey.json"


def is_passkey_configured() -> bool:
    """Return True when a passkey hash file exists on disk."""
    return passkey_path().is_file()


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64d(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _derive(passphrase: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256", passphrase.encode("utf-8"), salt, iterations, dklen=32
    )


def set_passkey(passphrase: str) -> None:
    """Hash and store a new passkey. Invalidates all existing sessions."""
    if not isinstance(passphrase, str):
        raise ValueError("Passkey must be text.")
    if len(passphrase) < _MIN_PASSPHRASE_LEN:
        raise ValueError(
            f"Passkey must be at least {_MIN_PASSPHRASE_LEN} characters long."
        )
    salt = secrets.token_bytes(16)
    digest = _derive(passphrase, salt, _PBKDF2_ITERATIONS)
    record = {
        "version": 1,
        "algorithm": "pbkdf2_sha256",
        "iterations": _PBKDF2_ITERATIONS,
        "salt": _b64e(salt),
        "hash": _b64e(digest),
        "created_at": int(time.time()),
    }
    secure_write_json(passkey_path(), record)


def clear_passkey() -> bool:
    """Remove the passkey, disabling the login gate. Returns True if removed."""
    try:
        passkey_path().unlink()
        return True
    except FileNotFoundError:
        return False


def _env_value(*names: str) -> str:
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def ensure_passkey_from_env() -> bool:
    """Seed ``passkey.json`` from environment on hosts with ephemeral disks.

    Cloud platforms (Render, containers, VPS images) start with no state
    directory, so a passkey set only on the local PC would vanish and leave
    the public gate inactive. Set ``ULTRON_PASSKEY`` (plain text, hashed on
    first boot) or ``ULTRON_PASSKEY_JSON`` (contents of passkey.json) and the
    server recreates the file before accepting requests.

    An existing ``passkey.json`` always wins so a rotated passkey is never
    overwritten by a stale environment value. Returns True if a file was
    written.
    """
    if is_passkey_configured():
        return False

    raw_json = _env_value("ULTRON_PASSKEY_JSON", "OPENJARVIS_PASSKEY_JSON")
    if raw_json:
        try:
            data = json.loads(raw_json)
        except ValueError:
            logger.warning("ULTRON_PASSKEY_JSON is not valid JSON; ignoring it")
        else:
            if isinstance(data, dict) and data.get("algorithm") == "pbkdf2_sha256":
                secure_write_json(passkey_path(), data)
                logger.info("Seeded passkey hash from ULTRON_PASSKEY_JSON")
                return True
            logger.warning("ULTRON_PASSKEY_JSON is not a pbkdf2_sha256 record")

    passphrase = _env_value("ULTRON_PASSKEY", "OPENJARVIS_PASSKEY")
    if passphrase:
        try:
            set_passkey(passphrase)
        except ValueError as exc:
            logger.warning("ULTRON_PASSKEY rejected: %s", exc)
        else:
            logger.info("Seeded passkey from ULTRON_PASSKEY")
            return True
    return False


def _load_record() -> dict[str, Any] | None:
    try:
        raw = passkey_path().read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("algorithm") != "pbkdf2_sha256":
        return None
    try:
        salt = _b64d(str(data["salt"]))
        stored = _b64d(str(data["hash"]))
        iterations = int(data["iterations"])
    except (KeyError, TypeError, ValueError, binascii.Error):
        return None
    if not salt or len(stored) != 32 or iterations < 1:
        return None
    return {"salt": salt, "hash": stored, "iterations": iterations}


def verify_passkey(passphrase: str) -> bool:
    """Constant-time passkey verification against the stored hash."""
    record = _load_record()
    if record is None or not isinstance(passphrase, str):
        return False
    candidate = _derive(passphrase, record["salt"], record["iterations"])
    return hmac.compare_digest(candidate, record["hash"])


# ---------------------------------------------------------------------------
# Signed session cookies
# ---------------------------------------------------------------------------


def _session_key(record: Mapping[str, Any]) -> bytes:
    # Derived from the stored hash+salt, so a passkey change invalidates all
    # previously issued session cookies without needing server-side storage.
    return hashlib.sha256(
        b"ultron-session-v1\x00" + record["hash"] + record["salt"]
    ).digest()


def create_session(ttl: int = SESSION_TTL_SECONDS) -> str:
    """Create a signed session token. Requires a configured passkey."""
    record = _load_record()
    if record is None:
        raise RuntimeError("No passkey configured")
    expires = int(time.time()) + max(60, int(ttl))
    nonce = secrets.token_urlsafe(16)
    payload = f"v1.{expires}.{nonce}"
    signature = hmac.new(
        _session_key(record), payload.encode("ascii"), hashlib.sha256
    ).digest()
    return f"{payload}.{_b64e(signature)}"


def verify_session(token: str) -> bool:
    """Return True if *token* is a valid, unexpired session for this passkey."""
    if not token or token.count(".") != 3:
        return False
    version, expires_raw, nonce, sig_raw = token.split(".", 3)
    if version != "v1" or not nonce:
        return False
    try:
        expires = int(expires_raw)
    except ValueError:
        return False
    if expires <= int(time.time()):
        return False
    record = _load_record()
    if record is None:
        return False
    payload = f"{version}.{expires_raw}.{nonce}"
    expected = hmac.new(
        _session_key(record), payload.encode("ascii"), hashlib.sha256
    ).digest()
    try:
        presented = _b64d(sig_raw)
    except (ValueError, binascii.Error):
        return False
    return hmac.compare_digest(presented, expected)


def read_session_cookie(cookie_header: str) -> str:
    """Extract the session token from a raw Cookie header (empty if absent)."""
    if not cookie_header:
        return ""
    try:
        jar = SimpleCookie()
        jar.load(cookie_header)
    except CookieError:
        return ""
    morsel = jar.get(COOKIE_NAME)
    return morsel.value if morsel is not None else ""


def build_session_cookie(
    token: str, *, secure: bool, max_age: int = SESSION_TTL_SECONDS
) -> str:
    parts = [
        f"{COOKIE_NAME}={token}",
        "Path=/",
        f"Max-Age={int(max_age)}",
        "HttpOnly",
        "SameSite=Lax",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def build_clear_cookie(*, secure: bool) -> str:
    parts = [
        f"{COOKIE_NAME}=",
        "Path=/",
        "Max-Age=0",
        "HttpOnly",
        "SameSite=Lax",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


# ---------------------------------------------------------------------------
# Trusted-local detection and login rate limiting
# ---------------------------------------------------------------------------


def _strip_port(host_value: str) -> str:
    value = (host_value or "").strip().lower()
    if not value:
        return ""
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end != -1 else value
    if value.count(":") == 1:
        return value.split(":", 1)[0]
    return value


def is_trusted_local(client_host: str, headers: Mapping[str, str]) -> bool:
    """True only for genuine direct loopback requests, never proxied traffic.

    Tailscale Serve/Funnel proxies through ``127.0.0.1``, so loopback alone is
    not enough: the request must also carry a loopback ``Host`` and none of
    the forwarding/Tailscale headers added by a proxy.
    """
    if (client_host or "").lower() not in _LOOPBACK_CLIENTS:
        return False
    host = _strip_port(headers.get("host", ""))
    if host not in _LOOPBACK_HOSTS:
        return False
    lowered = {key.lower(): value for key, value in headers.items()}
    if any(name in lowered for name in _PROXY_HEADERS):
        return False
    if any(name.startswith("tailscale-") for name in lowered):
        return False
    return True


def is_secure_request(headers: Mapping[str, str]) -> bool:
    """Whether the browser reached us over HTTPS (direct or via Tailscale)."""
    proto = headers.get("x-forwarded-proto", "")
    if proto.split(",")[0].strip().lower() == "https":
        return True
    host = _strip_port(headers.get("host", ""))
    return host.endswith(".ts.net")


class LoginRateLimiter:
    """Small in-memory failed-login limiter keyed by client address."""

    def __init__(
        self,
        *,
        max_attempts: int = 10,
        window_seconds: int = 600,
        lockout_seconds: int = 300,
    ) -> None:
        self._max_attempts = max_attempts
        self._window = window_seconds
        self._lockout = lockout_seconds
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> int:
        now = time.time()
        with self._lock:
            until = self._locked_until.get(key, 0.0)
            if until > now:
                return max(1, int(until - now) + 1)
            if until:
                self._locked_until.pop(key, None)
                self._failures.pop(key, None)
            return 0

    def record_failure(self, key: str) -> None:
        now = time.time()
        with self._lock:
            recent = [
                stamp
                for stamp in self._failures.get(key, [])
                if now - stamp <= self._window
            ]
            recent.append(now)
            self._failures[key] = recent
            if len(recent) >= self._max_attempts:
                self._locked_until[key] = now + self._lockout
                self._failures[key] = []

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._failures.clear()
                self._locked_until.clear()
            else:
                self._failures.pop(key, None)
                self._locked_until.pop(key, None)


login_rate_limiter = LoginRateLimiter()


def _client_key(headers: Mapping[str, str], client_host: str) -> str:
    forwarded = headers.get("x-forwarded-for", "")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    return client_host or "unknown"


def safe_next_path(next_path: str) -> str:
    """Allow only same-origin absolute paths as post-login redirect targets."""
    candidate = (next_path or "").strip()
    if not candidate.startswith("/") or candidate.startswith("//"):
        return "/"
    if "\\" in candidate or any(ord(ch) < 32 for ch in candidate):
        return "/"
    if candidate.startswith("/auth/"):
        return "/"
    return candidate


# ---------------------------------------------------------------------------
# Login page (self-contained, no external assets or scripts)
# ---------------------------------------------------------------------------


def login_page_html(
    *, error: str = "", next_path: str = "/", retry_after: int = 0
) -> str:
    safe_next = html.escape(safe_next_path(next_path), quote=True)
    error_block = ""
    if error:
        error_block = f'<p class="error" role="alert">{html.escape(error)}</p>'
    if retry_after:
        error_block += (
            '<p class="hint">Too many attempts. '
            f"Try again in {retry_after} seconds.</p>"
        )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex, nofollow">
<title>ULTRON - Locked</title>
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; min-height: 100vh; display: flex; align-items: center;
    justify-content: center; padding: 24px;
    background: radial-gradient(circle at 50% 0%, #1b2735 0%, #090a0f 70%);
    color: #e8eef7;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }}
  main {{
    width: 100%; max-width: 380px; padding: 32px 28px;
    background: rgba(16, 20, 28, 0.92); border: 1px solid #263243;
    border-radius: 18px; box-shadow: 0 24px 60px rgba(0, 0, 0, 0.55);
  }}
  .orb {{
    width: 54px; height: 54px; margin: 0 auto 18px; border-radius: 50%;
    background: radial-gradient(circle at 35% 30%, #8fe3ff, #1e7bd8 55%, #0d2a55);
    box-shadow: 0 0 28px rgba(79, 172, 254, 0.55);
  }}
  h1 {{
    margin: 0 0 6px; text-align: center; font-size: 24px;
    letter-spacing: 0.22em; font-weight: 700;
  }}
  p.sub {{
    margin: 0 0 24px; text-align: center; font-size: 13px;
    color: #8fa3bd;
  }}
  label {{ display: block; font-size: 13px; margin-bottom: 8px; color: #b9c7da; }}
  input[type=password] {{
    width: 100%; padding: 13px 14px; font-size: 16px; border-radius: 10px;
    border: 1px solid #2f3e54; background: #0c1119; color: #f2f6fb;
    outline: none; margin-bottom: 16px;
  }}
  input[type=password]:focus {{
    border-color: #4faefe; box-shadow: 0 0 0 3px rgba(79,174,254,0.18);
  }}
  button {{
    width: 100%; padding: 13px 14px; font-size: 15px; font-weight: 600;
    border: 0; border-radius: 10px; cursor: pointer; color: #06121f;
    background: linear-gradient(180deg, #7cd0ff, #3f9bff);
  }}
  button:active {{ transform: translateY(1px); }}
  .error {{
    margin: 16px 0 0; padding: 10px 12px; border-radius: 9px; font-size: 13px;
    background: rgba(255, 82, 82, 0.12); color: #ff9c9c;
    border: 1px solid rgba(255, 82, 82, 0.35);
  }}
  .hint {{ margin: 10px 0 0; font-size: 12px; color: #8fa3bd; }}
  .foot {{ margin-top: 20px; text-align: center; font-size: 11px; color: #5d6f86; }}
</style>
</head>
<body>
<main>
  <div class="orb" aria-hidden="true"></div>
  <h1>ULTRON</h1>
  <p class="sub">Enter your passkey to unlock this device's access</p>
  <form method="post" action="/auth/login" autocomplete="off">
    <input type="hidden" name="next" value="{safe_next}">
    <label for="passkey">Passkey</label>
    <input id="passkey" name="passkey" type="password" required autofocus
           autocomplete="current-password" autocapitalize="off" spellcheck="false">
    <button type="submit">Unlock ULTRON</button>
    {error_block}
  </form>
  <p class="foot">Encrypted connection. Only you have the passkey.</p>
</main>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# ASGI middleware
# ---------------------------------------------------------------------------


def _header_map(scope: Mapping[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for raw_key, raw_value in scope.get("headers", []):
        key = raw_key.decode("latin-1").lower()
        value = raw_value.decode("latin-1")
        if key in headers:
            headers[key] = f"{headers[key]}, {value}"
        else:
            headers[key] = value
    return headers


class PasskeyGateMiddleware:
    """Gate non-local traffic behind a passkey session.

    Inactive until a passkey is configured, so local installs are unchanged.
    """

    _PUBLIC_PATHS = ("/auth/", "/health")

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        scope_type = scope.get("type")
        if scope_type not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "") or ""
        if not is_passkey_configured() or path.startswith(self._PUBLIC_PATHS):
            await self.app(scope, receive, send)
            return

        headers = _header_map(scope)
        client = scope.get("client") or ("", 0)
        client_host = str(client[0] or "")
        if is_trusted_local(client_host, headers):
            await self.app(scope, receive, send)
            return

        token = read_session_cookie(headers.get("cookie", ""))
        if token and verify_session(token):
            await self.app(scope, receive, send)
            return

        if scope_type == "websocket":
            # Refuse the upgrade before accept so no socket is established.
            await send({"type": "websocket.close", "code": 1008})
            return

        method = (scope.get("method") or "GET").upper()
        accept = headers.get("accept", "").lower()
        is_api = path.startswith(
            (
                "/v1/",
                "/api/",
                "/metrics",
                "/openapi.json",
                "/docs",
                "/redoc",
                "/assets/",
            )
        )
        if (
            method in ("GET", "HEAD")
            and not is_api
            and ("text/html" in accept or path in ("/", "/ultron", "/ultron/"))
        ):
            query = scope.get("query_string", b"").decode("latin-1")
            next_path = f"{path}?{query}" if query else path
            body = login_page_html(next_path=next_path).encode("utf-8")
            response_headers = [
                (b"content-type", b"text/html; charset=utf-8"),
                (b"cache-control", b"no-store"),
                (
                    b"content-security-policy",
                    b"default-src 'none'; style-src 'unsafe-inline'; "
                    b"form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
                ),
                (b"x-frame-options", b"DENY"),
                (b"referrer-policy", b"no-referrer"),
            ]
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": response_headers,
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        body = json.dumps(
            {
                "detail": "Authentication required. Open the ULTRON page and "
                "enter your passkey."
            }
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"cache-control", b"no-store"),
                    (b"x-ultron-auth", b"required"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


# ---------------------------------------------------------------------------
# FastAPI routes: /auth/login, /auth/logout
# ---------------------------------------------------------------------------

try:  # FastAPI is an optional server extra.
    from fastapi import APIRouter, Request
    from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

    router = APIRouter()

    def _wants_json(request: Request) -> bool:
        accept = request.headers.get("accept", "").lower()
        content_type = request.headers.get("content-type", "").lower()
        return "application/json" in content_type or (
            "application/json" in accept and "text/html" not in accept
        )

    def _lower_headers(request: Request) -> dict[str, str]:
        return {key.lower(): value for key, value in request.headers.items()}

    @router.get("/auth/login")
    async def login_page(request: Request, next: str = "/") -> Any:  # noqa: A002
        token = read_session_cookie(request.headers.get("cookie", ""))
        if token and verify_session(token):
            return RedirectResponse(safe_next_path(next), status_code=303)
        return HTMLResponse(
            login_page_html(next_path=next),
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/auth/login")
    async def login_submit(request: Request) -> Any:
        wants_json = _wants_json(request)
        passkey = ""
        next_path = "/"
        content_type = request.headers.get("content-type", "").lower()
        if "application/json" in content_type:
            try:
                data = await request.json()
            except Exception:
                data = {}
            if isinstance(data, dict):
                passkey = str(data.get("passkey", ""))
                next_path = str(data.get("next", "/"))
        else:
            try:
                form = await request.form()
            except Exception:
                form = {}
            passkey = str(form.get("passkey", ""))
            next_path = str(form.get("next", "/"))
        next_path = safe_next_path(next_path)

        headers_map = _lower_headers(request)
        client_host = request.client.host if request.client else ""
        limiter_key = _client_key(headers_map, client_host)
        retry = login_rate_limiter.retry_after(limiter_key)
        if retry > 0:
            if wants_json:
                return JSONResponse(
                    {"detail": f"Too many attempts. Try again in {retry} seconds."},
                    status_code=429,
                    headers={"Retry-After": str(retry)},
                )
            return HTMLResponse(
                login_page_html(
                    error="Too many attempts.", next_path=next_path, retry_after=retry
                ),
                status_code=429,
                headers={"Retry-After": str(retry), "Cache-Control": "no-store"},
            )

        if not is_passkey_configured():
            if wants_json:
                return JSONResponse(
                    {"detail": "No passkey is configured."}, status_code=400
                )
            return HTMLResponse(
                login_page_html(
                    error="No passkey is configured on the server.",
                    next_path=next_path,
                ),
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )

        if not verify_passkey(passkey):
            login_rate_limiter.record_failure(limiter_key)
            retry = login_rate_limiter.retry_after(limiter_key)
            if wants_json:
                return JSONResponse({"detail": "Invalid passkey."}, status_code=401)
            message = (
                "Too many attempts. Try again later."
                if retry
                else "Incorrect passkey. Try again."
            )
            return HTMLResponse(
                login_page_html(error=message, next_path=next_path, retry_after=retry),
                status_code=429 if retry else 401,
                headers={"Cache-Control": "no-store"},
            )

        login_rate_limiter.reset(limiter_key)
        token = create_session()
        secure = is_secure_request(headers_map)
        if wants_json:
            response: Any = JSONResponse({"ok": True})
        else:
            response = RedirectResponse(next_path, status_code=303)
        response.headers["Set-Cookie"] = build_session_cookie(token, secure=secure)
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.post("/auth/logout")
    async def logout(request: Request) -> Any:
        secure = is_secure_request(_lower_headers(request))
        if _wants_json(request):
            response: Any = JSONResponse({"ok": True})
        else:
            response = RedirectResponse("/", status_code=303)
        response.headers["Set-Cookie"] = build_clear_cookie(secure=secure)
        response.headers["Cache-Control"] = "no-store"
        return response

except ImportError:  # pragma: no cover - server extra not installed
    router = None  # type: ignore[assignment]
