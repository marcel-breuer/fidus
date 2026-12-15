import importlib.util
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text

from tests.helpers import register

_MIGRATION_PATH = Path(__file__).parents[1] / "alembic" / "versions" / "0023_knowledge_base.py"
_SPEC = importlib.util.spec_from_file_location("knowledge_migration", _MIGRATION_PATH)
assert _SPEC and _SPEC.loader
_MIGRATION = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MIGRATION)


async def test_memory_migration_is_complete_audited_and_idempotent(
    client, owner_engine, tmp_path
) -> None:
    user_id = (await register(client, "knowledge-migration@example.com")).json()["id"]
    now = datetime.now(UTC)
    memory_rows = [
        (f"01H{index:023d}", user_id, f"Imported fact {index:02d}: " + chr(97 + index) * 750, "agent", now)
        for index in range(10)
    ]
    async with owner_engine.begin() as connection:
        await connection.execute(text(
            "CREATE TABLE memories (id varchar(26) PRIMARY KEY, user_id varchar(26) NOT NULL, "
            "content text NOT NULL, source varchar(20) NOT NULL, created_at timestamptz NOT NULL)"
        ))
        await connection.execute(text(
            "INSERT INTO memories (id, user_id, content, source, created_at) "
            "VALUES (:id, :user_id, :content, :source, :created_at)"
        ), [
            {"id": row[0], "user_id": row[1], "content": row[2], "source": row[3], "created_at": row[4]}
            for row in memory_rows
        ])
        await connection.execute(text("SELECT set_config('app.user_id', :user_id, true)"), {"user_id": user_id})
        await connection.run_sync(lambda sync_connection: _MIGRATION._migrate_memories(sync_connection, tmp_path))
        await connection.run_sync(lambda sync_connection: _MIGRATION._migrate_memories(sync_connection, tmp_path))

        file_rows = (await connection.execute(text(
            "SELECT fv.storage_key, fv.version FROM nodes n JOIN file_versions fv ON fv.node_id = n.id "
            "AND fv.user_id = n.user_id WHERE n.user_id = :user_id AND n.deleted_at IS NULL "
            "AND n.kind = 'file' AND (n.name = 'About me.md' OR n.name LIKE 'Imported memories %.md')"
        ), {"user_id": user_id})).all()
        contents = [_MIGRATION._read_storage(tmp_path, row.storage_key) for row in file_rows]
        assert contents and all(row.version == 1 for row in file_rows)
        assert all(len(content) <= 5_000 or "Imported memories" in content for content in contents)
        for index in range(10):
            marker = f"Imported fact {index:02d}:"
            assert sum(content.count(marker) for content in contents) == 1

        migration_audits = (await connection.execute(text(
            "SELECT details FROM audit_log WHERE user_id = :user_id AND action = 'knowledge.migrate'"
        ), {"user_id": user_id})).scalars().all()
        imported_ids = [memory_id for details in migration_audits for memory_id in details["memory_ids"]]
        assert sorted(imported_ids) == sorted(row[0] for row in memory_rows)
        assert (await connection.scalar(text("SELECT count(*) FROM documents WHERE user_id = :user_id"),
                                        {"user_id": user_id})) == len(file_rows)
        await connection.execute(text("DROP TABLE memories"))

    async with owner_engine.connect() as connection:
        assert await connection.scalar(text("SELECT to_regclass('public.memories')")) is None
