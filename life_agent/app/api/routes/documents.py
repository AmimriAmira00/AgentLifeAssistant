"""Document upload, indexing, listing, deletion, and question answering."""

import json
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.api.schemas import DocumentAsk
from app.config import settings
from app.database.database import get_db
from app.database.models import Document, PendingAction
from app.services import document_service
from app.services.llm_service import chat_unavailable_message, embedding_provider_label, embedding_unavailable_message

router = APIRouter(prefix="/api/documents", tags=["documents"])


def _document_dict(row: Document) -> dict:
    return {
        "id": row.id,
        "filename": row.filename,
        "content_type": row.content_type,
        "size_bytes": row.size_bytes,
        "chunk_count": row.chunk_count,
        "status": row.status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.post("", status_code=201)
async def upload_document(file: UploadFile = File(...), db: Session = Depends(get_db)):
    original = Path(file.filename or "").name
    suffix = Path(original).suffix.lower()
    if suffix not in document_service.ALLOWED_TYPES:
        raise HTTPException(400, "Unsupported file type. Upload a PDF, DOCX, or TXT file.")

    stored_name = f"{uuid4().hex}{suffix}"
    stored_path = settings.upload_dir / stored_name
    limit = settings.document_max_mb * 1024 * 1024
    size = 0
    try:
        with stored_path.open("wb") as output:
            while chunk := file.file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"Files must be at most {settings.document_max_mb} MB.")
                output.write(chunk)
        row = document_service.index_document(db, original, stored_path)
        return _document_dict(row)
    except HTTPException:
        stored_path.unlink(missing_ok=True)
        raise
    except ValueError as exc:
        stored_path.unlink(missing_ok=True)
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        stored_path.unlink(missing_ok=True)
        raise HTTPException(503, embedding_unavailable_message(exc)) from exc
    finally:
        await file.close()


@router.get("")
def list_documents(db: Session = Depends(get_db)):
    return document_service.list_documents(db)


@router.post("/ask")
def ask_documents(data: DocumentAsk, db: Session = Depends(get_db)):
    try:
        return {"answer": document_service.answer(data.question, top_k=data.top_k)}
    except Exception as exc:
        raise HTTPException(503, chat_unavailable_message(exc)) from exc


@router.post("/reindex")
def reindex_documents(db: Session = Depends(get_db)):
    try:
        count = document_service.reindex_all(db)
        return {"reindexed": count, "embedding_label": embedding_provider_label()}
    except Exception as exc:
        raise HTTPException(503, embedding_unavailable_message(exc)) from exc


@router.delete("/{document_id}")
def request_delete_document(document_id: int, db: Session = Depends(get_db)):
    row = db.get(Document, document_id)
    if row is None:
        raise HTTPException(404, "Document not found")
    pending = PendingAction(
        action="delete_document",
        payload=json.dumps({"document_id": document_id, "filename": row.filename}),
    )
    db.add(pending)
    db.commit()
    db.refresh(pending)
    return {
        "confirmation_required": True,
        "pending_action_id": pending.id,
        "message": f"Confirm removal of {row.filename}",
    }
