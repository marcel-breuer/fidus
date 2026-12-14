"""Bounded text extraction and deterministic overlap-aware chunking."""

import csv
import tempfile
from email import policy
from email.generator import BytesGenerator
from email.parser import BytesParser
from html.parser import HTMLParser
from io import BytesIO, StringIO
from zipfile import BadZipFile, ZipFile

MAX_EXTRACTION_BYTES = 25 * 1024 * 1024
MAX_PDF_PAGES = 500
MAX_ARCHIVE_ENTRIES = 1000
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_SPREADSHEET_ROWS = 10_000
MAX_SPREADSHEET_COLUMNS = 256
MAX_PRESENTATION_SLIDES = 500
MAX_EMAIL_ATTACHMENTS = 20
MAX_EMAIL_DEPTH = 1


class _TextHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.ignored_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if tag.lower() in {"script", "style"}:
            self.ignored_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"} and self.ignored_depth:
            self.ignored_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self.ignored_depth and data.strip():
            self.parts.append(data.strip())


def _html_to_text(value: str) -> str:
    parser = _TextHTMLParser()
    parser.feed(value)
    parser.close()
    return "\n".join(parser.parts)


def _check_archive(content: bytes, required: tuple[str, ...]) -> None:
    try:
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            if (len(entries) > MAX_ARCHIVE_ENTRIES
                    or sum(entry.file_size for entry in entries) > MAX_ARCHIVE_UNCOMPRESSED_BYTES
                    or not set(required).issubset(archive.namelist())):
                raise ExtractionError("CORRUPT_FILE")
            if any(entry.file_size > MAX_ARCHIVE_UNCOMPRESSED_BYTES for entry in entries):
                raise ExtractionError("CORRUPT_FILE")
            # Reading entries validates CRCs and avoids trusting declared ZIP metadata alone.
            for entry in entries:
                with archive.open(entry) as stream:
                    total = 0
                    while block := stream.read(64 * 1024):
                        total += len(block)
                        if total > entry.file_size or total > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                            raise ExtractionError("CORRUPT_FILE")
    except ExtractionError:
        raise
    except (BadZipFile, OSError, RuntimeError) as exc:
        raise ExtractionError("CORRUPT_FILE") from exc


def _extract_email(content: bytes, depth: int = 0) -> str:
    try:
        message = BytesParser(policy=policy.default).parsebytes(content)
        if not message.get("From") and not message.get("To") and not message.get("Subject"):
            raise ExtractionError("CORRUPT_FILE")
        parts = [f"{name}: {message.get(name, '')}" for name in ("From", "To", "Date", "Subject")]
        body_parts: list[str] = []
        attachment_parts: list[str] = []
        attachment_count = 0
        for part in message.walk():
            if part.is_multipart():
                continue
            disposition = part.get_content_disposition()
            filename = part.get_filename()
            if disposition == "attachment" or filename:
                attachment_count += 1
                if attachment_count > MAX_EMAIL_ATTACHMENTS:
                    raise ExtractionError("CORRUPT_FILE")
                if depth < MAX_EMAIL_DEPTH:
                    payload = part.get_payload(decode=True) or b""
                    name = filename or "attachment"
                    try:
                        extracted = extract_text(name, payload, _email_depth=depth + 1)
                    except ExtractionError:
                        continue
                    attachment_parts.append(f"Attachment {name}:\n{extracted}")
                continue
            if part.get_content_type() in {"text/plain", "text/html"}:
                payload = part.get_content()
                if isinstance(payload, str):
                    body_parts.append(_html_to_text(payload) if part.get_content_type() == "text/html" else payload)
        if body_parts:
            parts.append("Body:\n" + "\n".join(body_parts))
        parts.extend(attachment_parts)
        return "\n\n".join(value for value in parts if value.strip())
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError("CORRUPT_FILE") from exc


def extract_pptx_slides(content: bytes) -> list[str]:
    try:
        if not content.startswith(b"PK\x03\x04"):
            raise ExtractionError("CORRUPT_FILE")
        _check_archive(content, ("[Content_Types].xml", "ppt/presentation.xml"))
        from pptx import Presentation

        presentation = Presentation(BytesIO(content))
        if len(presentation.slides) > MAX_PRESENTATION_SLIDES:
            raise ExtractionError("CORRUPT_FILE")
        sections: list[str] = []
        for slide_number, slide in enumerate(presentation.slides, 1):
            title = slide.shapes.title.text.strip() if slide.shapes.title else ""
            section = [f"Slide {slide_number}" + (f": {title}" if title else "")]
            section.extend(
                shape.text for shape in slide.shapes
                if shape.has_text_frame and shape.text.strip() and shape is not slide.shapes.title
            )
            if slide.has_notes_slide:
                notes = slide.notes_slide.notes_text_frame.text.strip()
                if notes:
                    section.append(f"Slide {slide_number} speaker notes: {notes}")
            sections.append("\n".join(section))
        return sections
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError("CORRUPT_FILE") from exc


class ExtractionError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def extract_text(mime_or_extension: str, content: bytes, *, _email_depth: int = 0) -> str:
    if len(content) > MAX_EXTRACTION_BYTES:
        raise ExtractionError("CORRUPT_FILE")
    kind = mime_or_extension.lower().split(";")[0]
    if kind.endswith((".txt", ".md", ".markdown")) or kind in {"text/plain", "text/markdown"}:
        try:
            result = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ExtractionError("CORRUPT_FILE") from exc
    elif kind.endswith(".pdf") or kind == "application/pdf":
        try:
            from pypdf import PdfReader

            reader = PdfReader(BytesIO(content), strict=True)
            if reader.is_encrypted:
                raise ExtractionError("ENCRYPTED_PDF")
            if len(reader.pages) > MAX_PDF_PAGES:
                raise ExtractionError("TOO_MANY_PAGES")
            result = "\n\n".join(page.extract_text() or "" for page in reader.pages)
        except ExtractionError:
            raise
        except Exception as exc:
            raise ExtractionError("CORRUPT_FILE") from exc
    elif kind.endswith(".docx") or kind == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        try:
            if not content.startswith(b"PK\x03\x04"):
                raise ExtractionError("CORRUPT_FILE")
            _check_archive(content, ("[Content_Types].xml", "word/document.xml"))
            from docx import Document

            document = Document(BytesIO(content))
            parts = [paragraph.text for paragraph in document.paragraphs if paragraph.text]
            parts.extend(
                cell.text
                for table in document.tables
                for row in table.rows
                for cell in row.cells
                if cell.text
            )
            result = "\n\n".join(parts)
        except ExtractionError:
            raise
        except Exception as exc:
            raise ExtractionError("CORRUPT_FILE") from exc
    elif kind.endswith(".csv") or kind in {"text/csv", "application/csv"}:
        try:
            source = content.decode("utf-8-sig")
            rows = csv.reader(StringIO(source))
            result = "CSV rows (up to 10000 rows and 256 columns):\n" + "\n".join(
                "\t".join(row[:MAX_SPREADSHEET_COLUMNS])
                for _, row in zip(range(MAX_SPREADSHEET_ROWS), rows, strict=False)
            )
        except (UnicodeDecodeError, csv.Error) as exc:
            raise ExtractionError("CORRUPT_FILE") from exc
    elif kind.endswith(".xlsx") or kind == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
        try:
            if not content.startswith(b"PK\x03\x04"):
                raise ExtractionError("CORRUPT_FILE")
            _check_archive(content, ("[Content_Types].xml", "xl/workbook.xml"))
            from openpyxl import load_workbook

            workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
            output: list[str] = []
            output_size = 0
            for sheet in workbook.worksheets:
                output.append(f"Sheet: {sheet.title}")
                rows = sheet.iter_rows(
                    max_row=MAX_SPREADSHEET_ROWS + 1,
                    max_col=MAX_SPREADSHEET_COLUMNS + 1,
                )
                for row_index, row in enumerate(rows, 1):
                    if row_index > MAX_SPREADSHEET_ROWS:
                        break
                    values = [
                        str(cell.value) if cell.value is not None else ""
                        for cell in row[:MAX_SPREADSHEET_COLUMNS]
                    ]
                    output_size += sum(map(len, values)) + len(values)
                    if output_size > MAX_EXTRACTION_BYTES:
                        raise ExtractionError("CORRUPT_FILE")
                    output.append("\t".join(values))
            workbook.close()
            result = "\n".join(output)
        except ExtractionError:
            raise
        except Exception as exc:
            raise ExtractionError("CORRUPT_FILE") from exc
    elif kind.endswith(".pptx") or kind == "application/vnd.openxmlformats-officedocument.presentationml.presentation":
        result = "\n\n".join(extract_pptx_slides(content))
    elif kind.endswith(".eml") or kind == "message/rfc822":
        result = _extract_email(content, _email_depth)
    elif kind.endswith(".msg") or kind in {"application/vnd.ms-outlook", "application/x-ole-storage"}:
        try:
            if not content.startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
                raise ExtractionError("CORRUPT_FILE")

            from aspose.email_foss.msg import MapiMessage

            with tempfile.NamedTemporaryFile(suffix=".msg") as source:
                source.write(content)
                source.flush()
                message = MapiMessage.from_file(source.name)
                converted = BytesIO()
                BytesGenerator(converted, policy=policy.default).flatten(message.to_email_message())
                result = _extract_email(converted.getvalue(), _email_depth)
        except ExtractionError:
            raise
        except Exception as exc:
            raise ExtractionError("CORRUPT_FILE") from exc
    else:
        raise ExtractionError("CORRUPT_FILE")
    result = result.strip()
    if not result:
        raise ExtractionError("EMPTY_TEXT")
    return result


def chunk_text(text: str, size: int = 1200, overlap: int = 200) -> list[str]:
    if size < 1 or overlap < 0 or overlap >= size:
        raise ValueError("size must be positive and overlap must be smaller than size")
    if not text.strip():
        return []
    # Retain all source characters: prefer a paragraph/sentence edge near the limit,
    # falling back to a hard split for long tokens or unpunctuated text.
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            floor = start + max(1, size // 2)
            candidates = [text.rfind("\n\n", floor, end), text.rfind("\n", floor, end)]
            sentence = max(text.rfind(mark, floor, end) for mark in (". ", "! ", "? "))
            if sentence >= 0:
                candidates.append(sentence + 1)
            boundary = max(candidates)
            if boundary > start:
                end = boundary
        piece = text[start:end]
        if piece.strip():
            chunks.append(piece)
        if end >= len(text):
            break
        next_start = max(start + 1, end - overlap)
        # Make overlap start at a word boundary when possible; the adjacent chunks
        # still retain an unbroken source span even when a token is longer than size.
        whitespace = text.find(" ", next_start, end)
        newline = text.find("\n", next_start, end)
        boundaries = [position + 1 for position in (whitespace, newline) if position >= 0]
        start = min(boundaries) if boundaries else next_start
    return chunks
