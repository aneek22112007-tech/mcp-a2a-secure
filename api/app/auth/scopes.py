from fastapi import FastAPI
from fastapi.routing import APIRoute

NOTES_READ = "notes:read"
NOTES_WRITE = "notes:write"
FILES_READ = "files:read"
FILES_WRITE = "files:write"
AUDIT_READ = "audit:read"
METRICS_READ = "metrics:read"
AGENT_RUN = "agent:run"
SANDBOX_READ = "sandbox:read"
TOOLS_READ = "tools:read"
SCANNER_READ = "scanner:read"
LAB_CALL = "lab:call"
ANALYST_RUN = "analyst:run"
ADMIN = "admin"

ALL_SCOPES = frozenset(
    {
        NOTES_READ,
        NOTES_WRITE,
        FILES_READ,
        FILES_WRITE,
        AUDIT_READ,
        METRICS_READ,
        SANDBOX_READ,
        TOOLS_READ,
        SCANNER_READ,
        AGENT_RUN,
        LAB_CALL,
        ANALYST_RUN,
        ADMIN,
    }
)
MCP_REQUIRED_SCOPE = AGENT_RUN

TOOL_SCOPES: dict[str, str] = {
    "list_notes": NOTES_READ,
    "read_note": NOTES_READ,
    "write_note": NOTES_WRITE,
}

ROUTE_SCOPES: dict[tuple[str, str], str | None] = {
    ("GET", "/api/notes"): NOTES_READ,
    ("GET", "/api/notes/{name}"): NOTES_READ,
    ("PUT", "/api/notes/{name}"): NOTES_WRITE,
    ("GET", "/api/audit"): AUDIT_READ,
    ("GET", "/api/audit/stream"): AUDIT_READ,
    ("GET", "/api/metrics"): METRICS_READ,
    ("GET", "/api/sandbox/runs"): SANDBOX_READ,
    ("GET", "/api/sandbox/runs/{run_id}"): SANDBOX_READ,
    ("GET", "/api/sandbox/health"): SANDBOX_READ,
    ("GET", "/api/upstreams"): TOOLS_READ,
    ("GET", "/api/pins"): TOOLS_READ,
    ("GET", "/api/pins/{tool_name}"): TOOLS_READ,
    ("POST", "/api/pins/sync"): ADMIN,
    ("POST", "/api/pins/{tool_name}/approve"): ADMIN,
    ("POST", "/api/pins/{tool_name}/revoke"): ADMIN,
    ("GET", "/api/scanner/findings"): SCANNER_READ,
    ("GET", "/api/scanner/findings/{finding_id}"): SCANNER_READ,
    ("POST", "/api/scanner/run"): ADMIN,
    ("POST", "/api/scanner/run/{tool_name}"): ADMIN,
    ("POST", "/api/scanner/findings/{finding_id}/resolve"): ADMIN,
    ("POST", "/api/agents/notes/run"): AGENT_RUN,
    ("GET", "/api/llm/health"): ADMIN,
    ("GET", "/api/llm-calls"): ADMIN,
    ("POST", "/api/guard/check"): ADMIN,
    ("GET", "/api/status"): None,
    ("GET", "/api/mcp/info"): None,
    ("GET", "/health"): None,
    ("GET", "/ready"): None,
    ("POST", "/api/keys"): ADMIN,
    ("GET", "/api/keys"): ADMIN,
    # No extra scope: any valid key. The handler authenticates with get_principal.
    ("GET", "/api/keys/me"): None,
    ("DELETE", "/api/keys/{key_id}"): ADMIN,
    # A2A delegation endpoints
    ("POST", "/api/a2a/tasks/run"): AGENT_RUN,
    ("GET", "/api/a2a/tasks/{id}"): AGENT_RUN,
    ("GET", "/api/a2a/capabilities"): None,
    ("GET", "/api/a2a/agent-card"): None,
    ("GET", "/api/analyst/status"): ANALYST_RUN,
    ("GET", "/api/analyst/incidents"): AUDIT_READ,
    ("GET", "/api/analyst/incidents/{incident_id}"): AUDIT_READ,
    ("POST", "/api/analyst/explain"): ANALYST_RUN,
}


def check_route_scope_coverage(app: FastAPI) -> None:
    import fastapi.routing

    for ctx in fastapi.routing.iter_route_contexts(app.routes):
        if isinstance(ctx.route, APIRoute):
            for method in ctx.route.methods:
                check_method = "GET" if method == "HEAD" else method
                if (check_method, ctx.route.path) not in ROUTE_SCOPES:
                    raise RuntimeError(
                        f"Unmapped route for authorization: {check_method} {ctx.route.path}"
                    )

    for scope in ROUTE_SCOPES.values():
        if scope is not None and scope not in ALL_SCOPES:
            raise RuntimeError(f"Mapped scope {scope} is not in ALL_SCOPES")
