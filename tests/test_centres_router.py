"""Contract tests for the Centres API router (no server, no network)."""

from __future__ import annotations

from ultron.server.centres_router import router

EXPECTED = {
    "/v1/centres/overview",
    "/v1/hybrid/modes",
    "/v1/hybrid/routing/plan",
    "/v1/hybrid/providers",
    "/v1/hybrid/status",
    "/v1/hybrid/devices",
    "/v1/hybrid/devices/{device_id}",
    "/v1/osint/investigate",
    "/v1/osint/investigations",
    "/v1/osint/investigations/{investigation_id}/report",
    "/v1/research/deep",
    "/v1/plugins",
    "/v1/plugins/{plugin_id}/state",
    "/v1/mcp/servers",
    "/v1/vault/documents",
    "/v1/vault/search",
    "/v1/vault/index-path",
    "/v1/vault/documents/{doc_id}/summarize",
    "/v1/automation/reminders",
    "/v1/automation/reminders/{reminder_id}",
    "/v1/automation/tasks",
    "/v1/automation/tasks/{task_id}",
    "/v1/automation/tasks/{task_id}/run",
    "/v1/automation/morning-brief",
    "/v1/memory/unified",
    "/v1/memory/unified/{memory_id}",
    "/v1/memory/unified/search",
    "/v1/security/audit",
}


def test_router_exposes_all_centre_endpoints() -> None:
    paths = {route.path for route in router.routes}
    missing = EXPECTED - paths
    assert not missing, f"missing endpoints: {sorted(missing)}"


def test_every_route_is_under_v1() -> None:
    assert all(route.path.startswith("/v1/") for route in router.routes)


def test_http_methods_are_declared() -> None:
    by_path: dict[str, set[str]] = {}
    for route in router.routes:
        by_path.setdefault(route.path, set()).update(route.methods or set())
    assert "GET" in by_path["/v1/centres/overview"]
    assert "POST" in by_path["/v1/hybrid/routing/plan"]
    assert "DELETE" in by_path["/v1/hybrid/devices/{device_id}"]
    assert "PUT" in by_path["/v1/plugins/{plugin_id}/state"]
