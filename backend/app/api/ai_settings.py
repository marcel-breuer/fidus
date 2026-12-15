"""REST adapters for owner-scoped AI preferences."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_user_scoped_session
from app.auth.manager import current_active_user
from app.auth.rate_limit import enforce_user_rate_limit
from app.db.models import AIFunction, AIProvider, User
from app.services import ai_settings

router = APIRouter(tags=["ai settings"])


class EmbeddingReindexOut(BaseModel):
    status: Literal["queued", "running", "completed", "failed"]
    processed_chunks: int
    total_chunks: int
    error_code: str | None


class FunctionSettingsOut(BaseModel):
    provider: AIProvider
    model: str
    default_provider: AIProvider
    default_model: str
    enabled: bool | None
    allowed_providers: list[AIProvider]
    reindex: EmbeddingReindexOut | None = None


class ProviderSettingsOut(BaseModel):
    has_key: bool


class AISettingsOut(BaseModel):
    functions: dict[str, FunctionSettingsOut]
    providers: dict[str, ProviderSettingsOut]
    allow_user_ai_keys: bool
    allow_server_key_fallback: bool


class FunctionSettingsIn(BaseModel):
    provider: AIProvider
    model: str | None = Field(default=None, max_length=ai_settings.MAX_MODEL_LENGTH)
    enabled: bool | None = None


class APIKeyIn(BaseModel):
    api_key: SecretStr = Field(min_length=1, max_length=ai_settings.MAX_API_KEY_LENGTH)


class ProviderKeyOut(BaseModel):
    provider: AIProvider
    has_key: Literal[True]


class ConnectionTestOut(BaseModel):
    ok: bool
    error: Literal[
        "KEY_NOT_CONFIGURED", "USER_KEY_REQUIRED", "PROVIDER_NOT_ALLOWED",
        "INVALID_API_KEY", "MODEL_UNAVAILABLE", "CONNECTION_FAILED", "INVALID_EMBEDDING_DIMENSIONS"
    ] | None = None


def get_connection_tester() -> ai_settings.ConnectionTester:
    return ai_settings.DefaultConnectionTester()


def _invalid_setting(exc: ai_settings.InvalidAISetting) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))


@router.get("/ai-settings", response_model=AISettingsOut)
async def get_ai_settings(
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> AISettingsOut:
    return AISettingsOut(**(await ai_settings.get_settings_for_user(session, user)))


@router.put("/ai-settings/functions/{function}", response_model=FunctionSettingsOut)
async def put_function_settings(
    function: AIFunction,
    body: FunctionSettingsIn,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
    tester: ai_settings.ConnectionTester = Depends(get_connection_tester),
) -> FunctionSettingsOut:
    try:
        if function is AIFunction.EMBEDDING:
            await ai_settings.update_embedding_function(session, user, body.provider, body.model, tester)
        else:
            await ai_settings.update_function(
                session, user, function, body.provider, body.model, body.enabled
            )
        result = await ai_settings.get_settings_for_user(session, user)
    except ai_settings.InvalidAISetting as exc:
        raise _invalid_setting(exc) from exc
    return FunctionSettingsOut(**result["functions"][function.value])  # type: ignore[index,arg-type]


@router.delete("/ai-settings/functions/{function}", response_model=FunctionSettingsOut)
async def delete_function_settings(
    function: AIFunction,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
    tester: ai_settings.ConnectionTester = Depends(get_connection_tester),
) -> FunctionSettingsOut:
    try:
        if function is AIFunction.EMBEDDING:
            await ai_settings.reset_embedding_function(session, user, tester)
        else:
            await ai_settings.reset_function(session, user, function)
    except ai_settings.InvalidAISetting as exc:
        raise _invalid_setting(exc) from exc
    result = await ai_settings.get_settings_for_user(session, user)
    return FunctionSettingsOut(**result["functions"][function.value])  # type: ignore[index,arg-type]


@router.put("/ai-settings/keys/{provider}", response_model=ProviderKeyOut)
async def put_provider_key(
    provider: AIProvider,
    body: APIKeyIn,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> ProviderKeyOut:
    try:
        await ai_settings.set_key(session, user, provider, body.api_key.get_secret_value())
    except ai_settings.InvalidAISetting as exc:
        raise _invalid_setting(exc) from exc
    return ProviderKeyOut(provider=provider, has_key=True)


@router.delete("/ai-settings/keys/{provider}", status_code=204)
async def delete_provider_key(
    provider: AIProvider,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
) -> Response:
    try:
        await ai_settings.clear_key(session, user, provider)
    except ai_settings.InvalidAISetting as exc:
        raise _invalid_setting(exc) from exc
    return Response(status_code=204)


@router.post(
    "/ai-settings/test-connection/{function}",
    response_model=ConnectionTestOut,
    dependencies=[Depends(enforce_user_rate_limit("ai_settings_test_connection"))],
)
async def post_test_connection(
    function: AIFunction,
    user: User = Depends(current_active_user),
    session: AsyncSession = Depends(get_user_scoped_session),
    tester: ai_settings.ConnectionTester = Depends(get_connection_tester),
) -> ConnectionTestOut:
    result = await ai_settings.test_connection(session, user, function, tester)
    return ConnectionTestOut(ok=result.ok, error=result.error)  # type: ignore[arg-type]
