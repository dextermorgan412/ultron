"""``ultron selfheal`` -- auto-diagnose and repair ULTRON services.

Also available as ``ultron repair``. Runs the same engine the desktop tray
watchdog and ``POST /v1/ultron/selfheal/run`` use.
"""

from __future__ import annotations

import json
import sys
import threading

import click

from ultron.selfheal import SelfHealEngine, default_report, watch_forever


def _echo_report(report: dict, as_json: bool, *, plain: bool = False) -> None:
    if as_json:
        click.echo(json.dumps(report, indent=2, default=str))
        return
    results = report.get("results") or []
    fixes = report.get("fixes_applied") or []
    if plain:
        if not results:
            click.echo(report.get("message") or "No self-heal report yet. Run `ultron selfheal`.")
        return
    click.echo(
        f"ULTRON self-heal - {len(results)} checks, {len(fixes)} repaired"
        f" ({report.get('time') or 'now'})"
    )
    for item in results:
        if item.get("healthy"):
            tag, color, text = "OK", "green", "healthy"
        elif item.get("repaired"):
            tag, color = "FIXED", "cyan"
            text = item.get("detail") or item.get("problem", "")
        else:
            tag, color = "FAIL", "red"
            text = item.get("problem", "")
            if item.get("detail"):
                text = f"{text} -> {item['detail']}"
        click.secho(f"  [{tag:<5}] {item.get('name', '?'):<10} {text}", fg=color)
        if item.get("duration_ms", 0) >= 500:
            click.echo(f"          took {item['duration_ms']} ms")
    boot = report.get("boot") or {}
    if boot.get("total_seconds") is not None:
        click.echo(f"  last startup: {float(boot['total_seconds']):.2f}s (before bind)")
    stats = report.get("stats") or {}
    if stats:
        click.echo(
            "  totals: {runs} runs, {fixes} fixes, {failures} unresolved".format(
                runs=stats.get("runs", 0),
                fixes=stats.get("fixes", 0),
                failures=stats.get("failures", 0),
            )
        )


@click.group(invoke_without_command=True)
@click.option("--json", "as_json", is_flag=True, help="Output JSON.")
@click.pass_context
def selfheal(ctx: click.Context, as_json: bool) -> None:
    """Auto-diagnose and repair ULTRON (server, HUD, OmniRoute, public access).

    With no subcommand, runs all checks and applies fixes automatically.
    """
    ctx.ensure_object(dict)
    ctx.obj["as_json"] = as_json or bool(ctx.obj.get("as_json"))
    if ctx.invoked_subcommand is None:
        report = SelfHealEngine().run_once(fix=True)
        _echo_report(report, ctx.obj["as_json"])
        if not report.get("ok"):
            sys.exit(1)


@selfheal.command("run")
@click.option("--json", "as_json", is_flag=True, help="Output JSON.")
@click.option("--no-fix", is_flag=True, help="Only diagnose; do not repair.")
@click.pass_context
def run_cmd(ctx: click.Context, as_json: bool, no_fix: bool) -> None:
    """Run every check and repair what can be repaired."""
    report = SelfHealEngine().run_once(fix=not no_fix)
    _echo_report(report, as_json or bool((ctx.obj or {}).get("as_json")))
    if not report.get("ok"):
        sys.exit(1)


@selfheal.command("status")
@click.option("--json", "as_json", is_flag=True, help="Output JSON.")
@click.option("--live", is_flag=True, help="Probe services now (no repairs).")
@click.pass_context
def status_cmd(ctx: click.Context, as_json: bool, live: bool) -> None:
    """Show last self-heal report, or probe live with --live."""
    as_json = as_json or bool((ctx.obj or {}).get("as_json"))
    if live:
        report = SelfHealEngine().run_once(fix=False)
        _echo_report(report, as_json)
        return
    report = default_report()
    _echo_report(report, as_json, plain=True)


@selfheal.command("watch")
@click.option("--interval", default=15.0, show_default=True, type=float)
@click.option("--once", is_flag=True, help="Run a single pass and exit (for schedulers).")
@click.pass_context
def watch_cmd(ctx: click.Context, interval: float, once: bool) -> None:
    """Watch services continuously and repair them automatically."""
    engine = SelfHealEngine()
    as_json = bool((ctx.obj or {}).get("as_json"))
    if once:
        report = engine.run_once(fix=True)
        _echo_report(report, as_json)
        if not report.get("ok"):
            sys.exit(1)
        return
    stop = threading.Event()

    def _on_report(report: dict) -> None:
        if as_json:
            _echo_report(report, True)
        else:
            names = ", ".join(report.get("fixes_applied") or [])
            click.secho(f"self-heal repaired: {names}", fg="cyan")

    click.echo(f"Watching ULTRON every {interval:g}s (Ctrl+C to stop)...")
    try:
        watch_forever(engine, stop, interval=interval, on_report=_on_report)
    except KeyboardInterrupt:
        stop.set()
        click.echo("Stopped watching.")


@selfheal.command("journal")
@click.option("--limit", default=20, show_default=True, type=int)
@click.option("--json", "as_json", is_flag=True, help="Output JSON.")
@click.pass_context
def journal_cmd(ctx: click.Context, limit: int, as_json: bool) -> None:
    """Show recent self-heal incidents and repairs."""
    entries = SelfHealEngine().journal(limit=limit)
    as_json = as_json or bool((ctx.obj or {}).get("as_json"))
    if as_json:
        click.echo(json.dumps(entries, indent=2, default=str))
        return
    if not entries:
        click.echo("Self-heal journal is empty.")
        return
    for entry in entries:
        when = entry.get("time", "?")
        fixes = ", ".join(entry.get("fixes_applied") or []) or "none"
        unresolved = ", ".join(entry.get("unresolved") or []) or "none"
        click.echo(f"{when}  fixed=[{fixes}]  unresolved=[{unresolved}]")


__all__ = ["selfheal"]
