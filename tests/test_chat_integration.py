"""Tests for chat integration: MCP merge, context retrieval and backups."""

from __future__ import annotations

import json
import time
import zipfile

from ultron.core.config import resolve_mcp_servers
from ultron.hybrid.backup import create_backup
from ultron.integration.context import retrieve_context


def test_context_is_empty_for_empty_query() -> None:
    assert retrieve_context("") == ""
    assert retrieve_context("   ") == ""


def test_mcp_servers_from_plugins_json_are_merged(tmp_path) -> None:
    (tmp_path / "plugins.json").write_text(
        json.dumps(
            {
                "plugins": {"mcp:Remote": True},
                "mcp_servers": [
                    {"name": "Remote", "command": "npx", "args": ["-y", "demo"]}
                ],
            }
        ),
        encoding="utf-8",
    )
    servers = resolve_mcp_servers("[]", tmp_path)
    assert [s["name"] for s in servers] == ["Remote"]


def test_disabled_mcp_server_is_skipped(tmp_path) -> None:
    (tmp_path / "plugins.json").write_text(
        json.dumps(
            {"plugins": {"mcp:Remote": False}, "mcp_servers": [{"name": "Remote"}]}
        ),
        encoding="utf-8",
    )
    assert resolve_mcp_servers("[]", tmp_path) == []


def test_existing_config_server_can_be_disabled(tmp_path) -> None:
    (tmp_path / "plugins.json").write_text(
        json.dumps({"plugins": {"mcp:Local": False}, "mcp_servers": []}),
        encoding="utf-8",
    )
    raw = json.dumps([{"name": "Local", "command": "demo"}])
    assert resolve_mcp_servers(raw, tmp_path) == []


def test_malformed_plugins_json_keeps_config_servers(tmp_path) -> None:
    (tmp_path / "plugins.json").write_text("{not json", encoding="utf-8")
    raw = json.dumps([{"name": "Local", "command": "demo"}])
    assert [s["name"] for s in resolve_mcp_servers(raw, tmp_path)] == ["Local"]


def test_backup_includes_config_and_excludes_keys(tmp_path) -> None:
    (tmp_path / "config.toml").write_text("engine = 'ollama'\n", encoding="utf-8")
    (tmp_path / "ultron.db").write_bytes(b"sqlite")
    (tmp_path / "cloud-keys.env").write_text("SECRET=x\n", encoding="utf-8")
    (tmp_path / "credentials.toml").write_text("[a]\nkey='x'\n", encoding="utf-8")

    import ultron.hybrid.backup as backup_mod

    original = backup_mod.get_config_dir
    backup_mod.get_config_dir = lambda: tmp_path
    try:
        result = create_backup(tmp_path / "out")
    finally:
        backup_mod.get_config_dir = original

    with zipfile.ZipFile(result["path"]) as archive:
        names = set(archive.namelist())
    assert {"config.toml", "ultron.db", "manifest.json"} <= names
    assert "cloud-keys.env" not in names
    assert "credentials.toml" not in names


def test_restore_backup_round_trips_known_files(tmp_path) -> None:
    import ultron.hybrid.backup as backup_mod
    from ultron.hybrid.backup import restore_backup

    (tmp_path / "config.toml").write_text("engine = 'ollama'\n", encoding="utf-8")
    (tmp_path / "ultron.db").write_bytes(b"original")
    original = backup_mod.get_config_dir
    backup_mod.get_config_dir = lambda: tmp_path
    try:
        created = create_backup(tmp_path / "backups")
        (tmp_path / "ultron.db").write_bytes(b"changed")
        result = restore_backup(created["path"], overwrite=True)
    finally:
        backup_mod.get_config_dir = original

    assert set(result["restored"]) == {"config.toml", "ultron.db"}
    assert (tmp_path / "ultron.db").read_bytes() == b"original"


def test_restore_refuses_zip_slip_entry(tmp_path) -> None:
    import ultron.hybrid.backup as backup_mod
    from ultron.hybrid.backup import restore_backup

    archive = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../outside.db", b"nope")
        zf.writestr("ultron.db", b"ok")
    original = backup_mod.get_config_dir
    backup_mod.get_config_dir = lambda: tmp_path
    try:
        result = restore_backup(archive, overwrite=True)
    finally:
        backup_mod.get_config_dir = original
    assert result["restored"] == ["ultron.db"]
    assert not (tmp_path.parent / "outside.db").exists()


def test_scheduler_executes_a_due_task(tmp_path) -> None:
    from ultron.scheduler.scheduler import TaskScheduler
    from ultron.scheduler.store import SchedulerStore

    class FakeSystem:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def ask(self, prompt: str, **kwargs) -> str:
            self.calls.append(prompt)
            return "done"

    store = SchedulerStore(tmp_path / "scheduler.db")
    system = FakeSystem()
    scheduler = TaskScheduler(store, system, poll_interval=1)
    task = scheduler.create_task("ping", "once", "2000-01-01T00:00:00+00:00")
    scheduler.start()
    try:
        deadline = time.time() + 10
        while time.time() < deadline and not store.get_run_logs(task.id):
            time.sleep(0.2)
    finally:
        scheduler.stop()
    logs = store.get_run_logs(task.id)
    store.close()

    assert logs and logs[0]["success"] == 1
    assert system.calls == ["ping"]


def test_direct_targets_respect_local_only(monkeypatch) -> None:
    from ultron.server import ultron_brain

    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("ULTRON_LOCAL_ONLY", "1")
    assert ultron_brain._direct_targets() == []

    monkeypatch.setenv("ULTRON_LOCAL_ONLY", "0")
    monkeypatch.setattr(ultron_brain, "_local_only", lambda: False)
    names = [t["name"] for t in ultron_brain._direct_targets()]
    assert names == ["Groq", "Gemini"]
    assert all(t["url"].startswith("https://") for t in ultron_brain._direct_targets())


class _FakeStreamResponse:
    """Minimal httpx streaming response for the direct SSE parser."""

    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    def __enter__(self) -> "_FakeStreamResponse":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def raise_for_status(self) -> None:
        return None

    def iter_lines(self):
        return iter(self._lines)


def _sse_deltas(*deltas: dict) -> list[str]:
    lines = ["data: " + json.dumps({"choices": [{"delta": delta}]}) for delta in deltas]
    lines.append("data: [DONE]")
    return lines


def _drain(gen) -> tuple[str, dict | None]:
    text, message = [], None
    while True:
        try:
            text.append(next(gen))
        except StopIteration as stop:
            message = stop.value
            break
    return "".join(text), message


def test_direct_stream_yields_text_and_accumulates_message(monkeypatch) -> None:
    from ultron.server import ultron_brain

    monkeypatch.setattr(ultron_brain, "_local_only", lambda: False)
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    captured: dict = {}

    def fake_stream(method, url, **kwargs):
        captured.update(kwargs)
        return _FakeStreamResponse(_sse_deltas({"content": "Hel"}, {"content": "lo"}))

    monkeypatch.setattr(ultron_brain.httpx, "stream", fake_stream)

    text, message = _drain(
        ultron_brain._direct_stream([{"role": "user", "content": "hi"}])
    )
    assert text == "Hello"
    assert message is not None
    assert message["content"] == "Hello"
    assert message["role"] == "assistant"
    assert captured["json"]["stream"] is True
    assert captured["json"]["model"] == "openai/gpt-oss-20b"
    # Voice replies must not burn ~20 s on hidden reasoning by default.
    assert captured["json"]["reasoning_effort"] == "low"


def test_direct_stream_accumulates_tool_call_fragments(monkeypatch) -> None:
    from ultron.server import ultron_brain

    monkeypatch.setattr(ultron_brain, "_local_only", lambda: False)
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    lines = [
        "data: "
        + json.dumps(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_1",
                                    "function": {
                                        "name": "web_search",
                                        "arguments": '{"query":',
                                    },
                                }
                            ]
                        }
                    }
                ]
            }
        ),
        "data: "
        + json.dumps(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {"index": 0, "function": {"arguments": '"news"}'}}
                            ]
                        }
                    }
                ]
            }
        ),
        "data: [DONE]",
    ]
    monkeypatch.setattr(
        ultron_brain.httpx,
        "stream",
        lambda *a, **kw: _FakeStreamResponse(lines),
    )

    text, message = _drain(
        ultron_brain._direct_stream([{"role": "user", "content": "hi"}])
    )
    assert text == ""
    assert message is not None
    calls = message["tool_calls"]
    assert calls and calls[0]["id"] == "call_1"
    assert calls[0]["function"]["name"] == "web_search"
    assert json.loads(calls[0]["function"]["arguments"]) == {"query": "news"}


def test_chat_stream_falls_back_to_direct_provider(monkeypatch) -> None:
    from ultron.server import ultron_brain

    monkeypatch.setattr(ultron_brain, "_local_only", lambda: False)
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr(ultron_brain, "_omniroute_ready", lambda: True)
    monkeypatch.setattr(ultron_brain, "_omniroute_failed", lambda: None)

    def fake_stream(method, url, **kwargs):
        if "20128" in url:
            raise ConnectionError("gateway down")
        return _FakeStreamResponse(_sse_deltas({"content": "Fallback works"}))

    monkeypatch.setattr(ultron_brain.httpx, "stream", fake_stream)

    text, message = _drain(
        ultron_brain._chat_stream([{"role": "user", "content": "hi"}])
    )
    assert text == "Fallback works"
    assert message is not None
    assert message["content"] == "Fallback works"


def test_omniroute_failure_sets_cooldown() -> None:
    from ultron.server import ultron_brain

    original = ultron_brain._OMNI_DOWN_UNTIL
    try:
        ultron_brain._OMNI_DOWN_UNTIL = 0.0
        assert ultron_brain._omniroute_ready()
        ultron_brain._omniroute_failed()
        assert not ultron_brain._omniroute_ready()
    finally:
        ultron_brain._OMNI_DOWN_UNTIL = original


def test_omniroute_client_error_keeps_gateway_warm() -> None:
    from ultron.server import ultron_brain

    class _ClientError(Exception):
        response = type("R", (), {"status_code": 429})()

    original = ultron_brain._OMNI_DOWN_UNTIL
    try:
        ultron_brain._OMNI_DOWN_UNTIL = 0.0
        ultron_brain._note_omniroute_failure(_ClientError())
        assert ultron_brain._omniroute_ready()
    finally:
        ultron_brain._OMNI_DOWN_UNTIL = original


def test_local_only_chat_never_touches_cloud(monkeypatch) -> None:
    from ultron.server import ultron_brain

    monkeypatch.setattr(ultron_brain, "_local_only", lambda: True)
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")

    def explode(*args, **kwargs):
        raise AssertionError("local-only chat must not call a cloud provider")

    monkeypatch.setattr(ultron_brain.httpx, "stream", explode)
    monkeypatch.setattr(
        ultron_brain,
        "_local",
        lambda messages: {"role": "assistant", "content": "local only"},
    )

    text, message = _drain(
        ultron_brain._chat_stream([{"role": "user", "content": "hi"}])
    )
    assert text == "local only"
    assert message is not None and message["content"] == "local only"
