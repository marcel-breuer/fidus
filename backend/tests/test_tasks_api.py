from datetime import UTC, datetime, timedelta

import httpx

from app.db.models import Reminder, Task
from app.db.session import get_sessionmaker, set_user_context
from tests.helpers import PASSWORD, register


async def _login(client: httpx.AsyncClient, email: str) -> None:
    response = await client.post("/api/v1/auth/login", data={"username": email, "password": PASSWORD})
    assert response.status_code == 204
    client.headers["X-CSRF-Token"] = client.cookies.get("fidus_csrf") or ""


async def test_task_routes_authentication_csrf_and_cross_user_access(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/tasks")).status_code == 401
    first = await register(client, "tasks-api-a@example.com")
    assert first.status_code == 201
    await _login(client, "tasks-api-a@example.com")
    missing_csrf = await client.post("/api/v1/tasks", json={"title": "Denied"}, headers={"X-CSRF-Token": "bad"})
    assert missing_csrf.status_code == 403
    created = await client.post("/api/v1/tasks", json={"title": "Private", "notes": "Owner only"})
    assert created.status_code == 201
    task_id = created.json()["id"]
    assert (await client.post(f"/api/v1/tasks/{task_id}/complete")).status_code == 200

    second = await register(client, "tasks-api-b@example.com")
    assert second.status_code == 201
    await _login(client, "tasks-api-b@example.com")
    assert (await client.get(f"/api/v1/tasks/{task_id}")).status_code == 404
    assert (await client.patch(f"/api/v1/tasks/{task_id}", json={"title": "Steal"})).status_code == 404
    assert (await client.delete(f"/api/v1/tasks/{task_id}")).status_code == 404
    assert (await client.post(f"/api/v1/tasks/{task_id}/reopen")).status_code == 404
    assert (await client.get("/api/v1/tasks")).json()["items"] == []


async def test_reminder_routes_and_module_guard(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/reminders")).status_code == 401
    assert (await client.get("/api/v1/reminders/stream")).status_code == 401
    response = await register(client, "task-module-admin@example.com")
    assert response.status_code == 201
    await _login(client, "task-module-admin@example.com")
    created = await client.post("/api/v1/tasks", json={"title": "Module task"})
    assert created.status_code == 201
    # Disabled modules block every task capability while leaving the stored task intact.
    disabled = await client.put("/api/v1/admin/modules/tasks", json={"enabled": False})
    assert disabled.status_code == 200
    assert (await client.get("/api/v1/tasks")).status_code == 404
    assert (await client.get("/api/v1/reminders/stream")).status_code == 404
    enabled = await client.put("/api/v1/admin/modules/tasks", json={"enabled": True})
    assert enabled.status_code == 200
    assert (await client.get("/api/v1/tasks")).status_code == 200


async def test_reminder_route_cannot_list_or_dismiss_another_users_reminder(client: httpx.AsyncClient) -> None:
    owner = await register(client, "reminder-api-owner@example.com")
    assert owner.status_code == 201
    await _login(client, "reminder-api-owner@example.com")
    owner_id = owner.json()["id"]
    now = datetime(2026, 11, 23, 12, tzinfo=UTC)
    async with get_sessionmaker()() as session, session.begin():
        await set_user_context(session, owner_id)
        task = Task(user_id=owner_id, title="Owned reminder", remind_at=now)
        session.add(task)
        await session.flush()
        reminder = Reminder(user_id=owner_id, task_id=task.id, due_at=now, state="pending")
        session.add(reminder)
        await session.flush()
        reminder_id = reminder.id

    other = await register(client, "reminder-api-other@example.com")
    assert other.status_code == 201
    await _login(client, "reminder-api-other@example.com")
    assert (await client.get("/api/v1/reminders")).json() == []
    assert (await client.post(f"/api/v1/reminders/{reminder_id}/dismiss")).status_code == 404


async def test_task_change_feed_tombstones_pagination_and_user_scope(client: httpx.AsyncClient) -> None:
    owner = await register(client, "task-feed-owner@example.com")
    assert owner.status_code == 201
    await _login(client, "task-feed-owner@example.com")
    user_id = owner.json()["id"]
    since = datetime(2026, 11, 23, 12, tzinfo=UTC)
    updated = since + timedelta(minutes=1)
    async with get_sessionmaker()() as session, session.begin():
        await set_user_context(session, user_id)
        task_rows = [Task(user_id=user_id, title=f"Feed {index}", updated_at=updated) for index in range(3)]
        tombstone_at = updated + timedelta(minutes=1)
        task_rows.append(
            Task(user_id=user_id, title="Tombstone", updated_at=tombstone_at, deleted_at=tombstone_at)
        )
        session.add_all(task_rows)
        await session.flush()
        expected = sorted((task.id, task.updated_at) for task in task_rows)

    regular = await client.get("/api/v1/tasks", params={"status": "all"})
    assert regular.status_code == 200
    assert len(regular.json()["items"]) == 3
    assert all(item["deleted_at"] is None for item in regular.json()["items"])

    first = await client.get("/api/v1/tasks", params={"updated_since": since.isoformat(), "limit": 2})
    assert first.status_code == 200
    first_page = first.json()
    assert first_page["next_cursor"]
    second = await client.get(
        "/api/v1/tasks",
        params={"updated_since": since.isoformat(), "cursor": first_page["next_cursor"], "limit": 2},
    )
    assert second.status_code == 200
    items = first_page["items"] + second.json()["items"]
    assert [(item["id"], datetime.fromisoformat(item["updated_at"])) for item in items] == expected
    assert items[-1]["deleted_at"] is not None
    assert second.json()["next_cursor"] is None

    other = await register(client, "task-feed-other@example.com")
    assert other.status_code == 201
    await _login(client, "task-feed-other@example.com")
    isolated = await client.get("/api/v1/tasks", params={"updated_since": since.isoformat()})
    assert isolated.status_code == 200
    assert isolated.json()["items"] == []


async def test_task_change_feed_rejects_naive_updated_since(client: httpx.AsyncClient) -> None:
    created = await register(client, "task-feed-naive@example.com")
    assert created.status_code == 201
    await _login(client, "task-feed-naive@example.com")
    response = await client.get("/api/v1/tasks", params={"updated_since": "2026-11-23T12:00:00"})
    assert response.status_code == 422
