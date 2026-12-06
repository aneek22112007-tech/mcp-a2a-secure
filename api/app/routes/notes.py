"""MCP Guard — Notes REST routes.

Every tool invocation passes through ``app.gateway.call_tool``.  Route
handlers never access the filesystem directly; they only interpret the
gateway's structured response.

Endpoints
---------
GET  /api/notes           – list all note names (sorted)
GET  /api/notes/{name}    – read a single note
PUT  /api/notes/{name}    – create or overwrite a note  body: {"content": "..."}
GET  /api/mcp/info        – MCP Guard server metadata
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.audit.events import ACTION_TOOL_CALL, STATUS_DENIED, AuditRecord
from app.audit.redaction import (
    args_fingerprint,
    current_client_ip,
    current_request_id,
    safe_tool_name,
)
from app.audit.sink import record_event
from app.auth import Principal, authorize_route, get_principal
from app.gateway import call_tool

# Also keep a thin import of api_mcp_info helpers for the /api/mcp/info endpoint
from app.mcp_server import mcp
from app.models.audit_events import AUDIT_DECISION_DENIED
from app.services.pins import visible_tool_names
from app.tools.notes import MAX_NOTE_BYTES, NoteNameError, validate_note_name

router = APIRouter(prefix="/api", dependencies=[Depends(authorize_route)])


async def _reject_invalid_note_name(
    name: str,
    *,
    tool_name: str,
    arguments: dict[str, str],
    principal: Principal,
) -> None:
    """Deny a note name that fails the allowlist before the tool runs.

    The gateway would otherwise record the 400 as allowed.
    """

    try:
        validate_note_name(name)
    except NoteNameError as exc:
        await record_event(
            AuditRecord(
                action=ACTION_TOOL_CALL,
                decision=AUDIT_DECISION_DENIED,
                status=STATUS_DENIED,
                reason="invalid_note_name",
                tool_name=safe_tool_name(tool_name),
                args_hash=args_fingerprint(arguments),
                status_code=400,
                error_code="BAD_REQUEST",
                request_id=current_request_id(),
                client_ip=current_client_ip(),
                **AuditRecord.actor_fields(principal),
            ),
            required=False,
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: Maximum note body size in bytes (100 KiB).
MAX_CONTENT_BYTES: int = MAX_NOTE_BYTES


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class NoteBody(BaseModel):
    content: str


class NoteItem(BaseModel):
    name: str


class NoteDetail(BaseModel):
    name: str
    content: str


class McpInfo(BaseModel):
    server_name: str
    transport: str
    mcp_endpoint: str
    tools: list[str]


# ---------------------------------------------------------------------------
# Notes endpoints
# ---------------------------------------------------------------------------


@router.get("/notes", response_model=list[str], summary="List all notes")
async def api_list_notes(
    principal: Annotated[Principal, Depends(get_principal)],
) -> list[str]:
    """Return sorted list of note names (without .md extension).

    All I/O is routed through the MCP Guard gateway.
    """
    payload = await call_tool("list_notes", {}, actor=principal)
    result = payload["result"]
    # The tool returns a list; normalise in case the SDK wraps it.
    if isinstance(result, list):
        return result
    # Fallback: split a concatenated string (should not normally occur)
    if isinstance(result, str) and result.strip():
        return [n.strip() for n in result.split("\n") if n.strip()]
    return []


@router.get("/notes/{name}", response_model=NoteDetail, summary="Read a note")
async def api_read_note(
    name: str, principal: Annotated[Principal, Depends(get_principal)]
) -> NoteDetail:
    """Read the content of a single note by name.

    Returns 400 if *name* contains invalid characters or traversal sequences.
    Returns 404 if the note does not exist.
    All I/O is routed through the MCP Guard gateway.
    """
    arguments = {"name": name}
    await _reject_invalid_note_name(
        name, tool_name="read_note", arguments=arguments, principal=principal
    )
    payload = await call_tool("read_note", arguments, actor=principal)
    content = payload["result"]
    if not isinstance(content, str):
        content = str(content)
    return NoteDetail(name=name, content=content)


@router.put(
    "/notes/{name}", response_model=NoteDetail, summary="Create or update a note"
)
async def api_write_note(
    name: str, body: NoteBody, principal: Annotated[Principal, Depends(get_principal)]
) -> NoteDetail:
    """Create or overwrite a note with the supplied Markdown content.

    Body: ``{"content": "..."}``  (max 100 KiB).
    Returns 400 if *name* is invalid.
    Returns 413 if *content* exceeds the 100 KiB limit.
    All I/O is routed through the MCP Guard gateway.
    """
    if len(body.content.encode()) > MAX_CONTENT_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Note content exceeds the {MAX_CONTENT_BYTES // 1024} KiB limit.",
        )
    arguments = {"name": name, "content": body.content}
    await _reject_invalid_note_name(
        name, tool_name="write_note", arguments=arguments, principal=principal
    )
    await call_tool("write_note", arguments, actor=principal)
    return NoteDetail(name=name, content=body.content)


# ---------------------------------------------------------------------------
# MCP info endpoint — live MCP Guard server metadata
# ---------------------------------------------------------------------------


@router.get("/mcp/info", response_model=McpInfo, summary="MCP Guard server metadata")
async def api_mcp_info() -> McpInfo:
    """Return metadata about the running MCP Guard server and its registered tools.

    This endpoint is consumed by the frontend dashboard status badge.
    It does NOT pass through the gateway (it reads server metadata, not tool output).
    When tool pinning is enforced, only approved tool names are listed.
    """
    try:
        tool_names = [t.name for t in mcp._tool_manager.list_tools()]
    except AttributeError:
        tool_names = ["list_notes", "read_note", "write_note"]
    tool_names = await visible_tool_names(tool_names)

    return McpInfo(
        server_name=mcp.name,
        transport="streamable-http",
        mcp_endpoint="/mcp/",
        tools=tool_names,
    )
