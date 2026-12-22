import os
from pathlib import Path
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[1]
load_dotenv(ROOT_DIR / ".env")

class Settings:
    database_url = os.getenv("DATABASE_URL", f"sqlite:///{ROOT_DIR / 'data' / 'life_agent.db'}")
    timezone = os.getenv("TIMEZONE", "Africa/Casablanca")
    api_host = os.getenv("API_HOST", "127.0.0.1")
    api_port = int(os.getenv("API_PORT", "8000"))
    frontend_api_url = os.getenv("API_URL", "http://127.0.0.1:8000")

    # LLM provider: 'ollama' (default, local/offline) or 'gemini' (Google AI Studio).
    llm_provider = os.getenv("LLM_PROVIDER", "ollama").strip().lower()
    embedding_provider = os.getenv("EMBEDDING_PROVIDER", "").strip().lower()  # defaults to llm_provider

    # Ollama (local)
    ollama_base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    ollama_model = os.getenv("OLLAMA_MODEL", "qwen3:4b")

    # Gemini (optional, requires internet + API key)
    gemini_api_key = os.getenv("GEMINI_API_KEY", "")
    gemini_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

    # Document Q&A
    upload_dir = Path(os.getenv("UPLOAD_DIR", str(ROOT_DIR / "uploads")))
    document_max_mb = int(os.getenv("DOCUMENT_MAX_MB", "20"))
    chroma_persist_dir = Path(os.getenv("CHROMA_PERSIST_DIR", str(ROOT_DIR / "data" / "chroma")))
    embedding_model = os.getenv("EMBEDDING_MODEL", "nomic-embed-text")  # Ollama embedding model
    gemini_embedding_model = os.getenv("GEMINI_EMBEDDING_MODEL", "models/gemini-embedding-001")
    document_chunk_size = int(os.getenv("DOCUMENT_CHUNK_SIZE", "800"))
    document_chunk_overlap = int(os.getenv("DOCUMENT_CHUNK_OVERLAP", "120"))
    document_top_k = int(os.getenv("DOCUMENT_TOP_K", "4"))

    # Google Calendar sync
    google_sync_enabled = os.getenv("GOOGLE_SYNC_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
    google_client_id = os.getenv("GOOGLE_CLIENT_ID", "")
    google_client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "")
    google_calendar_id = os.getenv("GOOGLE_CALENDAR_ID", "primary")
    google_redirect_uri = os.getenv("GOOGLE_REDIRECT_URI", "http://127.0.0.1:8000/api/integrations/google/callback")
    google_token_path = Path(os.getenv("GOOGLE_TOKEN_PATH", str(ROOT_DIR / "data" / "google_token.json")))
    google_sync_poll_seconds = int(os.getenv("GOOGLE_SYNC_POLL_SECONDS", "300"))

settings = Settings()
