"""Local document ingestion and Q&A: extract text, embed in ChromaDB, answer with Ollama."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_ollama import ChatOllama, OllamaEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy.orm import Session

from app.config import settings
from app.database.models import Document

ALLOWED_TYPES = {".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".txt": "text/plain"}
COLLECTION_NAME = "life_agent_docs"

QA_SYSTEM = """You answer questions using ONLY the provided document excerpts.
Cite the source as [filename · chunk N] after each claim you make from an excerpt.
If the excerpts do not contain the answer, say so plainly. Never invent facts.
Be concise and warm."""

_collection = None
_embeddings = None


def _get_collection():
    global _collection
    if _collection is None:
        import chromadb
        from chromadb.config import Settings as ChromaSettings
        client = chromadb.PersistentClient(
            path=str(settings.chroma_persist_dir),
            settings=ChromaSettings(anonymized_telemetry=False),
        )
        _collection = client.get_or_create_collection(COLLECTION_NAME, metadata={"hnsw:space": "cosine"})
    return _collection


def _get_embeddings():
    global _embeddings
    if _embeddings is None:
        _embeddings = OllamaEmbeddings(model=settings.embedding_model, base_url=settings.ollama_base_url)
    return _embeddings


def _splitter() -> RecursiveCharacterTextSplitter:
    return RecursiveCharacterTextSplitter(
        chunk_size=settings.document_chunk_size,
        chunk_overlap=settings.document_chunk_overlap,
    )


def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader
        return "\n\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
    if suffix == ".docx":
        from docx import Document as DocxDocument
        document = DocxDocument(str(path))
        parts = [paragraph.text for paragraph in document.paragraphs if paragraph.text.strip()]
        for table in document.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text.strip() for cell in row.cells))
        return "\n".join(parts)
    if suffix == ".txt":
        return path.read_text(encoding="utf-8", errors="replace")
    raise ValueError("Unsupported file type. Use PDF, DOCX, or TXT.")


def list_documents(db: Session) -> list[dict]:
    return [
        {
            "id": row.id, "filename": row.filename, "content_type": row.content_type,
            "size_bytes": row.size_bytes, "chunk_count": row.chunk_count,
            "status": row.status, "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in db.query(Document).order_by(Document.created_at.desc()).all()
    ]


def index_document(db: Session, filename: str, stored_path: Path) -> Document:
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_TYPES:
        raise ValueError("Unsupported file type. Use PDF, DOCX, or TXT.")
    size = stored_path.stat().st_size
    if size > settings.document_max_mb * 1024 * 1024:
        raise ValueError(f"Files must be at most {settings.document_max_mb} MB.")
    text = extract_text(stored_path)
    if not text.strip():
        raise ValueError("No readable text was found in this document.")
    chunks = [chunk for chunk in _splitter().split_text(text) if chunk.strip()]
    if not chunks:
        raise ValueError("No readable text was found in this document.")

    row = Document(
        filename=Path(filename).name,
        stored_name=stored_path.name,
        content_type=ALLOWED_TYPES[suffix],
        size_bytes=size,
        chunk_count=len(chunks),
    )
    db.add(row); db.flush()
    try:
        vectors = _get_embeddings().embed_documents(chunks)
        _get_collection().upsert(
            ids=[f"doc-{row.id}-{index}" for index in range(len(chunks))],
            documents=chunks,
            embeddings=vectors,
            metadatas=[
                {"document_id": str(row.id), "filename": row.filename, "chunk_index": index}
                for index in range(len(chunks))
            ],
        )
    except Exception:
        db.delete(row); db.commit()
        raise
    db.commit(); db.refresh(row)
    return row


def search(query: str, top_k: int | None = None) -> list[dict]:
    collection = _get_collection()
    if collection.count() == 0:
        return []
    count = min(top_k or settings.document_top_k, collection.count())
    vector = _get_embeddings().embed_query(query)
    result = collection.query(
        query_embeddings=[vector], n_results=count,
        include=["documents", "metadatas", "distances"],
    )
    documents = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    distances = (result.get("distances") or [[]])[0]
    return [
        {
            "text": text,
            "filename": (meta or {}).get("filename", "unknown"),
            "chunk_index": (meta or {}).get("chunk_index", 0),
            "distance": distance,
        }
        for text, meta, distance in zip(documents, metadatas, distances)
    ]


def answer(question: str, llm=None, top_k: int | None = None) -> str:
    hits = search(question, top_k)
    if not hits:
        return "I don't have any indexed documents yet. Upload a PDF, DOCX, or TXT file first."
    context = "\n\n".join(
        f"[{hit['filename']} · chunk {hit['chunk_index']}]\n{hit['text']}" for hit in hits
    )
    model = llm or ChatOllama(model=settings.ollama_model, base_url=settings.ollama_base_url, temperature=0.2)
    response = model.invoke([
        SystemMessage(content=QA_SYSTEM),
        HumanMessage(content=f"Question: {question}\n\nDocument excerpts:\n{context}"),
    ])
    content = response.content
    return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)


def delete_document(db: Session, document_id: int) -> None:
    row = db.get(Document, document_id)
    if row is None:
        raise ValueError("Document not found.")
    collection = _get_collection()
    found = collection.get(where={"document_id": str(document_id)})
    if found and found.get("ids"):
        collection.delete(ids=found["ids"])
    stored = settings.upload_dir / row.stored_name
    db.delete(row); db.commit()
    if stored.exists():
        stored.unlink()
