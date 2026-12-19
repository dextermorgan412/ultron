"""Self keep-alive pings for free hosts that sleep after idle minutes.

Render's free web services (and similar tiers) spin down after ~15 minutes
without *inbound* traffic, which makes the next visitor wait ~50s for a cold
start. Pinging our own public ``/health`` URL from a background thread counts
as inbound traffic and keeps the instance warm -- no external cron account
needed.

Opt-in: set ``ULTRON_KEEPALIVE_URL`` (e.g. ``https://my-ultron.onrender.com``
or the full ``.../health`` URL); optionally ``ULTRON_KEEPALIVE_INTERVAL`` in
seconds (default 600, minimum 60). With no URL configured this module does
nothing, so local installs are unaffected.
"""

from __future__ import annotations

import logging
import os
import random
import threading
import time
import urllib.request

logger = logging.getLogger(__name__)

_URL_ENV = ("ULTRON_KEEPALIVE_URL", "OPENJARVIS_KEEPALIVE_URL")
_INTERVAL_ENV = ("ULTRON_KEEPALIVE_INTERVAL", "OPENJARVIS_KEEPALIVE_INTERVAL")
DEFAULT_INTERVAL_S = 600.0
MIN_INTERVAL_S = 60.0

_started = threading.Event()
_thread: threading.Thread | None = None


def keepalive_url() -> str:
    for name in _URL_ENV:
        value = (os.environ.get(name) or "").strip()
        if value:
            if "://" not in value:
                value = f"https://{value}"
            return value
    # Render exposes the service's public URL automatically, so free web
    # services stay warm without any extra configuration.
    render_url = (os.environ.get("RENDER_EXTERNAL_URL") or "").strip()
    if render_url:
        return render_url
    return ""


def keepalive_interval() -> float:
    for name in _INTERVAL_ENV:
        raw = (os.environ.get(name) or "").strip()
        if not raw:
            continue
        try:
            value = float(raw)
        except ValueError:
            logger.warning("Ignoring invalid %s=%r", name, raw)
            continue
        if value > 0:
            return max(MIN_INTERVAL_S, value)
    return DEFAULT_INTERVAL_S


def _health_url(url: str) -> str:
    trimmed = url.rstrip("/")
    if trimmed.endswith("/health"):
        return trimmed
    return f"{trimmed}/health"


def ping_keepalive(url: str, timeout: float = 20.0) -> bool:
    """GET the health endpoint once. Never raises; returns True on 2xx/3xx."""
    target = _health_url(url)
    try:
        request = urllib.request.Request(
            target,
            headers={"User-Agent": "ULTRON-keepalive/1"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            return 200 <= int(status) < 400
    except Exception as exc:  # noqa: BLE001 - network errors are expected
        logger.debug("Keep-alive ping to %s failed: %s", target, exc)
        return False


def start_keepalive() -> threading.Thread | None:
    """Start the daemon keep-alive thread once per process, if configured."""
    global _thread
    url = keepalive_url()
    if not url or _started.is_set():
        return None
    _started.set()
    interval = keepalive_interval()

    def _loop() -> None:
        # Small startup delay + jitter so restarts do not synchronize pings.
        time.sleep(min(30.0, interval / 10.0) + random.random() * 5.0)
        while True:
            ping_keepalive(url)
            time.sleep(interval)

    thread = threading.Thread(target=_loop, name="ultron-keepalive", daemon=True)
    thread.start()
    _thread = thread
    logger.info("Keep-alive enabled: pinging %s every %.0fs", _health_url(url), interval)
    return thread


def reset_for_tests() -> None:
    """Allow tests to start the thread again in the same process."""
    global _thread
    _started.clear()
    _thread = None
