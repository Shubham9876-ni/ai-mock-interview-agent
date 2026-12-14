"""Resume upload and extraction endpoints."""

from __future__ import annotations

from backend.app.auth.dependencies import get_current_user
from backend.app.db.session import get_db
from backend.app.models import User
from backend.app.schemas.documents import ResumeProcessingResponse
from backend.app.services.document_service import (
    MAX_UPLOAD_BYTES,
    DocumentOwnerNotFound,
    DocumentProcessingError,
    persist_document_metadata,
    process_resume_upload,
    remove_stored_resume,
)
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post("/upload", response_model=ResumeProcessingResponse, status_code=201)
async def upload_resume(
    file: UploadFile = File(...),
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ResumeProcessingResponse:
    """Store a resume and persist metadata for the authenticated user only."""
    try:
        content = await file.read(MAX_UPLOAD_BYTES + 1)
        stored = process_resume_upload(file.filename, content)
    except DocumentProcessingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Resume could not be processed") from exc
    finally:
        await file.close()

    try:
        document = persist_document_metadata(session, user_id=current_user.id, stored=stored)
    except DocumentOwnerNotFound as exc:
        remove_stored_resume(stored)
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        session.rollback()
        remove_stored_resume(stored)
        raise HTTPException(status_code=503, detail="Document metadata could not be saved") from exc

    return ResumeProcessingResponse(
        document_id=document.id,
        original_filename=stored.original_filename,
        file_type=stored.file_type,
        resume=stored.resume,
    )
