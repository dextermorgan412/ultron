"""Persistent device registry and routing telemetry for ULTRON.

Both tables live in ``~/.openjarvis/hybrid.db``. Device tokens are stored as
SHA-256 hashes only; the plaintext token is returned exactly once at
registration so a phone can pair without the server ever retaining the secret.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from ultron.core.paths import get_config_dir

_CREATE_DEVICES = """\
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'client',
    token_hash TEXT NOT NULL,
    created_at REAL NOT NULL,
    last_seen_at REAL,
    revoked INTEGER NOT NULL DEFAULT 0
)
"""

_CREATE_STATS = """\
CREATE TABLE IF NOT EXISTS routing_stats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT,
    model TEXT,
    mode TEXT,
    ok INTEGER NOT NULL,
    latency_ms REAL NOT NULL,
    created_at REAL NOT NULL
)
"""


def _default_db() -> Path:
    return get_config_dir() / "hybrid.db"


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class HybridStore:
    """SQLite-backed device registry + routing stats."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._db_path = str(db_path or _default_db())
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(_CREATE_DEVICES)
        self._conn.execute(_CREATE_STATS)
        self._conn.commit()

    # -- devices ---------------------------------------------------------

    def register_device(self, name: str, kind: str = "client") -> tuple[dict, str]:
        name = (name or "").strip()
        if not name:
            raise ValueError("Device name is required")
        kind = (kind or "client").strip() or "client"
        device_id = f"dev_{secrets.token_hex(8)}"
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO devices (id, name, kind, token_hash, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (device_id, name, kind, _hash_token(token), now),
            )
            self._conn.commit()
        return (
            {
                "id": device_id,
                "name": name,
                "kind": kind,
                "created_at": now,
                "last_seen_at": None,
                "revoked": False,
            },
            token,
        )

    def list_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, kind, created_at, last_seen_at, revoked "
                "FROM devices ORDER BY created_at DESC"
            ).fetchall()
        return [
            {
                **dict(row),
                "created_at": _iso(row["created_at"]),
                "last_seen_at": _iso(row["last_seen_at"]),
                "revoked": bool(row["revoked"]),
            }
            for row in rows
        ]

    def revoke_device(self, device_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE devices SET revoked = 1 WHERE id = ?", (device_id,)
            )
            self._conn.commit()
        return cur.rowcount > 0

    def authenticate_device(self, token: str) -> dict | None:
        """Return the device for a valid, non-revoked token (or ``None``)."""
        if not token:
            return None
        digest = _hash_token(token)
        with self._lock:
            row = self._conn.execute(
                "SELECT id, name, kind, created_at, revoked FROM devices "
                "WHERE token_hash = ?",
                (digest,),
            ).fetchone()
            if row is None or row["revoked"]:
                return None
            self._conn.execute(
                "UPDATE devices SET last_seen_at = ? WHERE id = ?",
                (time.time(), row["id"]),
            )
            self._conn.commit()
        return dict(row)

    # -- routing stats ---------------------------------------------------

    def record_routing(
        self,
        *,
        provider: str | None,
        model: str | None,
        mode: str,
        ok: bool,
        latency_ms: float,
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO routing_stats "
                "(provider, model, mode, ok, latency_ms, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (provider, model, mode, 1 if ok else 0, latency_ms, time.time()),
            )
            self._conn.commit()

    def provider_stats(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT provider, COUNT(*) AS calls, "
                "SUM(ok) AS successes, AVG(latency_ms) AS avg_latency_ms "
                "FROM routing_stats WHERE provider IS NOT NULL "
                "GROUP BY provider"
            ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            calls = int(row["calls"] or 0)
            successes = int(row["successes"] or 0)
            out[row["provider"]] = {
                "calls": calls,
                "successes": successes,
                "failures": calls - successes,
                "avg_latency_ms": round(float(row["avg_latency_ms"] or 0.0), 1),
            }
        return out

    def close(self) -> None:
        self._conn.close()


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


__all__ = ["HybridStore"]
