"""Move durable memories into versioned Knowledge pages and remove the memory table."""

import hashlib
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

ROOT_NAME = "Knowledge"
ABOUT_ME_LIMIT = 5_000
MAX_PAGE_CHARACTERS = 20_000
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _stable_id(*parts: str) -> str:
    value = int.from_bytes(hashlib.sha256("\0".join(parts).encode()).digest()[:16], "big")
    output = ["0"] * 26
    for index in range(25, -1, -1):
        output[index] = _ALPHABET[value & 31]
        value >>= 5
    return "".join(output)


def _memory_block(row: dict[str, Any], index: int) -> str:
    created_at = row["created_at"]
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    created = created_at.astimezone(UTC).isoformat()
    return (
        f"### Imported entry {index:03d}\n\n"
        f"Source: {row['source']} · Saved: {created}\n\n"
        f"{row['content']}\n\n"
    )


def _ensure_storage_key(storage_root: Path, user_id: str, blob_id: str, content: str) -> str:
    key = f"{user_id}/{blob_id}"
    root = storage_root.resolve()
    target = root.joinpath(user_id, blob_id)
    if not target.resolve().is_relative_to(root):
        raise RuntimeError("Invalid storage key during memory migration")
    target.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8")
    if len(data) > 25 * 1024 * 1024:
        raise RuntimeError("Migrated Knowledge page exceeds file storage limit")
    descriptor, temporary = tempfile.mkstemp(prefix=".migration-", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise
    return key


def _read_storage(storage_root: Path, key: str) -> str:
    root = storage_root.resolve()
    target = root.joinpath(*key.split("/"))
    if not target.resolve().is_relative_to(root):
        raise RuntimeError("Invalid existing storage key during memory migration")
    data = target.read_bytes()
    if len(data) > 25 * 1024 * 1024:
        raise RuntimeError("Existing Knowledge page exceeds file storage limit")
    return data.decode("utf-8")


def _find_node(connection: sa.Connection, user_id: str, parent_id: str | None, name: str) -> dict[str, Any] | None:
    parent = "parent_id IS NULL" if parent_id is None else "parent_id = :parent_id"
    params: dict[str, Any] = {"user_id": user_id, "name": name}
    if parent_id is not None:
        params["parent_id"] = parent_id
    result = connection.execute(
        sa.text(
            f"SELECT id, kind FROM nodes WHERE user_id = :user_id AND {parent} "
            "AND name = :name AND deleted_at IS NULL"
        ),
        params,
    ).mappings().first()
    return dict(result) if result else None


def _add_node(
    connection: sa.Connection,
    user_id: str,
    parent_id: str | None,
    name: str,
    kind: str,
    node_id: str,
    now: datetime,
) -> str:
    existing = _find_node(connection, user_id, parent_id, name)
    if existing is not None:
        if existing["kind"] != kind:
            raise RuntimeError(f"Knowledge migration found a conflicting Files node named {name!r}")
        return str(existing["id"])
    connection.execute(
        sa.text(
            "INSERT INTO nodes (id, user_id, parent_id, kind, name, created_at, updated_at, deleted_at) "
            "VALUES (:id, :user_id, :parent_id, :kind, :name, :now, :now, NULL)"
        ),
        {"id": node_id, "user_id": user_id, "parent_id": parent_id, "kind": kind, "name": name, "now": now},
    )
    return node_id


def _existing_text(
    connection: sa.Connection, storage_root: Path, user_id: str, node_id: str
) -> tuple[int, str] | None:
    row = connection.execute(
        sa.text(
            "SELECT version, storage_key FROM file_versions WHERE user_id = :user_id AND node_id = :node_id "
            "ORDER BY version DESC LIMIT 1"
        ),
        {"user_id": user_id, "node_id": node_id},
    ).mappings().first()
    if row is None:
        return None
    return int(row["version"]), _read_storage(storage_root, str(row["storage_key"]))


def _write_page(
    connection: sa.Connection,
    storage_root: Path,
    user_id: str,
    root_id: str,
    path: str,
    content: str,
    now: datetime,
    memory_ids: list[str],
    *,
    preserve_existing: bool = True,
) -> None:
    topic, filename = path.split("/", 1) if "/" in path else (None, path)
    parent_id = root_id
    if topic is not None:
        parent_id = _add_node(
            connection, user_id, root_id, topic, "folder", _stable_id(user_id, "folder", topic), now
        )
        _add_node(
            connection, user_id, parent_id, "Sources", "folder", _stable_id(user_id, "folder", topic, "Sources"), now
        )
    node_id = _add_node(
        connection, user_id, parent_id, filename, "file", _stable_id(user_id, "file", path), now
    )
    existing = _existing_text(connection, storage_root, user_id, node_id)
    if existing is not None:
        old_version, old_content = existing
        if preserve_existing:
            content = old_content.rstrip() + "\n\n" + content.lstrip()
        version_number = old_version + 1
    else:
        version_number = 1
    page_limit = ABOUT_ME_LIMIT if path == "About me.md" else MAX_PAGE_CHARACTERS
    if len(content) > page_limit:
        raise RuntimeError(f"Knowledge migration exceeded the page limit for {path!r}")
    version_id = _stable_id(user_id, "version", path, str(version_number))
    storage_key = _ensure_storage_key(storage_root, user_id, version_id, content)
    connection.execute(
        sa.text(
            "INSERT INTO file_versions "
            "(id, user_id, node_id, version, storage_key, size_bytes, mime_type, sha256, created_at) "
            "VALUES (:id, :user_id, :node_id, :version, :storage_key, :size_bytes, :mime_type, :sha256, :now) "
            "ON CONFLICT (node_id, version) DO NOTHING"
        ),
        {
            "id": version_id,
            "user_id": user_id,
            "node_id": node_id,
            "version": version_number,
            "storage_key": storage_key,
            "size_bytes": len(content.encode("utf-8")),
            "mime_type": "text/markdown; charset=utf-8",
            "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "now": now,
        },
    )
    document_id = _stable_id(user_id, "document", path, str(version_number))
    connection.execute(
        sa.text(
            "INSERT INTO documents "
            "(id, user_id, node_id, version_id, source, title, content, status, error_code, chunk_count, "
            "created_at, updated_at) "
            "VALUES (:id, :user_id, :node_id, :version_id, 'upload', :title, NULL, 'pending', NULL, 0, :now, :now) "
            "ON CONFLICT (id) DO NOTHING"
        ),
        {
            "id": document_id,
            "user_id": user_id,
            "node_id": node_id,
            "version_id": version_id,
            "title": filename,
            "now": now,
        },
    )
    audit_table = sa.table(
        "audit_log",
        sa.column("id", sa.String(26)),
        sa.column("user_id", sa.String(26)),
        sa.column("actor", sa.String(20)),
        sa.column("action", sa.String(64)),
        sa.column("target_type", sa.String(40)),
        sa.column("target_id", sa.String(26)),
        sa.column("details", postgresql.JSONB()),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    audit_values = {
        "id": _stable_id(user_id, "audit", path, str(version_number)),
        "user_id": user_id,
        "actor": "system",
        "action": "knowledge.migrate",
        "target_type": "file",
        "target_id": node_id,
        "details": {
            "path": path,
            "version": version_number,
            "memory_count": len(memory_ids),
            "memory_ids": memory_ids,
        },
        "created_at": now,
    }
    if connection.dialect.name == "postgresql":
        insert_audit = postgresql.insert(audit_table).values(**audit_values).on_conflict_do_nothing(
            index_elements=["id"]
        )
    else:
        insert_audit = sa.insert(audit_table).values(**audit_values)
    connection.execute(insert_audit)


def _migrate_memories(connection: sa.Connection, storage_root: Path) -> None:
    rows = [dict(row) for row in connection.execute(sa.text(
        "SELECT id, user_id, content, source, created_at FROM memories ORDER BY user_id, created_at, id"
    )).mappings()]
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row["user_id"]), []).append(row)
    now = datetime.now(UTC)
    for user_id, memories in grouped.items():
        imported_ids: set[str] = set()
        for audit_row in connection.execute(
            sa.text("SELECT details FROM audit_log WHERE user_id = :user_id AND action = 'knowledge.migrate'"),
            {"user_id": user_id},
        ).mappings():
            details = audit_row["details"] or {}
            imported_ids.update(str(memory_id) for memory_id in details.get("memory_ids", []))
        memories = [row for row in memories if str(row["id"]) not in imported_ids]
        if not memories:
            continue
        root_id = _add_node(
            connection, user_id, None, ROOT_NAME, "folder", _stable_id(user_id, "folder", ROOT_NAME), now
        )
        about_node = _find_node(connection, user_id, root_id, "About me.md")
        about_content = "# About me\n\n"
        about_version = None
        if about_node is not None:
            if about_node["kind"] != "file":
                raise RuntimeError("Knowledge migration found a folder named 'About me.md'")
            about_version = _existing_text(connection, storage_root, user_id, str(about_node["id"]))
            if about_version is not None:
                about_content = about_version[1]
        blocks = [_memory_block(row, index) for index, row in enumerate(memories, start=1)]
        imported_to_about: list[str] = []
        about_memory_ids: list[str] = []
        overflow: list[str] = []
        overflow_ids: list[str] = []
        for memory, block in zip(memories, blocks, strict=True):
            memory_id = str(memory["id"])
            if len(about_content) + len(block) <= ABOUT_ME_LIMIT:
                imported_to_about.append(block)
                about_memory_ids.append(memory_id)
                about_content += block
            else:
                overflow.append(block)
                overflow_ids.append(memory_id)
        if imported_to_about or about_node is None:
            _write_page(
                connection, storage_root, user_id, root_id, "About me.md", about_content, now,
                about_memory_ids, preserve_existing=False,
            )
        chunk: list[str] = []
        chunk_ids: list[str] = []
        chunk_characters = 0
        topic_index = 1
        for block, memory_id in zip(overflow, overflow_ids, strict=True):
            if chunk_characters + len(block) > MAX_PAGE_CHARACTERS - 128:
                while _find_node(connection, user_id, root_id, f"Imported memories {topic_index:02d}") is not None:
                    topic_index += 1
                path = f"Imported memories {topic_index:02d}/Imported memories {topic_index:02d}.md"
                _write_page(connection, storage_root, user_id, root_id, path,
                            f"# Imported memories {topic_index:02d}\n\n" + "".join(chunk), now, chunk_ids)
                topic_index += 1
                chunk = []
                chunk_ids = []
                chunk_characters = 0
            chunk.append(block)
            chunk_ids.append(memory_id)
            chunk_characters += len(block)
        if chunk:
            while _find_node(connection, user_id, root_id, f"Imported memories {topic_index:02d}") is not None:
                topic_index += 1
            path = f"Imported memories {topic_index:02d}/Imported memories {topic_index:02d}.md"
            _write_page(connection, storage_root, user_id, root_id, path,
                        f"# Imported memories {topic_index:02d}\n\n" + "".join(chunk), now, chunk_ids)


def upgrade() -> None:
    op.add_column(
        "agent_settings",
        sa.Column("knowledge_auto_write", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    connection = op.get_bind()
    storage_root = Path(os.environ.get("STORAGE_PATH", "/data/files"))
    _migrate_memories(connection, storage_root)
    op.execute("DROP POLICY IF EXISTS memories_owner ON memories")
    op.drop_table("memories")


def downgrade() -> None:
    raise RuntimeError("Revision 0023 is irreversible: memory entries have been migrated into editable Knowledge pages")
