"""Agent tool for searching the local document index."""

import json

from langchain_core.tools import tool

from app.services import document_service


def build_document_tools():
    @tool
    def search_documents(query: str) -> str:
        """Search uploaded PDF, DOCX, and TXT documents. Returns cited excerpts with source filenames and chunk numbers. Use this for any question about uploaded documents."""
        try:
            hits = document_service.search(query)
            if not hits:
                return json.dumps({"found": False, "message": "No indexed documents or no relevant excerpts."}, ensure_ascii=False)
            return json.dumps({"found": True, "excerpts": hits}, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"found": False, "error": str(exc)}, ensure_ascii=False)

    return [search_documents]
