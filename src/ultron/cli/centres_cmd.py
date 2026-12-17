"""``ultron centres`` — inspect ULTRON's hybrid intelligence and knowledge centres.

These commands call the same Python modules the HTTP API uses, so they work
with the server running or stopped.
"""

from __future__ import annotations

import json

import click
from rich.console import Console
from rich.table import Table


def _echo(data: object) -> None:
    click.echo(json.dumps(data, indent=2, default=str))


@click.group(help="Hybrid intelligence, routing, devices and knowledge centres.")
def centres() -> None:
    """Top-level ``centres`` group."""


@centres.command("overview")
def overview() -> None:
    """Show providers, local engines and pending approvals."""
    from ultron.hybrid.providers import PROVIDERS
    from ultron.hybrid.store import HybridStore

    store = HybridStore()
    stats = store.provider_stats()
    console = Console()
    table = Table(title="ULTRON Centres")
    table.add_column("Provider")
    table.add_column("Local")
    table.add_column("Configured")
    table.add_column("Calls")
    table.add_column("Avg latency")
    for provider in PROVIDERS:
        row = stats.get(provider.id, {})
        table.add_row(
            provider.label,
            "yes" if provider.local else "no",
            "yes" if provider.configured() else "no",
            str(row.get("calls", 0)),
            f"{row.get('avg_latency_ms', 0.0)} ms",
        )
    console.print(table)


@centres.command("plan")
@click.argument("text")
@click.option(
    "--mode",
    default=None,
    help="force a mode (fast/reasoning/research/coding/private/autonomous)",
)
@click.option("--sensitive", is_flag=True, help="force local-only routing")
def plan(text: str, mode: str | None, sensitive: bool) -> None:
    """Show how ULTRON would route a request."""
    from ultron.hybrid.router import HybridRouter

    _echo(HybridRouter().plan(text, mode=mode, sensitive=sensitive))


@centres.command("providers")
def providers() -> None:
    """List providers with credentials and routing statistics."""
    from ultron.hybrid.router import HybridRouter

    _echo(HybridRouter().providers())


@centres.group("devices")
def devices() -> None:
    """Manage paired devices."""


@devices.command("list")
def devices_list() -> None:
    from ultron.hybrid.store import HybridStore

    _echo(HybridStore().list_devices())


@devices.command("register")
@click.argument("name")
@click.option("--kind", default="client", show_default=True)
def devices_register(name: str, kind: str) -> None:
    from ultron.hybrid.store import HybridStore

    device, token = HybridStore().register_device(name, kind)
    _echo({"device": device, "token": token, "note": "shown once — store it safely"})


@devices.command("revoke")
@click.argument("device_id")
def devices_revoke(device_id: str) -> None:
    from ultron.hybrid.store import HybridStore

    _echo({"revoked": HybridStore().revoke_device(device_id)})


@centres.command("osint")
@click.argument("target")
@click.option("--kind", default="auto", show_default=True)
def osint_cmd(target: str, kind: str) -> None:
    """Run an OSINT investigation (public sources only)."""
    from ultron.osint import InvestigationStore, OsintService

    store = InvestigationStore()
    result = OsintService(store=store).investigate(target, kind)
    _echo(result)
    if result.get("id"):
        click.echo(f"\nReport id: {result['id']}")


@centres.command("research")
@click.argument("query")
@click.option("--max-sources", default=8, show_default=True)
def research_cmd(query: str, max_sources: int) -> None:
    """Run deep research and save the report."""
    from ultron.research_engine import DeepResearchEngine, save_report

    result = DeepResearchEngine().run(query, max_sources=max_sources)
    path = save_report(result)
    click.echo(result.get("report_markdown", ""))
    click.echo(f"\nSaved: {path}")


@centres.command("vault-search")
@click.argument("query")
@click.option("--project", default=None)
def vault_search_cmd(query: str, project: str | None) -> None:
    """Search the Knowledge Vault."""
    from ultron.vault import KnowledgeVault

    _echo(KnowledgeVault().search(query, project=project))


@centres.command("remember")
@click.argument("text")
@click.option("--scope", default="user", show_default=True)
@click.option("--project", default=None)
def remember_cmd(text: str, scope: str, project: str | None) -> None:
    """Store a unified memory."""
    from ultron.memory.unified import UnifiedMemory

    _echo({"id": UnifiedMemory().remember(text, scope=scope, project=project)})


@centres.command("backup")
@click.option(
    "--to", "destination", default=None, help="destination folder or .zip path"
)
def backup_cmd(destination: str | None) -> None:
    """Back up databases and config (API keys are excluded)."""
    from ultron.hybrid.backup import create_backup

    _echo(create_backup(destination))


@centres.command("restore")
@click.argument("source", type=click.Path(exists=True, dir_okay=False))
@click.option("--overwrite", is_flag=True, help="replace existing files")
def restore_cmd(source: str, overwrite: bool) -> None:
    """Restore a backup zip (stop ULTRON before restoring)."""
    from ultron.hybrid.backup import restore_backup

    _echo(restore_backup(source, overwrite=overwrite))


__all__ = ["centres"]
