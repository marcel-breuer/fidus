import logging

import httpx
import pytest
from sqlalchemy import func, select

from app.ai.deps import get_optional_embedding_provider
from app.ai.fakes import KeywordEmbeddingProvider
from app.db.models import Document, UsageRecord
from app.db.session import user_session
from app.services import usage
from app.worker.tasks import process_index_document
from tests.helpers import login, register


async def _login(client: httpx.AsyncClient, email: str) -> None:
	assert (await login(client, email)).status_code == 204
	client.headers["X-CSRF-Token"] = client.cookies.get("fidus_csrf") or ""


async def test_global_search_returns_indexed_knowledge_page_semantic_hit(
	client: httpx.AsyncClient, memory_storage
) -> None:
	registered = await register(client, "palette-knowledge@example.com")
	assert registered.status_code == 201
	user_id = registered.json()["id"]
	await _login(client, "palette-knowledge@example.com")
	updated = await client.put(
		"/api/v1/files/knowledge/pages/content",
		params={"path": "Ecology/Ecology.md"},
		json={"content": "# Ecology\n\nRare cyanobacteria shape the hidden microbial ecosystem."},
	)
	assert updated.status_code == 200
	async with user_session(user_id) as session:
		document_id = await session.scalar(select(Document.id).where(Document.node_id == updated.json()["node_id"]))
		assert document_id is not None
		assert (await session.get(Document, document_id)).source == "upload"
	await process_index_document(user_id, document_id, memory_storage, KeywordEmbeddingProvider())
	async with user_session(user_id) as session:
		before = await session.scalar(select(func.coalesce(func.sum(UsageRecord.quantity), 0)).where(
			UsageRecord.user_id == user_id, UsageRecord.metric == usage.EMBEDDING_CHUNKS
		))

	response = await client.get("/api/v1/search/global", params={"q": "rare cyanobacteria"})
	assert response.status_code == 200
	assert any(
		item["type"] == "knowledge" and item["title"] == "Ecology.md"
		for item in response.json()["results"]
	)
	async with user_session(user_id) as session:
		after = await session.scalar(select(func.coalesce(func.sum(UsageRecord.quantity), 0)).where(
			UsageRecord.user_id == user_id, UsageRecord.metric == usage.EMBEDDING_CHUNKS
		))
	assert after == before + 1


async def test_global_search_falls_back_to_title_results_when_embedding_fails(
	client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
	assert (await register(client, "palette-embedding-error@example.com")).status_code == 201
	await _login(client, "palette-embedding-error@example.com")
	created = await client.post(
		"/api/v1/files/text", json={"name": "Saffron Atlas.md", "content": "private page content"}
	)
	assert created.status_code == 201

	class FailingEmbedder:
		async def embed(self, texts: list[str]) -> list[list[float]]:
			raise RuntimeError(f"provider failed for {texts[0]}")

	app = client._transport.app
	app.dependency_overrides[get_optional_embedding_provider] = lambda: FailingEmbedder()
	caplog.set_level(logging.WARNING, logger="app.services.global_search")
	response = await client.get("/api/v1/search/global", params={"q": "Saffron Atlas"})

	assert response.status_code == 200
	assert any(item["title"] == "Saffron Atlas.md" for item in response.json()["results"])
	assert "Saffron Atlas" not in caplog.text


async def test_global_search_escapes_like_wildcards(client: httpx.AsyncClient) -> None:
	assert (await register(client, "palette-wildcard@example.com")).status_code == 201
	await _login(client, "palette-wildcard@example.com")
	created = await client.post("/api/v1/tasks", json={"title": "An unrelated task"})
	assert created.status_code == 201

	response = await client.get("/api/v1/search/global", params={"q": "%%%"})

	assert response.status_code == 200
	assert response.json()["results"] == []


async def test_global_search_is_owner_scoped_and_respects_disabled_modules(
	client: httpx.AsyncClient,
) -> None:
	assert (await register(client, "palette-owner@example.com")).status_code == 201
	assert (await register(client, "palette-other@example.com")).status_code == 201
	await _login(client, "palette-owner@example.com")
	task = await client.post("/api/v1/tasks", json={"title": "Private Nebula marker"})
	assert task.status_code == 201
	conversation = await client.post("/api/v1/conversations", json={"title": "Private Nebula chat"})
	assert conversation.status_code == 201
	file = await client.post(
		"/api/v1/files/text",
		json={"name": "Private Nebula file.md", "content": "Private content"},
	)
	assert file.status_code == 201
	owner_results = (await client.get("/api/v1/search/global", params={"q": "Private Nebula"})).json()["results"]
	assert {"task", "conversation", "file"} <= {item["type"] for item in owner_results}

	await _login(client, "palette-other@example.com")
	response = await client.get("/api/v1/search/global", params={"q": "Private Nebula"})
	assert response.status_code == 200
	assert response.json()["results"] == []

	await _login(client, "palette-owner@example.com")
	assert (await client.put("/api/v1/admin/modules/tasks", json={"enabled": False})).status_code == 200
	assert (await client.put("/api/v1/admin/modules/files", json={"enabled": False})).status_code == 200
	assert (await client.put("/api/v1/admin/modules/chat", json={"enabled": False})).status_code == 200
	results = (await client.get("/api/v1/search/global", params={"q": "Private Nebula"})).json()["results"]
	assert not {"task", "file", "knowledge", "conversation"}.intersection(item["type"] for item in results)
	for module in ("tasks", "files", "chat"):
		assert (await client.put(f"/api/v1/admin/modules/{module}", json={"enabled": True})).status_code == 200
