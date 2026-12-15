"""REST adapters for owner-scoped assistant routines."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_user_scoped_session
from app.auth.manager import current_active_user
from app.auth.rate_limit import get_redis
from app.db.models import Routine, User
from app.db.session import user_session
from app.modules.guard import require_module
from app.services import routines

router = APIRouter(dependencies=[Depends(require_module("routines"))], tags=["routines"])


class RoutineCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=routines.MAX_PROMPT_CHARACTERS)
    schedule_type: Literal["daily", "weekly", "weekdays", "cron"]
    schedule_time: time | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    cron_expression: str | None = Field(default=None, max_length=100)
    timezone: str = Field(min_length=1, max_length=64)
    web_search: bool = False
    enabled: bool = True

    @field_validator("name", "prompt")
    @classmethod
    def fields_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("field cannot be blank")
        return value


class RoutineUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    prompt: str | None = Field(default=None, min_length=1, max_length=routines.MAX_PROMPT_CHARACTERS)
    schedule_type: Literal["daily", "weekly", "weekdays", "cron"] | None = None
    schedule_time: time | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    cron_expression: str | None = Field(default=None, max_length=100)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    web_search: bool | None = None
    enabled: bool | None = None

    @field_validator("name", "prompt")
    @classmethod
    def fields_must_not_be_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("field cannot be blank")
        return value


class RoutineTemplateOut(BaseModel):
    id: str
    name_key: str
    prompt: str
    web_search: bool


class RoutineRunOut(BaseModel):
    id: str
    run_kind: Literal["scheduled", "manual"]
    scheduled_for: datetime
    status: Literal["queued", "running", "completed", "skipped", "failed"]
    skip_reason: str | None
    conversation_id: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


class RoutineOut(BaseModel):
    id: str
    name: str
    prompt: str
    schedule_type: Literal["daily", "weekly", "weekdays", "cron"]
    schedule_time: time | None
    weekday: int | None
    cron_expression: str | None
    timezone: str
    enabled: bool
    web_search: bool
    next_run_at: datetime | None
    last_run_at: datetime | None
    last_status: Literal["queued", "running", "completed", "skipped", "failed"] | None
    created_at: datetime
    updated_at: datetime
    runs: list[RoutineRunOut]


class RoutineNotificationOut(BaseModel):
    id: str
    routine_id: str
    routine_name: str
    conversation_id: str
    finished_at: datetime


class RoutineRunAccepted(BaseModel):
    id: str
    routine_id: str
    status: Literal["queued"]


async def get_stream_sleep() -> Callable[[float], Awaitable[None]]:
    return asyncio.sleep


def _raise_routine_error(exc: routines.RoutineError) -> None:
    status = 403 if exc.code == "MODULE_DISABLED" else 422
    raise HTTPException(status_code=status, detail=exc.code) from exc


async def _routine_out(session: AsyncSession, user: User, routine: Routine) -> RoutineOut:
    history = await routines.list_routine_runs(session, user, routine.id)
    return RoutineOut(
        id=routine.id,
        name=routine.name,
        prompt=routine.prompt,
        schedule_type=routine.schedule_type,
        schedule_time=routine.schedule_time,
        weekday=routine.weekday,
        cron_expression=routine.cron_expression,
        timezone=routine.timezone,
        enabled=routine.enabled,
        web_search=routine.web_search,
        next_run_at=routine.next_run_at,
        last_run_at=routine.last_run_at,
        last_status=routine.last_status,
        created_at=routine.created_at,
        updated_at=routine.updated_at,
        runs=[RoutineRunOut.model_validate(run, from_attributes=True) for run in history],
    )


@router.get("/routines/templates", response_model=list[RoutineTemplateOut])
async def get_templates() -> list[RoutineTemplateOut]:
    return [
        RoutineTemplateOut(
            id=item.id,
            name_key=item.name_key,
            prompt=item.prompt,
            web_search=item.web_search,
        )
        for item in routines.template_list()
    ]


@router.get("/routines/notifications", response_model=list[RoutineNotificationOut])
async def get_notifications(
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> list[RoutineNotificationOut]:
    return [
        RoutineNotificationOut(
            id=run.id,
            routine_id=run.routine_id,
            routine_name=name,
            conversation_id=run.conversation_id,
            finished_at=run.finished_at or run.created_at,
        )
        for run, name in await routines.list_run_notifications(session, user)
        if run.conversation_id is not None
    ]


@router.get("/routines/stream")
async def stream_notifications(
    request: Request,
    user: User = Depends(current_active_user),
    redis: Redis = Depends(get_redis),
    sleep: Callable[[float], Awaitable[None]] = Depends(get_stream_sleep),
) -> StreamingResponse:
    async def active_payload() -> str:
        async with user_session(user.id) as session:
            items = await get_notifications(user=user, session=session)
        return json.dumps([item.model_dump(mode="json") for item in items])

    async def events() -> AsyncIterator[str]:
        pubsub = redis.pubsub()
        await pubsub.subscribe(f"routines:{user.id}")
        try:
            yield f"event: routines\ndata: {await active_payload()}\n\n"
            while not await request.is_disconnected():
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=20)
                if message:
                    yield f"event: routines\ndata: {await active_payload()}\n\n"
                else:
                    await sleep(0)
                    yield ": keepalive\n\n"
        finally:
            await pubsub.unsubscribe(f"routines:{user.id}")
            await pubsub.aclose()

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/routines", response_model=RoutineOut, status_code=201)
async def post_routine(
    body: RoutineCreate,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> RoutineOut:
    try:
        routine = await routines.create_routine(session, user, **body.model_dump())
    except routines.RoutineError as exc:
        _raise_routine_error(exc)
    return await _routine_out(session, user, routine)


@router.get("/routines", response_model=list[RoutineOut])
async def get_routines(
    limit: int = Query(default=100, ge=1, le=100),
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> list[RoutineOut]:
    try:
        items = await routines.list_routines(session, user, limit=limit)
    except routines.RoutineError as exc:
        _raise_routine_error(exc)
    return [await _routine_out(session, user, routine) for routine in items]


@router.patch("/routines/{routine_id}", response_model=RoutineOut)
async def patch_routine(
    routine_id: str,
    body: RoutineUpdate,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> RoutineOut:
    try:
        routine = await routines.update_routine(
            session, user, routine_id, body.model_dump(exclude_unset=True)
        )
    except routines.RoutineError as exc:
        _raise_routine_error(exc)
    if routine is None:
        raise HTTPException(status_code=404, detail="ROUTINE_NOT_FOUND")
    return await _routine_out(session, user, routine)


@router.delete("/routines/{routine_id}", status_code=204)
async def remove_routine(
    routine_id: str,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> Response:
    try:
        deleted = await routines.delete_routine(session, user, routine_id)
    except routines.RoutineError as exc:
        _raise_routine_error(exc)
    if not deleted:
        raise HTTPException(status_code=404, detail="ROUTINE_NOT_FOUND")
    return Response(status_code=204)


@router.post("/routines/{routine_id}/run-now", response_model=RoutineRunAccepted, status_code=202)
async def post_run_now(
    routine_id: str,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> RoutineRunAccepted:
    try:
        run = await routines.request_routine_run(session, user, routine_id)
    except routines.RoutineError as exc:
        _raise_routine_error(exc)
    if run is None:
        raise HTTPException(status_code=404, detail="ROUTINE_NOT_FOUND")
    session.info.setdefault("after_commit", []).append(
        lambda: routines.enqueue_routine_run(user.id, routine_id, run.id)
    )
    return RoutineRunAccepted(id=run.id, routine_id=routine_id, status="queued")


@router.post("/routines/runs/{run_id}/dismiss", status_code=204)
async def post_dismiss_notification(
    run_id: str,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> Response:
    try:
        dismissed = await routines.dismiss_run_notification(session, user, run_id)
    except routines.RoutineError as exc:
        _raise_routine_error(exc)
    if not dismissed:
        raise HTTPException(status_code=404, detail="ROUTINE_RUN_NOT_FOUND")
    return Response(status_code=204)
