"""Document ingestion: stored contract file -> pages of text with citation locators.

PDF pages keep their real page numbers. DOCX/text have no reliable pages, so they are split into
numbered sections and cited as "section N" (never as a fake page number). Scanned pages (no text
layer) are detected and reported as 'needs_ocr'; OCR itself is not performed (see OcrBackend).
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Protocol

from dealwise.db.models import ContractDocument, DocumentPage
from dealwise.intelligence.base import IntelligenceBase
from dealwise.security.logging import get_logger
from dealwise.services import storage
from dealwise.services.access import audit
from dealwise.services.errors import ValidationError
from sqlalchemy import delete
from sqlmodel import select

log = get_logger("dealwise.ingest")

MAX_PAGES = 800
MAX_CHARS = 3_000_000
MIN_TEXT_CHARS_PER_PAGE = 25  # fewer characters than this = treated as an image-only page
SECTION_TARGET_CHARS = 3000


class ExtractionError(Exception):
    """A file could not be read. The message is safe to show to users (no document content)."""


@dataclass
class RawPage:
    page_number: int | None
    locator: str
    text: str


@dataclass
class ExtractedDocument:
    pages: list[RawPage]
    method: str
    pages_without_text: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def char_count(self) -> int:
        return sum(len(p.text) for p in self.pages)


class OcrBackend(Protocol):
    """Optional hook for scanned documents. No OCR engine ships with DealWise (an engine such as
    Tesseract, or Kotaemon's Azure/Adobe readers, can be plugged in here)."""

    def ocr_page(self, image_png: bytes) -> str: ...


# ------------------------------------------------------------------ format readers ------------
def read_pdf(path: Path, ocr: OcrBackend | None = None) -> ExtractedDocument:
    import fitz  # PyMuPDF, part of the Kotaemon core dependency set

    try:
        doc = fitz.open(path)
    except Exception:
        raise ExtractionError("The PDF could not be opened. It may be corrupted.")
    with doc:
        if doc.needs_pass or doc.is_encrypted:
            raise ExtractionError("The PDF is password-protected. Remove the password and upload it again.")
        if doc.page_count == 0:
            raise ExtractionError("The PDF has no pages.")
        if doc.page_count > MAX_PAGES:
            raise ExtractionError(f"The PDF has more than {MAX_PAGES} pages, which is above the limit.")
        pages, blank = [], 0
        for i, page in enumerate(doc, start=1):
            try:
                text = page.get_text("text") or ""
            except Exception:
                text = ""
            if len(text.strip()) < MIN_TEXT_CHARS_PER_PAGE:
                if ocr is not None:
                    try:
                        text = ocr.ocr_page(page.get_pixmap(dpi=200).tobytes("png"))
                    except Exception:
                        text = ""
                if len(text.strip()) < MIN_TEXT_CHARS_PER_PAGE:
                    blank += 1
            pages.append(RawPage(i, f"p. {i}", text))
    return ExtractedDocument(pages, "pymupdf", blank)


def read_docx(path: Path) -> ExtractedDocument:
    import docx  # python-docx, part of the Kotaemon core dependency set

    try:
        d = docx.Document(str(path))
    except Exception:
        raise ExtractionError("The Word document could not be opened. It may be corrupted.")
    blocks: list[str] = [p.text for p in d.paragraphs if p.text.strip()]
    for table in d.tables:  # tables often hold prices and dates
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                blocks.append(" | ".join(cells))
    return _sectioned(blocks, "python-docx")


class _TextOfHtml(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def read_text(path: Path, is_html: bool = False) -> ExtractedDocument:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeError:
            continue
    else:
        raise ExtractionError("The text file uses an unsupported encoding.")
    if is_html:
        p = _TextOfHtml()
        p.feed(text)
        text = html.unescape("".join(p.parts))
    return _sectioned([b for b in re.split(r"\n\s*\n|\n", text) if b.strip()], "text")


def _sectioned(blocks: list[str], method: str) -> ExtractedDocument:
    """Group paragraphs into sections of ~SECTION_TARGET_CHARS; cite them as 'section N'."""
    if not blocks:
        return ExtractedDocument([], method, 0, ["The document contains no text."])
    pages: list[RawPage] = []
    buf: list[str] = []
    size = 0
    for b in blocks:
        buf.append(b.strip())
        size += len(b)
        if size >= SECTION_TARGET_CHARS:
            pages.append(RawPage(None, f"section {len(pages) + 1}", "\n".join(buf)))
            buf, size = [], 0
    if buf:
        pages.append(RawPage(None, f"section {len(pages) + 1}", "\n".join(buf)))
    return ExtractedDocument(pages, method)


def read_file(path: Path, ext: str, ocr: OcrBackend | None = None) -> ExtractedDocument:
    ext = ext.lower()
    if ext == ".pdf":
        return read_pdf(path, ocr)
    if ext == ".docx":
        return read_docx(path)
    if ext in (".txt", ".md"):
        return read_text(path)
    if ext == ".html":
        return read_text(path, is_html=True)
    if ext in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
        return ExtractedDocument([], "image", 1, ["This is an image; OCR is required to read it."])
    raise ExtractionError(f"Text extraction is not supported for {ext or 'this'} files yet (PDF, DOCX, TXT and HTML are).")


# ------------------------------------------------------------------ service -------------------
class IngestionService(IntelligenceBase):
    def ingest(self, contract_id: str, ocr: OcrBackend | None = None) -> ContractDocument:
        """(Re)read the stored file of a contract the caller may edit, and store its text.

        Failures never raise to the UI as stack traces: they are recorded as status 'failed' with a
        safe message (and any earlier text for that contract is removed, so 'failed' always means
        'no text available')."""
        with self._session() as session:
            c = self._contract(session, contract_id, edit=True)
            if not c.stored_path:
                raise ValidationError("This contract has no stored file to read.")
            path = storage.resolve_path(self.root, c.stored_path)
            ext = Path(c.file_name or path.name).suffix
            sha = c.file_sha256
            doc_row = session.exec(
                select(ContractDocument).where(ContractDocument.contract_id == contract_id)
            ).first()
            result: ExtractedDocument | None = None
            error: str | None = None
            try:
                if not path.exists():
                    raise ExtractionError("The stored file is missing from the server.")
                result = read_file(path, ext, ocr)
                total = result.char_count
                if total > MAX_CHARS:
                    raise ExtractionError("The document text is larger than the supported limit.")
            except ExtractionError as exc:
                error = str(exc)
            except Exception as exc:  # unexpected parser failure: log the type only, never content
                log.error("ingest failed type=%s contract=%s", type(exc).__name__, contract_id)
                error = "The file could not be read."

            if doc_row is None:
                doc_row = ContractDocument(org_id=c.org_id, contract_id=contract_id, created_by=self.user.user_id)
            else:
                session.exec(delete(DocumentPage).where(DocumentPage.contract_id == contract_id))
            doc_row.source_sha256 = sha
            doc_row.created_by = self.user.user_id
            if error or result is None:
                doc_row.status, doc_row.error = "failed", error
                doc_row.page_count = doc_row.char_count = doc_row.pages_without_text = 0
                doc_row.method = None
            else:
                readable = [p for p in result.pages if len(p.text.strip()) >= 1]
                blank = result.pages_without_text
                # "too little text" only means "scanned" for formats that are normally rendered pages;
                # a short .txt/.docx is simply a short document.
                scan_prone = result.method in ("pymupdf", "image")
                no_text_at_all = result.char_count < MIN_TEXT_CHARS_PER_PAGE if scan_prone else result.char_count == 0
                doc_row.method = result.method
                doc_row.page_count = len(result.pages) or (1 if result.method == "image" else 0)
                doc_row.char_count = result.char_count
                doc_row.pages_without_text = blank
                if no_text_at_all and not scan_prone:
                    doc_row.status, doc_row.error = "failed", "The document contains no text."
                elif no_text_at_all:
                    doc_row.status = "needs_ocr"
                    doc_row.error = ("No readable text was found. This looks like a scanned document or "
                                     "image; OCR is required and is not installed.")
                else:
                    doc_row.status = "ready"
                    doc_row.error = (f"{blank} of {len(result.pages)} page(s) have no text layer (scanned?) "
                                     "and were not analysed.") if blank else None
                session.add(doc_row)
                session.flush()
                for seq, p in enumerate(readable, start=1):
                    session.add(DocumentPage(
                        org_id=c.org_id, document_id=doc_row.id, contract_id=contract_id, seq=seq,
                        page_number=p.page_number, locator=p.locator, text=p.text))
            session.add(doc_row)
            audit(session, self.user, "contract.ingest", "contract", contract_id,
                  {"status": doc_row.status, "pages": doc_row.page_count})
            session.commit()
            return doc_row

    def get_document(self, contract_id: str) -> ContractDocument | None:
        with self._session() as session:
            self._contract(session, contract_id)
            return session.exec(
                select(ContractDocument).where(ContractDocument.contract_id == contract_id)
            ).first()

    def get_pages(self, contract_id: str):
        with self._session() as session:
            self._contract(session, contract_id)
            return self._pages(session, contract_id)
