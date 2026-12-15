"""Owner-scoped search for the authenticated user's command palette."""

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.ai.providers import EmbeddingProvider
from app.db.models import Conversation, Node, Task, User
from app.services import files as file_service
from app.services.module_settings import enabled_module_keys
from app.services.retrieval import search_knowledge
from app.storage.base import Storage


async def global_search(
    session: AsyncSession,
    user: User,
    query: str,
    embedder: EmbeddingProvider | None,
    storage: Storage,
    *,
    limit: int = 8,
) -> list[dict[str, str]]:
    phrase = query.strip()
    if len(phrase) < 3:
        return []
    enabled = await enabled_module_keys(session)
    results: list[dict[str, str]] = []
    pattern = f"%{phrase}%"

    if "files" in enabled:
        parent = aliased(Node)
        grandparent = aliased(Node)
        nodes = await session.execute(
            select(
                Node.id, Node.name, Node.parent_id, parent.name.label("parent_name"),
                grandparent.name.label("grandparent_name"),
            )
            .outerjoin(parent, parent.id == Node.parent_id)
            .outerjoin(grandparent, grandparent.id == parent.parent_id)
            .where(
                Node.user_id == user.id,
                Node.kind == "file",
                Node.deleted_at.is_(None),
                Node.name.ilike(pattern),
            )
            .order_by(Node.updated_at.desc(), Node.id)
            .limit(limit)
        )
        for row in nodes:
            is_knowledge = (
                row.parent_name == "Knowledge"
                or row.grandparent_name == "Knowledge"
                or row.name == "About me.md"
            )
            results.append({
                "id": str(row.id),
                "type": "knowledge" if is_knowledge else "file",
                "title": str(row.name),
                "snippet": str(row.name),
                "href": (
                    f"/files?node={row.id}"
                    if row.name.lower().endswith((".txt", ".md", ".markdown"))
                    else f"/files?folder={row.parent_id or ''}#file-{row.id}"
                ),
            })

        if embedder is not None:
            citations = await search_knowledge(
                session,
                user,
                phrase,
                embedder,
                top_k=limit,
                include_memos=False,
            )
            for citation in citations:
                if citation.node_id and not citation.memo_id:
                    result_type = "knowledge" if citation.source == "agent" else "file"
                    if citation.source == "agent" or citation.file_name.lower().endswith((".txt", ".md", ".markdown")):
                        href = f"/files?node={citation.node_id}"
                    else:
                        folder = f"?folder={citation.folder_id}" if citation.folder_id else ""
                        href = f"/files{folder}#file-{citation.node_id}"
                else:
                    continue
                results.append({
                    "id": citation.memo_id or citation.node_id or citation.document_id,
                    "type": result_type,
                    "title": citation.file_name,
                    "snippet": citation.snippet[:240],
                    "href": href,
                })

            knowledge_nodes = await session.execute(
                select(Node.id, Node.name)
                .join(parent, parent.id == Node.parent_id)
                .outerjoin(grandparent, grandparent.id == parent.parent_id)
                .where(
                    Node.user_id == user.id,
                    Node.kind == "file",
                    Node.deleted_at.is_(None),
                    Node.name.ilike("%.md"),
                    (parent.name == "Knowledge") | (grandparent.name == "Knowledge"),
                )
                .order_by(Node.updated_at.desc(), Node.id)
                .limit(50)
            )
            pages: list[tuple[str, str, str]] = []
            for row in knowledge_nodes:
                try:
                    page = await file_service.read_text_file(session, storage, user, str(row.id))
                except file_service.FilesError:
                    continue
                if page is not None and page[2].strip():
                    pages.append((str(row.id), str(row.name), page[2][:20_000]))
            if pages:
                vectors = await embedder.embed([phrase, *(content for _, _, content in pages)])
                query_vector = vectors[0]
                for (node_id, name, content), vector in zip(pages, vectors[1:], strict=True):
                    score = sum(left * right for left, right in zip(query_vector, vector, strict=True))
                    if score < 0.05:
                        continue
                    snippet = next(
                        (line.strip() for line in content.splitlines() if line.strip() and any(
                            token.casefold() in line.casefold() for token in phrase.split()
                        )),
                        content[:240].strip(),
                    )
                    results.append({
                        "id": node_id,
                        "type": "knowledge",
                        "title": name,
                        "snippet": snippet[:240],
                        "href": f"/files?node={node_id}",
                    })

    if "chat" in enabled:
        rows = await session.execute(
            text("""
                SELECT c.id, c.title, left(m.content, 240) AS snippet
                FROM messages AS m
                JOIN conversations AS c ON c.id = m.conversation_id
                WHERE m.user_id = :user_id AND c.user_id = :user_id
                  AND m.deleted_at IS NULL AND c.deleted_at IS NULL
                  AND m.role IN ('user', 'assistant')
                  AND m.search @@ plainto_tsquery('simple', :query)
                ORDER BY ts_rank(m.search, plainto_tsquery('simple', :query)) DESC,
                         m.created_at DESC, m.id DESC
                LIMIT :limit
            """),
            {"user_id": user.id, "query": phrase, "limit": limit},
        )
        seen_conversations: set[str] = set()
        for row in rows.mappings():
            conversation_id = str(row["id"])
            if conversation_id in seen_conversations:
                continue
            seen_conversations.add(conversation_id)
            results.append({
                "id": conversation_id,
                "type": "conversation",
                "title": str(row["title"]),
                "snippet": str(row["snippet"] or "")[:240],
                "href": f"/chat/{conversation_id}",
            })
        if len(seen_conversations) < limit:
            titles = await session.scalars(
                select(Conversation)
                .where(
                    Conversation.user_id == user.id,
                    Conversation.deleted_at.is_(None),
                    Conversation.title.ilike(pattern),
                    Conversation.id.not_in(seen_conversations) if seen_conversations else True,
                )
                .order_by(Conversation.updated_at.desc(), Conversation.id)
                .limit(limit - len(seen_conversations))
            )
            results.extend({
                "id": item.id,
                "type": "conversation",
                "title": item.title,
                "snippet": item.title,
                "href": f"/chat/{item.id}",
            } for item in titles)

    if "tasks" in enabled:
        tasks = await session.scalars(
            select(Task)
            .where(
                Task.user_id == user.id,
                Task.deleted_at.is_(None),
                Task.title.ilike(pattern),
            )
            .order_by(Task.updated_at.desc(), Task.id)
            .limit(limit)
        )
        results.extend({
            "id": item.id,
            "type": "task",
            "title": item.title,
            "snippet": item.title,
            "href": f"/tasks?task={item.id}",
        } for item in tasks)

    deduplicated: dict[tuple[str, str], dict[str, str]] = {}
    for result in results:
        key = (result["type"], result["id"])
        previous = deduplicated.get(key)
        if previous is None or previous["snippet"] == previous["title"]:
            deduplicated[key] = result
    return list(deduplicated.values())[: limit * 4]
