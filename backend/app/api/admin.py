"""Admin-only user management and registration mode. Thin adapters over the services."""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_user_scoped_session
from app.auth.manager import current_active_user
from app.config import RegistrationMode, get_settings
from app.db.models import User
from app.services import admin_users, audit, instance_settings, pagination, usage

router = APIRouter(prefix="/admin", tags=["admin"])


async def current_admin(user: User = Depends(current_active_user)) -> User:
    if not user.is_superuser:
        raise HTTPException(status_code=403, detail="ADMIN_REQUIRED")
    return user


class AdminUserOut(BaseModel):
    id: str
    email: str
    role: Literal["admin", "member"]
    is_active: bool
    created_at: datetime


class AdminUsersPage(BaseModel):
    items: list[AdminUserOut]
    next_cursor: str | None


class AdminAuditEntryOut(BaseModel):
    id: str
    user_id: str
    actor: str
    action: str
    target_type: str
    target_id: str | None
    created_at: datetime


class AdminAuditPage(BaseModel):
    items: list[AdminAuditEntryOut]
    next_cursor: str | None


class AdminUsageOut(BaseModel):
    email: str
    chat_requests: int
    input_tokens: int
    output_tokens: int
    transcription_seconds: int
    embedding_chunks: int
    mcp_calls: int


class AdminUsagePage(BaseModel):
    items: list[AdminUsageOut]
    next_cursor: str | None


class AdminUserUpdate(BaseModel):
    is_active: bool | None = None
    role: Literal["admin", "member"] | None = None

    @model_validator(mode="after")
    def _not_empty(self) -> "AdminUserUpdate":
        if self.is_active is None and self.role is None:
            raise ValueError("is_active or role is required")
        return self


class RegistrationOut(BaseModel):
    mode: RegistrationMode
    default: RegistrationMode
    overridden: bool


class RegistrationUpdate(BaseModel):
    mode: RegistrationMode


class QuotasOut(BaseModel):
    monthly_token_limit: int | None
    monthly_transcription_minutes: int | None


class QuotasUpdate(QuotasOut):
    monthly_token_limit: int | None = Field(default=None, ge=1)
    monthly_transcription_minutes: int | None = Field(default=None, ge=1)


class AIKeySettingsOut(BaseModel):
    allow_user_ai_keys: bool
    allow_server_key_fallback: bool


class AIKeySettingsUpdate(AIKeySettingsOut):
    pass


def _user_out(user: User) -> AdminUserOut:
    return AdminUserOut(
        id=user.id, email=user.email, role="admin" if user.is_superuser else "member",
        is_active=user.is_active, created_at=user.created_at,
    )


async def _registration_out(session: AsyncSession) -> RegistrationOut:
    return RegistrationOut(
        mode=await instance_settings.get_registration_mode(session),
        default=get_settings().registration_mode,
        overridden=await instance_settings.has_registration_override(session),
    )


@router.get("/users", response_model=AdminUsersPage)
async def get_users(
    q: str = Query(default="", max_length=254),
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
    admin: User = Depends(current_admin),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AdminUsersPage:
    try:
        decoded = pagination.decode_cursor(cursor)
    except pagination.InvalidCursor as exc:
        raise HTTPException(status_code=400, detail="INVALID_CURSOR") from exc
    rows = await admin_users.list_users(
        session, admin, query=q.strip(),
        before_created_at=decoded.created_at if decoded else None,
        before_id=decoded.item_id if decoded else None,
        limit=limit,
    )
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = pagination.encode_cursor(last.created_at, last.id)
        rows = rows[:limit]
    return AdminUsersPage(items=[_user_out(user) for user in rows], next_cursor=next_cursor)


@router.get("/audit", response_model=AdminAuditPage)
async def get_admin_audit(
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
    admin: User = Depends(current_admin),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AdminAuditPage:
    try:
        decoded = pagination.decode_cursor(cursor)
    except pagination.InvalidCursor as exc:
        raise HTTPException(status_code=400, detail="INVALID_CURSOR") from exc
    rows = await audit.list_instance_entries(
        session,
        admin,
        before_created_at=decoded.created_at if decoded else None,
        before_id=decoded.item_id if decoded else None,
        limit=limit + 1,
    )
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = pagination.encode_cursor(last["created_at"], str(last["id"]))
        rows = rows[:limit]
    return AdminAuditPage(items=[AdminAuditEntryOut(**row) for row in rows], next_cursor=next_cursor)


@router.get("/usage", response_model=AdminUsagePage)
async def get_admin_usage(
    days: int = Query(default=usage.DEFAULT_DAYS, ge=1, le=usage.MAX_DAYS),
    cursor: str | None = Query(default=None, max_length=512),
    admin: User = Depends(current_admin),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AdminUsagePage:
    try:
        after_email = pagination.decode_value_cursor(cursor, max_length=254)
    except pagination.InvalidCursor as exc:
        raise HTTPException(status_code=400, detail="INVALID_CURSOR") from exc
    rows = await usage.admin_summary(session, admin, days=days, after_email=after_email, limit=101)
    next_cursor = pagination.encode_value_cursor(rows[100]["email"]) if len(rows) > 100 else None
    return AdminUsagePage(
        items=[AdminUsageOut(**row) for row in rows[:100]], next_cursor=next_cursor
    )


@router.patch("/users/{user_id}", response_model=AdminUserOut)
async def patch_user(
    user_id: str,
    body: AdminUserUpdate,
    admin: User = Depends(current_admin),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AdminUserOut:
    try:
        user = await admin_users.update_user(
            session, admin, user_id,
            is_active=body.is_active,
            is_admin=None if body.role is None else body.role == "admin",
        )
    except admin_users.UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail="USER_NOT_FOUND") from exc
    except admin_users.SelfLockoutError as exc:
        raise HTTPException(status_code=409, detail="CANNOT_MODIFY_SELF") from exc
    except admin_users.LastAdminError as exc:
        raise HTTPException(status_code=409, detail="LAST_ADMIN_REQUIRED") from exc
    return _user_out(user)


@router.get("/registration", response_model=RegistrationOut)
async def get_registration(
    _admin: User = Depends(current_admin),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> RegistrationOut:
    return await _registration_out(session)


@router.put("/registration", response_model=RegistrationOut)
async def put_registration(
    body: RegistrationUpdate,
    admin: User = Depends(current_admin),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> RegistrationOut:
    await instance_settings.set_registration_mode(session, admin, body.mode)
    return await _registration_out(session)


@router.get("/quotas", response_model=QuotasOut)
async def get_quotas(
    _admin: User = Depends(current_admin),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> QuotasOut:
    return QuotasOut(**(await instance_settings.get_quotas(session)).__dict__)


@router.put("/quotas", response_model=QuotasOut)
async def put_quotas(
    body: QuotasUpdate,
    admin: User = Depends(current_admin),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> QuotasOut:
    try:
        quotas = instance_settings.MonthlyQuotas(**body.model_dump())
        await instance_settings.set_quotas(session, admin, quotas)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="ADMIN_REQUIRED") from exc
    return QuotasOut(**quotas.__dict__)


@router.get("/ai-settings", response_model=AIKeySettingsOut)
async def get_ai_key_settings(
    _admin: User = Depends(current_admin),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AIKeySettingsOut:
    return AIKeySettingsOut(**(await instance_settings.get_ai_key_settings(session)).__dict__)


@router.put("/ai-settings", response_model=AIKeySettingsOut)
async def put_ai_key_settings(
    body: AIKeySettingsUpdate,
    admin: User = Depends(current_admin),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AIKeySettingsOut:
    try:
        settings = instance_settings.AIKeySettings(**body.model_dump())
        await instance_settings.set_ai_key_settings(session, admin, settings)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="ADMIN_REQUIRED") from exc
    return AIKeySettingsOut(**settings.__dict__)
