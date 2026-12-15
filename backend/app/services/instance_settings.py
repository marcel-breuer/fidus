"""Instance-wide settings that override environment defaults at runtime."""

import json
from dataclasses import dataclass
from typing import get_args

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import RegistrationMode, get_settings
from app.db.models import InstanceSetting, User
from app.services import audit

_REGISTRATION_KEY = "registration_mode"
_MODES: tuple[str, ...] = get_args(RegistrationMode)
_QUOTAS_KEY = "monthly_quotas"
_ALLOW_USER_AI_KEYS_KEY = "allow_user_ai_keys"
_ALLOW_SERVER_KEY_FALLBACK_KEY = "allow_server_key_fallback"


@dataclass(frozen=True)
class MonthlyQuotas:
    monthly_token_limit: int | None = None
    monthly_transcription_minutes: int | None = None


@dataclass(frozen=True)
class AIKeySettings:
    allow_user_ai_keys: bool = True
    allow_server_key_fallback: bool = True


class InvalidRegistrationModeError(ValueError):
    """Raised for a registration mode outside open, invite-only and closed."""


async def get_ai_key_settings(session: AsyncSession) -> AIKeySettings:
    """Return the persisted AI key policy, defaulting both switches to enabled."""
    user_keys_row = await session.get(InstanceSetting, _ALLOW_USER_AI_KEYS_KEY)
    fallback_row = await session.get(InstanceSetting, _ALLOW_SERVER_KEY_FALLBACK_KEY)
    return AIKeySettings(
        allow_user_ai_keys=user_keys_row is None or user_keys_row.value == "true",
        allow_server_key_fallback=fallback_row is None or fallback_row.value == "true",
    )


async def user_keys_allowed(session: AsyncSession) -> bool:
    return (await get_ai_key_settings(session)).allow_user_ai_keys


async def server_key_fallback_allowed(session: AsyncSession) -> bool:
    return (await get_ai_key_settings(session)).allow_server_key_fallback


async def set_ai_key_settings(
    session: AsyncSession,
    admin: User,
    settings: AIKeySettings,
) -> AIKeySettings:
    if not admin.is_superuser or not admin.is_active:
        raise PermissionError("ADMIN_REQUIRED")
    previous = await get_ai_key_settings(session)
    if previous == settings:
        return settings
    values = {
        _ALLOW_USER_AI_KEYS_KEY: settings.allow_user_ai_keys,
        _ALLOW_SERVER_KEY_FALLBACK_KEY: settings.allow_server_key_fallback,
    }
    for key, enabled in values.items():
        row = await session.get(InstanceSetting, key)
        if row is None:
            session.add(InstanceSetting(key=key, value=str(enabled).lower(), updated_by=admin.id))
        else:
            row.value = str(enabled).lower()
            row.updated_by = admin.id
    await audit.record(
        session,
        admin,
        "admin.ai_key_settings.set",
        "instance_setting",
        None,
        details={
            "from": {
                "allow_user_ai_keys": previous.allow_user_ai_keys,
                "allow_server_key_fallback": previous.allow_server_key_fallback,
            },
            "to": {
                "allow_user_ai_keys": settings.allow_user_ai_keys,
                "allow_server_key_fallback": settings.allow_server_key_fallback,
            },
        },
        actor="admin",
    )
    return settings


async def get_registration_mode(session: AsyncSession) -> RegistrationMode:
    """The admin-set mode when one exists, otherwise the REGISTRATION_MODE default."""
    row = await session.get(InstanceSetting, _REGISTRATION_KEY)
    if row is not None and row.value in _MODES:
        return row.value  # type: ignore[return-value]
    return get_settings().registration_mode


async def has_registration_override(session: AsyncSession) -> bool:
    return await session.get(InstanceSetting, _REGISTRATION_KEY) is not None


async def get_quotas(session: AsyncSession) -> MonthlyQuotas:
    row = await session.get(InstanceSetting, _QUOTAS_KEY)
    if row is None:
        return MonthlyQuotas()
    try:
        values = json.loads(row.value)
        return MonthlyQuotas(**values)
    except (TypeError, ValueError):
        return MonthlyQuotas()


async def set_quotas(
    session: AsyncSession, admin: User, quotas: MonthlyQuotas
) -> MonthlyQuotas:
    if not admin.is_superuser or not admin.is_active:
        raise PermissionError("ADMIN_REQUIRED")
    previous = await get_quotas(session)
    row = await session.get(InstanceSetting, _QUOTAS_KEY)
    if row is None:
        session.add(InstanceSetting(
            key=_QUOTAS_KEY, value=json.dumps(quotas.__dict__), updated_by=admin.id
        ))
    else:
        row.value = json.dumps(quotas.__dict__)
        row.updated_by = admin.id
    if previous != quotas:
        await audit.record(
            session, admin, "admin.quotas.set", "instance_setting", _QUOTAS_KEY,
            {"from": previous.__dict__, "to": quotas.__dict__}, actor="admin",
        )
    return quotas


async def set_registration_mode(
    session: AsyncSession, admin: User, mode: str
) -> RegistrationMode:
    if not admin.is_superuser:
        raise PermissionError("ADMIN_REQUIRED")
    if mode not in _MODES:
        raise InvalidRegistrationModeError(mode)
    previous = await get_registration_mode(session)
    row = await session.get(InstanceSetting, _REGISTRATION_KEY)
    if row is None:
        session.add(InstanceSetting(key=_REGISTRATION_KEY, value=mode, updated_by=admin.id))
    else:
        row.value = mode
        row.updated_by = admin.id
    await audit.record(
        session, admin, "admin.registration_mode.set", "instance_setting", None,
        {"from": previous, "to": mode}, actor="admin",
    )
    return mode  # type: ignore[return-value]
