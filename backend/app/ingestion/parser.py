"""Extract structured page-level text from PDF, DOCX, TXT, and Markdown files."""

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import fitz  # PyMuPDF
from docx import Document as DocxDocument

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".docx", ".txt", ".md"})


@dataclass(frozen=True)
class ParsedPage:
    """Extracted text for a single logical page or document section."""

    page_number: int
    text: str


def detect_file_type(filename: str) -> str:
    """Return normalized lowercase file extension or raise ValueError if unsupported."""
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise ValueError(f"Unsupported file type '{ext}'. Allowed: {supported}")
    return ext.lstrip(".")


def parse_document_bytes(data: bytes, filename: str) -> list[ParsedPage]:
    """Parse PDF, DOCX, TXT, or Markdown bytes into non-empty ParsedPage entries."""
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        return _parse_pdf(data)
    if ext == ".docx":
        return _parse_docx(data)
    if ext in {".txt", ".md"}:
        return _parse_text(data)
    raise ValueError(f"Unsupported file extension: '{ext}'")


def _parse_pdf(data: bytes) -> list[ParsedPage]:
    pages: list[ParsedPage] = []
    with fitz.open(stream=data, filetype="pdf") as pdf:
        for idx, page in enumerate(pdf, start=1):
            text = page.get_text("text").strip()
            if text:
                pages.append(ParsedPage(page_number=idx, text=text))
    return pages


def _parse_docx(data: bytes) -> list[ParsedPage]:
    doc = DocxDocument(BytesIO(data))
    parts: list[str] = []
    for paragraph in doc.paragraphs:
        text = paragraph.text.strip()
        if text:
            parts.append(text)
    for table in doc.tables:
        for row in table.rows:
            row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
            if row_text:
                parts.append(row_text)
    combined = "\n".join(parts).strip()
    return [ParsedPage(page_number=1, text=combined)] if combined else []


def _parse_text(data: bytes) -> list[ParsedPage]:
    text = data.decode("utf-8", errors="replace").strip()
    return [ParsedPage(page_number=1, text=text)] if text else []
