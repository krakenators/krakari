"""Tasks, deadlines, and open-loops API routes."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.auth import UserContext, get_user_context
from app.routers.deps import check_target_circle
from app.schemas import TaskCreate, TaskOut, TaskUpdate
from app.services.tasks import create_task, delete_task, get_task_by_id, list_tasks, update_task

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


@router.get("", response_model=list[TaskOut])
def api_list_tasks(
    status: str | None = Query(default="active"),
    assignee: str | None = None,
    scope: str | None = None,
    visibility: str | None = None,
    limit: int = Query(default=100, ge=1, le=200),
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    return list_tasks(
        current_user=user.username,
        user_circles=user.circles,
        status=status,
        assignee=assignee,
        scope=scope,
        visibility=visibility,
        limit=limit,
    )


@router.post("", response_model=TaskOut, status_code=201)
def api_create_task(
    payload: TaskCreate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    checked_vis = check_target_circle(payload.visibility, user)
    return create_task(payload.model_copy(update={"visibility": checked_vis}), owner_user=user.username)


@router.get("/{task_id}", response_model=TaskOut)
def api_get_task(
    task_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    task = get_task_by_id(task_id, current_user=user.username, user_circles=user.circles)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@router.patch("/{task_id}", response_model=TaskOut)
def api_update_task(
    task_id: UUID,
    payload: TaskUpdate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    if payload.visibility is not None:
        checked_vis = check_target_circle(payload.visibility, user)
        payload = payload.model_copy(update={"visibility": checked_vis})
    updated = update_task(task_id, payload, current_user=user.username, user_circles=user.circles)
    if not updated:
        raise HTTPException(status_code=404, detail="Task not found")
    return updated


@router.delete("/{task_id}", status_code=204)
def api_delete_task(
    task_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> Response:
    if not delete_task(task_id, current_user=user.username, user_circles=user.circles):
        raise HTTPException(status_code=404, detail="Task not found")
    return Response(status_code=204)
