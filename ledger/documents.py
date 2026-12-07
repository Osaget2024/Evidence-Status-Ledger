"""Document Store and Intake Service (FR-01, NFR-04 source side).

Pages matter because every fact must cite (document, page, passage). Plain-text files are
split into pages on form feeds or on lines like `--- Page 2 ---`. PDFs use `pypdf` when it
is installed; images (no OCR in this prototype) and PDFs without a text layer are stored
with ocr_confidence 0 so the Escalation Guard routes them to the human queue.
"""
from __future__ import annotations

import hashlib
import io
import os
import re
from dataclasses import dataclass
from typing import List, Optional

from .audit import AuditLog
from .auth import Auth
from .config import Settings
from .db import Database
from .models import STAFF_READ
from .util import new_id, utcnow_iso

TEXT_TYPES = {".txt": "text", ".md": "text"}
IMAGE_TYPES = {".png": "image", ".jpg": "image", ".jpeg": "image", ".tif": "image", ".tiff": "image"}
_PAGE_MARKER = re.compile(r"^[ \t]*-{3,}[ \t]*page[ \t]+\d+[ \t]*-{3,}[ \t]*$", re.I | re.M)


class IntakeError(Exception):
    """The upload was refused (unknown matter, unsupported type, too large...)."""


def split_pages(text: str) -> List[str]:
    if "\f" in text:
        pages = text.split("\f")
    elif _PAGE_MARKER.search(text):
        pages = _PAGE_MARKER.split(text)
    else:
        pages = [text]
    pages = [p.strip("\n") for p in pages]
    while pages and not pages[-1].strip():
        pages.pop()
    while pages and not pages[0].strip():
        pages.pop(0)
    return pages


def _pdf_pages(data: bytes) -> Optional[List[str]]:
    try:
        from pypdf import PdfReader  # optional dependency
    except ImportError:
        return None
    try:
        reader = PdfReader(io.BytesIO(data))
        return [(p.extract_text() or "") for p in reader.pages]
    except Exception:
        return None


class DocumentStore:
    def __init__(self, db: Database):
        self.db = db

    def get(self, doc_id: str) -> Optional[dict]:
        return self.db.one("SELECT * FROM document_record WHERE doc_id = ?", (doc_id,))

    def pages(self, doc_id: str) -> List[str]:
        rows = self.db.all("SELECT text FROM document_page WHERE doc_id = ? ORDER BY page_no", (doc_id,))
        return [r["text"] for r in rows]

    def page(self, doc_id: str, page_no: int) -> Optional[str]:
        row = self.db.one("SELECT text FROM document_page WHERE doc_id = ? AND page_no = ?", (doc_id, page_no))
        return row["text"] if row else None

    def for_matter(self, matter_id: str) -> List[dict]:
        return self.db.all("SELECT * FROM document_record WHERE matter_id = ? ORDER BY received_at, doc_id",
                           (matter_id,))

    def set_status(self, doc_id: str, status: str) -> None:
        with self.db.tx() as c:
            c.execute("UPDATE document_record SET extraction_status = ? WHERE doc_id = ?", (status, doc_id))

    def notes(self, doc_id: str) -> List[dict]:
        return self.db.all("SELECT * FROM extraction_note WHERE doc_id = ? ORDER BY note_id", (doc_id,))

    def add_note(self, doc_id: str, kind: str, reason: str, field_type: Optional[str] = None,
                 detail: Optional[str] = None) -> None:
        with self.db.tx() as c:
            c.execute("INSERT INTO extraction_note (doc_id, kind, field_type, reason, detail, created_at)"
                      " VALUES (?,?,?,?,?,?)", (doc_id, kind, field_type, reason, detail, utcnow_iso()))

    def clear_notes(self, doc_id: str) -> None:
        with self.db.tx() as c:
            c.execute("DELETE FROM extraction_note WHERE doc_id = ?", (doc_id,))


@dataclass
class RegisterResult:
    doc_id: str
    duplicate: bool
    record: dict


class IntakeService:
    def __init__(self, db: Database, store: DocumentStore, auth: Auth, audit: AuditLog, settings: Settings):
        self.db, self.store, self.auth, self.audit, self.settings = db, store, auth, audit, settings

    def register_document(self, token: str, matter_id: str, filename: str, data: bytes, source: str,
                          received_at: Optional[str] = None, ocr_confidence: Optional[float] = None,
                          request_text: str = "") -> RegisterResult:
        p = self.auth.require(token, roles=STAFF_READ, matter_id=matter_id)
        if not self.db.one("SELECT 1 AS x FROM matter WHERE matter_id = ?", (matter_id,)):
            raise IntakeError(f"unknown matter {matter_id!r}")
        if len(data) > self.settings.max_upload_bytes:
            raise IntakeError("file is larger than the upload limit")
        if not data:
            raise IntakeError("file is empty")
        name = re.sub(r"[\x00-\x1f]", "", os.path.basename(filename or "")).strip()[:200]
        ext = os.path.splitext(name)[1].lower()
        source = (source or "").strip()[:200] or "unspecified"

        if ext in TEXT_TYPES:
            file_type = "text"
            if b"\x00" in data:
                raise IntakeError("file does not look like plain text")
            pages = split_pages(data.decode("utf-8", errors="replace"))
            confidence = 1.0
        elif ext == ".pdf":
            file_type = "pdf"
            pages = _pdf_pages(data) or []
            has_text = any(pg.strip() for pg in pages)
            if not has_text:
                pages = []
            confidence = 1.0 if has_text else 0.0
        elif ext in IMAGE_TYPES:
            file_type, pages, confidence = "image", [], 0.0  # no OCR in the prototype
        else:
            raise IntakeError(f"unsupported file type {ext or '(none)'}; use .txt, .md, .pdf or an image")
        if ocr_confidence is not None:
            confidence = max(0.0, min(1.0, float(ocr_confidence)))

        content_hash = hashlib.sha256(data).hexdigest()
        dup = self.db.one("SELECT * FROM document_record WHERE matter_id = ? AND content_hash = ?",
                          (matter_id, content_hash))
        if dup:
            self.audit.log(p.user_id, "document.duplicate", target_id=dup["doc_id"], matter_id=matter_id,
                           detail={"filename": name})
            return RegisterResult(dup["doc_id"], True, dup)

        prior = self.db.one("SELECT MAX(version) AS v FROM document_record WHERE matter_id = ? AND filename = ?",
                            (matter_id, name))
        version = (prior["v"] or 0) + 1
        doc_id = new_id("D")
        received = (received_at or utcnow_iso())[:40]
        with self.db.tx() as c:
            c.execute(
                "INSERT INTO document_record (doc_id, matter_id, filename, source, received_at, file_type, version,"
                " content_hash, uploader_id, page_count, ocr_confidence, extraction_status, request_text)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (doc_id, matter_id, name, source, received, file_type, version, content_hash, p.user_id,
                 len(pages), confidence, "pending", (request_text or "")[:1000]))
            for i, text in enumerate(pages, 1):
                c.execute("INSERT INTO document_page (doc_id, page_no, text) VALUES (?,?,?)", (doc_id, i, text))
            self.audit.log(p.user_id, "document.register", target_id=doc_id, matter_id=matter_id,
                           after={"filename": name, "file_type": file_type, "version": version,
                                  "pages": len(pages), "sha256": content_hash[:16]})
        return RegisterResult(doc_id, False, self.store.get(doc_id))
