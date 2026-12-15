import hashlib
import tempfile
import unicodedata
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import NamedTuple
from zipfile import BadZipFile, ZipFile

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import new_id
from app.db.models import FileVersion, Node, User
from app.services import audit
from app.services.indexing import create_pending_document
from app.storage.base import Storage, StorageTooLarge

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_KNOWLEDGE_PAGE_CHARACTERS = 20_000
MAX_ABOUT_ME_CHARACTERS = 5_000
ALLOWED_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".pdf", ".docx", ".xlsx", ".csv", ".pptx", ".eml", ".msg",
    ".png", ".jpg", ".jpeg", ".webp",
}


class FilesError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class Download(NamedTuple):
    version: FileVersion
    stream: AsyncIterator[bytes]


def sanitize_name(value: str) -> str:
    name = value.replace("\\", "/").split("/")[-1]
    name = "".join(character for character in name if unicodedata.category(character) != "Cc").strip()
    if not name or name in {".", ".."} or len(name) > 255:
        raise FilesError("INVALID_NAME")
    return name


async def _parent(session: AsyncSession, user: User, parent_id: str | None) -> Node | None:
    if parent_id is None:
        return None
    parent = await session.scalar(
        select(Node).where(
            Node.id == parent_id,
            Node.user_id == user.id,
            Node.kind == "folder",
            Node.deleted_at.is_(None),
        )
    )
    if parent is None:
        raise FilesError("PARENT_NOT_FOUND")
    return parent


async def _knowledge_page_limit(
    session: AsyncSession, user: User, parent_id: str | None, name: str
) -> int | None:
    if parent_id is None:
        return None
    parent = await session.scalar(
        select(Node).where(
            Node.id == parent_id, Node.user_id == user.id, Node.kind == "folder", Node.deleted_at.is_(None)
        )
    )
    if parent is None:
        return None
    if parent.name == "Knowledge" and parent.parent_id is None:
        return MAX_ABOUT_ME_CHARACTERS if name == "About me.md" else MAX_KNOWLEDGE_PAGE_CHARACTERS
    if parent.parent_id is None:
        return None
    root = await session.scalar(
        select(Node).where(
            Node.id == parent.parent_id,
            Node.user_id == user.id,
            Node.kind == "folder",
            Node.name == "Knowledge",
            Node.parent_id.is_(None),
            Node.deleted_at.is_(None),
        )
    )
    if root is not None and parent.name != "Sources" and name == f"{parent.name}.md":
        return MAX_KNOWLEDGE_PAGE_CHARACTERS
    return None


async def is_inside_knowledge(session: AsyncSession, user: User, node_id: str) -> bool:
    result = await session.scalar(
        text(
            "WITH RECURSIVE ancestors(id, parent_id, name) AS ("
            "SELECT id, parent_id, name FROM nodes WHERE id = :node_id AND user_id = :user_id AND deleted_at IS NULL "
            "UNION ALL SELECT parent.id, parent.parent_id, parent.name FROM nodes parent "
            "JOIN ancestors child ON parent.id = child.parent_id AND parent.user_id = :user_id "
            "WHERE parent.deleted_at IS NULL) "
            "SELECT EXISTS (SELECT 1 FROM ancestors WHERE name = 'Knowledge' AND parent_id IS NULL)"
        ),
        {"node_id": node_id, "user_id": user.id},
    )
    return bool(result)


async def list_children(session: AsyncSession, user: User, parent_id: str | None) -> list[Node]:
    if parent_id is not None:
        await _parent(session, user, parent_id)
    return list(
        (
            await session.scalars(
                select(Node)
                .where(
                    Node.user_id == user.id,
                    Node.parent_id.is_(None) if parent_id is None else Node.parent_id == parent_id,
                    Node.deleted_at.is_(None),
                )
                .order_by(Node.kind.desc(), Node.name.collate("C"), Node.id)
            )
        ).all()
    )


async def create_folder(
    session: AsyncSession, user: User, name: str, parent_id: str | None
) -> Node:
    clean = sanitize_name(name)
    await _parent(session, user, parent_id)
    node = Node(user_id=user.id, parent_id=parent_id, kind="folder", name=clean)
    session.add(node)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise FilesError("NAME_CONFLICT") from exc
    return node


async def upload_file(
    session: AsyncSession,
    storage: Storage,
    user: User,
    parent_id: str | None,
    filename: str,
    content: AsyncIterator[bytes],
    declared_mime: str | None = None,
) -> tuple[Node, FileVersion]:
    del declared_mime  # Client supplied MIME values are untrusted.
    name = sanitize_name(filename)
    extension = ("." + name.rsplit(".", 1)[-1]).lower() if "." in name else ""
    if extension not in ALLOWED_EXTENSIONS:
        raise FilesError("UNSUPPORTED_TYPE")
    await _parent(session, user, parent_id)
    page_limit = await _knowledge_page_limit(session, user, parent_id, name)
    node = await session.scalar(
        select(Node).where(
            Node.user_id == user.id,
            Node.parent_id.is_(None) if parent_id is None else Node.parent_id == parent_id,
            Node.name == name,
            Node.deleted_at.is_(None),
        ).with_for_update()
    )
    if node is not None and node.kind != "file":
        raise FilesError("NAME_CONFLICT")

    blob_id = new_id()
    storage_key = f"{user.id}/{blob_id}"
    digest = hashlib.sha256()
    text_decoder = None
    if extension in {".txt", ".md", ".markdown", ".csv", ".eml"}:
        import codecs

        text_decoder = codecs.getincrementaldecoder("utf-8")("strict")
    prefix = bytearray()
    size_seen = 0
    characters_seen = 0

    async def checked() -> AsyncIterator[bytes]:
        nonlocal size_seen, characters_seen
        async for chunk in content:
            size_seen += len(chunk)
            if size_seen > MAX_UPLOAD_BYTES:
                raise StorageTooLarge
            digest.update(chunk)
            if len(prefix) < 12:
                prefix.extend(chunk[: 12 - len(prefix)])
            if text_decoder is not None:
                if b"\x00" in chunk:
                    raise FilesError("UNSUPPORTED_TYPE")
                try:
                    decoded = text_decoder.decode(chunk, final=False)
                except UnicodeDecodeError as exc:
                    raise FilesError("UNSUPPORTED_TYPE") from exc
                characters_seen += len(decoded)
                if page_limit is not None and characters_seen > page_limit:
                    raise FilesError("PAGE_TOO_LARGE")
            yield chunk
        if text_decoder is not None:
            try:
                decoded = text_decoder.decode(b"", final=True)
            except UnicodeDecodeError as exc:
                raise FilesError("UNSUPPORTED_TYPE") from exc
            characters_seen += len(decoded)
            if page_limit is not None and characters_seen > page_limit:
                raise FilesError("PAGE_TOO_LARGE")
        if extension == ".pdf" and not prefix.startswith(b"%PDF-"):
            raise FilesError("UNSUPPORTED_TYPE")
        if extension in {".docx", ".xlsx", ".pptx"} and not prefix.startswith(b"PK\x03\x04"):
            raise FilesError("UNSUPPORTED_TYPE")
        if extension == ".msg" and not prefix.startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
            raise FilesError("UNSUPPORTED_TYPE")
        if extension == ".png" and not prefix.startswith(b"\x89PNG\r\n\x1a\n"):
            raise FilesError("UNSUPPORTED_TYPE")
        if extension in {".jpg", ".jpeg"} and not prefix.startswith(b"\xff\xd8\xff"):
            raise FilesError("UNSUPPORTED_TYPE")
        if extension == ".webp" and (prefix[:4] != b"RIFF" or prefix[8:12] != b"WEBP"):
            raise FilesError("UNSUPPORTED_TYPE")
        if extension == ".eml" and b":" not in prefix:
            raise FilesError("UNSUPPORTED_TYPE")

    try:
        size = await storage.put(storage_key, checked())
        cleanup = session.info.setdefault("file_storage_cleanup", [])
        cleanup.append((storage, storage_key))
        if size != size_seen:
            raise RuntimeError("Storage size did not match uploaded bytes")
        if extension in {".docx", ".xlsx", ".pptx"}:
            with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as archive:
                async for chunk in storage.open(storage_key):
                    archive.write(chunk)
                archive.seek(0)
                try:
                    with ZipFile(archive) as document:
                        required_entry = {
                            ".docx": "word/document.xml", ".xlsx": "xl/workbook.xml", ".pptx": "ppt/presentation.xml",
                        }[extension]
                        entries = document.infolist()
                        if (
                            "[Content_Types].xml" not in document.namelist()
                            or required_entry not in document.namelist()
                            or len(entries) > 1000
                            or sum(entry.file_size for entry in entries) > 50 * 1024 * 1024
                        ):
                            raise FilesError("UNSUPPORTED_TYPE")
                except BadZipFile as exc:
                    raise FilesError("UNSUPPORTED_TYPE") from exc
        if node is None:
            node = Node(user_id=user.id, parent_id=parent_id, kind="file", name=name)
            session.add(node)
            await session.flush()
            version_number = 1
        else:
            latest = await session.scalar(
                select(FileVersion.version)
                .where(FileVersion.node_id == node.id, FileVersion.user_id == user.id)
                .order_by(FileVersion.version.desc())
                .limit(1)
            )
            version_number = (latest or 0) + 1
            node.updated_at = datetime.now(UTC)
        version = FileVersion(
            user_id=user.id,
            node_id=node.id,
            version=version_number,
            storage_key=storage_key,
            size_bytes=size,
            mime_type={
                ".txt": "text/plain; charset=utf-8",
                ".md": "text/markdown; charset=utf-8",
                ".markdown": "text/markdown; charset=utf-8",
                ".pdf": "application/pdf",
                ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ".csv": "text/csv; charset=utf-8",
                ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                ".eml": "message/rfc822",
                ".msg": "application/vnd.ms-outlook",
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".webp": "image/webp",
            }[extension],
            sha256=digest.hexdigest(),
        )
        session.add(version)
        await session.flush()
        await create_pending_document(session, user, node, version)
        return node, version
    except BaseException:
        if await storage.exists(storage_key):
            await storage.delete(storage_key)
        cleanup_items = session.info.get("file_storage_cleanup", [])
        session.info["file_storage_cleanup"] = [
            item for item in cleanup_items if item != (storage, storage_key)
        ]
        raise


TEXT_EXTENSIONS = {".txt", ".md", ".markdown"}


def _text_extension(name: str) -> str:
    return ("." + name.rsplit(".", 1)[-1]).lower() if "." in name else ""


async def _text_chunks(content: str) -> AsyncIterator[bytes]:
    yield content.encode("utf-8")


async def create_text_file(
    session: AsyncSession, storage: Storage, user: User, parent_id: str | None, name: str, content: str
) -> tuple[Node, FileVersion]:
    """Create a new text file for the agent. Unlike an upload, an existing name is a conflict."""
    if "/" in name or "\\" in name:
        raise FilesError("INVALID_NAME")
    clean = sanitize_name(name)
    if _text_extension(clean) not in TEXT_EXTENSIONS:
        raise FilesError("UNSUPPORTED_TYPE")
    await _parent(session, user, parent_id)
    page_limit = await _knowledge_page_limit(session, user, parent_id, clean)
    if page_limit is not None and len(content) > page_limit:
        raise FilesError("PAGE_TOO_LARGE")
    taken = await session.scalar(
        select(Node.id).where(
            Node.user_id == user.id,
            Node.parent_id.is_(None) if parent_id is None else Node.parent_id == parent_id,
            Node.name == clean,
            Node.deleted_at.is_(None),
        )
    )
    if taken is not None:
        raise FilesError("NAME_CONFLICT")
    return await upload_file(session, storage, user, parent_id, clean, _text_chunks(content))


async def update_text_file(
    session: AsyncSession, storage: Storage, user: User, node_id: str, content: str
) -> tuple[Node, FileVersion]:
    """Store a new version of one of the user's text files; the name and place stay unchanged."""
    node = await session.scalar(
        select(Node).where(
            Node.id == node_id, Node.user_id == user.id, Node.kind == "file", Node.deleted_at.is_(None)
        ).with_for_update()
    )
    if node is None:
        raise FilesError("NODE_NOT_FOUND")
    if _text_extension(node.name) not in TEXT_EXTENSIONS:
        raise FilesError("UNSUPPORTED_TYPE")
    page_limit = await _knowledge_page_limit(session, user, node.parent_id, node.name)
    if page_limit is not None and len(content) > page_limit:
        raise FilesError("PAGE_TOO_LARGE")
    return await upload_file(session, storage, user, node.parent_id, node.name, _text_chunks(content))


async def read_text_file(
    session: AsyncSession, storage: Storage, user: User, node_id: str
) -> tuple[Node, FileVersion, str] | None:
    """Read the current stored text version, scoped to its owner."""
    node = await session.scalar(
        select(Node).where(
            Node.id == node_id, Node.user_id == user.id, Node.kind == "file", Node.deleted_at.is_(None)
        )
    )
    if node is None:
        return None
    if _text_extension(node.name) not in TEXT_EXTENSIONS:
        raise FilesError("UNSUPPORTED_TYPE")
    version = await session.scalar(
        select(FileVersion)
        .where(FileVersion.node_id == node.id, FileVersion.user_id == user.id)
        .order_by(FileVersion.version.desc())
        .limit(1)
    )
    if version is None:
        return None
    try:
        content = b"".join([chunk async for chunk in storage.open(version.storage_key)]).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FilesError("CONTENT_UNAVAILABLE") from exc
    return node, version, content


async def edit_text_file(
    session: AsyncSession,
    storage: Storage,
    user: User,
    node_id: str,
    expected_version: int | None,
    *,
    content: str | None = None,
    restore_version: int | None = None,
) -> tuple[Node, FileVersion]:
    """Save or restore a text version only when the caller's current version is still latest."""
    node = await session.scalar(
        select(Node).where(
            Node.id == node_id, Node.user_id == user.id, Node.kind == "file", Node.deleted_at.is_(None)
        ).with_for_update()
    )
    if node is None:
        raise FilesError("NODE_NOT_FOUND")
    if _text_extension(node.name) not in TEXT_EXTENSIONS:
        raise FilesError("UNSUPPORTED_TYPE")
    latest = await session.scalar(
        select(FileVersion)
        .where(FileVersion.node_id == node.id, FileVersion.user_id == user.id)
        .order_by(FileVersion.version.desc())
        .limit(1)
    )
    if latest is None:
        raise FilesError("NODE_NOT_FOUND")
    if expected_version is not None and latest.version != expected_version:
        raise FilesError("VERSION_CONFLICT")

    restored_from: int | None = None
    if restore_version is not None:
        previous = await session.scalar(
            select(FileVersion).where(
                FileVersion.node_id == node.id,
                FileVersion.user_id == user.id,
                FileVersion.version == restore_version,
            )
        )
        if previous is None:
            raise FilesError("VERSION_NOT_FOUND")
        try:
            content = b"".join([chunk async for chunk in storage.open(previous.storage_key)]).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise FilesError("CONTENT_UNAVAILABLE") from exc
        restored_from = previous.version
    if content is None:
        raise FilesError("CONTENT_REQUIRED")

    updated_node, version = await update_text_file(session, storage, user, node_id, content)
    if restored_from is None:
        await audit.record(
            session, user, "file.edit", "file", updated_node.id,
            {"version": version.version}, actor="user",
        )
    else:
        await audit.record(
            session, user, "file.restore", "file", updated_node.id,
            {"version": version.version, "restored_version": restored_from}, actor="user",
        )
    return updated_node, version


async def rename_or_move(
    session: AsyncSession,
    user: User,
    node_id: str,
    *,
    name: str | None = None,
    parent_id: str | None = None,
    move_requested: bool = False,
) -> Node | None:
    node = await session.scalar(
        select(Node).where(Node.id == node_id, Node.user_id == user.id, Node.deleted_at.is_(None))
    )
    if node is None:
        return None
    if name is not None:
        node.name = sanitize_name(name)
    if move_requested:
        await _parent(session, user, parent_id)
        if node.kind == "folder" and parent_id is not None:
            descendants = text(
                "WITH RECURSIVE tree(id) AS ("
                "SELECT id FROM nodes WHERE id = :node_id AND user_id = :user_id AND deleted_at IS NULL "
                "UNION ALL SELECT child.id FROM nodes child JOIN tree ON child.parent_id = tree.id "
                "WHERE child.user_id = :user_id AND child.deleted_at IS NULL) SELECT id FROM tree"
            )
            result = await session.execute(descendants, {"node_id": node.id, "user_id": user.id})
            ids = {row[0] for row in result.all()}
            if parent_id in ids:
                raise FilesError("MOVE_CYCLE")
        node.parent_id = parent_id
    node.updated_at = datetime.now(UTC)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise FilesError("NAME_CONFLICT") from exc
    return node


async def soft_delete(session: AsyncSession, user: User, node_id: str) -> bool:
    node = await session.scalar(
        select(Node).where(Node.id == node_id, Node.user_id == user.id, Node.deleted_at.is_(None))
    )
    if node is None:
        return False
    now = datetime.now(UTC)
    await session.execute(
        text(
            "WITH RECURSIVE tree(id) AS (SELECT id FROM nodes WHERE id = :id AND user_id = :user_id "
            "UNION ALL SELECT child.id FROM nodes child JOIN tree ON child.parent_id = tree.id "
            "WHERE child.user_id = :user_id) UPDATE nodes SET deleted_at = :now, updated_at = :now "
            "WHERE id IN (SELECT id FROM tree) AND user_id = :user_id AND deleted_at IS NULL"
        ),
        {"id": node.id, "user_id": user.id, "now": now},
    )
    await session.execute(
        text(
            "WITH RECURSIVE tree(id) AS (SELECT id FROM nodes WHERE id = :id AND user_id = :user_id "
            "UNION ALL SELECT child.id FROM nodes child JOIN tree ON child.parent_id = tree.id "
            "WHERE child.user_id = :user_id) "
            "DELETE FROM documents WHERE user_id = :user_id AND node_id IN (SELECT id FROM tree)"
        ),
        {"id": node.id, "user_id": user.id},
    )
    return True


async def list_versions(session: AsyncSession, user: User, node_id: str) -> list[FileVersion] | None:
    node = await session.scalar(
        select(Node).where(
            Node.id == node_id, Node.user_id == user.id, Node.kind == "file", Node.deleted_at.is_(None)
        )
    )
    if node is None:
        return None
    return list(
        (
            await session.scalars(
                select(FileVersion)
                .where(FileVersion.node_id == node.id, FileVersion.user_id == user.id)
                .order_by(FileVersion.version.desc())
            )
        ).all()
    )


async def get_download(
    session: AsyncSession, storage: Storage, user: User, node_id: str, version: int | None = None
) -> Download | None:
    node = await session.scalar(
        select(Node).where(
            Node.id == node_id, Node.user_id == user.id, Node.kind == "file", Node.deleted_at.is_(None)
        )
    )
    if node is None:
        return None
    statement = select(FileVersion).where(FileVersion.node_id == node.id, FileVersion.user_id == user.id)
    if version is not None:
        statement = statement.where(FileVersion.version == version)
    row = await session.scalar(statement.order_by(FileVersion.version.desc()).limit(1))
    if row is None:
        return None
    return Download(row, storage.open(row.storage_key))


async def list_all_files(session: AsyncSession, user: User) -> list[Node]:
    """List every live file for resource adapters, including files in nested folders."""
    return list(
        (
            await session.scalars(
                select(Node)
                .where(Node.user_id == user.id, Node.kind == "file", Node.deleted_at.is_(None))
                .order_by(Node.name.collate("C"), Node.id)
            )
        ).all()
    )


async def read_text_content(
    session: AsyncSession, storage: Storage, user: User, node_id: str
) -> tuple[Node, str] | None:
    """Return extracted text, falling back to the current raw blob for plain-text files."""
    node = await session.scalar(
        select(Node).where(
            Node.id == node_id, Node.user_id == user.id, Node.kind == "file", Node.deleted_at.is_(None)
        )
    )
    if node is None:
        return None
    from app.services.indexing import latest_document

    document = await latest_document(session, user, node.id)
    if document is not None and document.content is not None:
        return node, document.content
    if _text_extension(node.name) not in TEXT_EXTENSIONS:
        raise FilesError("CONTENT_NOT_READY")
    download = await get_download(session, storage, user, node.id)
    if download is None:
        return None
    try:
        content = b"".join([chunk async for chunk in download.stream]).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FilesError("CONTENT_UNAVAILABLE") from exc
    return node, content
