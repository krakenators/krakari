"""Per-user saved chat threads, SSE streaming, and inline capture routes."""

from __future__ import annotations

import hashlib
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from app.auth import UserContext, get_current_user, get_user_context
from app.config import get_settings
from app.routers.deps import check_target_write, parse_entities_form
from app.schemas import (
    ChatMessageCreate,
    ChatThreadCreate,
    ChatThreadDetailOut,
    ChatThreadOut,
    ChatThreadUpdate,
    ChatTurnResponse,
)
from app.services.chat import (
    capture_in_thread,
    create_thread,
    delete_thread,
    get_thread,
    list_threads,
    post_thread_message,
    stream_thread_message,
    update_thread,
)

router = APIRouter(prefix="/api/threads", tags=["chat"])


@router.get("", response_model=list[ChatThreadOut])
def api_list_threads(
    include_shared: bool = Query(default=False),
    include_archived: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: str = Depends(get_current_user),
) -> list[dict[str, Any]]:
    return list_threads(
        owner_user=current_user,
        include_shared=include_shared,
        include_archived=include_archived,
        limit=limit,
    )


@router.post("", response_model=ChatThreadOut, status_code=201)
def api_create_thread(
    payload: ChatThreadCreate,
    current_user: str = Depends(get_current_user),
) -> dict[str, Any]:
    return create_thread(owner_user=current_user, payload=payload)


@router.get("/{thread_id}", response_model=ChatThreadDetailOut)
def api_get_thread(
    thread_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    thread = get_thread(thread_id=thread_id, owner_user=user.username, user_circles=user.circles)
    if not thread:
        raise HTTPException(status_code=404, detail="Chat thread not found")
    return thread


@router.patch("/{thread_id}", response_model=ChatThreadOut)
def api_update_thread(
    thread_id: UUID,
    payload: ChatThreadUpdate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    updated = update_thread(
        thread_id=thread_id,
        owner_user=user.username,
        payload=payload,
        user_circles=user.circles,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Chat thread not found")
    return updated


@router.delete("/{thread_id}", status_code=204)
def api_delete_thread(
    thread_id: UUID,
    current_user: str = Depends(get_current_user),
) -> Response:
    if not delete_thread(thread_id=thread_id, owner_user=current_user):
        raise HTTPException(status_code=404, detail="Chat thread not found")
    return Response(status_code=204)


@router.post("/{thread_id}/messages", response_model=ChatTurnResponse)
def api_post_thread_message(
    thread_id: UUID,
    payload: ChatMessageCreate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    try:
        turn = post_thread_message(
            thread_id=thread_id,
            owner_user=user.username,
            payload=payload,
            user_circles=user.circles,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not turn:
        raise HTTPException(status_code=404, detail="Chat thread not found")
    return turn


@router.post("/{thread_id}/messages/stream")
def api_stream_thread_message(
    thread_id: UUID,
    payload: ChatMessageCreate,
    user: UserContext = Depends(get_user_context),
) -> StreamingResponse:
    return StreamingResponse(
        stream_thread_message(
            thread_id=thread_id,
            owner_user=user.username,
            payload=payload,
            user_circles=user.circles,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


MAX_FILES_PER_CAPTURE = 10


@router.post("/{thread_id}/capture", response_model=ChatTurnResponse)
async def api_capture_in_thread(
    thread_id: UUID,
    file: UploadFile | None = File(default=None),
    files: list[UploadFile] | None = File(default=None),
    text: str | None = Form(default=None),
    title: str | None = Form(default=None),
    caption: str | None = Form(default=None),
    category: str | None = Form(default=None),
    entities: str | None = Form(default=None),
    doc_date: datetime | None = Form(default=None),
    visibility: str = Form(default="household"),
    domain: str = Form(default="household"),
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    checked_vis, checked_domain = check_target_write(visibility, domain, user)
    max_bytes = get_settings().max_upload_bytes

    upload_list: list[UploadFile] = []
    if files:
        upload_list.extend(f for f in files if f is not None and (f.filename or f.size))
    if file is not None and (file.filename or file.size):
        upload_list.append(file)
    if len(upload_list) > MAX_FILES_PER_CAPTURE:
        raise HTTPException(
            status_code=400,
            detail=f"You can attach at most {MAX_FILES_PER_CAPTURE} files per message.",
        )

    attachments: list[dict[str, Any]] = []
    tmp_paths: list[Path] = []
    try:
        for upload in upload_list:
            fname = upload.filename or "upload.bin"
            ctype = upload.content_type
            suffix = Path(fname).suffix or ".bin"
            hasher = hashlib.sha256()
            total = 0
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tpath = Path(tmp.name)
                tmp_paths.append(tpath)
                while True:
                    chunk = await upload.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail=f"Uploaded file '{fname}' exceeds maximum allowed size ({max_bytes // (1024 * 1024)} MiB).",
                        )
                    tmp.write(chunk)
                    hasher.update(chunk)
            if total == 0:
                raise HTTPException(status_code=400, detail=f"Uploaded file '{fname}' is empty")
            attachments.append(
                {
                    "file_path": tpath,
                    "filename": fname,
                    "content_type": ctype,
                    "content_hash": hasher.hexdigest(),
                    "size_bytes": total,
                }
            )

        first = attachments[0] if len(attachments) == 1 else None
        turn = await run_in_threadpool(
            capture_in_thread,
            thread_id=thread_id,
            owner_user=user.username,
            user_circles=user.circles,
            text=text,
            file_path=first["file_path"] if first else None,
            filename=first["filename"] if first else None,
            content_type=first["content_type"] if first else None,
            content_hash=first["content_hash"] if first else None,
            size_bytes=first["size_bytes"] if first else None,
            attachments=attachments if len(attachments) > 1 else None,
            title=title,
            caption=caption,
            category=category,
            entities=parse_entities_form(entities),
            doc_date=doc_date,
            visibility=checked_vis,
            domain=checked_domain,
        )
    except HTTPException:
        for p in tmp_paths:
            p.unlink(missing_ok=True)
        raise
    except ValueError as exc:
        for p in tmp_paths:
            p.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        for p in tmp_paths:
            p.unlink(missing_ok=True)
        raise

    if not turn:
        for p in tmp_paths:
            p.unlink(missing_ok=True)
        raise HTTPException(status_code=404, detail="Chat thread not found")
    return turn
