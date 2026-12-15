import httpx

from tests.helpers import login, register


async def _login(client: httpx.AsyncClient, email: str) -> None:
	assert (await login(client, email)).status_code == 204
	client.headers["X-CSRF-Token"] = client.cookies.get("fidus_csrf") or ""


async def test_global_search_returns_knowledge_page_semantic_hit(client: httpx.AsyncClient) -> None:
	assert (await register(client, "palette-knowledge@example.com")).status_code == 201
	await _login(client, "palette-knowledge@example.com")
	updated = await client.put(
		"/api/v1/files/knowledge/pages/content",
		params={"path": "Ecology/Ecology.md"},
		json={"content": "# Ecology\n\nRare cyanobacteria shape the hidden microbial ecosystem."},
	)
	assert updated.status_code == 200

	response = await client.get("/api/v1/search/global", params={"q": "rare cyanobacteria"})
	assert response.status_code == 200
	assert any(
		item["type"] == "knowledge" and item["title"] == "Ecology.md"
		for item in response.json()["results"]
	)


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
