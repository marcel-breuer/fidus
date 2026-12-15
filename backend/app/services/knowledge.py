"""Owner-scoped Markdown pages stored in the versioned Files tree."""

import hashlib
import html
import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import FileVersion, Message, MessageAttachment, Node, User
from app.services import audit, chat_attachments, files
from app.storage.base import Storage, StorageTooLarge

ROOT_NAME = "Knowledge"
ABOUT_ME_PATH = "About me.md"
ABOUT_ME_LIMIT = 5_000
TOPIC_INDEX_LIMIT = 2_000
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


@dataclass(frozen=True)
class FiledAttachments:
    topic: str
    page: Page
    files: list[dict[str, str]]


async def _attachment_sha256(storage: Storage, item: MessageAttachment) -> str:
    digest = hashlib.sha256()
    size = 0
    async for chunk in storage.open(item.storage_key):
        size += len(chunk)
        if size > chat_attachments.MAX_ATTACHMENT_BYTES:
            raise KnowledgeError("FILE_TOO_LARGE")
        digest.update(chunk)
    if size != item.size_bytes:
        raise KnowledgeError("ATTACHMENT_UNAVAILABLE")
    return digest.hexdigest()


def _markdown_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _markdown_point(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ").strip()


def _append_filed_source(
    content: str, topic: str, filename: str, href: str, key_points: list[str]
) -> str:
    if href in content:
        return content
    content = content.rstrip()
    if not content:
        content = f"# {topic}\n"
    if not re.search(r"^## Key points[ \t]*$", content, re.MULTILINE):
        content += "\n\n## Key points"
    source_heading = re.search(r"^## Sources[ \t]*$", content, re.MULTILINE)
    if source_heading:
        key_content = content[: source_heading.start()].rstrip()
        source_content = content[source_heading.end() :].strip()
    else:
        key_content = content
        source_content = ""
    points = "\n".join(f"- {_markdown_point(point)}" for point in key_points)
    key_content += f"\n\n### {_markdown_label(filename)}\n\n{points}"
    source_link = f"- [{_markdown_label(filename)}]({href})"
    source_content = f"{source_content}\n{source_link}".strip()
    return f"{key_content}\n\n## Sources\n\n{source_content}\n"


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


async def file_attachments(
    session: AsyncSession,
    storage: Storage,
    user: User,
    conversation_id: str,
    attachment_ids: list[str],
    topic_name: str,
    key_points: list[str],
) -> FiledAttachments:
    """File this user's conversation attachments into a topic and update its source page."""
    if (
        not attachment_ids
        or len(attachment_ids) > chat_attachments.MAX_ATTACHMENTS_PER_MESSAGE
        or len(set(attachment_ids)) != len(attachment_ids)
    ):
        raise KnowledgeError("INVALID_ATTACHMENTS")
    if not key_points or len(key_points) > 12:
        raise KnowledgeError("INVALID_KEY_POINTS")
    cleaned_points = [point.strip() for point in key_points]
    if any(not point for point in cleaned_points) or sum(map(len, cleaned_points)) > MAX_TURN_WRITE_CHARACTERS:
        raise KnowledgeError("KNOWLEDGE_TURN_LIMIT")
    path = f"{topic_name}/{topic_name}.md"
    try:
        _validate_path(path)
    except KnowledgeError as exc:
        raise KnowledgeError("INVALID_TOPIC") from exc

    rows = list((await session.scalars(
        select(MessageAttachment)
        .join(Message, Message.id == MessageAttachment.message_id)
        .where(
            MessageAttachment.id.in_(attachment_ids),
            MessageAttachment.user_id == user.id,
            MessageAttachment.conversation_id == conversation_id,
            MessageAttachment.message_id.is_not(None),
            Message.user_id == user.id,
            Message.conversation_id == conversation_id,
            Message.role == "user",
            Message.deleted_at.is_(None),
        )
    )).all())
    if len(rows) != len(attachment_ids):
        raise KnowledgeError("ATTACHMENT_NOT_FOUND")
    by_id = {item.id: item for item in rows}
    ordered = [by_id[attachment_id] for attachment_id in attachment_ids]

    root = await _root(session, user)
    topic_folder = await _topic_folder(session, user, root, topic_name)
    locked_topic = await session.scalar(
        select(Node).where(Node.id == topic_folder.id, Node.user_id == user.id).with_for_update()
    )
    if locked_topic is None:
        raise KnowledgeError("PAGE_CONFLICT")
    await _ensure_sources(session, user, locked_topic)
    sources_folder = await _find_child(session, user, locked_topic.id, "Sources")
    if sources_folder is None or sources_folder.kind != "folder":
        raise KnowledgeError("PAGE_CONFLICT")

    filed_sources: list[dict[str, str]] = []
    seen_nodes: set[str] = set()
    for item in ordered:
        digest = await _attachment_sha256(storage, item)
        existing_node = await session.scalar(
            select(Node)
            .join(FileVersion, FileVersion.node_id == Node.id)
            .where(
                Node.user_id == user.id,
                Node.parent_id == sources_folder.id,
                Node.kind == "file",
                Node.deleted_at.is_(None),
                FileVersion.user_id == user.id,
                FileVersion.sha256 == digest,
            )
            .order_by(FileVersion.version.desc())
            .limit(1)
        )
        duplicate = existing_node is not None
        if existing_node is None:
            try:
                existing_node, _ = await files.upload_file(
                    session,
                    storage,
                    user,
                    sources_folder.id,
                    chat_attachments.files_filename(item.filename, item.mime_type),
                    storage.open(item.storage_key),
                    item.mime_type,
                )
            except chat_attachments.AttachmentError as exc:
                raise KnowledgeError(exc.code) from exc
            except files.FilesError as exc:
                raise KnowledgeError(exc.code) from exc
            except StorageTooLarge as exc:
                raise KnowledgeError("FILE_TOO_LARGE") from exc
        await audit.record(
            session,
            user,
            "knowledge.file_attachment",
            "file",
            existing_node.id,
            {
                "conversation_id": conversation_id,
                "attachment_id": item.id,
                "filename": item.filename,
                "duplicate": duplicate,
            },
            actor="agent",
        )
        if existing_node.id not in seen_nodes:
            seen_nodes.add(existing_node.id)
            filed_sources.append({
                "filename": existing_node.name,
                "href": f"/api/v1/files/nodes/{quote(existing_node.id, safe='')}/download",
            })

    page_path = f"{topic_name}/{topic_name}.md"
    current = await _current_page(session, storage, user, root, page_path)
    next_content = current.content if current is not None else f"# {topic_name}\n"
    for source in filed_sources:
        next_content = _append_filed_source(
            next_content, topic_name, source["filename"], source["href"], cleaned_points
        )
    if current is None or next_content != current.content:
        page = await update_page(
            session,
            storage,
            user,
            page_path,
            content=next_content,
            actor="agent",
            conversation_id=conversation_id,
            audit_details={"source_node_ids": list(seen_nodes)},
        )
    else:
        page = current
    return FiledAttachments(topic_name, page, filed_sources)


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


async def topic_index_context(session: AsyncSession, storage: Storage, user: User) -> str | None:
    """Return a bounded summary of this user's topic pages for the chat prompt."""
    entries: list[tuple[datetime, int, str]] = []
    for listed_page in await list_pages(session, storage, user):
        path = str(listed_page["path"])
        if "/" not in path:
            continue
        topic = path.split("/", 1)[0]
        page = await read_page(session, storage, user, path)
        if page is None:
            continue
        lines = [line.strip() for line in page.content.splitlines() if line.strip()]
        if lines and re.fullmatch(r"#{1,6}[ \t]+" + re.escape(topic) + r"[ \t]*#*", lines[0]):
            lines.pop(0)
        summary = lines[0] if lines else ""
        entries.append((page.node.created_at, len(page.content), f"- {topic}: {summary}".rstrip()))

    if not entries:
        return None

    # Keep newer, larger topics first so older and smaller entries are the first omitted.
    entries.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
    selected = [entry[2] for entry in entries]
    omitted = False
    hint = "More topics are available; use list_knowledge_pages to see them."
    while True:
        body = "\n".join(selected + ([hint] if omitted else []))
        if len(html.escape(body, quote=False)) <= TOPIC_INDEX_LIMIT:
            return body
        if len(selected) > 1:
            selected.pop()
            omitted = True
            continue
        if selected:
            suffix = "…"
            budget = TOPIC_INDEX_LIMIT - len(html.escape(hint, quote=False)) - len(suffix) - 1
            clipped = ""
            for character in selected[0]:
                if len(html.escape(clipped + character, quote=False)) > budget:
                    break
                clipped += character
            selected[0] = clipped + suffix
            omitted = True
            continue
        return hint[:TOPIC_INDEX_LIMIT]
