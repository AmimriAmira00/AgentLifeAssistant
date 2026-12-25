"""Phase 4 agent tools for inspectable memory and proactive assistance."""

from __future__ import annotations

import json

from langchain_core.tools import tool
from sqlalchemy.orm import Session

from app.services import memory_service, proactive_service, security_service


def build_memory_tools(db: Session):
    @tool
    def save_agent_memory(content: str, category: str = "fact", key: str = "", valid_until: str = "") -> str:
        """Save an explicit long-term user preference or fact. Never store passwords, tokens or app passwords. category=preference|fact|decision|document_note|integration_context."""
        try:
            until = None
            if valid_until:
                from datetime import datetime
                until = datetime.fromisoformat(valid_until)
            row = memory_service.remember(
                db, content, category=category, key=key or None,
                valid_until=until, source="agent_user_request",
            )
            return json.dumps({"ok": True, "memory": row}, ensure_ascii=False)
        except ValueError as exc:
            return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def list_agent_memories(category: str = "") -> str:
        """Inspect stored long-term memory notes and whether they are stale. Live tool results always take precedence."""
        rows = memory_service.list_memories(db, category=category or None, include_stale=True, limit=30)
        return json.dumps({"ok": True, "count": len(rows), "memories": rows}, ensure_ascii=False)

    @tool
    def delete_agent_memory(memory_id: int) -> str:
        """Delete one stored memory entry by id (user-requested privacy control)."""
        try:
            return json.dumps({"ok": True, **memory_service.delete_memory(db, memory_id)})
        except ValueError as exc:
            return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def get_proactive_insights(limit: int = 10) -> str:
        """List open proactive suggestions. These are informational only and never applied automatically."""
        rows = proactive_service.list_insights(db, status="open", limit=limit)
        return json.dumps({"ok": True, "mode": proactive_service.get_proactive_mode(db), "insights": rows}, ensure_ascii=False)

    @tool
    def privacy_info() -> str:
        """Explain what is processed locally versus sent to Gemini or other external services."""
        return json.dumps({"ok": True, **security_service.privacy_disclosure()}, ensure_ascii=False)

    return [save_agent_memory, list_agent_memories, delete_agent_memory, get_proactive_insights, privacy_info]
