"""HTTP transport of the MCP endpoint: streamable HTTP with JSON responses and no server stream."""

import inspect
import json

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from app.ai.deps import get_chat_provider, get_embedding_provider, get_web_search_provider
from app.ai.provider_factory import ProviderUnavailable, close_provider, resolve_provider
from app.ai.providers import ChatProvider, WebSearchProvider
from app.db.models import AIFunction
from app.db.session import user_session
from app.mcp.auth import McpPrincipal, current_mcp_principal
from app.mcp.protocol import (
    INVALID_REQUEST,
    PARSE_ERROR,
    SUPPORTED_PROTOCOL_VERSIONS,
    JsonRpcError,
    McpContext,
    handle_message,
)
from app.mcp.tools import ToolError
from app.storage.base import Storage
from app.storage.deps import get_storage

MAX_BODY_BYTES = 1024 * 1024

router = APIRouter(prefix="/mcp", include_in_schema=False)


class _LazyEmbedder:
    """Resolves the embedding provider on first use so that initialize and tools/list keep
    working when no provider key is configured. Honors dependency overrides used by tests."""

    def __init__(self, request: Request, principal: McpPrincipal) -> None:
        self._request = request
        self._principal = principal

    async def embed(self, texts: list[str]) -> list[list[float]]:
        factory = self._request.app.dependency_overrides.get(get_embedding_provider)
        if factory is not None:
            provider = factory()
            if inspect.isawaitable(provider):
                provider = await provider
            return await provider.embed(texts)
        try:
            async with user_session(self._principal.user.id) as session:
                provider = await resolve_provider(session, self._principal.user, AIFunction.EMBEDDING)
        except ProviderUnavailable as exc:
            raise ToolError(exc.code) from exc
        try:
            return await provider.embed(texts)
        finally:
            await close_provider(provider)


async def _chat_provider(request: Request, principal: McpPrincipal) -> ChatProvider:
    factory = request.app.dependency_overrides.get(get_chat_provider)
    if factory is not None:
        provider = factory()
        return await provider if inspect.isawaitable(provider) else provider
    async with user_session(principal.user.id) as session:
        return await resolve_provider(session, principal.user, AIFunction.CHAT)


async def _web_search_provider(request: Request, principal: McpPrincipal) -> WebSearchProvider | None:
    factory = request.app.dependency_overrides.get(get_web_search_provider)
    if factory is not None:
        provider = factory()
        return await provider if inspect.isawaitable(provider) else provider
    try:
        async with user_session(principal.user.id) as session:
            return await resolve_provider(session, principal.user, AIFunction.WEB_SEARCH)
    except ProviderUnavailable:
        return None


def _error(code: int, message: str, status: int) -> JSONResponse:
    return JSONResponse(JsonRpcError(code, message).body(None), status_code=status)


@router.post("")
@router.post("/")
async def post_mcp(
    request: Request,
    principal: McpPrincipal = Depends(current_mcp_principal),
    storage: Storage = Depends(get_storage),
) -> Response:
    version = request.headers.get("mcp-protocol-version")
    if version is not None and version not in SUPPORTED_PROTOCOL_VERSIONS:
        return _error(INVALID_REQUEST, "Unsupported MCP-Protocol-Version", 400)
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        return _error(INVALID_REQUEST, "Request too large", 413)
    try:
        message = json.loads(body)
    except ValueError:
        return _error(PARSE_ERROR, "Parse error", 400)
    if isinstance(message, list):
        return _error(INVALID_REQUEST, "Batch requests are not supported", 400)

    web_search = None
    params = message.get("params") if isinstance(message, dict) else None
    if isinstance(params, dict) and params.get("name") == "ask_assistant":
        web_search = await _web_search_provider(request, principal)
    ctx = McpContext(
        principal=principal,
        open_session=lambda: user_session(principal.user.id),
        embedder=_LazyEmbedder(request, principal),
        storage=storage,
        chat_provider=lambda: _chat_provider(request, principal),
        web_search=web_search,
        rate_limit_store=principal.rate_limit_store,
    )
    try:
        response = await handle_message(message, ctx)
        if response is None:
            return Response(status_code=202)
        return JSONResponse(response)
    finally:
        if web_search is not None and hasattr(web_search, "client"):
            await close_provider(web_search)


@router.get("")
@router.get("/")
@router.delete("")
@router.delete("/")
async def unsupported_method() -> Response:
    # No server-to-client stream and no sessions to terminate.
    return Response(status_code=405, headers={"Allow": "POST"})
