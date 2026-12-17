"""Local backup of ULTRON's databases and configuration.

Writes a single zip containing the SQLite stores and ``config.toml``. Credential
files (``cloud-keys.env``, ``credentials.toml``) and API keys are deliberately
excluded so a backup can be copied to another machine safely.
"""

from __future__ import annotations

import json
import shutil
import time
import zipfile
from pathlib import Path

from ultron.core.paths import get_config_dir

_BACKUP_FILES = (
    "config.toml",
    "ultron.db",
    "knowledge.db",
    "knowledge_vault.db",
    "memory.db",
    "ultron_memory.db",
    "hybrid.db",
    "osint.db",
    "scheduler.db",
)


def create_backup(destination: str | Path | None = None) -> dict:
    """Create a timestamped zip and return ``{path, files, created_at}``."""
    config_dir = get_config_dir()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if destination is None:
        backup_dir = config_dir / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        path = backup_dir / f"ultron-backup-{stamp}.zip"
    else:
        path = Path(destination)
        if path.suffix.lower() != ".zip":
            path = path / f"ultron-backup-{stamp}.zip"
        path.parent.mkdir(parents=True, exist_ok=True)

    included: list[str] = []
    skipped: list[str] = []
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in _BACKUP_FILES:
            source = config_dir / name
            if not source.exists():
                skipped.append(name)
                continue
            archive.write(source, arcname=name)
            included.append(name)
        archive.writestr(
            "manifest.json",
            json.dumps(
                {
                    "app": "ULTRON",
                    "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "files": included,
                    "excluded_secrets": ["cloud-keys.env", "credentials.toml"],
                },
                indent=2,
            ),
        )
    return {
        "path": str(path),
        "files": included,
        "skipped": skipped,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def restore_backup(source: str | Path, *, overwrite: bool = False) -> dict:
    """Restore a backup zip created by :func:`create_backup`.

    Only known database/config filenames are extracted and every entry must be
    a bare filename (no directories), which prevents zip-slip. Existing files
    are left untouched unless ``overwrite=True``; stop ULTRON before restoring
    so SQLite files are not in use.
    """
    path = Path(source)
    if not path.exists():
        raise FileNotFoundError(f"Backup not found: {path}")
    config_dir = get_config_dir()
    restored: list[str] = []
    skipped: list[str] = []
    with zipfile.ZipFile(path) as archive:
        for member in archive.infolist():
            name = member.filename
            if (
                "/" in name
                or "\\" in name
                or name not in _BACKUP_FILES
                or member.is_dir()
            ):
                skipped.append(name)
                continue
            target = config_dir / name
            if target.exists() and not overwrite:
                skipped.append(name)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            restored.append(name)
    return {
        "path": str(path),
        "restored": restored,
        "skipped": skipped,
        "overwrite": overwrite,
    }


__all__ = ["create_backup", "restore_backup"]
