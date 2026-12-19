"""Command-line interface for Ultron (Click-based)."""

from __future__ import annotations

import importlib
import sys

import click

import ultron
from ultron.cli.scan_cmd import scan

# Command name -> "module:attribute". Each command module is imported only when
# that command (or --help's listener, or the command itself) is actually used.
# Previously every module was imported eagerly at CLI startup, so `ultron serve`
# paid ~10s for torch/transformers/openai pulled in by unrelated commands
# (digest -> agents -> tools -> faiss -> torch). Keep this mapping free of
# imports: it is the hot path for every CLI invocation.
_LAZY_COMMANDS: dict[str, str] = {
    "_bootstrap": "ultron.cli._bootstrap:bootstrap_cmd",
    "add": "ultron.cli.add_cmd:add",
    "agents": "ultron.cli.agent_cmd:agent",
    "ask": "ultron.cli.ask:ask",
    "auth": "ultron.cli.auth_cmd:auth",
    "bench": "ultron.cli.bench_cmd:bench",
    "channel": "ultron.cli.channel_cmd:channel",
    "channels": "ultron.cli.channels_cmd:channels",
    "chat": "ultron.cli.chat_cmd:chat",
    "compose": "ultron.cli.compose_cmd:compose",
    "config": "ultron.cli.config_cmd:config",
    "connect": "ultron.cli.connect_cmd:connect",
    "start": "ultron.cli.daemon_cmd:start",
    "stop": "ultron.cli.daemon_cmd:stop",
    "restart": "ultron.cli.daemon_cmd:restart",
    "status": "ultron.cli.daemon_cmd:status",
    "digest": "ultron.cli.digest_cmd:digest",
    "doctor": "ultron.cli.doctor_cmd:doctor",
    "eval": "ultron.cli.eval_cmd:eval_group",
    "feedback": "ultron.cli.feedback_cmd:feedback_group",
    "gateway": "ultron.cli.gateway_cmd:gateway",
    "gui": "ultron.cli.gui_cmd:gui",
    "host": "ultron.cli.host_cmd:host",
    "init": "ultron.cli.init_cmd:init",
    "memory": "ultron.cli.memory_cmd:memory",
    "mine": "ultron.cli.mine_cmd:mine",
    "model": "ultron.cli.model:model",
    "operators": "ultron.cli.operators_cmd:operators",
    "optimize": "ultron.cli.optimize_cmd:optimize_group",
    "pearl": "ultron.cli.pearl_cmd:pearl",
    "quickstart": "ultron.cli.quickstart_cmd:quickstart",
    "registry": "ultron.cli.registry_cmd:registry",
    "remote": "ultron.cli.remote_cmd:remote",
    "scheduler": "ultron.cli.scheduler_cmd:scheduler",
    "self-update": "ultron.cli.self_update_cmd:self_update",
    "serve": "ultron.cli.serve:serve",
    "skill": "ultron.cli.skill_cmd:skill",
    "telemetry": "ultron.cli.telemetry_cmd:telemetry",
    "tool": "ultron.cli.tool_cmd:tool",
    "vault": "ultron.cli.vault_cmd:vault",
    "workflow": "ultron.cli.workflow_cmd:workflow",
    "centres": "ultron.cli.centres_cmd:centres",
    "deep-research-setup": "ultron.cli.deep_research_setup_cmd:deep_research_setup",
    "research": "ultron.cli.deep_research_setup_cmd:deep_research_setup",
    "tunnel": "ultron.cli.tunnel_cmd:tunnel",
    "selfheal": "ultron.cli.selfheal_cmd:selfheal",
    "repair": "ultron.cli.selfheal_cmd:selfheal",
}


# Short descriptions shown by ``ultron --help`` without importing each module.
_LAZY_HELP: dict[str, str] = {
    "_bootstrap": "Bootstrap first-run state.",
    "add": "Add a provider, model, or tool.",
    "agents": "Manage managed agents.",
    "ask": "Ask a single question and print the answer.",
    "auth": "Passkey login for public access (set, clear, status).",
    "bench": "Benchmark an engine or model.",
    "channel": "Manage a messaging channel.",
    "channels": "List and manage channels.",
    "chat": "Interactive chat in the terminal.",
    "compose": "Run a workflow described in YAML.",
    "config": "Inspect or edit ULTRON configuration.",
    "connect": "Connect accounts and credentials.",
    "start": "Start the ULTRON API daemon.",
    "stop": "Stop the ULTRON API daemon.",
    "restart": "Restart the ULTRON API daemon.",
    "status": "Show daemon status.",
    "digest": "Morning digest and briefing commands.",
    "doctor": "Diagnose engines, models, speech, and setup.",
    "eval": "Run evaluations.",
    "feedback": "Send or manage feedback.",
    "gateway": "Run the channel gateway.",
    "gui": "Start the graphical HUD and API.",
    "host": "Host an OpenAI-compatible endpoint.",
    "init": "Initialise configuration and models.",
    "memory": "Inspect and search ULTRON memory.",
    "mine": "Mine local data for insights.",
    "model": "List, pull, or switch models.",
    "operators": "Manage operators.",
    "optimize": "Optimise prompts and routing.",
    "pearl": "Pearl knowledge tools.",
    "quickstart": "Guided first-time setup.",
    "registry": "Inspect the capability registry.",
    "remote": "Tailscale remote and public access.",
    "scheduler": "Manage scheduled jobs.",
    "self-update": "Update ULTRON.",
    "serve": "Start the OpenAI-compatible API server.",
    "skill": "Manage skills.",
    "telemetry": "Inspect telemetry and usage.",
    "tool": "Run or list tools.",
    "vault": "Knowledge Vault commands.",
    "workflow": "Multi-step workflow commands.",
    "centres": "Advanced centres (OSINT, research, devices, security).",
    "deep-research-setup": "Set up deep research.",
    "research": "Set up deep research.",
    "tunnel": "Tunnel public access.",
    "selfheal": "Auto-diagnose and repair ULTRON services.",
    "repair": "Alias for selfheal (auto-repair services).",
}


class _LazyGroup(click.Group):
    """Click group whose subcommands are imported on first use."""

    def __init__(self, *args, lazy_commands: dict[str, str] | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self._lazy_commands: dict[str, str] = dict(lazy_commands or {})

    def get_command(self, ctx: click.Context, cmd_name: str):
        command = super().get_command(ctx, cmd_name)
        if command is not None:
            return command
        target = self._lazy_commands.get(cmd_name)
        if not target:
            return None
        module_name, attr = target.split(":", 1)
        try:
            module = importlib.import_module(module_name)
            command = getattr(module, attr)
        except Exception as exc:  # optional extras may not be installed
            raise click.ClickException(
                f"Command '{cmd_name}' is unavailable: {exc}"
            ) from exc
        self.add_command(command, cmd_name)
        return command

    def list_commands(self, ctx: click.Context) -> list[str]:
        names = set(super().list_commands(ctx)) | set(self._lazy_commands)
        return sorted(names)

    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        """List commands from static help text so ``--help`` stays instant."""
        rows: list[tuple[str, str]] = []
        for name in self.list_commands(ctx):
            target = self._lazy_commands.get(name)
            if target:
                if name.startswith("_"):
                    continue
                rows.append((name, _LAZY_HELP.get(name, "")))
                continue
            command = super().get_command(ctx, name)
            if command is None or getattr(command, "hidden", False):
                continue
            rows.append((name, command.get_short_help_str(limit=60)))
        if rows:
            with formatter.section("Commands"):
                formatter.write_dl(rows)


class _LazyCommandDict(dict):
    """``cli.commands`` facade: ``commands["serve"]`` loads on demand."""

    def __init__(self, group: "_LazyGroup"):
        super().__init__()
        self._group = group

    def __missing__(self, key: str):
        command = self._group.get_command(None, key)  # type: ignore[arg-type]
        if command is None:
            raise KeyError(key)
        return command


def _invoked_command(argv: list[str]) -> str:
    """Return the first positional CLI token after global flags."""
    for arg in argv:
        if arg.startswith("-"):
            continue
        return arg
    return ""


# A data-boundary scan must be able to diagnose an invalid OPENJARVIS_HOME.
# Importing the rest of the CLI eagerly would import core.config and resolve that
# path before the scan can turn the failure into a finding.
_DATA_BOUNDARY_BOOTSTRAP = (
    _invoked_command(sys.argv[1:]) == "scan" and "--data-boundaries" in sys.argv[1:]
)


def _should_skip_update_check(ctx: click.Context, argv: list[str]) -> bool:
    """Return true for commands whose diagnostics should remain local-only."""
    if "--research" in argv:
        return True
    return ctx.invoked_subcommand == "scan" and "--data-boundaries" in argv


@click.group(
    help="Ultron - modular AI assistant backend",
    invoke_without_command=True,
    cls=_LazyGroup,
    lazy_commands=_LAZY_COMMANDS,
)
@click.version_option(version=ultron.__version__, prog_name="ultron")
@click.option("--verbose", is_flag=True, default=False, help="Enable debug logging")
@click.option("--quiet", is_flag=True, default=False, help="Suppress non-error output")
@click.option(
    "--pick-model",
    "pick_model_bare",
    is_flag=True,
    default=False,
    help=(
        "Bare ``ultron``: force interactive model list "
        "(overrides ULTRON_SKIP_MODEL_PICK)."
    ),
)
@click.pass_context
def cli(ctx: click.Context, verbose: bool, quiet: bool, pick_model_bare: bool) -> None:
    """Top-level CLI group."""
    from ultron.cli.log_config import setup_logging

    ctx.ensure_object(dict)
    ctx.obj["verbose"] = verbose
    ctx.obj["quiet"] = quiet
    ctx.obj["pick_model_bare"] = pick_model_bare
    setup_logging(verbose=verbose, quiet=quiet)

    # Check for updates on interactive commands. The banner is noise in
    # demo recordings of ``ultron ask --research``, so skip it whenever
    # the research flag is in argv (cheap argv sniff — Click hasn't
    # parsed the subcommand's args yet at this point). Also skip
    # ``ultron scan --data-boundaries`` because it is intended to be a
    # local application-data diagnostic with no outbound calls.
    import sys

    skip_update_check = _should_skip_update_check(ctx, sys.argv[1:])
    if not quiet and ctx.invoked_subcommand and not skip_update_check:
        import threading

        from ultron.cli._version_check import check_for_updates

        # Run the PyPI version poll off the hot path: on a cache miss it does
        # a blocking urlopen (up to 3s) that otherwise delays every command,
        # notably `ultron serve` startup (#263). It's best-effort and never
        # raises, and the nudge prints to stderr, so a daemon thread is safe —
        # for long-lived commands (serve) it finishes; for short commands that
        # exit first, the check is simply skipped this run (same as a miss).
        threading.Thread(
            target=check_for_updates,
            args=(ctx.invoked_subcommand,),
            daemon=True,
        ).start()

    # First-run guard — routes bare `ultron` to chat or init.
    if ctx.invoked_subcommand is None:
        from ultron.cli._first_run import check_and_route

        check_and_route(ctx)


cli.commands = _LazyCommandDict(cli)
cli.add_command(scan, "scan")


def main() -> None:
    """Entry point registered as ``ultron`` console script."""
    import sys

    if sys.platform == "win32":
        for _stream in (sys.stdout, sys.stderr):
            if hasattr(_stream, "reconfigure"):
                try:
                    _stream.reconfigure(encoding="utf-8", errors="replace")
                except (AttributeError, OSError):
                    pass
    cli()


__all__ = ["cli", "main"]
