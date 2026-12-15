from email.message import EmailMessage
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app.ai.fakes import FakeChatProvider, FakeEmbeddingProvider
from app.ai.providers import Completed, TextDelta, Usage
from app.db.models import Chunk, Document, FileVersion
from app.db.session import user_session
from app.worker.tasks import process_index_document
from tests.helpers import PASSWORD, register


async def _login(client: httpx.AsyncClient, email: str) -> str:
	registered = await register(client, email)
	assert registered.status_code == 201
	response = await client.post("/api/v1/auth/login", data={"username": email, "password": PASSWORD})
	assert response.status_code == 204
	client.headers["X-CSRF-Token"] = client.cookies.get("fidus_csrf") or ""
	return registered.json()["id"]


async def _upload(client: httpx.AsyncClient, name: str, content: bytes) -> str:
	response = await client.post("/api/v1/files/upload", files={"file": (name, content, "text/plain")})
	assert response.status_code == 201
	return response.json()["id"]


async def test_indexing_stores_chunks_and_new_version_removes_stale_chunks(
	client: httpx.AsyncClient, memory_storage, monkeypatch: pytest.MonkeyPatch
) -> None:
	async def ignore_queue(user_id: str, document_id: str) -> None:
		return None

	monkeypatch.setattr("app.services.indexing.enqueue_index_document", ignore_queue)
	user_id = await _login(client, "indexing-happy@example.com")
	node_id = await _upload(client, "notes.txt", b"shared words in the first version")
	async with user_session(user_id) as session:
		document_id = await session.scalar(select(Document.id).where(Document.node_id == node_id))
	assert document_id is not None
	await process_index_document(user_id, document_id, memory_storage, FakeEmbeddingProvider())
	async with user_session(user_id) as session:
		document = await session.get(Document, document_id)
		chunks = list((await session.scalars(select(Chunk).where(Chunk.document_id == document_id))).all())
	assert document is not None and document.status == "ready" and document.chunk_count == 1
	assert len(chunks) == 1 and len(chunks[0].embedding) == 1536
	search = await client.get("/api/v1/knowledge/search", params={"q": "shared words"})
	assert search.status_code == 200
	assert search.json()["results"][0]["file_name"] == "notes.txt"

	await _upload(client, "notes.txt", b"shared words in the second version")
	async with user_session(user_id) as session:
		latest_id = await session.scalar(
			select(Document.id)
			.join(FileVersion, Document.version_id == FileVersion.id)
			.where(Document.node_id == node_id)
			.order_by(FileVersion.version.desc())
			.limit(1)
		)
	assert latest_id is not None
	await process_index_document(user_id, latest_id, memory_storage, FakeEmbeddingProvider())
	async with user_session(user_id) as session:
		assert await session.scalar(select(Chunk.id).where(Chunk.document_id == document_id)) is None
		assert await session.scalar(select(Chunk.id).where(Chunk.document_id == latest_id)) is not None

	deleted = await client.delete(f"/api/v1/files/nodes/{node_id}")
	assert deleted.status_code == 204
	async with user_session(user_id) as session:
		assert await session.scalar(select(Document.id).where(Document.node_id == node_id)) is None
		assert await session.scalar(select(Chunk.id).where(Chunk.document_id == latest_id)) is None


async def test_worker_indexing_reports_extraction_failure(
	client: httpx.AsyncClient, memory_storage, monkeypatch: pytest.MonkeyPatch
) -> None:
	async def ignore_queue(user_id: str, document_id: str) -> None:
		return None

	monkeypatch.setattr("app.services.indexing.enqueue_index_document", ignore_queue)
	user_id = await _login(client, "indexing-failure@example.com")
	node_id = await _upload(client, "bad.pdf", b"%PDF- invalid document bytes")
	async with user_session(user_id) as session:
		document_id = await session.scalar(select(Document.id).where(Document.node_id == node_id))
	assert document_id is not None
	await process_index_document(user_id, document_id, memory_storage, FakeEmbeddingProvider())
	async with user_session(user_id) as session:
		document = await session.get(Document, document_id)
	assert document is not None and document.status == "failed"
	assert document.error_code == "CORRUPT_FILE"


async def test_worker_marks_document_ai_not_configured(
	client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
	from sqlalchemy import select

	from app.ai.provider_factory import ProviderUnavailable
	from app.db.models import Document
	from app.db.session import user_session

	async def ignore_queue(user_id: str, document_id: str) -> None:
		return None

	monkeypatch.setattr("app.services.indexing.enqueue_index_document", ignore_queue)
	user_id = await _login(client, "indexing-no-key@example.com")
	node_id = await _upload(client, "waiting.txt", b"awaiting index")
	async with user_session(user_id) as session:
		document_id = await session.scalar(select(Document.id).where(Document.node_id == node_id))
	assert document_id is not None

	async def no_key(session, user, function):
		raise ProviderUnavailable

	monkeypatch.setattr("app.worker.tasks.resolve_provider", no_key)
	from app.worker.tasks import index_document_job

	await index_document_job(user_id, document_id)
	status = await client.get(f"/api/v1/files/nodes/{node_id}/document")
	assert status.json()["status"] == "failed"
	assert status.json()["error_code"] == "AI_PROVIDER_NOT_AVAILABLE"


async def test_image_indexing_uses_one_chat_call_and_stores_searchable_text(
	client: httpx.AsyncClient, memory_storage, monkeypatch: pytest.MonkeyPatch
) -> None:
	from app.db.models import Document
	from app.db.session import user_session
	from app.services.indexing import _image_dimensions

	async def ignore_queue(user_id: str, document_id: str) -> None:
		return None

	monkeypatch.setattr("app.services.indexing.enqueue_index_document", ignore_queue)
	provider = FakeChatProvider([TextDelta("A screenshot contains violetinvoice 7392."), Completed(Usage(12, 8))])
	async def resolve(session, user, function):
		from app.db.models import AIFunction
		assert function is AIFunction.VISION
		return provider

	monkeypatch.setattr("app.worker.tasks.resolve_provider", resolve)
	user_id = await _login(client, "image-indexing@example.com")
	image = (
		b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR"
		+ (800).to_bytes(4, "big") + (600).to_bytes(4, "big") + b"\x08\x02\x00\x00\x00"
	)
	upload = await client.post("/api/v1/files/upload", files={"file": ("receipt.png", image, "image/png")})
	assert upload.status_code == 201
	async with user_session(user_id) as session:
		document_id = await session.scalar(select(Document.id).where(Document.node_id == upload.json()["id"]))
	assert document_id is not None
	await process_index_document(user_id, document_id, memory_storage, FakeEmbeddingProvider())
	await process_index_document(user_id, document_id, memory_storage, FakeEmbeddingProvider())
	async with user_session(user_id) as session:
		document = await session.get(Document, document_id)
	assert document is not None and document.status == "ready"
	assert "violetinvoice 7392" in (document.content or "")
	assert len(provider.requests) == 1
	assert provider.requests[0].messages[0].image_data_urls is not None
	assert _image_dimensions("image/png", image) == (800, 600)
	webp = bytearray(30)
	webp[:4], webp[8:16] = b"RIFF", b"WEBPVP8X"
	webp[24:27], webp[27:30] = (799).to_bytes(3, "little"), (599).to_bytes(3, "little")
	assert _image_dimensions("image/webp", bytes(webp)) == (800, 600)
	search = await client.get("/api/v1/knowledge/search", params={"q": "violetinvoice"})
	assert search.status_code == 200
	assert any(item["file_name"] == "receipt.png" for item in search.json()["results"])


async def test_search_does_not_return_another_users_chunks(
	client: httpx.AsyncClient, memory_storage, monkeypatch: pytest.MonkeyPatch
) -> None:
	async def ignore_queue(user_id: str, document_id: str) -> None:
		return None

	monkeypatch.setattr("app.services.indexing.enqueue_index_document", ignore_queue)
	owner_id = await _login(client, "knowledge-owner@example.com")
	node_id = await _upload(client, "private.txt", b"confidential emerald terms")
	async with user_session(owner_id) as session:
		document_id = await session.scalar(select(Document.id).where(Document.node_id == node_id))
	assert document_id is not None
	await process_index_document(owner_id, document_id, memory_storage, FakeEmbeddingProvider())

	await client.post("/api/v1/auth/logout")
	client.headers.pop("X-CSRF-Token", None)
	await _login(client, "knowledge-other@example.com")
	response = await client.get("/api/v1/knowledge/search", params={"q": "confidential emerald"})
	assert response.status_code == 200
	assert response.json()["results"] == []


async def test_search_rejects_empty_query_and_invalid_limit(client: httpx.AsyncClient) -> None:
	assert (await client.get("/api/v1/knowledge/search", params={"q": "x"})).status_code == 401
	await _login(client, "knowledge-validation@example.com")
	assert (await client.get("/api/v1/knowledge/search", params={"q": "   "})).status_code == 422
	assert (await client.get("/api/v1/knowledge/search", params={"q": "words", "limit": 21})).status_code == 422


async def test_office_csv_and_email_files_are_searchable_with_source_positions(
	client: httpx.AsyncClient,
	memory_storage,
	monkeypatch: pytest.MonkeyPatch,
	tmp_path: Path,
) -> None:
	from aspose.email_foss.msg import MapiMessage
	from openpyxl import Workbook
	from pptx import Presentation

	async def ignore_queue(user_id: str, document_id: str) -> None:
		return None

	monkeypatch.setattr("app.services.indexing.enqueue_index_document", ignore_queue)
	user_id = await _login(client, "office-indexing@example.com")

	workbook = Workbook()
	workbook.active.title = "Forecast"
	workbook.active.append(["Metric", "Value"])
	workbook.active.append(["workbookcobalt", "34"])
	xlsx = BytesIO()
	workbook.save(xlsx)

	presentation = Presentation()
	for title, text in (("Opening", "slideoneviolet 18"), ("Decision", "slidetwoamber 29")):
		slide = presentation.slides.add_slide(presentation.slide_layouts[5])
		slide.shapes.title.text = title
		slide.shapes.add_textbox(0, 0, 1, 1).text = text
	pptx = BytesIO()
	presentation.save(pptx)

	mail = EmailMessage()
	mail["From"] = "sender@example.test"
	mail["To"] = "recipient@example.test"
	mail["Subject"] = "Mail fixture"
	mail.set_content("The emailbodyteal deadline is Friday.")
	mail.add_attachment(b"emailattachmentgold evidence", maintype="text", subtype="plain", filename="source.txt")

	msg = MapiMessage.create("MSG fixture", "The msgbodyplum review is ready.")
	msg.add_recipient("recipient@example.test")
	msg_path = tmp_path / "sample.msg"
	msg.save(str(msg_path))
	fixtures = [
		("forecast.xlsx", xlsx.getvalue(), "workbookcobalt", 0),
		("forecast.csv", b"Metric,Value\nfilecsvgreen,26\n", "filecsvgreen", 0),
		("planning.pptx", pptx.getvalue(), "slidetwoamber", 1),
		("update.eml", mail.as_bytes(), "emailattachmentgold", 0),
		("update.msg", msg_path.read_bytes(), "msgbodyplum", 0),
	]
	for filename, content, query, citation_position in fixtures:
		upload = await client.post(
			"/api/v1/files/upload",
			files={"file": (filename, content, "application/octet-stream")},
		)
		assert upload.status_code == 201
		async with user_session(user_id) as session:
			document_id = await session.scalar(select(Document.id).where(Document.node_id == upload.json()["id"]))
		assert document_id is not None
		await process_index_document(user_id, document_id, memory_storage, FakeEmbeddingProvider())
		search = await client.get("/api/v1/knowledge/search", params={"q": query})
		assert search.status_code == 200
		match = next(item for item in search.json()["results"] if item["file_name"] == filename)
		assert match["position"] == citation_position
