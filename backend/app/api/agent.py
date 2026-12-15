"""Agent policy, pending actions and the audit trail (chat module)."""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_user_scoped_session
from app.auth.manager import current_active_user
from app.db.models import AgentAction, AuditLog, User
from app.modules.guard import require_module
from app.services import agent_actions, agent_settings, audit, conversations
from app.storage.base import Storage
from app.storage.deps import get_storage

router = APIRouter(tags=["agent"], dependencies=[Depends(require_module("chat"))])


class AgentSettingsOut(BaseModel):
    write_mode: Literal["ask", "allow"]
    knowledge_auto_write: bool


class AgentSettingsIn(BaseModel):
    write_mode: Literal["ask", "allow"] | None = None
    knowledge_auto_write: bool | None = None


class MasterPromptIn(BaseModel):
    master_prompt: str = Field(min_length=1, max_length=agent_settings.MAX_MASTER_PROMPT_LENGTH)


class MasterPromptOut(BaseModel):
    master_prompt: str


class AgentActionOut(BaseModel):
    id: str
    conversation_id: str
    message_id: str | None
    tool: str
    arguments: dict
    status: Literal["pending", "approved", "rejected", "failed"]
    created_at: datetime
    decided_at: datetime | None

    @classmethod
    def from_model(cls, item: AgentAction) -> "AgentActionOut":
        public_arguments = {key: value for key, value in item.arguments.items() if not key.startswith("_")}
        return cls(
            id=item.id, conversation_id=item.conversation_id, message_id=item.message_id, tool=item.tool,
            arguments=public_arguments, status=item.status,  # type: ignore[arg-type]
            created_at=item.created_at, decided_at=item.decided_at,
        )


class AuditEntryOut(BaseModel):
    id: str
    actor: str
    action: str
    target_type: str
    target_id: str | None
    created_at: datetime

    @classmethod
    def from_model(cls, item: AuditLog) -> "AuditEntryOut":
        return cls(
            id=item.id, actor=item.actor, action=item.action, target_type=item.target_type,
            target_id=item.target_id, created_at=item.created_at,
        )


@router.get("/agent/settings", response_model=AgentSettingsOut)
async def get_agent_settings(
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AgentSettingsOut:
    return AgentSettingsOut(
        write_mode=await agent_settings.get_write_mode(session, user),
        knowledge_auto_write=await agent_settings.get_knowledge_auto_write(session, user),
    )


@router.put("/agent/settings", response_model=AgentSettingsOut)
async def put_agent_settings(
    body: AgentSettingsIn,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AgentSettingsOut:
    if body.write_mode is not None:
        await agent_settings.set_write_mode(session, user, body.write_mode)
    if body.knowledge_auto_write is not None:
        await agent_settings.set_knowledge_auto_write(session, user, body.knowledge_auto_write)
    return AgentSettingsOut(
        write_mode=await agent_settings.get_write_mode(session, user),
        knowledge_auto_write=await agent_settings.get_knowledge_auto_write(session, user),
    )


@router.get("/agent/master-prompt", response_model=MasterPromptOut)
async def get_master_prompt(
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> MasterPromptOut:
    return MasterPromptOut(master_prompt=await agent_settings.get_master_prompt(session, user))


@router.put("/agent/master-prompt", response_model=MasterPromptOut)
async def put_master_prompt(
    body: MasterPromptIn,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> MasterPromptOut:
    try:
        value = await agent_settings.set_master_prompt(session, user, body.master_prompt)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="INVALID_MASTER_PROMPT") from exc
    return MasterPromptOut(master_prompt=value)


@router.post("/agent/master-prompt/reset", response_model=MasterPromptOut)
async def post_master_prompt_reset(
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> MasterPromptOut:
    return MasterPromptOut(master_prompt=await agent_settings.reset_master_prompt(session, user))


@router.get("/conversations/{conversation_id}/actions", response_model=list[AgentActionOut])
async def get_conversation_actions(
    conversation_id: str,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> list[AgentActionOut]:
    if await conversations.get_conversation(session, user, conversation_id) is None:
        raise HTTPException(status_code=404, detail="CONVERSATION_NOT_FOUND")
    return [
        AgentActionOut.from_model(item)
        for item in await agent_actions.list_for_conversation(session, user, conversation_id)
    ]


async def _decide(
    session: AsyncSession, user: User, action_id: str, approve: bool, storage: Storage
) -> AgentActionOut:
    try:
        return AgentActionOut.from_model(await agent_actions.decide(session, user, action_id, approve, storage))
    except agent_actions.ActionNotFound as exc:
        raise HTTPException(status_code=404, detail="ACTION_NOT_FOUND") from exc
    except agent_actions.ActionNotPending as exc:
        raise HTTPException(status_code=409, detail="ACTION_NOT_PENDING") from exc


@router.post("/agent/actions/{action_id}/approve", response_model=AgentActionOut)
async def approve_action(
    action_id: str,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
    storage: Storage = Depends(get_storage),
) -> AgentActionOut:
    return await _decide(session, user, action_id, True, storage)


@router.post("/agent/actions/{action_id}/reject", response_model=AgentActionOut)
async def reject_action(
    action_id: str,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
    storage: Storage = Depends(get_storage),
) -> AgentActionOut:
    return await _decide(session, user, action_id, False, storage)


@router.get("/agent/audit", response_model=list[AuditEntryOut])
async def get_audit_log(
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> list[AuditEntryOut]:
    return [AuditEntryOut.from_model(item) for item in await audit.list_entries(session, user)]
