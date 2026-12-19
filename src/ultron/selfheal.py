"""Self-healing watchdog for ULTRON.

Automatically detects and repairs the recurring operational problems that used
to leave ULTRON "down" until someone intervened by hand:

* the API server crashed, hung, or is not answering on its port;
* the HUD (Vite) is not running even though the API is;
* OmniRoute's local gateway is not listening;
* Tailscale Funnel is publishing without a passkey (auto-disables it) or is
  pointing at the wrong local port.

Every run is recorded in ``~/.openjarvis/selfheal.jsonl`` (incident journal)
and summarised in ``~/.openjarvis/selfheal.json`` (last status). The engine is
used by the desktop tray watchdog, ``ultron selfheal`` (alias ``repair``) and
the ``/v1/ultron/selfheal`` HTTP routes.

Design notes
------------
* Localhost only: repairs always start services bound to ``127.0.0.1``.
* Never exposes secrets: cloud keys are copied into child processes from the
  encrypted-at-rest-style env file, never logged or returned in reports.
* Every healer is best-effort and exception-isolated; a broken probe can never
  take down the watchdog or the server.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

from ultron.core.paths import get_config_dir

OMNIROUTE_PORT = 20128
DEFAULT_API_PORT = 8000
DEFAULT_HUD_PORT = 5173
_PROXY_PORT_RE = re.compile(r"proxy\s+https?://(?:127\.0\.0\.1|localhost):(\d+)", re.I)


# ---------------------------------------------------------------------------
# Result + healer interfaces
# ---------------------------------------------------------------------------


@dataclass
class HealResult:
    """Outcome of one healer check (and optional repair)."""

    name: str
    healthy: bool
    problem: str = ""
    repaired: bool = False
    detail: str = ""
    duration_ms: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "healthy": self.healthy,
            "problem": self.problem,
            "repaired": self.repaired,
            "detail": self.detail,
            "duration_ms": self.duration_ms,
        }


class Healer:
    """A named probe + repair pair."""

    name: str = "healer"
    cooldown_s: float = 20.0

    def check(self) -> str | None:
        """Return ``None`` when healthy, otherwise a human-readable problem."""
        raise NotImplementedError

    def repair(self) -> tuple[bool, str]:
        """Attempt a fix. Return ``(repaired, detail)``."""
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Shared context (ports, processes, spawning)
# ---------------------------------------------------------------------------


@dataclass
class SelfHealContext:
    """Filesystem + process helpers shared by all healers (injectable for tests)."""

    home_dir: Path = field(default_factory=get_config_dir)
    root_dir: Path = field(
        default_factory=lambda: Path(__file__).resolve().parents[2]
    )
    boot_timeout_s: float = 25.0
    probe_timeout_s: float = 2.5
    log: Any = None

    # -- state files -------------------------------------------------------
    def _read_json(self, name: str) -> dict[str, Any]:
        try:
            data = json.loads((self.home_dir / name).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def server_state(self) -> dict[str, Any]:
        state = self._read_json("server.json")
        pid = state.get("pid")
        port = state.get("port")
        return {
            "pid": pid if type(pid) is int and pid > 0 else None,
            "port": port if type(port) is int and 0 < port <= 65535 else None,
            "host": state.get("host") if isinstance(state.get("host"), str) else "",
        }

    def server_pid(self) -> int | None:
        state = self.server_state()
        if state["pid"]:
            return int(state["pid"])
        try:
            pid = int((self.home_dir / "server.pid").read_text().strip())
            return pid if pid > 0 else None
        except (OSError, ValueError):
            return None

    def api_port(self) -> int:
        env_port = os.environ.get("ULTRON_API_PORT", "")
        if env_port.isdigit():
            return int(env_port)
        port = self.server_state().get("port")
        if port:
            return int(port)
        return DEFAULT_API_PORT

    def hud_port(self) -> int:
        env_port = os.environ.get("ULTRON_HUD_PORT", "")
        if env_port.isdigit():
            return int(env_port)
        state = self._read_json("frontend.json")
        port = state.get("port")
        if type(port) is int and 0 < port <= 65535:
            return port
        return DEFAULT_HUD_PORT

    def boot_timing(self) -> dict[str, Any]:
        data = self._read_json("boot-timing.json")
        return data if "total_seconds" in data else {}

    # -- network probes ----------------------------------------------------
    def server_healthy(self, port: int | None = None) -> bool:
        port = port or self.api_port()
        try:
            r = httpx.get(
                f"http://127.0.0.1:{port}/health", timeout=self.probe_timeout_s
            )
            return r.status_code == 200
        except Exception:
            return False

    def hud_healthy(self, port: int | None = None) -> bool:
        port = port or self.hud_port()
        for host in ("localhost", "127.0.0.1"):
            try:
                r = httpx.get(f"http://{host}:{port}/", timeout=self.probe_timeout_s)
                if r.status_code == 200 and "ultron" in r.text.lower():
                    return True
            except Exception:
                continue
        return False

    def port_open(self, port: int, host: str = "127.0.0.1", timeout: float = 0.4) -> bool:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    def free_api_port(self) -> int:
        preferred = self.api_port()
        if not self.port_open(preferred) or self.server_healthy(preferred):
            return preferred
        for candidate in range(DEFAULT_API_PORT, DEFAULT_API_PORT + 10):
            if not self.port_open(candidate):
                return candidate
        return preferred

    def free_hud_port(self) -> int:
        preferred = self.hud_port()
        if not self.port_open(preferred, host="localhost") or self.hud_healthy(preferred):
            return preferred
        for candidate in range(DEFAULT_HUD_PORT, DEFAULT_HUD_PORT + 10):
            if not self.port_open(candidate, host="localhost"):
                return candidate
        return preferred

    def wait_for(
        self, predicate: Callable[[], bool], timeout: float, interval: float = 0.35
    ) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if predicate():
                    return True
            except Exception:
                pass
            time.sleep(interval)
        try:
            return bool(predicate())
        except Exception:
            return False

    # -- processes ---------------------------------------------------------
    def ultron_argv(self) -> list[str]:
        if sys.platform == "win32":
            candidate = self.root_dir / ".venv" / "Scripts" / "ultron.exe"
        else:
            candidate = self.root_dir / ".venv" / "bin" / "ultron"
        if candidate.exists():
            return [str(candidate)]
        return [sys.executable, "-m", "ultron.cli"]

    def child_env(self) -> dict[str, str]:
        """Environment for spawned services, with local cloud keys present."""
        env = os.environ.copy()
        env.setdefault("OMNIROUTE_SERVER_HOST", "127.0.0.1")
        env.setdefault("UV_NO_SYNC", "1")
        env.setdefault("ULTRON_NUM_CTX", "8192")
        env.setdefault("ULTRON_NUM_GPU", "999")
        try:
            text = (self.home_dir / "cloud-keys.env").read_text(
                encoding="utf-8-sig"
            )
        except OSError:
            text = ""
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if key and value:
                env.setdefault(key, value)
        return env

    def spawn(
        self,
        argv: list[str],
        *,
        log_path: Path,
        cwd: Path | None = None,
    ) -> subprocess.Popen:
        """Start a detached service with output appended to *log_path*."""
        log_path.parent.mkdir(parents=True, exist_ok=True)
        out = open(log_path, "ab")  # noqa: SIM115 -- closed after Popen duplicates it
        kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NO_WINDOW", 0
            ) | getattr(subprocess, "DETACHED_PROCESS", 0)
        else:
            kwargs["start_new_session"] = True
        try:
            return subprocess.Popen(
                argv,
                cwd=str(cwd or self.root_dir),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=out,
                env=self.child_env(),
                **kwargs,
            )
        finally:
            out.close()

    def pid_alive(self, pid: int) -> bool:
        try:
            import psutil

            proc = psutil.Process(pid)
            return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
        except Exception:
            try:
                os.kill(pid, 0)
                return True
            except OSError:
                return False

    def looks_like_ultron_server(self, pid: int) -> bool:
        """Only kill processes we can positively identify as an ULTRON server."""
        try:
            import psutil

            cmdline = " ".join(psutil.Process(pid).cmdline()).lower()
        except Exception:
            return False
        return "ultron" in cmdline and "serve" in cmdline and "gui" not in cmdline

    def terminate_pid(self, pid: int, timeout: float = 4.0) -> None:
        try:
            import psutil

            proc = psutil.Process(pid)
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except psutil.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
        except Exception:
            try:
                os.kill(pid, 9 if os.name != "nt" else 15)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Healers
# ---------------------------------------------------------------------------


class ServerHealer(Healer):
    """Keep the ULTRON API answering on localhost."""

    name = "server"
    cooldown_s = 20.0

    def __init__(self, ctx: SelfHealContext):
        self.ctx = ctx

    def check(self) -> str | None:
        port = self.ctx.api_port()
        if self.ctx.server_healthy(port):
            self._healthy = True
            return None
        self._healthy = False
        return f"ULTRON API is not answering on 127.0.0.1:{port}"

    def repair(self) -> tuple[bool, str]:
        ctx = self.ctx
        prefix = ""
        old_pid = ctx.server_pid()
        if old_pid and ctx.pid_alive(old_pid) and ctx.looks_like_ultron_server(old_pid):
            # A live server with recorded state may simply still be booting.
            if ctx.wait_for(lambda: ctx.server_healthy(ctx.api_port()), 8.0):
                return True, f"server (pid {old_pid}) finished booting"
            ctx.terminate_pid(old_pid)
            ctx.wait_for(lambda: not ctx.port_open(ctx.api_port()), 4.0)
            prefix = f"restarted wedged server pid {old_pid}; "
        port = ctx.free_api_port()
        argv = [*ctx.ultron_argv(), "serve", "--host", "127.0.0.1", "--port", str(port)]
        try:
            ctx.spawn(argv, log_path=ctx.home_dir / "server.log")
        except Exception as exc:
            return False, f"{prefix}could not launch server: {exc}"
        if ctx.wait_for(lambda: ctx.server_healthy(port), ctx.boot_timeout_s):
            return True, f"{prefix}started server on 127.0.0.1:{port}"
        return (
            False,
            f"{prefix}server did not become healthy within {ctx.boot_timeout_s:.0f}s "
            f"(see {ctx.home_dir / 'server.log'})",
        )


class HudHealer(Healer):
    """Keep the browser HUD (Vite) running alongside the API."""

    name = "hud"
    cooldown_s = 20.0

    def __init__(self, ctx: SelfHealContext):
        self.ctx = ctx

    def check(self) -> str | None:
        port = self.ctx.hud_port()
        if self.ctx.hud_healthy(port):
            return None
        return f"ULTRON HUD is not answering on http://localhost:{port}"

    def repair(self) -> tuple[bool, str]:
        ctx = self.ctx
        api_port = ctx.api_port()
        hud_port = ctx.free_hud_port()
        argv = [
            *ctx.ultron_argv(),
            "gui",
            "--no-browser",
            "--api-port",
            str(api_port),
            "--frontend-port",
            str(hud_port),
        ]
        if ctx.server_healthy(api_port):
            argv.append("--no-server")
        try:
            ctx.spawn(argv, log_path=ctx.home_dir / "desktop-services.log")
        except Exception as exc:
            return False, f"could not launch HUD: {exc}"
        if ctx.wait_for(lambda: ctx.hud_healthy(hud_port), 35.0):
            return True, f"started HUD on http://localhost:{hud_port}/ultron"
        return False, "HUD did not become ready within 35s"


class OmniRouteHealer(Healer):
    """Keep the local OmniRoute gateway listening when it is installed."""

    name = "omniroute"
    cooldown_s = 25.0

    def __init__(self, ctx: SelfHealContext):
        self.ctx = ctx

    def _binary(self) -> str | None:
        if sys.platform == "win32":
            candidate = Path(os.environ.get("APPDATA", "")) / "npm" / "omniroute.cmd"
            return str(candidate) if candidate.exists() else None
        return shutil.which("omniroute")

    def check(self) -> str | None:
        if self._binary() is None:
            return None  # not installed: nothing to heal
        if self.ctx.port_open(OMNIROUTE_PORT):
            return None
        return f"OmniRoute gateway is not listening on 127.0.0.1:{OMNIROUTE_PORT}"

    def repair(self) -> tuple[bool, str]:
        binary = self._binary()
        if binary is None:
            return False, "omniroute is not installed"
        try:
            self.ctx.spawn(
                [binary, "--no-open"],
                log_path=self.ctx.home_dir / "desktop-services.log",
                cwd=Path.home(),
            )
        except Exception as exc:
            return False, f"could not launch OmniRoute: {exc}"
        if self.ctx.wait_for(lambda: self.ctx.port_open(OMNIROUTE_PORT), 25.0):
            return True, f"started OmniRoute on port {OMNIROUTE_PORT}"
        return False, f"OmniRoute did not open port {OMNIROUTE_PORT} in time"


def _find_tailscale() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    for candidate in (
        Path(r"C:\Program Files\Tailscale\tailscale.exe"),
        Path(r"C:\Program Files (x86)\Tailscale\tailscale.exe"),
        Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"),
        Path("/usr/bin/tailscale"),
        Path("/usr/local/bin/tailscale"),
    ):
        if candidate.exists():
            return str(candidate)
    return None


class PublicAccessHealer(Healer):
    """Protect and repair Tailscale Funnel (public) access."""

    name = "public"
    cooldown_s = 30.0

    def __init__(
        self,
        ctx: SelfHealContext,
        *,
        tailscale_finder: Callable[[], str | None] = _find_tailscale,
        passkey_checker: Callable[[], bool] | None = None,
        runner: Callable[..., subprocess.CompletedProcess] | None = None,
    ):
        self.ctx = ctx
        self._find_tailscale = tailscale_finder
        self._passkey_checker = passkey_checker
        self._runner = runner or subprocess.run
        self._last_status = ""

    def _run(self, binary: str, *args: str, timeout: float = 15.0):
        try:
            return self._runner(
                [binary, *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except Exception:
            return None

    def _passkey_configured(self) -> bool:
        if self._passkey_checker is not None:
            return bool(self._passkey_checker())
        try:
            from ultron.server.passkey import is_passkey_configured

            return bool(is_passkey_configured())
        except Exception:
            return False

    def _funnel_status(self, binary: str) -> str:
        result = self._run(binary, "funnel", "status", timeout=10.0)
        if result is None:
            return ""
        return f"{result.stdout or ''}\n{result.stderr or ''}"

    @staticmethod
    def _mapped_port(status: str) -> int | None:
        matches = _PROXY_PORT_RE.findall(status)
        if not matches:
            return None
        try:
            return int(matches[-1])
        except ValueError:
            return None

    def check(self) -> str | None:
        binary = self._find_tailscale()
        if not binary:
            return None
        status = self._funnel_status(binary)
        self._last_status = status
        if "funnel on" not in status.lower():
            return None
        if not self._passkey_configured():
            return "public access is on but no passkey is configured (unsafe)"
        mapped = self._mapped_port(status)
        port = self.ctx.api_port()
        if mapped is not None and mapped != port:
            return f"public access proxies to port {mapped}, but the server is on {port}"
        return None

    def repair(self) -> tuple[bool, str]:
        binary = self._find_tailscale()
        if not binary:
            return False, "tailscale is not installed"
        status = self._last_status or self._funnel_status(binary)
        public_on = "funnel on" in status.lower()
        if public_on and not self._passkey_configured():
            self._run(binary, "funnel", "reset")
            self._run(binary, "serve", "reset")
            still_on = "funnel on" in self._funnel_status(binary).lower()
            if still_on:
                return False, "could not disable public access without a passkey"
            return True, "disabled public access because no passkey is configured"
        port = self.ctx.api_port()
        if not self.ctx.server_healthy(port):
            return False, "server is not healthy yet; public route left unchanged"
        result = self._run(binary, "funnel", "--bg", str(port), timeout=20.0)
        if result is None or result.returncode != 0:
            detail = ""
            if result is not None:
                detail = (result.stderr or result.stdout or "").strip()[:200]
            return False, f"tailscale funnel failed: {detail or 'timeout'}"
        status = self._funnel_status(binary)
        mapped = self._mapped_port(status)
        if "funnel on" in status.lower() and mapped == port:
            return True, f"public access restored to port {port}"
        return False, "funnel command ran but the mapping was not confirmed"


def _is_cloud_mode() -> bool:
    """True on managed hosts (Render, Docker containers, cloud VMs)."""
    for name in ("ULTRON_CLOUD", "OPENJARVIS_CLOUD"):
        if (os.environ.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}:
            return True
    return False


def default_healers(ctx: SelfHealContext) -> list[Healer]:
    """Healers in dependency order: API first, then HUD, then routing/public."""
    if _is_cloud_mode():
        # The platform (Docker restart policy, Render, systemd) is responsible
        # for reviving processes, and there is no local HUD, OmniRoute gateway
        # or Tailscale sidecar inside the container. Spawning desktop-side
        # children here would fight the platform instead of healing it.
        return []
    return [
        ServerHealer(ctx),
        HudHealer(ctx),
        OmniRouteHealer(ctx),
        PublicAccessHealer(ctx),
    ]


# ---------------------------------------------------------------------------
# Engine (runs healers, journals outcomes, exposes status)
# ---------------------------------------------------------------------------


class SelfHealEngine:
    """Runs all healers, applies fixes with cooldowns, journals every incident."""

    def __init__(
        self,
        healers: list[Healer] | None = None,
        *,
        ctx: SelfHealContext | None = None,
        journal_path: Path | None = None,
        state_path: Path | None = None,
    ):
        self.ctx = ctx or SelfHealContext()
        self.healers: list[Healer] = (
            list(healers) if healers is not None else default_healers(self.ctx)
        )
        self.journal_path = Path(journal_path or (self.ctx.home_dir / "selfheal.jsonl"))
        self.state_path = Path(state_path or (self.ctx.home_dir / "selfheal.json"))
        self._lock = threading.Lock()
        self._last_attempt: dict[str, float] = {}
        self._stats = {"runs": 0, "fixes": 0, "failures": 0}
        self._load_stats()

    # -- persistence -------------------------------------------------------
    def _load_stats(self) -> None:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            stats = state.get("stats") if isinstance(state, dict) else None
            if isinstance(stats, dict):
                for key in ("runs", "fixes", "failures"):
                    if type(stats.get(key)) is int:
                        self._stats[key] = stats[key]
        except (OSError, ValueError, TypeError):
            pass

    def _write_json_atomic(self, path: Path, payload: dict[str, Any]) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(payload, indent=1, default=str), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            pass

    def _append_journal(self, report: dict[str, Any]) -> None:
        try:
            self.journal_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if self.journal_path.stat().st_size > 2_000_000:
                    lines = self.journal_path.read_text(
                        encoding="utf-8", errors="replace"
                    ).splitlines()[-1000:]
                    self.journal_path.write_text(
                        "\n".join(lines) + "\n", encoding="utf-8"
                    )
            except OSError:
                pass
            with self.journal_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(report, default=str) + "\n")
        except OSError:
            pass

    def journal(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return the most recent incident records (newest last)."""
        try:
            lines = self.journal_path.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()
        except OSError:
            return []
        limit = max(1, int(limit))
        out: list[dict[str, Any]] = []
        for line in lines[-limit:]:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                out.append(item)
        return out

    def last_report(self) -> dict[str, Any]:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            return state if isinstance(state, dict) else {}
        except (OSError, ValueError):
            return {}

    # -- execution ---------------------------------------------------------
    def run_once(self, *, fix: bool = True) -> dict[str, Any]:
        with self._lock:
            started = time.time()
            results: list[dict[str, Any]] = []
            for healer in self.healers:
                t0 = time.perf_counter()
                try:
                    problem = healer.check()
                except Exception as exc:
                    problem = f"check failed: {exc}"
                if not problem:
                    results.append(
                        HealResult(
                            healer.name,
                            True,
                            duration_ms=int((time.perf_counter() - t0) * 1000),
                        ).as_dict()
                    )
                    continue

                repaired = False
                detail = "not attempted (status only)" if not fix else ""
                if fix:
                    cooldown = float(getattr(healer, "cooldown_s", 20.0))
                    now = time.monotonic()
                    last = self._last_attempt.get(healer.name, 0.0)
                    if now - last < cooldown:
                        detail = f"repair skipped (cooldown {cooldown:.0f}s)"
                    else:
                        self._last_attempt[healer.name] = now
                        try:
                            repaired, detail = healer.repair()
                        except Exception as exc:
                            repaired, detail = False, f"repair error: {exc}"
                        repaired = bool(repaired)
                results.append(
                    HealResult(
                        healer.name,
                        False,
                        problem=problem,
                        repaired=repaired,
                        detail=detail,
                        duration_ms=int((time.perf_counter() - t0) * 1000),
                    ).as_dict()
                )

            fixes_applied = [r["name"] for r in results if r["repaired"]]
            unresolved = [
                r["name"] for r in results if not r["healthy"] and not r["repaired"]
            ]
            self._stats["runs"] += 1
            self._stats["fixes"] += len(fixes_applied)
            self._stats["failures"] += len(unresolved)
            report: dict[str, Any] = {
                "timestamp": started,
                "time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(started)),
                "ok": not unresolved,
                "fix_mode": bool(fix),
                "results": results,
                "fixes_applied": fixes_applied,
                "unresolved": unresolved,
                "stats": dict(self._stats),
                "boot": self.ctx.boot_timing(),
            }
            if any(not r["healthy"] for r in results):
                self._append_journal(report)
            self._write_json_atomic(
                self.state_path, {"last_report": report, "stats": dict(self._stats)}
            )
            return report


def default_report() -> dict[str, Any]:
    """Return the last stored report without probing anything."""
    engine = SelfHealEngine()
    report = engine.last_report()
    if report:
        return report
    return {
        "ok": None,
        "time": "",
        "results": [],
        "fixes_applied": [],
        "unresolved": [],
        "stats": dict(engine._stats),
        "message": "selfheal has not run yet",
    }


_DEFAULT_ENGINE: SelfHealEngine | None = None
_DEFAULT_ENGINE_LOCK = threading.Lock()


def get_default_engine() -> SelfHealEngine:
    """Process-wide engine so cooldowns work across API/scheduler callers."""
    global _DEFAULT_ENGINE
    with _DEFAULT_ENGINE_LOCK:
        if _DEFAULT_ENGINE is None:
            _DEFAULT_ENGINE = SelfHealEngine()
        return _DEFAULT_ENGINE


# ---------------------------------------------------------------------------
# Watchdog loop
# ---------------------------------------------------------------------------


def watch_forever(
    engine: SelfHealEngine | None = None,
    stop_event: threading.Event | None = None,
    *,
    interval: float = 15.0,
    on_report: Callable[[dict[str, Any]], None] | None = None,
    initial_delay: float = 5.0,
) -> None:
    """Background loop: run selfheal every *interval* seconds until stopped."""
    engine = engine or get_default_engine()
    stop = stop_event or threading.Event()
    try:
        if stop.wait(max(0.0, initial_delay)):
            return
        while not stop.is_set():
            try:
                report = engine.run_once(fix=True)
                if on_report is not None and report.get("fixes_applied"):
                    on_report(report)
            except Exception:
                pass
            if stop.wait(interval):
                break
    except KeyboardInterrupt:
        return


__all__ = [
    "HealResult",
    "Healer",
    "SelfHealContext",
    "ServerHealer",
    "HudHealer",
    "OmniRouteHealer",
    "PublicAccessHealer",
    "default_healers",
    "SelfHealEngine",
    "default_report",
    "get_default_engine",
    "watch_forever",
]
