"""Permission hardening must not crash on filesystems without POSIX modes."""

from __future__ import annotations

import errno

import pytest

from ultron.security import file_utils


def test_secure_mkdir_tolerates_unsupported_chmod(tmp_path, monkeypatch):
    def deny(*args, **kwargs):
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(file_utils.os, "chmod", deny)
    target = tmp_path / "state"
    assert file_utils.secure_mkdir(target) == target
    assert target.is_dir()


def test_secure_write_text_tolerates_unsupported_chmod(tmp_path, monkeypatch):
    def deny(*args, **kwargs):
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(file_utils.os, "chmod", deny)
    if hasattr(file_utils.os, "fchmod"):
        monkeypatch.setattr(file_utils.os, "fchmod", deny)
    target = tmp_path / "passkey.json"
    file_utils.secure_write_text(target, '{"ok": true}')
    assert target.read_text(encoding="utf-8") == '{"ok": true}'


def test_secure_mkdir_still_raises_unexpected_errors(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(file_utils.os, "chmod", boom)
    with pytest.raises(OSError):
        file_utils.secure_mkdir(tmp_path / "broken")
