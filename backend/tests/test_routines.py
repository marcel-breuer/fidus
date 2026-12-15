from datetime import UTC, datetime, time, timedelta

import httpx
import pytest
from sqlalchemy import select

from app.ai.fakes import FakeChatProvider, FakeWebSearchProvider, KeywordEmbeddingProvider
from app.ai.providers import Completed, TextDelta, Usage
from app.db.models import AgentSetting, Routine, RoutineRun, UsageRecord, User
from app.db.session import user_session
from app.services import routines, usage
from app.storage.memory import MemoryStorage
from app.worker.tasks import process_due_routines, process_routine_run
from tests.helpers import PASSWORD, register


async def _login(client: httpx.AsyncClient, email: str) -> str:
    response = await register(client, email)
    assert response.status_code == 201
    user_id = response.json()["id"]
    await _sign_in(client, email)
    return user_id


async def _sign_in(client: httpx.AsyncClient, email: str) -> None:
    login = await client.post("/api/v1/auth/login", data={"username": email, "password": PASSWORD})
    assert login.status_code == 204
    client.headers["X-CSRF-Token"] = client.cookies.get("fidus_csrf") or ""


def _payload(**changes: object) -> dict[str, object]:
    return {
        "name": "Morning notes",
        "prompt": "Review the tasks I have due today.",
        "schedule_type": "daily",
        "schedule_time": "08:30:00",
        "weekday": None,
        "cron_expression": None,
        "timezone": "Europe/Berlin",
        "web_search": False,
        **changes,
    }


def _routine(
    *,
    schedule_type: str,
    schedule_time: time | None,
    timezone: str,
    weekday: int | None = None,
    cron_expression: str | None = None,
) -> Routine:
    return Routine(
        user_id="01HAAAAAAAAAAAAAAAAAAAAAAA",
        name="Routine",
        prompt="Review my day",
        schedule_type=schedule_type,
        schedule_time=schedule_time,
        weekday=weekday,
        cron_expression=cron_expression,
        timezone=timezone,
        enabled=True,
        web_search=False,
    )


def test_daily_schedule_resolves_dst_gap_and_repeated_hour_once() -> None:
    daily = _routine(schedule_type="daily", schedule_time=time(2, 30), timezone="Europe/Berlin")
    before_spring_change = datetime(2026, 3, 28, 1, 45, tzinfo=UTC)
    assert routines.next_run_at(daily, before_spring_change) == datetime(2026, 3, 29, 1, 0, tzinfo=UTC)

    before_fall_change = datetime(2026, 10, 24, 0, 45, tzinfo=UTC)
    first_fold = routines.next_run_at(daily, before_fall_change)
    assert first_fold == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
    assert routines.next_run_at(daily, first_fold + timedelta(minutes=1)) == datetime(2026, 10, 26, 1, 30, tzinfo=UTC)


def test_cron_schedule_supports_standard_fields_and_rejects_invalid_expression() -> None:
    routine = _routine(schedule_type="cron", schedule_time=None, timezone="UTC", cron_expression="*/15 8-9 * * 1-5")
    assert routines.next_run_at(
        routine, datetime(2026, 12, 14, 8, 7, tzinfo=UTC)
    ) == datetime(2026, 12, 14, 8, 15, tzinfo=UTC)
    alternate_day = _routine(
        schedule_type="cron", schedule_time=None, timezone="UTC", cron_expression="0 8 15 * 1"
    )
    assert routines.next_run_at(
        alternate_day, datetime(2026, 12, 13, 8, 1, tzinfo=UTC)
    ) == datetime(2026, 12, 14, 8, tzinfo=UTC)
    with pytest.raises(routines.RoutineError, match="INVALID_CRON"):
        routines.validate_schedule("cron", None, None, "61 * * * *", "UTC")


async def test_routine_api_is_owner_scoped_and_run_now_is_queued(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    enqueued: list[tuple[str, str, str]] = []

    async def record_enqueue(user_id: str, routine_id: str, run_id: str) -> None:
        enqueued.append((user_id, routine_id, run_id))

    monkeypatch.setattr("app.services.routines.enqueue_routine_run", record_enqueue)
    owner_id = await _login(client, "routines-owner@example.com")
    created = await client.post("/api/v1/routines", json=_payload())
    assert created.status_code == 201, created.text
    routine_id = created.json()["id"]
    assert created.json()["timezone"] == "Europe/Berlin"
    assert created.json()["next_run_at"]

    templates = (await client.get("/api/v1/routines/templates")).json()
    assert [item["web_search"] for item in templates] == [False, False, True]

    other_id = await _login(client, "routines-other@example.com")
    assert other_id != owner_id
    assert (await client.get("/api/v1/routines")).json() == []
    assert (await client.patch(f"/api/v1/routines/{routine_id}", json={"name": "stolen"})).status_code == 404
    assert (await client.post(f"/api/v1/routines/{routine_id}/run-now")).status_code == 404
    assert (await client.delete(f"/api/v1/routines/{routine_id}")).status_code == 404

    await _sign_in(client, "routines-owner@example.com")
    queued = await client.post(f"/api/v1/routines/{routine_id}/run-now")
    assert queued.status_code == 202
    assert queued.json()["status"] == "queued"
    assert enqueued == [(owner_id, routine_id, queued.json()["id"])]
    listed = (await client.get("/api/v1/routines")).json()
    assert listed[0]["runs"][0]["id"] == queued.json()["id"]


async def test_scheduler_claims_each_due_routine_once(client: httpx.AsyncClient) -> None:
    user_id = await _login(client, "routines-scheduler@example.com")
    now = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    async with user_session(user_id) as session:
        user = await session.get(User, user_id)
        assert user is not None
        routine = await routines.create_routine(
            session,
            user,
            name="Daily",
            prompt="Review today",
            schedule_type="daily",
            schedule_time=time(8),
            weekday=None,
            cron_expression=None,
            timezone="UTC",
            web_search=False,
            now=now,
        )
        routine.next_run_at = now - timedelta(hours=1)
        routine_id = routine.id

    enqueued: list[tuple[str, str, str]] = []

    async def record_enqueue(owner_id: str, owned_routine_id: str, run_id: str) -> None:
        enqueued.append((owner_id, owned_routine_id, run_id))

    assert await process_due_routines(now, enqueue=record_enqueue) == 1
    assert await process_due_routines(now, enqueue=record_enqueue) == 0
    assert len(enqueued) == 1
    async with user_session(user_id) as session:
        run = await session.scalar(select(RoutineRun).where(RoutineRun.id == enqueued[0][2]))
        stored = await session.get(Routine, routine_id)
        assert run is not None and run.status == "queued" and run.run_kind == "scheduled"
        assert stored is not None and stored.next_run_at == datetime(2026, 12, 15, 8, tzinfo=UTC)


async def test_scheduler_skips_inactive_users_without_enqueueing(client: httpx.AsyncClient) -> None:
    user_id = await _login(client, "routines-inactive@example.com")
    now = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    async with user_session(user_id) as session:
        user = await session.get(User, user_id)
        assert user is not None
        routine = await routines.create_routine(
            session,
            user,
            name="Daily",
            prompt="Review today",
            schedule_type="daily",
            schedule_time=time(8),
            weekday=None,
            cron_expression=None,
            timezone="UTC",
            web_search=False,
            now=now,
        )
        routine.next_run_at = now - timedelta(hours=1)
        user.is_active = False

    enqueued: list[tuple[str, str, str]] = []
    assert await process_due_routines(now, enqueue=lambda *args: _append(enqueued, args)) == 0
    async with user_session(user_id) as session:
        run = await session.scalar(select(RoutineRun).where(RoutineRun.routine_id == routine.id))
        assert run is not None and run.status == "skipped" and run.skip_reason == "USER_INACTIVE"
        assert enqueued == []


async def _append(target: list, values: tuple) -> None:
    target.append(values)


@pytest.mark.parametrize(("web_search", "includes_web_search"), [(False, False), (True, True)])
async def test_worker_uses_chat_service_master_prompt_and_web_search_policy(
    client: httpx.AsyncClient, rate_limit_store, web_search: bool, includes_web_search: bool
) -> None:
    user_id = await _login(client, "routines-worker@example.com")
    now = datetime(2026, 12, 14, 7, 0, tzinfo=UTC)
    async with user_session(user_id) as session:
        user = await session.get(User, user_id)
        assert user is not None
        routine = Routine(
            user_id=user_id,
            name="Explore",
            prompt="Research this topic",
            schedule_type="daily",
            schedule_time=time(8),
            timezone="UTC",
            enabled=True,
            web_search=web_search,
            next_run_at=now,
        )
        session.add(routine)
        session.add(AgentSetting(user_id=user_id, master_prompt="Ask me sharp questions."))
        await session.flush()
        run = RoutineRun(
            user_id=user_id,
            routine_id=routine.id,
            run_kind="manual",
            scheduled_for=now,
            status="queued",
        )
        session.add(run)
        await session.flush()
        run_id, routine_id = run.id, routine.id

    provider = FakeChatProvider([TextDelta("Routine result."), Completed(Usage(5, 3))])
    await process_routine_run(
        user_id,
        routine_id,
        run_id,
        now=now,
        provider=provider,
        embedder=KeywordEmbeddingProvider(),
        web_search=FakeWebSearchProvider(),
        storage=MemoryStorage(),
        rate_limit_store=rate_limit_store,
    )
    assert provider.requests
    assert "Ask me sharp questions." in provider.requests[0].system
    assert ("web_search" in {tool.name for tool in provider.requests[0].tools}) is includes_web_search
    async with user_session(user_id) as session:
        completed = await session.get(RoutineRun, run_id)
        records = list(await session.scalars(select(UsageRecord).where(UsageRecord.user_id == user_id)))
        assert completed is not None and completed.status == "completed" and completed.conversation_id
        assert {record.metric for record in records} >= {"chat_requests", "input_tokens", "output_tokens"}


async def test_worker_marks_quota_exhausted_run_skipped_before_provider_use(
    client: httpx.AsyncClient, rate_limit_store
) -> None:
    user_id = await _login(client, "routines-quota@example.com")
    assert (await client.put("/api/v1/admin/quotas", json={"monthly_token_limit": 5})).status_code == 200
    now = datetime(2026, 12, 14, 7, 0, tzinfo=UTC)
    async with user_session(user_id) as session:
        user = await session.get(User, user_id)
        assert user is not None
        routine = Routine(
            user_id=user_id,
            name="Daily",
            prompt="Review today",
            schedule_type="daily",
            schedule_time=time(8),
            timezone="UTC",
            enabled=True,
            web_search=False,
        )
        session.add(routine)
        await session.flush()
        run = RoutineRun(
            user_id=user_id,
            routine_id=routine.id,
            run_kind="manual",
            scheduled_for=now,
            status="queued",
        )
        session.add(run)
        await usage.add(session, user_id, {usage.INPUT_TOKENS: 5}, day=now.date())
        await session.flush()
        run_id, routine_id = run.id, routine.id

    provider = FakeChatProvider([TextDelta("This should not run."), Completed(Usage(1, 1))])
    await process_routine_run(
        user_id,
        routine_id,
        run_id,
        now=now,
        provider=provider,
        embedder=KeywordEmbeddingProvider(),
        storage=MemoryStorage(),
        rate_limit_store=rate_limit_store,
    )
    assert provider.requests == []
    async with user_session(user_id) as session:
        skipped = await session.get(RoutineRun, run_id)
        assert skipped is not None and skipped.status == "skipped" and skipped.skip_reason == "QUOTA_EXCEEDED"


async def test_disabled_module_blocks_routine_routes(client: httpx.AsyncClient) -> None:
    user_id = await _login(client, "routines-module@example.com")
    now = datetime(2026, 12, 14, 7, 0, tzinfo=UTC)
    async with user_session(user_id) as session:
        routine = Routine(
            user_id=user_id,
            name="Daily",
            prompt="Review today",
            schedule_type="daily",
            schedule_time=time(8),
            timezone="UTC",
            enabled=True,
            web_search=False,
        )
        session.add(routine)
        await session.flush()
        run = RoutineRun(
            user_id=user_id,
            routine_id=routine.id,
            run_kind="manual",
            scheduled_for=now,
            status="queued",
        )
        session.add(run)
        await session.flush()
        routine_id, run_id = routine.id, run.id

    disabled = await client.put("/api/v1/admin/modules/routines", json={"enabled": False})
    assert disabled.status_code == 200
    assert (await client.get("/api/v1/routines")).status_code == 404
    provider = FakeChatProvider([TextDelta("This should not run."), Completed(Usage(1, 1))])
    await process_routine_run(
        user_id,
        routine_id,
        run_id,
        now=now,
        provider=provider,
        embedder=KeywordEmbeddingProvider(),
        storage=MemoryStorage(),
    )
    assert provider.requests == []
    async with user_session(user_id) as session:
        skipped = await session.get(RoutineRun, run_id)
        assert skipped is not None and skipped.status == "skipped" and skipped.skip_reason == "MODULE_DISABLED"
    await client.put("/api/v1/admin/modules/routines", json={"enabled": True})
