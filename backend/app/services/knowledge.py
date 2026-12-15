"""Owner-scoped Markdown pages stored in the versioned Files tree."""

import re
from dataclasses import dataclass
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import FileVersion, Node, User
from app.services import audit, files
from app.storage.base import Storage, StorageTooLarge

ROOT_NAME = "Knowledge"
ABOUT_ME_PATH = "About me.md"
ABOUT_ME_LIMIT = 5_000
MAX_PAGE_CHARACTERS = 20_000
MAX_TURN_WRITE_CHARACTERS = 10_000
_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$", re.MULTILINE)


class KnowledgeError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Page:
    path: str
    node: Node
    version: FileVersion
    content: str


def _validate_path(path: str) -> tuple[str | None, str]:
    if path == ABOUT_ME_PATH:
        return None, ABOUT_ME_PATH
    if "\\" in path or path.count("/") != 1:
        raise KnowledgeError("INVALID_PATH")
    topic, filename = path.split("/", 1)
    if not topic or topic.casefold() == "sources" or filename != f"{topic}.md":
        raise KnowledgeError("INVALID_PATH")
    try:
        if files.sanitize_name(topic) != topic or len(topic) > 100:
            raise KnowledgeError("INVALID_PATH")
    except files.FilesError as exc:
        raise KnowledgeError("INVALID_PATH") from exc
    return topic, filename


async def _find_child(
    session: AsyncSession, user: User, parent_id: str | None, name: str
) -> Node | None:
    return await session.scalar(
        select(Node).where(
            Node.user_id == user.id,
            Node.parent_id.is_(None) if parent_id is None else Node.parent_id == parent_id,
            Node.name == name,
            Node.deleted_at.is_(None),
        )
    )


async def _root(session: AsyncSession, user: User) -> Node:
    root = await _find_child(session, user, None, ROOT_NAME)
    if root is not None:
        if root.kind != "folder":
            raise KnowledgeError("ROOT_CONFLICT")
        return root
    try:
        return await files.create_folder(session, user, ROOT_NAME, None)
    except files.FilesError as exc:
        raise KnowledgeError(exc.code) from exc


async def _topic_folder(session: AsyncSession, user: User, root: Node, topic: str) -> Node:
    folder = await _find_child(session, user, root.id, topic)
    if folder is not None:
        if folder.kind != "folder":
            raise KnowledgeError("PAGE_CONFLICT")
        return folder
    try:
        return await files.create_folder(session, user, topic, root.id)
    except files.FilesError as exc:
        raise KnowledgeError(exc.code) from exc


async def _ensure_sources(session: AsyncSession, user: User, topic: Node) -> None:
    sources = await _find_child(session, user, topic.id, "Sources")
    if sources is not None:
        if sources.kind != "folder":
            raise KnowledgeError("PAGE_CONFLICT")
        return
    try:
        await files.create_folder(session, user, "Sources", topic.id)
    except files.FilesError as exc:
        raise KnowledgeError(exc.code) from exc


async def _current_page(
    session: AsyncSession, storage: Storage, user: User, root: Node, path: str
) -> Page | None:
    topic, filename = _validate_path(path)
    parent = root if topic is None else await _find_child(session, user, root.id, topic)
    if parent is None:
        return None
    if parent.kind != "folder":
        raise KnowledgeError("PAGE_CONFLICT")
    node = await _find_child(session, user, parent.id, filename)
    if node is None:
        return None
    if node.kind != "file":
        raise KnowledgeError("PAGE_CONFLICT")
    try:
        result = await files.read_text_file(session, storage, user, node.id)
    except files.FilesError as exc:
        raise KnowledgeError(exc.code) from exc
    if result is None:
        return None
    current, version, content = result
    return Page(path, current, version, content)


async def _create_about_me(
    session: AsyncSession,
    storage: Storage,
    user: User,
    root: Node,
    conversation_id: str | None,
) -> Page:
    existing = await _current_page(session, storage, user, root, ABOUT_ME_PATH)
    if existing is not None:
        return existing
    try:
        node, version = await files.create_text_file(
            session, storage, user, root.id, ABOUT_ME_PATH, "# About me\n\n"
        )
    except files.FilesError as exc:
        raise KnowledgeError(exc.code) from exc
    except StorageTooLarge as exc:
        raise KnowledgeError("PAGE_TOO_LARGE") from exc
    await audit.record(
        session,
        user,
        "knowledge.initialize",
        "file",
        node.id,
        {"path": ABOUT_ME_PATH, "version": version.version, "conversation_id": conversation_id},
        actor="system",
    )
    return Page(ABOUT_ME_PATH, node, version, "# About me\n\n")


async def list_pages(
    session: AsyncSession,
    storage: Storage,
    user: User,
    *,
    conversation_id: str | None = None,
) -> list[dict[str, str | int]]:
    root = await _root(session, user)
    await _create_about_me(session, storage, user, root, conversation_id)
    pages: list[dict[str, str | int]] = []
    for child in await files.list_children(session, user, root.id):
        if child.kind == "file" and child.name.lower().endswith(".md"):
            result = await files.list_versions(session, user, child.id)
            if result:
                pages.append({"path": child.name, "node_id": child.id, "version": result[0].version})
            continue
        if child.kind != "folder" or child.name == "Sources":
            continue
        for page_node in await files.list_children(session, user, child.id):
            if page_node.kind != "file" or page_node.name != f"{child.name}.md":
                continue
            result = await files.list_versions(session, user, page_node.id)
            if result:
                pages.append({
                    "path": f"{child.name}/{page_node.name}",
                    "node_id": page_node.id,
                    "version": result[0].version,
                })
    return sorted(pages, key=lambda page: str(page["path"]).casefold())


async def read_page(
    session: AsyncSession, storage: Storage, user: User, path: str
) -> Page | None:
    _validate_path(path)
    root = await _root(session, user)
    page = await _current_page(session, storage, user, root, path)
    if page is None and path == ABOUT_ME_PATH:
        page = await _create_about_me(session, storage, user, root, None)
    return page


def _patch_section(content: str, section: str, replacement: str) -> str:
    wanted = section.lstrip("#").strip()
    matches = []
    for match in _HEADING.finditer(content):
        title = match.group(2).strip()
        if title == wanted:
            matches.append(match)
    if not matches:
        raise KnowledgeError("SECTION_NOT_FOUND")
    if len(matches) > 1:
        raise KnowledgeError("SECTION_AMBIGUOUS")
    heading = matches[0]
    level = len(heading.group(1))
    end = len(content)
    for following in _HEADING.finditer(content, heading.end()):
        if len(following.group(1)) <= level:
            end = following.start()
            break
    return content[: heading.end()] + "\n" + replacement.strip() + "\n" + content[end:]


def version_href(page: Page) -> str:
    folder = f"?folder={quote(page.node.parent_id)}" if page.node.parent_id else ""
    return f"/files{folder}#version-{page.node.id}-{page.version.version}"


async def update_page(
    session: AsyncSession,
    storage: Storage,
    user: User,
    path: str,
    *,
    content: str | None = None,
    section: str | None = None,
    patch: str | None = None,
    actor: str = "user",
    conversation_id: str | None = None,
    audit_details: dict | None = None,
) -> Page:
    topic_name, filename = _validate_path(path)
    replace_mode = content is not None and section is None and patch is None
    patch_mode = content is None and section is not None and patch is not None
    if not (replace_mode or patch_mode):
        raise KnowledgeError("INVALID_UPDATE")
    root = await _root(session, user)
    topic = root if topic_name is None else await _topic_folder(session, user, root, topic_name)
    if topic_name is not None:
        await _ensure_sources(session, user, topic)

    current = await _current_page(session, storage, user, root, path)
    if current is None:
        if patch_mode:
            raise KnowledgeError("PAGE_NOT_FOUND")
        next_content = content or ""
        page_limit = ABOUT_ME_LIMIT if path == ABOUT_ME_PATH else MAX_PAGE_CHARACTERS
        if len(next_content) > page_limit:
            raise KnowledgeError("PAGE_TOO_LARGE")
        try:
            node, version = await files.create_text_file(session, storage, user, topic.id, filename, next_content)
        except files.FilesError as exc:
            raise KnowledgeError(exc.code) from exc
        except StorageTooLarge as exc:
            raise KnowledgeError("PAGE_TOO_LARGE") from exc
        current = Page(path, node, version, next_content)
    else:
        next_content = content if replace_mode else _patch_section(current.content, section or "", patch or "")
        try:
            page_limit = ABOUT_ME_LIMIT if path == ABOUT_ME_PATH else MAX_PAGE_CHARACTERS
            if len(next_content) > page_limit:
                raise KnowledgeError("PAGE_TOO_LARGE")
            node, version = await files.update_text_file(
                session, storage, user, current.node.id, next_content
            )
        except files.FilesError as exc:
            raise KnowledgeError(exc.code) from exc
        except StorageTooLarge as exc:
            raise KnowledgeError("PAGE_TOO_LARGE") from exc
        current = Page(path, node, version, next_content)
    page_limit = ABOUT_ME_LIMIT if path == ABOUT_ME_PATH else MAX_PAGE_CHARACTERS
    if len(current.content) > page_limit:
        raise KnowledgeError("PAGE_TOO_LARGE")
    details: dict = {
        "path": path,
        "version": current.version.version,
        "conversation_id": conversation_id,
    }
    if audit_details:
        details.update(audit_details)
    await audit.record(
        session, user, "knowledge.update", "file", current.node.id, details, actor=actor
    )
    return current


async def about_me_context(
    session: AsyncSession,
    storage: Storage,
    user: User,
    *,
    conversation_id: str,
) -> str:
    root = await _root(session, user)
    page = await _create_about_me(session, storage, user, root, conversation_id)
    return page.content[:ABOUT_ME_LIMIT]
