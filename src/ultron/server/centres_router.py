"""ULTRON Centres API: mission control, hybrid routing, OSINT, research,
plugin/MCP centre, knowledge vault, automation, unified memory, security and
device sync.

All routes live under ``/v1`` so the existing auth middleware, CORS rules and
localhost-only brain guard apply. Remote failures are reported as errors, never
faked.
"""

from __future__ import annotations

import asyncio
import json
import platform
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from ultron.core.paths import get_config_dir

router = APIRouter()

_state: dict[str, Any] = {}


# ---------------------------------------------------------------------------
# Lazy singletons
# ---------------------------------------------------------------------------


def _hybrid_store():
    if "hybrid_store" not in _state:
        from ultron.hybrid.store import HybridStore

        _state["hybrid_store"] = HybridStore()
    return _state["hybrid_store"]


def _hybrid_router():
    if "hybrid_router" not in _state:
        from ultron.hybrid.router import HybridRouter

        _state["hybrid_router"] = HybridRouter(store=_hybrid_store())
    return _state["hybrid_router"]


def _vault():
    if "vault" not in _state:
        from ultron.vault import KnowledgeVault

        _state["vault"] = KnowledgeVault()
    return _state["vault"]


def _memory():
    if "memory" not in _state:
        from ultron.memory.unified import UnifiedMemory

        _state["memory"] = UnifiedMemory()
    return _state["memory"]


def _osint_store():
    if "osint_store" not in _state:
        from ultron.osint import InvestigationStore

        _state["osint_store"] = InvestigationStore()
    return _state["osint_store"]


def _osint():
    if "osint" not in _state:
        from ultron.osint import OsintService

        _state["osint"] = OsintService(
            firecrawl_api_key=_env("FIRECRAWL_API_KEY"),
            github_token=_env("GITHUB_TOKEN"),
            nvd_api_key=_env("NVD_API_KEY"),
            store=_osint_store(),
        )
    return _state["osint"]


def _env(name: str) -> str | None:
    import os

    value = (os.environ.get(name) or "").strip()
    return value or None


def _plugins_path() -> Path:
    return get_config_dir() / "plugins.json"


def _plugin_state() -> dict:
    path = _plugins_path()
    if not path.exists():
        return {"plugins": {}, "mcp_servers": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"plugins": {}, "mcp_servers": []}
    data.setdefault("plugins", {})
    data.setdefault("mcp_servers", [])
    return data


def _save_plugin_state(data: dict) -> None:
    path = _plugins_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _config_mcp_servers() -> list[dict]:
    try:
        from ultron.core.config import load_config, resolve_mcp_servers

        cfg = load_config()
        servers = resolve_mcp_servers(cfg.tools.mcp.servers, get_config_dir())
        return list(servers or [])
    except Exception:
        return []


def _iso(ts: float | None) -> str | None:
    return None if not ts else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


# ---------------------------------------------------------------------------
# Overview / status
# ---------------------------------------------------------------------------


async def _reachable(url: str) -> bool | None:
    try:
        async with httpx.AsyncClient(timeout=1.5) as client:
            resp = await client.get(url)
            return resp.status_code < 500
    except Exception:
        return None


@router.get("/v1/hybrid/status")
async def hybrid_status() -> dict:
    from ultron.core.config import load_config

    try:
        cfg = load_config()
        model = cfg.intelligence.default_model
        engine = cfg.engine.default
    except Exception:
        model, engine = "", ""
    omniroute, ollama = await asyncio.gather(
        _reachable("http://127.0.0.1:20128/"),
        _reachable("http://127.0.0.1:11434/api/tags"),
    )
    ollama_models: list[str] = []
    try:
        async with httpx.AsyncClient(timeout=1.5) as client:
            resp = await client.get("http://127.0.0.1:11434/api/tags")
            if resp.status_code == 200:
                ollama_models = [
                    m.get("name", "") for m in resp.json().get("models", [])
                ]
    except Exception:
        pass
    return {
        "cloud_core": {
            "role": "always-on backend",
            "available": True,
            "note": (
                "Runs wherever the ULTRON server runs; deploy it to a VPS for "
                "always-on access."
            ),
        },
        "windows_node": {
            "platform": platform.system(),
            "role": "local desktop capabilities",
            "available": platform.system() == "Windows",
        },
        "selected": {"engine": engine, "model": model},
        "omniroute": {"reachable": omniroute},
        "ollama": {"reachable": ollama, "models": ollama_models},
        "local_only": _hybrid_router().local_only(),
    }


@router.get("/v1/centres/overview")
async def centres_overview() -> dict:
    from ultron.server import ultron_safety

    approvals = 0
    try:
        from ultron.server.approval_routes import _get_store

        approvals = len(_get_store().list_pending())
    except Exception:
        pass
    reminders = 0
    try:
        conn = ultron_safety.db()
        row = conn.execute("SELECT COUNT(*) FROM reminders WHERE done=0").fetchone()
        reminders = int(row[0]) if row else 0
    except Exception:
        pass
    tasks = 0
    try:
        from ultron.scheduler.store import SchedulerStore

        tasks = len(SchedulerStore(get_config_dir() / "scheduler.db").list_tasks())
    except Exception:
        pass
    status = await hybrid_status()
    providers = _hybrid_router().providers()["providers"]
    return {
        "health": {
            "status": "ok",
            "ollama": status["ollama"]["reachable"],
            "omniroute": status["omniroute"]["reachable"],
        },
        "info": status["selected"],
        "hybrid": {
            "local_only": status["local_only"],
            "configured_providers": len([p for p in providers if p["configured"]]),
            "total_providers": len(providers),
        },
        "approvals_pending": approvals,
        "providers": providers,
        "devices": _hybrid_store().list_devices(),
        "automation": {"reminders": reminders, "tasks": tasks},
    }


# ---------------------------------------------------------------------------
# Hybrid routing
# ---------------------------------------------------------------------------


class RoutingPlanRequest(BaseModel):
    text: str
    mode: str | None = None
    task_kind: str | None = None
    sensitive: bool = False


@router.get("/v1/hybrid/modes")
def hybrid_modes() -> dict:
    from ultron.hybrid.modes import list_modes

    return {"modes": list_modes()}


@router.post("/v1/hybrid/routing/plan")
def hybrid_plan(req: RoutingPlanRequest) -> dict:
    return _hybrid_router().plan(
        req.text, mode=req.mode, task_kind=req.task_kind, sensitive=req.sensitive
    )


@router.get("/v1/hybrid/providers")
def hybrid_providers() -> dict:
    return _hybrid_router().providers()


@router.get("/v1/hybrid/backup")
def hybrid_backup() -> dict:
    from ultron.hybrid.backup import create_backup

    try:
        return create_backup()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


class BackupRestoreRequest(BaseModel):
    path: str
    overwrite: bool = False


@router.post("/v1/hybrid/backup/restore")
def hybrid_restore(req: BackupRestoreRequest) -> dict:
    from ultron.hybrid.backup import restore_backup

    try:
        return restore_backup(req.path, overwrite=req.overwrite)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Devices & sync
# ---------------------------------------------------------------------------


class DeviceRequest(BaseModel):
    name: str
    kind: str = "client"


@router.get("/v1/hybrid/devices")
def list_devices() -> dict:
    return {"devices": _hybrid_store().list_devices()}


@router.post("/v1/hybrid/devices")
def register_device(req: DeviceRequest) -> dict:
    try:
        device, token = _hybrid_store().register_device(req.name, req.kind)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"device": device, "token": token}


@router.delete("/v1/hybrid/devices/{device_id}")
def revoke_device(device_id: str) -> dict:
    if not _hybrid_store().revoke_device(device_id):
        raise HTTPException(status_code=404, detail="Device not found")
    return {"revoked": True, "id": device_id}


# ---------------------------------------------------------------------------
# OSINT
# ---------------------------------------------------------------------------


class OsintRequest(BaseModel):
    target: str
    kind: str = "auto"


@router.post("/v1/osint/investigate")
async def osint_investigate(req: OsintRequest) -> dict:
    if not req.target.strip():
        raise HTTPException(status_code=400, detail="Target is required")
    try:
        return await asyncio.to_thread(_osint().investigate, req.target, req.kind)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/v1/osint/investigations")
def osint_history(limit: int = Query(20, ge=1, le=100)) -> dict:
    return {"investigations": _osint_store().list(limit=limit)}


@router.get("/v1/osint/investigations/{investigation_id}/report")
def osint_report(investigation_id: int) -> dict:
    inv = _osint_store().get(investigation_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="Investigation not found")
    return {"markdown": _osint_store().report_markdown(inv)}


# ---------------------------------------------------------------------------
# Deep research
# ---------------------------------------------------------------------------


class DeepResearchRequest(BaseModel):
    query: str
    max_sources: int = 8


@router.post("/v1/research/deep")
async def deep_research(req: DeepResearchRequest) -> dict:
    if not req.query.strip():
        raise HTTPException(status_code=400, detail="Query is required")
    from ultron.research_engine import DeepResearchEngine, save_report

    engine = DeepResearchEngine()

    def _run() -> dict:
        result = engine.run(req.query, max_sources=max(2, min(req.max_sources, 12)))
        try:
            save_report(result, vault=_vault())
        except Exception:
            pass
        return result

    try:
        return await asyncio.to_thread(_run)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Plugin & MCP centre
# ---------------------------------------------------------------------------


def _plugin_catalog() -> list[dict]:
    state = _plugin_state()
    out: list[dict] = []
    seen: set[str] = set()
    servers = _config_mcp_servers() + state.get("mcp_servers", [])
    for server in servers:
        name = server.get("name") or server.get("command") or "mcp-server"
        pid = f"mcp:{name}"
        if pid in seen:
            continue
        seen.add(pid)
        enabled = state["plugins"].get(pid, True)
        out.append(
            {
                "id": pid,
                "kind": "mcp",
                "name": name,
                "description": "Model Context Protocol server",
                "enabled": bool(enabled),
                "permission": "tools:call",
                "configured": True,
                "trust": "user-configured",
            }
        )
    try:
        import ultron.connectors  # noqa: F401
        from ultron.core.registry import ConnectorRegistry

        for key in sorted(ConnectorRegistry.keys()):
            pid = f"connector:{key}"
            seen.add(pid)
            out.append(
                {
                    "id": pid,
                    "kind": "connector",
                    "name": key,
                    "description": "Data connector (read-only ingestion)",
                    "enabled": bool(state["plugins"].get(pid, True)),
                    "permission": "data:read",
                    "configured": True,
                    "trust": "bundled",
                }
            )
    except Exception:
        pass
    skills_dir = get_config_dir() / "skills"
    if skills_dir.exists():
        for child in sorted(skills_dir.iterdir())[:200]:
            if child.is_dir() or child.suffix == ".toml":
                pid = f"skill:{child.stem if child.is_file() else child.name}"
                out.append(
                    {
                        "id": pid,
                        "kind": "skill",
                        "name": child.stem if child.is_file() else child.name,
                        "description": "Installed skill",
                        "enabled": bool(state["plugins"].get(pid, True)),
                        "permission": "manifest-declared",
                        "configured": True,
                        "trust": "installed",
                    }
                )
    return out


@router.get("/v1/plugins")
def list_plugins() -> dict:
    return {"plugins": _plugin_catalog()}


class PluginStateRequest(BaseModel):
    enabled: bool


@router.put("/v1/plugins/{plugin_id}/state")
def set_plugin_state(plugin_id: str, req: PluginStateRequest) -> dict:
    state = _plugin_state()
    state["plugins"][plugin_id] = req.enabled
    _save_plugin_state(state)
    return {"id": plugin_id, "enabled": req.enabled}


@router.get("/v1/mcp/servers")
def list_mcp_servers() -> dict:
    state = _plugin_state()
    servers = []
    for server in _config_mcp_servers():
        name = server.get("name") or "mcp-server"
        servers.append(
            {
                "name": name,
                "transport": "http" if server.get("url") else "stdio",
                "enabled": bool(state["plugins"].get(f"mcp:{name}", True)),
                "healthy": None,
                "detail": (
                    "Configured in config.toml; health is checked at server start."
                ),
            }
        )
    for server in state.get("mcp_servers", []):
        name = server.get("name") or "mcp-server"
        if any(s["name"] == name for s in servers):
            continue
        servers.append(
            {
                "name": name,
                "transport": "http" if server.get("url") else "stdio",
                "enabled": bool(state["plugins"].get(f"mcp:{name}", True)),
                "healthy": None,
                "detail": (
                    "Added from the Centres UI; restart the server to connect it."
                ),
            }
        )
    return {"servers": servers}


class McpServerRequest(BaseModel):
    name: str
    command: str | None = None
    args: list[str] = []
    url: str | None = None
    confirm: bool = False


@router.post("/v1/mcp/servers")
def add_mcp_server(req: McpServerRequest) -> dict:
    if not req.confirm:
        raise HTTPException(
            status_code=400,
            detail="MCP servers execute external commands. Re-send with confirm=true.",
        )
    if not req.url and not req.command:
        raise HTTPException(status_code=400, detail="Provide a command or a URL")
    state = _plugin_state()
    entry: dict[str, Any] = {"name": req.name}
    if req.url:
        entry["url"] = req.url
    else:
        entry["command"] = req.command
        entry["args"] = req.args
    state["mcp_servers"].append(entry)
    _save_plugin_state(state)
    return {
        "added": entry,
        "message": (
            "Saved. Restart the ULTRON server to connect this MCP server; "
            "it will then be loaded by the existing MCP loader."
        ),
    }


# ---------------------------------------------------------------------------
# Knowledge Vault
# ---------------------------------------------------------------------------


@router.get("/v1/vault/documents")
def vault_documents(
    project: str | None = None, limit: int = Query(50, ge=1, le=200)
) -> dict:
    try:
        return {"documents": _vault().list_documents(project=project, limit=limit)}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


class VaultDocRequest(BaseModel):
    title: str
    text: str
    project: str = "default"
    doc_type: str = "document"


@router.post("/v1/vault/documents")
def vault_add_document(req: VaultDocRequest) -> dict:
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="Document text is empty")
    try:
        doc_id = _vault().add_document(
            title=req.title, text=req.text, project=req.project, doc_type=req.doc_type
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"id": doc_id}


class VaultSearchRequest(BaseModel):
    query: str
    project: str | None = None
    limit: int = 10


@router.post("/v1/vault/search")
def vault_search(req: VaultSearchRequest) -> dict:
    try:
        return {
            "results": _vault().search(req.query, project=req.project, limit=req.limit)
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


class VaultIndexRequest(BaseModel):
    path: str
    project: str = "default"


@router.post("/v1/vault/index-path")
async def vault_index_path(req: VaultIndexRequest) -> dict:
    try:
        doc_id = await asyncio.to_thread(
            _vault().add_file, req.path, project=req.project
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"id": doc_id}


@router.post("/v1/vault/documents/{doc_id}/summarize")
def vault_summarize(doc_id: int) -> dict:
    try:
        return {"summary": _vault().summarize_document(doc_id)}
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Automation
# ---------------------------------------------------------------------------


def _reminders_conn():
    from ultron.server import ultron_safety

    return ultron_safety.db()


@router.get("/v1/automation/reminders")
def list_reminders() -> dict:
    try:
        rows = (
            _reminders_conn()
            .execute("SELECT id, due, text FROM reminders WHERE done=0 ORDER BY due")
            .fetchall()
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {
        "reminders": [{"id": r[0], "due_at": _iso(r[1]), "text": r[2]} for r in rows]
    }


class ReminderRequest(BaseModel):
    text: str
    in_minutes: int = 30


@router.post("/v1/automation/reminders")
def add_reminder(req: ReminderRequest) -> dict:
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="Reminder text is required")
    due = time.time() + max(1, req.in_minutes) * 60
    try:
        conn = _reminders_conn()
        cur = conn.execute(
            "INSERT INTO reminders (due, text) VALUES (?,?)", (due, req.text.strip())
        )
        conn.commit()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"id": cur.lastrowid, "due_at": _iso(due), "text": req.text.strip()}


@router.delete("/v1/automation/reminders/{reminder_id}")
def delete_reminder(reminder_id: int) -> dict:
    conn = _reminders_conn()
    cur = conn.execute("DELETE FROM reminders WHERE id=?", (reminder_id,))
    conn.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="Reminder not found")
    return {"deleted": True, "id": reminder_id}


def _scheduler_store():
    from ultron.scheduler.store import SchedulerStore

    return SchedulerStore(get_config_dir() / "scheduler.db")


@router.get("/v1/automation/tasks")
def list_tasks() -> dict:
    try:
        return {"tasks": _scheduler_store().list_tasks()}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


class TaskRequest(BaseModel):
    name: str
    prompt: str
    schedule_type: str = "cron"
    schedule_value: str = "0 9 * * *"
    requires_approval: bool = False
    agent: str = "simple"


@router.post("/v1/automation/tasks")
def create_task(req: TaskRequest) -> dict:
    if not req.prompt.strip():
        raise HTTPException(status_code=400, detail="Prompt is required")
    if req.schedule_type not in {"cron", "interval", "once"}:
        raise HTTPException(
            status_code=400, detail="schedule_type must be cron, interval or once"
        )
    schedule_value = req.schedule_value
    next_run = None
    try:
        if req.schedule_type == "cron":
            from croniter import croniter

            next_run = _iso(croniter(schedule_value).get_next())
        elif req.schedule_type == "interval":
            next_run = _iso(time.time() + int(schedule_value))
        else:
            next_run = (
                schedule_value if "T" in schedule_value else _iso(float(schedule_value))
            )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid schedule: {exc}") from exc
    task = {
        "id": uuid.uuid4().hex,
        "prompt": req.prompt,
        "schedule_type": req.schedule_type,
        "schedule_value": schedule_value,
        "context_mode": "isolated",
        "status": "active",
        "next_run": next_run,
        "last_run": None,
        "agent": req.agent,
        "tools": "",
        "metadata": {
            "name": req.name,
            "requires_approval": req.requires_approval,
        },
    }
    try:
        _scheduler_store().save_task(task)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"task": task}


@router.post("/v1/automation/tasks/{task_id}/run")
def run_task_now(task_id: str) -> dict:
    store = _scheduler_store()
    task = store.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    try:
        from ultron.server import ultron_brain

        text, _draft = ultron_brain.reply(
            f"task:{task_id}", [{"role": "user", "content": task["prompt"]}]
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"task_id": task_id, "result": text}


@router.delete("/v1/automation/tasks/{task_id}")
def delete_task(task_id: str) -> dict:
    store = _scheduler_store()
    if store.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail="Task not found")
    store.delete_task(task_id)
    return {"deleted": True, "id": task_id}


@router.post("/v1/automation/morning-brief")
async def morning_brief() -> dict:
    try:
        from ultron.server import assistant_tools

        result = await asyncio.to_thread(assistant_tools.run, "morning_brief", {}, "")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"brief": result}


# ---------------------------------------------------------------------------
# Unified memory
# ---------------------------------------------------------------------------


@router.get("/v1/memory/unified")
def list_memories(
    scope: str | None = None,
    project: str | None = None,
    limit: int = Query(50, ge=1, le=200),
) -> dict:
    try:
        return {
            "memories": _memory().list_memories(
                scope=scope, project=project, limit=limit
            )
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


class MemoryRequest(BaseModel):
    text: str
    scope: str = "user"
    project: str | None = None
    kind: str = "fact"


@router.post("/v1/memory/unified")
def add_memory(req: MemoryRequest) -> dict:
    try:
        memory_id = _memory().remember(
            req.text, scope=req.scope, project=req.project, kind=req.kind
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"id": memory_id}


@router.delete("/v1/memory/unified/{memory_id}")
def delete_memory(memory_id: int) -> dict:
    if not _memory().forget(memory_id=memory_id):
        raise HTTPException(status_code=404, detail="Memory not found")
    return {"deleted": True, "id": memory_id}


class MemorySearchRequest(BaseModel):
    query: str
    scope: str | None = None
    project: str | None = None
    limit: int = 10


@router.post("/v1/memory/unified/search")
def search_memory(req: MemorySearchRequest) -> dict:
    try:
        results = _memory().recall(
            req.query, scope=req.scope, project=req.project, limit=req.limit
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"results": results}


# ---------------------------------------------------------------------------
# Security audit
# ---------------------------------------------------------------------------


@router.get("/v1/security/audit")
def security_audit(limit: int = Query(50, ge=1, le=500)) -> dict:
    try:
        from ultron.server import ultron_safety

        return {"actions": ultron_safety.recent_actions(limit=limit)}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


__all__ = ["router"]
