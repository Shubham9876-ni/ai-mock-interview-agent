"""Safe storage and processing for uploaded resume documents."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from sqlalchemy.orm import Session

from backend.app.models import Document, User
from modules.document_ingestion import ResumeIngestion, ingest_resume

PROJECT_ROOT = Path(__file__).resolve().parents[3]
UPLOADS_DIRECTORY = PROJECT_ROOT / "uploads"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024


class DocumentProcessingError(ValueError):
    """Raised when an uploaded file cannot be safely processed."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class DocumentOwnerNotFound(ValueError):
    """Raised when an upload is associated with an unknown user."""


@dataclass(frozen=True)
class StoredResume:
    """A successfully stored resume with its parsed content."""

    original_filename: str
    file_type: str
    relative_path: str
    resume: ResumeIngestion


def _safe_original_filename(filename: str | None) -> str:
    """Reduce a client filename to a safe basename for display and metadata."""
    if not filename or "\x00" in filename:
        raise DocumentProcessingError("A valid filename is required")
    basename = filename.replace("\\", "/").rsplit("/", maxsplit=1)[-1].strip()
    if not basename or basename in {".", ".."} or len(basename) > 255:
        raise DocumentProcessingError("A valid filename is required")
    if any(ord(character) < 32 for character in basename):
        raise DocumentProcessingError("A valid filename is required")
    if Path(basename).suffix.lower() not in {".pdf", ".txt"}:
        raise DocumentProcessingError("Resume must be a PDF or TXT file", status_code=415)
    return basename


def process_resume_upload(
    filename: str | None,
    content: bytes,
    *,
    uploads_directory: Path | None = None,
) -> StoredResume:
    """Validate, safely store, and process a PDF/TXT resume via Phase 2 logic."""
    original_filename = _safe_original_filename(filename)
    if not content:
        raise DocumentProcessingError("Uploaded resume is empty")
    if len(content) > MAX_UPLOAD_BYTES:
        raise DocumentProcessingError("Resume exceeds the 10 MB upload limit", status_code=413)

    directory = (uploads_directory or UPLOADS_DIRECTORY).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    extension = Path(original_filename).suffix.lower()
    stored_name = f"{uuid4().hex}{extension}"
    destination = (directory / stored_name).resolve()
    if destination.parent != directory:
        raise DocumentProcessingError("Invalid upload destination")

    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stored_file:
            stored_file.write(content)
        parsed_resume = ingest_resume(destination)
        resume = parsed_resume.model_copy(
            update={
                "source_document": original_filename,
                "chunks": [
                    chunk.model_copy(update={"source_document": original_filename})
                    for chunk in parsed_resume.chunks
                ],
            }
        )
    except Exception:
        destination.unlink(missing_ok=True)
        raise

    relative_path = (
        destination.relative_to(PROJECT_ROOT).as_posix()
        if destination.is_relative_to(PROJECT_ROOT)
        else stored_name
    )
    return StoredResume(
        original_filename=original_filename,
        file_type=extension.removeprefix("."),
        relative_path=relative_path,
        resume=resume,
    )


def remove_stored_resume(stored: StoredResume) -> None:
    """Remove an upload when metadata persistence fails."""
    relative = Path(stored.relative_path)
    if relative.is_absolute() or ".." in relative.parts:
        return
    path = (
        (PROJECT_ROOT / relative).resolve()
        if relative.parts and relative.parts[0] == "uploads"
        else (UPLOADS_DIRECTORY / relative.name).resolve()
    )
    if path.parent == UPLOADS_DIRECTORY.resolve():
        path.unlink(missing_ok=True)


def resolve_stored_resume_path(
    document: Document, *, uploads_directory: Path | None = None
) -> Path | None:
    """Resolve a metadata path only when it points directly inside private uploads."""
    uploads_root = (uploads_directory or UPLOADS_DIRECTORY).resolve()
    relative = Path(document.file_path)
    if relative.is_absolute() or ".." in relative.parts:
        return None
    if relative.parts and relative.parts[0] == "uploads" and uploads_directory is None:
        path = (PROJECT_ROOT / relative).resolve()
    else:
        # Older records stored only the randomized filename.
        path = (uploads_root / relative.name).resolve()
    if path.parent != uploads_root or not path.is_file():
        return None
    return path


def load_stored_resume(
    document: Document, *, uploads_directory: Path | None = None
) -> ResumeIngestion | None:
    """Re-extract an owned stored resume; parsed profile data is derived, not persisted."""
    path = resolve_stored_resume_path(document, uploads_directory=uploads_directory)
    if path is None:
        return None
    try:
        parsed = ingest_resume(path)
    except (OSError, ValueError):
        return None
    return parsed.model_copy(
        update={
            "source_document": document.original_filename,
            "chunks": [
                chunk.model_copy(update={"source_document": document.original_filename})
                for chunk in parsed.chunks
            ],
        }
    )


def persist_document_metadata(
    session: Session, *, user_id, stored: StoredResume
) -> Document:
    """Persist upload metadata only when an existing user is explicitly supplied."""
    if session.get(User, user_id) is None:
        raise DocumentOwnerNotFound("User was not found")
    document = Document(
        user_id=user_id,
        original_filename=stored.original_filename,
        file_type=stored.file_type,
        file_path=stored.relative_path,
        document_type="resume",
    )
    session.add(document)
    session.commit()
    session.refresh(document)
    return document
