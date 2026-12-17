"""Tailscale-based remote access for ULTRON.

Everything stays bound to ``127.0.0.1``. ``tailscale serve`` puts the local
server on the user's private tailnet with Tailscale's own device authentication,
so there is no public port and no extra password to leak. Commands fail with a
clear message when Tailscale is not installed or not logged in.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import click
import httpx


def _echo(data: object) -> None:
    click.echo(json.dumps(data, indent=2, default=str))


def _tailscale() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    candidates = (
        Path(r"C:\Program Files\Tailscale\tailscale.exe"),
        Path(r"C:\Program Files (x86)\Tailscale\tailscale.exe"),
        Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"),
        Path("/usr/bin/tailscale"),
        Path("/usr/local/bin/tailscale"),
    )
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return None


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    binary = _tailscale()
    if binary is None:
        raise click.ClickException(
            "Tailscale is not installed. Install it from "
            "https://tailscale.com/download, sign in, then run this command again."
        )
    return subprocess.run(
        [binary, *args],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )


def _run_serve(*args: str) -> subprocess.CompletedProcess[str]:
    """Run ``tailscale serve`` without hanging on tailnet approval prompts.

    On a tailnet where Serve has not been enabled, Tailscale prints a login URL
    and then waits indefinitely. We stop after 20 seconds and return the output
    so the caller can show the link instead of appearing frozen.
    """
    binary = _tailscale()
    if binary is None:
        raise click.ClickException("Tailscale is not installed.")
    try:
        return subprocess.run(
            [binary, *args],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode(errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace")
        return subprocess.CompletedProcess(
            [binary, *args], returncode=124, stdout=stdout, stderr=stderr
        )


def _server_ok(port: int) -> bool:
    try:
        response = httpx.get(f"http://127.0.0.1:{port}/health", timeout=3)
        return response.status_code == 200
    except Exception:
        return False


@click.group()
def remote() -> None:
    """Expose ULTRON to your own devices through Tailscale (private tailnet)."""


@remote.command("status")
@click.option("--port", default=8000, show_default=True)
def status_cmd(port: int) -> None:
    """Show tailnet identity and whether ULTRON is reachable locally."""
    if _tailscale() is None:
        raise click.ClickException(
            "Tailscale is not installed. Install it from https://tailscale.com/download."
        )
    ip = _run("ip", "-4")
    state = _run("status", "--json")
    name = ""
    tailnet_ips: list[str] = []
    https_capable = False
    if state.returncode == 0 and state.stdout.strip():
        try:
            data = json.loads(state.stdout)
            self_node = data.get("Self", {})
            name = str(self_node.get("DNSName", "")).rstrip(".")
            tailnet_ips = [str(value) for value in self_node.get("TailscaleIPs") or []]
            caps = self_node.get("Capabilities") or []
            https_capable = any("https" in str(cap).lower() for cap in caps)
        except (json.JSONDecodeError, AttributeError, TypeError):
            pass
    _echo(
        {
            "installed": True,
            "logged_in": state.returncode == 0,
            "device": name,
            "tailnet_ip": (
                ip.stdout.strip().splitlines()[0]
                if ip.stdout.strip()
                else (tailnet_ips[0] if tailnet_ips else "")
            ),
            "tailnet_ips": tailnet_ips,
            "https_capable": https_capable,
            "server_local": _server_ok(port),
            "local_url": f"http://127.0.0.1:{port}",
            "next": "Run `ultron remote enable` to publish it to your tailnet.",
        }
    )


@remote.command("enable")
@click.option("--port", default=8000, show_default=True)
def enable_cmd(port: int) -> None:
    """Publish the local server to your tailnet with HTTPS and device auth."""
    if not _server_ok(port):
        raise click.ClickException(
            f"ULTRON is not answering on 127.0.0.1:{port}. Start it first "
            "with Start Ultron.cmd."
        )
    result = _run_serve("serve", "--bg", str(port))
    combined = f"{result.stdout}\n{result.stderr}"
    if result.returncode != 0:
        match = re.search(r"https://login\.tailscale\.com/\S+", combined)
        if match:
            raise click.ClickException(
                "Tailscale Serve is not enabled for your tailnet yet.\n"
                f"Open this link once in a browser, approve Serve, then run "
                f"`ultron remote enable` again:\n\n  {match.group(0)}\n"
            )
        detail = combined.strip() or "no output"
        raise click.ClickException(
            f"tailscale serve failed (exit {result.returncode}): {detail}"
        )
    status = _run("serve", "status")
    click.echo("Remote access enabled. Open ULTRON from any device in your tailnet:")
    click.echo(status.stdout.strip() or status.stderr.strip())
    click.echo(
        "\nOnly devices signed in to your Tailscale account can reach it. "
        "Run `ultron remote disable` to turn it off."
    )


@remote.command("public")
@click.option("--port", default=8000, show_default=True)
def public_cmd(port: int) -> None:
    """Make the passkey-protected server reachable from anywhere (Tailscale Funnel)."""
    if not _server_ok(port):
        raise click.ClickException(
            f"ULTRON is not answering on 127.0.0.1:{port}. Start it first "
            "with Start Ultron.cmd."
        )
    from ultron.server.passkey import is_passkey_configured

    if not is_passkey_configured():
        raise click.ClickException(
            "Set a passkey first so the public URL is protected:\n"
            "  uv run ultron auth set-passkey"
        )
    result = _run_serve("funnel", "--bg", str(port))
    combined = f"{result.stdout}\n{result.stderr}"
    if result.returncode != 0:
        match = re.search(r"https://login\.tailscale\.com/\S+", combined)
        if match:
            raise click.ClickException(
                "Tailscale Funnel is not enabled for your tailnet yet.\n"
                "Open this link once in a normal browser (not an in-app "
                "browser), approve Funnel, then run `ultron remote public` "
                f"again:\n\n  {match.group(0)}\n"
            )
        detail = combined.strip() or "no output"
        raise click.ClickException(
            f"tailscale funnel failed (exit {result.returncode}): {detail}"
        )
    status = _run("funnel", "status")
    if status.returncode != 0 or not status.stdout.strip():
        status = _run("serve", "status")
    click.echo("Public access enabled. Sign in with your passkey:")
    click.echo(status.stdout.strip() or status.stderr.strip())
    click.echo(
        "\nAnyone with the URL must enter your passkey to use ULTRON. "
        "Local access on this PC stays keyless. Run `ultron remote disable` "
        "to turn public access off."
    )


@remote.command("disable")
def disable_cmd() -> None:
    """Stop publishing ULTRON to the tailnet and the public internet."""
    result = _run("serve", "reset")
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise click.ClickException(f"tailscale serve reset failed: {detail}")
    click.echo("Remote access disabled. ULTRON is localhost-only again.")


__all__ = ["remote"]
