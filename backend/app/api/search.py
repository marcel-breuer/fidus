"""REST adapter for owner-scoped command palette search."""

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.deps import get_optional_embedding_provider
from app.ai.providers import EmbeddingProvider
from app.api.deps import get_user_scoped_session
from app.auth.manager import current_active_user
from app.auth.rate_limit import enforce_user_rate_limit
from app.db.models import User
from app.services.global_search import global_search
from app.storage.base import Storage
from app.storage.deps import get_storage

router = APIRouter(
    tags=["search"],
    dependencies=[Depends(enforce_user_rate_limit("chat"))],
)


class GlobalSearchResult(BaseModel):
    id: str
    type: Literal["file", "knowledge", "conversation", "task"]
    title: str
    snippet: str
    href: str


class GlobalSearchOut(BaseModel):
    results: list[GlobalSearchResult]


@router.get("/search/global", response_model=GlobalSearchOut)
async def get_global_search(
    q: str = Query(min_length=3, max_length=2000),
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
    embedder: EmbeddingProvider | None = Depends(get_optional_embedding_provider),
    storage: Storage = Depends(get_storage),
) -> GlobalSearchOut:
    results = await global_search(session, user, q, embedder, storage)
    return GlobalSearchOut(results=[GlobalSearchResult.model_validate(item) for item in results])
