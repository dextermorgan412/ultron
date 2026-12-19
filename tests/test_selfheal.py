"""Tests for ULTRON self-heal (auto problem solving) + lazy CLI startup."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from click.testing import CliRunner

from ultron.selfheal import (
    Healer,
    HudHealer,
    PublicAccessHealer,
    SelfHealContext,
    SelfHealEngine,
    ServerHealer,
)

ROOT = Path(__file__).resolve().parents[1]


class FakeHealer(Healer):
    def __init__(
        self,
        name: str,
        problem: str | None = None,
        *,
        repaired: bool = True,
        detail: str = "fixed it",
        cooldown_s: float = 60.0,
    ):
        self.name = name
        self.problem = problem
        self.repaired = repaired
        self.detail = detail
        self.cooldown_s = cooldown_s
        self.repairs = 0

    def check(self):
        return self.problem

    def repair(self):
        self.repairs += 1
        if self.repaired:
            self.problem = None
        return self.repaired, self.detail


def _engine(tmp_path, healers):
    ctx = SelfHealContext(home_dir=tmp_path)
    return SelfHealEngine(
        healers=healers,
        ctx=ctx,
        journal_path=tmp_path / "selfheal.jsonl",
        state_path=tmp_path / "selfheal.json",
    )


def test_engine_all_healthy_writes_state_but_no_journal(tmp_path):
    engine = _engine(tmp_path, [FakeHealer("server"), FakeHealer("hud")])
    report = engine.run_once(fix=True)
    assert report["ok"] is True
    assert report["fixes_applied"] == []
    assert report["unresolved"] == []
    assert all(r["healthy"] for r in report["results"])
    assert not (tmp_path / "selfheal.jsonl").exists()
    assert json.loads((tmp_path / "selfheal.json").read_text())["last_report"]["ok"] is True
    assert engine.journal() == []


def test_engine_repairs_journals_and_summarises(tmp_path):
    engine = _engine(tmp_path, [FakeHealer("server", "API down")])
    report = engine.run_once(fix=True)
    assert report["ok"] is True
    assert report["fixes_applied"] == ["server"]
    result = report["results"][0]
    assert result["healthy"] is False and result["repaired"] is True
    assert result["problem"] == "API down"
    entries = engine.journal()
    assert len(entries) == 1
    assert entries[0]["fixes_applied"] == ["server"]
    assert engine.last_report()["last_report"]["ok"] is True


def test_engine_reports_unresolved_failure(tmp_path):
    engine = _engine(
        tmp_path, [FakeHealer("server", "still down", repaired=False, detail="port busy")]
    )
    report = engine.run_once(fix=True)
    assert report["ok"] is False
    assert report["fixes_applied"] == []
    assert report["unresolved"] == ["server"]
    assert report["results"][0]["detail"] == "port busy"


def test_engine_status_only_never_repairs(tmp_path):
    healer = FakeHealer("server", "API down")
    engine = _engine(tmp_path, [healer])
    report = engine.run_once(fix=False)
    assert report["ok"] is False
    assert healer.repairs == 0
    assert "not attempted" in report["results"][0]["detail"]


def test_engine_cooldown_prevents_repair_storm(tmp_path):
    healer = FakeHealer("server", "API down", repaired=True)
    engine = _engine(tmp_path, [healer])
    first = engine.run_once(fix=True)
    assert first["fixes_applied"] == ["server"]
    # Force the fake back into a problem state inside the cooldown window.
    healer.problem = "API down again"
    second = engine.run_once(fix=True)
    assert healer.repairs == 1
    assert second["results"][0]["repaired"] is False
    assert "cooldown" in second["results"][0]["detail"]


# -- ServerHealer -------------------------------------------------------------


class FakeServerCtx:
    def __init__(self, tmp_path, *, pid: int | None = None):
        self.home_dir = tmp_path
        self.boot_timeout_s = 0.2
        self.spawned: list[list[str]] = []
        self.terminated: list[int] = []
        self.healthy = False
        self._pid = pid

    def api_port(self):
        return 8000

    def server_healthy(self, port=None):
        return self.healthy

    def server_pid(self):
        return self._pid

    def pid_alive(self, pid):
        return self._pid is not None and pid == self._pid

    def looks_like_ultron_server(self, pid):
        return True

    def wait_for(self, predicate, timeout, interval=0.05):
        self.last_wait_timeout = timeout
        return bool(predicate())

    def terminate_pid(self, pid, timeout=4.0):
        self.terminated.append(pid)
        self._pid = None

    def port_open(self, port, host="127.0.0.1", timeout=0.4):
        return False

    def free_api_port(self):
        return 8000

    def ultron_argv(self):
        return ["ultron"]

    def spawn(self, argv, *, log_path, cwd=None):
        self.spawned.append(list(argv))
        self.healthy = True
        return object()


def test_server_healer_starts_server_when_down(tmp_path):
    ctx = FakeServerCtx(tmp_path)
    healer = ServerHealer(ctx)
    assert healer.check() is not None
    repaired, detail = healer.repair()
    assert repaired is True
    assert "started server" in detail
    assert ctx.spawned == [["ultron", "serve", "--host", "127.0.0.1", "--port", "8000"]]
    assert healer.check() is None


def test_server_healer_restarts_wedged_server(tmp_path):
    ctx = FakeServerCtx(tmp_path, pid=4242)
    healer = ServerHealer(ctx)
    repaired, detail = healer.repair()
    assert repaired is True
    assert "restarted wedged server pid 4242" in detail
    assert ctx.terminated == [4242]
    assert len(ctx.spawned) == 1


# -- HudHealer ----------------------------------------------------------------


class FakeHudCtx(FakeServerCtx):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.hud_up = False
        self.server_up = True

    def hud_healthy(self, port=None):
        return self.hud_up

    def hud_port(self):
        return 5173

    def free_hud_port(self):
        return 5173

    def server_healthy(self, port=None):
        return self.server_up

    def spawn(self, argv, *, log_path, cwd=None):
        self.spawned.append(list(argv))
        if "gui" in argv:
            self.hud_up = True
        return object()


def test_hud_healer_restarts_hud_without_server(tmp_path):
    ctx = FakeHudCtx(tmp_path)
    healer = HudHealer(ctx)
    assert healer.check() is not None
    repaired, detail = healer.repair()
    assert repaired is True
    assert "started HUD" in detail
    argv = ctx.spawned[0]
    assert argv[:2] == ["ultron", "gui"]
    assert "--no-server" in argv
    assert healer.check() is None


# -- PublicAccessHealer -------------------------------------------------------


class FakeTailscale:
    def __init__(self, *, funnel_on=True, mapped=8000):
        self.funnel_on = funnel_on
        self.mapped = mapped
        self.calls: list[list[str]] = []

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        args = list(argv[1:])
        if args[:2] == ["funnel", "status"]:
            text = (
                f"Funnel on:\n|-- / proxy http://127.0.0.1:{self.mapped}\n"
                if self.funnel_on
                else "No serve config"
            )
            return SimpleNamespace(returncode=0, stdout=text, stderr="")
        if args[:2] in (["funnel", "reset"], ["serve", "reset"]):
            self.funnel_on = False
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if args[:2] == ["funnel", "--bg"]:
            self.funnel_on = True
            self.mapped = int(args[2])
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")


def _public_ctx(tmp_path, *, api_port=8000, server_up=True):
    ctx = SelfHealContext(home_dir=tmp_path)
    ctx.api_port = lambda: api_port  # type: ignore[method-assign]
    ctx.server_healthy = lambda port=None: server_up  # type: ignore[method-assign]
    return ctx


def test_public_healer_disables_funnel_without_passkey(tmp_path):
    tailscale = FakeTailscale(funnel_on=True, mapped=8000)
    ctx = _public_ctx(tmp_path)
    healer = PublicAccessHealer(
        ctx,
        tailscale_finder=lambda: "tailscale",
        passkey_checker=lambda: False,
        runner=tailscale,
    )
    problem = healer.check()
    assert problem and "passkey" in problem
    repaired, detail = healer.repair()
    assert repaired is True
    assert "disabled public access" in detail
    assert tailscale.funnel_on is False
    assert healer.check() is None


def test_public_healer_healthy_when_matching_port_and_passkey(tmp_path):
    tailscale = FakeTailscale(funnel_on=True, mapped=8000)
    healer = PublicAccessHealer(
        _public_ctx(tmp_path),
        tailscale_finder=lambda: "tailscale",
        passkey_checker=lambda: True,
        runner=tailscale,
    )
    assert healer.check() is None


def test_public_healer_repairs_wrong_port(tmp_path):
    tailscale = FakeTailscale(funnel_on=True, mapped=8000)
    healer = PublicAccessHealer(
        _public_ctx(tmp_path, api_port=8100),
        tailscale_finder=lambda: "tailscale",
        passkey_checker=lambda: True,
        runner=tailscale,
    )
    problem = healer.check()
    assert problem and "8000" in problem and "8100" in problem
    repaired, detail = healer.repair()
    assert repaired is True
    assert "restored to port 8100" in detail
    assert tailscale.mapped == 8100
    assert healer.check() is None


def test_public_healer_noop_when_funnel_off_or_tailscale_missing(tmp_path):
    tailscale = FakeTailscale(funnel_on=False)
    healer = PublicAccessHealer(
        _public_ctx(tmp_path),
        tailscale_finder=lambda: "tailscale",
        passkey_checker=lambda: False,
        runner=tailscale,
    )
    assert healer.check() is None

    missing = PublicAccessHealer(
        _public_ctx(tmp_path),
        tailscale_finder=lambda: None,
        passkey_checker=lambda: False,
        runner=tailscale,
    )
    assert missing.check() is None


# -- CLI + lazy startup -------------------------------------------------------


def test_selfheal_cli_json_and_exit_codes(monkeypatch):
    from ultron.cli.selfheal_cmd import selfheal

    class FakeEngine:
        report = {"ok": True, "time": "now", "results": [], "fixes_applied": [], "stats": {}}

        def run_once(self, fix=True):
            return dict(self.report)

    monkeypatch.setattr("ultron.cli.selfheal_cmd.SelfHealEngine", FakeEngine)
    ok = CliRunner().invoke(selfheal, ["--json"])
    assert ok.exit_code == 0
    assert json.loads(ok.output)["ok"] is True

    FakeEngine.report = {"ok": False, "time": "now", "results": [], "fixes_applied": [], "unresolved": ["server"], "stats": {}}
    bad = CliRunner().invoke(selfheal, ["--json"])
    assert bad.exit_code == 1


def test_default_healers_empty_in_cloud_mode(monkeypatch, tmp_path):
    from ultron.selfheal import default_healers

    monkeypatch.setenv("ULTRON_CLOUD", "1")
    assert default_healers(SelfHealContext(home_dir=tmp_path)) == []
    monkeypatch.delenv("ULTRON_CLOUD")
    names = [h.name for h in default_healers(SelfHealContext(home_dir=tmp_path))]
    assert names == ["server", "hud", "omniroute", "public"]


def test_cli_import_is_lazy_no_torch_or_serve():
    code = (
        "import sys, ultron.cli;"
        "print(int('ultron.cli.serve' in sys.modules),"
        "int('torch' in sys.modules),"
        "int('ultron.speech' in sys.modules))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=90,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "0 0 0"


def test_cli_commands_getitem_resolves_lazily():
    from ultron.cli import cli

    assert "serve" in cli.list_commands(None)  # type: ignore[arg-type]
    assert "selfheal" in cli.list_commands(None)  # type: ignore[arg-type]
    command = cli.commands["init"]
    assert command.name == "init"
