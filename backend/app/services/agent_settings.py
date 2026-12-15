"""Per-user agent policy."""

from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.prompts import DEFAULT_MASTER_PROMPT
from app.db.models import AgentSetting, User
from app.services import audit

type WriteMode = Literal["ask", "allow"]
MAX_MASTER_PROMPT_LENGTH = 5000
DEFAULT_KNOWLEDGE_AUTO_WRITE = True


async def get_write_mode(session: AsyncSession, user: User) -> WriteMode:
    setting = await session.get(AgentSetting, user.id)
    return "allow" if setting is not None and setting.write_mode == "allow" else "ask"


async def set_write_mode(session: AsyncSession, user: User, mode: WriteMode) -> WriteMode:
    setting = await session.get(AgentSetting, user.id)
    if setting is None:
        session.add(AgentSetting(user_id=user.id, write_mode=mode))
    else:
        setting.write_mode = mode
    await session.flush()
    return mode


async def get_knowledge_auto_write(session: AsyncSession, user: User) -> bool:
    setting = await session.get(AgentSetting, user.id)
    return DEFAULT_KNOWLEDGE_AUTO_WRITE if setting is None else setting.knowledge_auto_write


async def set_knowledge_auto_write(session: AsyncSession, user: User, enabled: bool) -> bool:
    setting = await session.get(AgentSetting, user.id)
    if setting is None:
        setting = AgentSetting(user_id=user.id, knowledge_auto_write=enabled)
        session.add(setting)
    else:
        setting.knowledge_auto_write = enabled
    await session.flush()
    return enabled


async def get_master_prompt(session: AsyncSession, user: User) -> str:
    setting = await session.get(AgentSetting, user.id)
    if setting is None or setting.master_prompt is None:
        return DEFAULT_MASTER_PROMPT
    return setting.master_prompt


async def set_master_prompt(session: AsyncSession, user: User, prompt: str) -> str:
    normalized = prompt.strip()
    if not normalized or len(normalized) > MAX_MASTER_PROMPT_LENGTH:
        raise ValueError("INVALID_MASTER_PROMPT")
    setting = await session.get(AgentSetting, user.id)
    if setting is None:
        setting = AgentSetting(user_id=user.id, master_prompt=normalized)
        session.add(setting)
    else:
        setting.master_prompt = normalized
    await audit.record(session, user, "master_prompt.update", "master_prompt", None, actor="user")
    await session.flush()
    return normalized


async def reset_master_prompt(session: AsyncSession, user: User) -> str:
    setting = await session.get(AgentSetting, user.id)
    if setting is not None:
        setting.master_prompt = None
    await audit.record(session, user, "master_prompt.reset", "master_prompt", None, actor="user")
    await session.flush()
    return DEFAULT_MASTER_PROMPT
