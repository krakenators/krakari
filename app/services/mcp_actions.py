"""Persistent MCP Action Confirmation service (Phase 2D).

Mutating MCP tools (e.g., creating Google Calendar events, drafting/sending Gmail messages)
are queued in `mcp_pending_actions` rather than executed silently. Only the initiating user
can approve or cancel an action, and server/tool scoping is re-verified at execution time.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from app.db import get_conn
from app.mcp_client import DiscoveredMCPTool, get_mcp_manager
from app.services.connectors import call_registered_connector_tool

logger = logging.getLogger(__name__)


def build_action_summary(tool: DiscoveredMCPTool, arguments: dict[str, Any]) -> str:
    """Produce a concise, human-readable one-line summary for an Action Confirmation Card."""
    pretty_tool = tool.raw_name.replace("_", " ").strip().title()
    hints: list[str] = []
    for key in ("summary", "title", "subject", "to", "recipient", "start_time", "start", "event_id"):
        val = arguments.get(key)
        if val not in (None, "", []):
            s = ", ".join(str(x) for x in val) if isinstance(val, list) else str(val)
            hints.append(f"{s[:64]}")
            if len(hints) >= 2:
                break
    if hints:
        return f"{pretty_tool}: " + " · ".join(hints)
    return f"{pretty_tool} on {tool.server_label}"


def _serialize_action_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for k in ("id", "thread_id"):
        if out.get(k) is not None:
            out[k] = str(out[k])
    for k in ("expires_at", "decided_at", "created_at", "updated_at"):
        if isinstance(out.get(k), datetime):
            out[k] = out[k].isoformat()
    return out


def create_pending_action(
    *,
    owner_user: str,
    tool: DiscoveredMCPTool,
    arguments: dict[str, Any],
    thread_id: UUID | str | None = None,
) -> dict[str, Any]:
    summary = build_action_summary(tool, arguments)
    tid = str(thread_id) if thread_id else None
    with get_conn() as conn:
        row = conn.execute(
            """
            INSERT INTO mcp_pending_actions (
                thread_id, owner_user, server_name, server_label,
                tool_name, namespaced_tool, summary, arguments, status
            )
            VALUES (%s::uuid, %s, %s, %s, %s, %s, %s, %s::jsonb, 'pending')
            RETURNING id, thread_id, owner_user, server_name, server_label,
                      tool_name, namespaced_tool, summary, arguments, status,
                      result_payload, error_message, expires_at, decided_at,
                      created_at, updated_at
            """,
            (
                tid,
                owner_user,
                tool.server_name,
                tool.server_label,
                tool.raw_name,
                tool.namespaced_name,
                summary,
                json.dumps(arguments or {}, default=str),
            ),
        ).fetchone()
        conn.commit()
    return _serialize_action_row(dict(row))


def list_pending_actions(
    *,
    owner_user: str,
    status: str | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, thread_id, owner_user, server_name, server_label,
                   tool_name, namespaced_tool, summary, arguments, status,
                   result_payload, error_message, expires_at, decided_at,
                   created_at, updated_at
            FROM mcp_pending_actions
            WHERE lower(owner_user) = lower(%s)
              AND (%s::text IS NULL OR status = %s)
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (owner_user, status, status, limit),
        ).fetchall()
    return [_serialize_action_row(dict(r)) for r in rows]


def get_pending_action(
    action_id: UUID | str,
    *,
    owner_user: str,
) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT id, thread_id, owner_user, server_name, server_label,
                   tool_name, namespaced_tool, summary, arguments, status,
                   result_payload, error_message, expires_at, decided_at,
                   created_at, updated_at
            FROM mcp_pending_actions
            WHERE id = %s::uuid
              AND lower(owner_user) = lower(%s)
            """,
            (str(action_id), owner_user),
        ).fetchone()
    return _serialize_action_row(dict(row)) if row else None


def approve_pending_action(
    action_id: UUID | str,
    *,
    owner_user: str,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    """Atomically claim a pending action (preventing TOCTOU double-execution), run MCP, and persist outcome."""
    with get_conn() as conn:
        claimed = conn.execute(
            """
            UPDATE mcp_pending_actions
            SET decided_at = now(),
                updated_at = now()
            WHERE id = %s::uuid
              AND lower(owner_user) = lower(%s)
              AND status = 'pending'
              AND decided_at IS NULL
              AND expires_at > now()
            RETURNING id, thread_id, owner_user, server_name, server_label,
                      tool_name, namespaced_tool, summary, arguments, status,
                      result_payload, error_message, expires_at, decided_at,
                      created_at, updated_at
            """,
            (str(action_id), owner_user),
        ).fetchone()
        if not claimed:
            row = conn.execute(
                """
                SELECT status, decided_at, expires_at
                FROM mcp_pending_actions
                WHERE id = %s::uuid
                  AND lower(owner_user) = lower(%s)
                """,
                (str(action_id), owner_user),
            ).fetchone()
            if not row:
                return None
            if row["status"] == "pending" and row.get("expires_at") and row["expires_at"] <= datetime.now(timezone.utc):
                conn.execute(
                    """
                    UPDATE mcp_pending_actions
                    SET status = 'expired', updated_at = now()
                    WHERE id = %s::uuid
                    """,
                    (str(action_id),),
                )
                conn.commit()
                raise ValueError("This confirmation request has expired. Please ask again in chat.")
            if row["status"] == "pending" and row.get("decided_at") is not None:
                raise ValueError("Action is already being executed.")
            raise ValueError(f"Action is already {row['status']} and cannot be executed again.")
        conn.commit()
        action = dict(claimed)

    manager = get_mcp_manager()
    try:
        if str(action["server_name"]).startswith("connector_"):
            result = call_registered_connector_tool(
                server_name=action["server_name"],
                tool_name=action["tool_name"],
                arguments=action.get("arguments") or {},
                current_user=owner_user,
                user_circles=user_circles,
            )
        else:
            result = manager.call_tool(
                server_name=action["server_name"],
                tool_name=action["tool_name"],
                arguments=action.get("arguments") or {},
                current_user=owner_user,
                user_circles=user_circles,
            )
        ok = bool(result.get("ok", True)) and not bool(result.get("is_error", False))
        new_status = "executed" if ok else "failed"
        err_msg = None if ok else str(result.get("error") or result.get("text") or "MCP tool returned an error")[:500]
    except Exception as exc:
        result = {"ok": False, "is_error": True, "error": str(exc)}
        new_status = "failed"
        err_msg = str(exc)[:500]

    with get_conn() as conn:
        updated = conn.execute(
            """
            UPDATE mcp_pending_actions
            SET status = %s,
                result_payload = %s::jsonb,
                error_message = %s,
                decided_at = now(),
                updated_at = now()
            WHERE id = %s::uuid
            RETURNING id, thread_id, owner_user, server_name, server_label,
                      tool_name, namespaced_tool, summary, arguments, status,
                      result_payload, error_message, expires_at, decided_at,
                      created_at, updated_at
            """,
            (new_status, json.dumps(result, default=str), err_msg, str(action_id)),
        ).fetchone()
        conn.commit()
    return _serialize_action_row(dict(updated))


def cancel_pending_action(
    action_id: UUID | str,
    *,
    owner_user: str,
) -> dict[str, Any] | None:
    with get_conn() as conn:
        existing = conn.execute(
            """
            SELECT status FROM mcp_pending_actions
            WHERE id = %s::uuid
              AND lower(owner_user) = lower(%s)
            """,
            (str(action_id), owner_user),
        ).fetchone()
        if not existing:
            return None
        if existing["status"] != "pending":
            raise ValueError(f"Action is already {existing['status']}.")
        updated = conn.execute(
            """
            UPDATE mcp_pending_actions
            SET status = 'cancelled',
                decided_at = now(),
                updated_at = now()
            WHERE id = %s::uuid
            RETURNING id, thread_id, owner_user, server_name, server_label,
                      tool_name, namespaced_tool, summary, arguments, status,
                      result_payload, error_message, expires_at, decided_at,
                      created_at, updated_at
            """,
            (str(action_id),),
        ).fetchone()
        conn.commit()
    return _serialize_action_row(dict(updated))
