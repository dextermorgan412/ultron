"""CLI commands for API key management."""

from __future__ import annotations

import os
import re
import stat

import click

from ultron.core.config import (
    DEFAULT_CONFIG_DIR,
    DEFAULT_CONFIG_PATH,
)
from ultron.server.auth_middleware import generate_api_key


@click.group("auth")
def auth() -> None:
    """Manage API authentication keys."""


@auth.command("create-key")
def create_key() -> None:
    """Generate a new API key and store it in config."""
    key = generate_api_key()
    config_path = DEFAULT_CONFIG_PATH

    # Ensure config directory exists
    DEFAULT_CONFIG_DIR.mkdir(parents=True, exist_ok=True)

    # Read existing config or start fresh
    if config_path.exists():
        content = config_path.read_text(encoding="utf-8")
    else:
        content = ""

    # Update or add [server.auth] section
    if "[server.auth]" in content:
        content = re.sub(
            r'(api_key\s*=\s*)"[^"]*"',
            f'\\1"{key}"',
            content,
        )
    else:
        content += f'\n[server.auth]\napi_key = "{key}"\n'

    config_path.write_text(content, encoding="utf-8")
    os.chmod(config_path, stat.S_IRUSR | stat.S_IWUSR)  # 0600

    click.echo(f"API key generated: {key}")
    click.echo(f"Stored in: {config_path}")
    click.echo("File permissions set to 0600 (user-only read/write).")


@auth.command("revoke-key")
def revoke_key() -> None:
    """Revoke the current API key."""
    config_path = DEFAULT_CONFIG_PATH
    if not config_path.exists():
        click.echo("No config file found.")
        return

    content = config_path.read_text(encoding="utf-8")
    if "api_key" not in content:
        click.echo("No API key found in config.")
        return

    content = re.sub(r'api_key\s*=\s*"[^"]*"', 'api_key = ""', content)
    config_path.write_text(content, encoding="utf-8")
    click.echo("API key revoked.")


@auth.command("set-passkey")
@click.option(
    "--passphrase",
    default=None,
    help="Passkey value. Omit to be prompted securely (recommended).",
)
def set_passkey_cmd(passphrase: str | None) -> None:
    """Set the passkey required to log in from remote/public devices."""
    from ultron.server.passkey import set_passkey

    if passphrase is None:
        passphrase = click.prompt(
            "New ULTRON passkey (min 8 characters)",
            hide_input=True,
            confirmation_prompt=True,
        )
    try:
        set_passkey(passphrase)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("Passkey set. Remote visitors must enter it to unlock ULTRON.")
    click.echo("All previously signed-in devices have been logged out.")


@auth.command("clear-passkey")
def clear_passkey_cmd() -> None:
    """Remove the passkey (disables the remote login gate)."""
    from ultron.server.passkey import clear_passkey

    if clear_passkey():
        click.echo("Passkey removed.")
    else:
        click.echo("No passkey was configured.")


@auth.command("passkey-status")
def passkey_status_cmd() -> None:
    """Show whether a remote login passkey is configured."""
    from ultron.server.passkey import is_passkey_configured, passkey_path

    if is_passkey_configured():
        click.echo(f"Passkey is set ({passkey_path()}).")
    else:
        click.echo("No passkey is set. Remote access is disabled by the gate.")
