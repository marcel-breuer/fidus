"""Pending agent writes and the user's decision on them."""

import logging
from datetime import UTC, datetime

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentAction, User
from app.services import agent_tools, audit, knowledge, module_settings
from app.storage.base import Storage

logger = logging.getLogger(__name__)


class ActionNotFound(Exception):
    """The action is missing or belongs to another user."""


class ActionNotPending(Exception):
    """The action was already decided."""


async def outcome_context(session: AsyncSession, user: User, conversation_id: str, action_id: str) -> str:
    action = await session.scalar(select(AgentAction).where(
        AgentAction.id == action_id, AgentAction.user_id == user.id,
        AgentAction.conversation_id == conversation_id,
    ))
    if action is None:
        raise ActionNotFound
    if action.status == "pending":
        raise ActionNotPending
    decision = {"approved": "approved", "rejected": "rejected"}.get(action.status, "could not complete")
    return (
        f"The user {decision} the proposed {action.tool} action. Outcome: {action.status}. "
        "Continue the conversation and acknowledge this result."
    )


async def knowledge_notice_for_action(
    session: AsyncSession,
    user: User,
    conversation_id: str,
    action_id: str,
    storage: Storage,
) -> dict[str, str | int] | None:
    action = await session.scalar(select(AgentAction).where(
        AgentAction.id == action_id,
        AgentAction.user_id == user.id,
        AgentAction.conversation_id == conversation_id,
    ))
    if action is None or action.status != "approved" or action.tool != "update_knowledge_page":
        return None
    tool = agent_tools.REGISTRY[action.tool]
    try:
        arguments = tool.input_model.model_validate(action.arguments)
        page = await knowledge.read_page(session, storage, user, arguments.path)
    except (ValidationError, knowledge.KnowledgeError):
        return None
    if page is None:
        return None
    return {"path": page.path, "version": page.version.version, "href": knowledge.version_href(page)}


async def filing_notice_for_action(
    session: AsyncSession, user: User, conversation_id: str, action_id: str
) -> dict[str, object] | None:
    action = await session.scalar(select(AgentAction).where(
        AgentAction.id == action_id,
        AgentAction.user_id == user.id,
        AgentAction.conversation_id == conversation_id,
    ))
    if action is None or action.status != "approved" or action.tool != "file_chat_attachments":
        return None
    notice = action.arguments.get("_filing_notice")
    return notice if isinstance(notice, dict) else None


async def create_pending(
    session: AsyncSession, user: User, conversation_id: str, message_id: str | None,
    tool: str, arguments: dict,
) -> AgentAction:
    action = AgentAction(
        user_id=user.id, conversation_id=conversation_id, message_id=message_id,
        tool=tool, arguments=arguments, status="pending",
    )
    session.add(action)
    await session.flush()
    return action


async def list_for_conversation(session: AsyncSession, user: User, conversation_id: str) -> list[AgentAction]:
    return list((await session.scalars(
        select(AgentAction)
        .where(AgentAction.user_id == user.id, AgentAction.conversation_id == conversation_id)
        .order_by(AgentAction.created_at, AgentAction.id)
    )).all())


async def decide(
    session: AsyncSession, user: User, action_id: str, approve: bool, storage: Storage | None = None
) -> AgentAction:
    """Run (approve) or discard (reject) a pending action. Only the owner can decide, once."""
    action = await session.scalar(
        select(AgentAction)
        .where(AgentAction.id == action_id, AgentAction.user_id == user.id)
        .with_for_update()
    )
    if action is None:
        raise ActionNotFound
    if action.status != "pending":
        raise ActionNotPending
    action.decided_at = datetime.now(UTC)
    if not approve:
        action.status = "rejected"
        await session.flush()
        await audit.record(
            session, user, "agent.action.reject", "agent_action", action.id, actor="user"
        )
        return action
    action.status = "failed"
    tool = agent_tools.REGISTRY.get(action.tool)
    enabled = await module_settings.enabled_module_keys(session)
    if tool is not None and tool.write and (tool.module is None or tool.module in enabled):
        try:
            public_arguments = {key: value for key, value in action.arguments.items() if not key.startswith("_")}
            arguments = tool.input_model.model_validate(public_arguments)
            attachment_ids = action.arguments.get("_attachment_ids", [])
            if not isinstance(attachment_ids, list) or not all(isinstance(item, str) for item in attachment_ids):
                attachment_ids = []
            # The savepoint keeps a failed tool from discarding the recorded decision.
            async with session.begin_nested():
                context = agent_tools.ToolContext(
                    user=user, session=session, storage=storage, conversation_id=action.conversation_id,
                    attachment_ids=tuple(attachment_ids),
                )
                output = await agent_tools.run_tool(context, tool, arguments)
                if tool.name == "file_chat_attachments" and output.ui_notice is not None:
                    notice = output.ui_notice.get("knowledge_filed")
                    if isinstance(notice, dict):
                        action.arguments = {**action.arguments, "_filing_notice": notice}
            action.status = "approved"
        except (ValidationError, agent_tools.ToolError):
            await _discard_blobs(session)
            pass
        except Exception:
            logger.warning("Agent action %s failed", action.id, exc_info=True)
            await _discard_blobs(session)
    await session.flush()
    return action


async def _discard_blobs(session: AsyncSession) -> None:
    """Remove storage objects written by an action that rolled back to its savepoint."""
    for storage, key in session.info.pop("file_storage_cleanup", []):
        if await storage.exists(key):
            await storage.delete(key)
