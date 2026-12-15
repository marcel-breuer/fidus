from urllib.parse import urlencode

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from app.ai.prompts import DEFAULT_MASTER_PROMPT
from app.db.models import AuditLog
from app.db.session import user_session
from app.services import audit
from tests.helpers import login, register


async def _login(client: httpx.AsyncClient, email: str) -> str:
    await register(client, email)
    assert (await login(client, email)).status_code == 204
    client.headers["X-CSRF-Token"] = client.cookies.get("fidus_csrf") or ""
    return (await client.get("/api/v1/users/me")).json()["id"]


def _page_url(path: str) -> str:
    return "/api/v1/files/knowledge/pages/content?" + urlencode({"path": path})


async def test_knowledge_pages_create_patch_versions_and_audit(
    client: httpx.AsyncClient, memory_storage
) -> None:
    assert (await client.get("/api/v1/files/knowledge/pages")).status_code == 401
    user_id = await _login(client, "knowledge-pages@example.com")
    pages = await client.get("/api/v1/files/knowledge/pages")
    assert pages.status_code == 200
    assert [page["path"] for page in pages.json()["pages"]] == ["About me.md"]

    first = await client.put(
        _page_url("Habits/Habits.md"),
        json={"content": "# Habits\n\n## Food\nTea\n\n## Work\nDesign"},
    )
    assert first.status_code == 200
    page = first.json()
    assert page["version"] == 1 and page["content"].startswith("# Habits")
    assert "#version-" + page["node_id"] + "-1" in page["href"]

    updated = await client.put(
        _page_url("Habits/Habits.md"), json={"section": "Food", "patch": "Coffee"}
    )
    assert updated.status_code == 200 and updated.json()["version"] == 2
    assert "## Food\nCoffee" in updated.json()["content"]
    assert "## Work\nDesign" in updated.json()["content"]
    audit_rows = (await client.get("/api/v1/agent/audit")).json()
    assert sorted(row["action"] for row in audit_rows) == [
        "knowledge.initialize", "knowledge.update", "knowledge.update"
    ]
    async with user_session(user_id) as session:
        write = await session.scalar(
            select(AuditLog).where(AuditLog.action == "knowledge.update").order_by(AuditLog.created_at.desc())
        )
        assert write and write.target_id == page["node_id"]
        assert write.details == {"path": "Habits/Habits.md", "version": 2, "conversation_id": None}
        assert memory_storage.objects


async def test_knowledge_paths_are_valid_bounded_and_private(client: httpx.AsyncClient) -> None:
    await _login(client, "knowledge-owner@example.com")
    url = _page_url("Health/Health.md")
    created = await client.put(url, json={"content": "Owner-only health notes"})
    assert created.status_code == 200
    page_id = created.json()["node_id"]
    await _login(client, "knowledge-other@example.com")
    assert (await client.get(_page_url("Health/Health.md"))).status_code == 404
    assert (await client.put(_page_url("Health/Health.md"), json={"content": "overwrite"})).status_code == 200
    await _login(client, "knowledge-owner@example.com")
    assert (await client.get(_page_url("Health/Health.md"))).json()["node_id"] == page_id

    for path in ("../Health.md", "A/../A.md", "Sources/Sources.md", "A\\A.md", "A/B/C.md"):
        response = await client.get(_page_url(path))
        assert response.status_code == 422, path
    too_large = await client.put(_page_url("About me.md"), json={"content": "x" * 5001})
    assert too_large.status_code == 413 and too_large.json()["detail"] == "PAGE_TOO_LARGE"
    knowledge_root = next(
        node for node in (await client.get("/api/v1/files/nodes")).json() if node["name"] == "Knowledge"
    )
    uploaded = await client.post(
        "/api/v1/files/upload",
        data={"parent_id": knowledge_root["id"]},
        files={"file": ("About me.md", b"x" * 5001, "text/markdown")},
    )
    assert uploaded.status_code == 413 and uploaded.json()["detail"] == "PAGE_TOO_LARGE"
    invalid_patch = await client.put(
        _page_url("Health/Health.md"), json={"section": "Missing", "patch": "x"}
    )
    assert invalid_patch.status_code == 422


async def test_knowledge_update_requires_csrf_and_files_module(client: httpx.AsyncClient, owner_engine) -> None:
    await _login(client, "knowledge-policy@example.com")
    client.headers.pop("X-CSRF-Token")
    assert (await client.put(_page_url("About me.md"), json={"content": "# About me"})).status_code == 403
    client.headers["X-CSRF-Token"] = client.cookies.get("fidus_csrf") or ""
    async with owner_engine.begin() as connection:
        await connection.exec_driver_sql(
            "INSERT INTO module_settings (module_key, enabled) VALUES ('files', false) "
            "ON CONFLICT (module_key) DO UPDATE SET enabled = false"
        )
    assert (await client.get("/api/v1/files/knowledge/pages")).status_code == 404
    async with owner_engine.begin() as connection:
        await connection.exec_driver_sql("DELETE FROM module_settings WHERE module_key = 'files'")


async def test_agent_settings_default_and_knowledge_switch_are_user_scoped(client: httpx.AsyncClient) -> None:
    await _login(client, "settings-a@example.com")
    settings_url = "/api/v1/agent/settings"
    assert (await client.get(settings_url)).json() == {"write_mode": "ask", "knowledge_auto_write": True}
    assert (await client.put(settings_url, json={"write_mode": "allow"})).json() == {
        "write_mode": "allow", "knowledge_auto_write": True
    }
    assert (await client.put(settings_url, json={"knowledge_auto_write": False})).json() == {
        "write_mode": "allow", "knowledge_auto_write": False
    }
    assert (await client.put(settings_url, json={"write_mode": "never"})).status_code == 422
    await _login(client, "settings-b@example.com")
    assert (await client.get(settings_url)).json() == {"write_mode": "ask", "knowledge_auto_write": True}
    await _login(client, "settings-a@example.com")
    assert (await client.get(settings_url)).json() == {"write_mode": "allow", "knowledge_auto_write": False}


async def test_master_prompt_default_save_reset_and_audit(client: httpx.AsyncClient) -> None:
    await _login(client, "master-prompt@example.com")
    endpoint = "/api/v1/agent/master-prompt"
    assert (await client.get(endpoint)).json() == {"master_prompt": DEFAULT_MASTER_PROMPT}
    saved = await client.put(endpoint, json={"master_prompt": "  Be concise and challenge assumptions.  "})
    assert saved.status_code == 200
    assert saved.json() == {"master_prompt": "Be concise and challenge assumptions."}
    assert (await client.put(endpoint, json={"master_prompt": "   "})).status_code == 422
    assert (await client.put(endpoint, json={"master_prompt": "x" * 5001})).status_code == 422
    assert (await client.get(endpoint)).json() == saved.json()
    assert (await client.post(f"{endpoint}/reset")).json() == {"master_prompt": DEFAULT_MASTER_PROMPT}
    rows = (await client.get("/api/v1/agent/audit")).json()
    assert [row["action"] for row in rows] == ["master_prompt.reset", "master_prompt.update"]


async def test_master_prompts_are_private_to_their_owner(client: httpx.AsyncClient) -> None:
    await _login(client, "master-prompt-a@example.com")
    endpoint = "/api/v1/agent/master-prompt"
    await client.put(endpoint, json={"master_prompt": "A's private preferences"})
    await _login(client, "master-prompt-b@example.com")
    assert (await client.get(endpoint)).json() == {"master_prompt": DEFAULT_MASTER_PROMPT}
    await client.put(endpoint, json={"master_prompt": "B's preferences"})
    await _login(client, "master-prompt-a@example.com")
    assert (await client.get(endpoint)).json() == {"master_prompt": "A's private preferences"}


async def test_audit_log_is_user_scoped_and_append_only(client: httpx.AsyncClient) -> None:
    user_a = await _login(client, "audit-a@example.com")
    user_b = (await register(client, "audit-b@example.com")).json()["id"]
    async with user_session(user_a) as session:
        from app.db.models import User

        owner = await session.get(User, user_a)
        assert owner
        entry = await audit.record(session, owner, "knowledge.update", "file", "01HAAAAAAAAAAAAAAAAAAAAAAA")
        entry_id = entry.id
    assert [item["action"] for item in (await client.get("/api/v1/agent/audit")).json()] == ["knowledge.update"]

    async with user_session(user_b) as session:
        assert (await session.scalars(text("SELECT id FROM audit_log"))).all() == []
        with pytest.raises((DBAPIError, ProgrammingError)):
            await session.execute(text("DELETE FROM audit_log WHERE id = :id"), {"id": entry_id})
    async with user_session(user_a) as session:
        with pytest.raises((DBAPIError, ProgrammingError)):
            await session.execute(text("UPDATE audit_log SET action = 'x' WHERE id = :id"), {"id": entry_id})
    await _login(client, "audit-b@example.com")
    assert (await client.get("/api/v1/agent/audit")).json() == []


async def test_knowledge_routes_follow_files_module_and_settings_follow_chat_module(
    client: httpx.AsyncClient, owner_engine
) -> None:
    await _login(client, "module@example.com")
    async with owner_engine.begin() as connection:
        await connection.exec_driver_sql(
            "INSERT INTO module_settings (module_key, enabled) VALUES ('chat', false), ('files', false) "
            "ON CONFLICT (module_key) DO UPDATE SET enabled = false"
        )
    assert (await client.get("/api/v1/files/knowledge/pages")).status_code == 404
    assert (await client.get("/api/v1/agent/settings")).status_code == 404
    async with owner_engine.begin() as connection:
        await connection.exec_driver_sql("DELETE FROM module_settings WHERE module_key IN ('chat', 'files')")
