"""Generic MCP connections and pending action confirmation routes."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import UserContext, get_user_context
from app.mcp_client import get_mcp_manager
from app.schemas import MCPPendingActionOut
from app.services.mcp_actions import (
    approve_pending_action,
    cancel_pending_action,
    get_pending_action,
    list_pending_actions,
)

router = APIRouter(prefix="/api/mcp", tags=["mcp"])


@router.get("/servers")
def api_list_mcp_servers(
    probe: bool = Query(default=False),
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    return get_mcp_manager().list_servers_status(
        username=user.username,
        user_circles=user.circles,
        is_admin=user.is_admin,
        probe=probe,
        force_refresh=probe,
    )


@router.post("/servers/refresh")
def api_refresh_mcp_servers(
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin circle required to flush global MCP server cache.")
    manager = get_mcp_manager()
    manager.invalidate_cache()
    return manager.list_servers_status(
        username=user.username,
        user_circles=user.circles,
        is_admin=user.is_admin,
        probe=True,
        force_refresh=True,
    )


@router.post("/servers/{server_name}/test")
def api_test_mcp_server(
    server_name: str,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    manager = get_mcp_manager()
    server = manager.get_server(server_name)
    if not server:
        raise HTTPException(status_code=404, detail="MCP server not found")
    if not server.is_visible_to(user.username, user.circles) and not user.is_admin:
        raise HTTPException(status_code=403, detail="Not permitted to test this MCP server")
    manager.discover_tools(server, force_refresh=True)
    statuses = manager.list_servers_status(
        username=user.username,
        user_circles=user.circles,
        is_admin=user.is_admin,
        probe=False,
    )
    for item in statuses:
        if item["name"] == server_name:
            return item
    raise HTTPException(status_code=404, detail="MCP server not found")


@router.get("/actions", response_model=list[MCPPendingActionOut])
def api_list_mcp_actions(
    status: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    return list_pending_actions(owner_user=user.username, status=status, limit=limit)


@router.get("/actions/{action_id}", response_model=MCPPendingActionOut)
def api_get_mcp_action(
    action_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    action = get_pending_action(action_id, owner_user=user.username)
    if not action:
        raise HTTPException(status_code=404, detail="Action not found")
    return action


@router.post("/actions/{action_id}/approve", response_model=MCPPendingActionOut)
def api_approve_mcp_action(
    action_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    try:
        result = approve_pending_action(
            action_id,
            owner_user=user.username,
            user_circles=user.circles,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not result:
        raise HTTPException(status_code=404, detail="Action not found")
    return result


@router.post("/actions/{action_id}/cancel", response_model=MCPPendingActionOut)
def api_cancel_mcp_action(
    action_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    try:
        result = cancel_pending_action(action_id, owner_user=user.username)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not result:
        raise HTTPException(status_code=404, detail="Action not found")
    return result
