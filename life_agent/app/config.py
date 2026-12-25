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

    # Google (Gmail/Calendar OAuth)
    google_sync_enabled = os.getenv("GOOGLE_SYNC_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
    google_client_id = os.getenv("GOOGLE_CLIENT_ID", "")
    google_client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "")
    google_calendar_id = os.getenv("GOOGLE_CALENDAR_ID", "primary")
    google_redirect_uri = os.getenv("GOOGLE_REDIRECT_URI", "http://127.0.0.1:8000/api/integrations/google/callback")
    google_gmail_redirect_uri = os.getenv("GOOGLE_GMAIL_REDIRECT_URI", "http://127.0.0.1:8000/api/integrations/email/gmail/callback")
    google_token_path = Path(os.getenv("GOOGLE_TOKEN_PATH", str(ROOT_DIR / "data" / "google_token.json")))
    google_sync_poll_seconds = int(os.getenv("GOOGLE_SYNC_POLL_SECONDS", "300"))

    # Microsoft (Outlook mail/calendar OAuth)
    microsoft_client_id = os.getenv("MICROSOFT_CLIENT_ID", "")
    microsoft_client_secret = os.getenv("MICROSOFT_CLIENT_SECRET", "")
    microsoft_tenant = os.getenv("MICROSOFT_TENANT", "common")
    microsoft_redirect_uri = os.getenv("MICROSOFT_REDIRECT_URI", "http://127.0.0.1:8000/api/integrations/microsoft/callback")
    microsoft_mail_redirect_uri = os.getenv("MICROSOFT_MAIL_REDIRECT_URI", "http://127.0.0.1:8000/api/integrations/email/outlook/callback")
    microsoft_calendar_redirect_uri = os.getenv("MICROSOFT_CALENDAR_REDIRECT_URI", "http://127.0.0.1:8000/api/integrations/calendar/outlook/callback")
    microsoft_scopes = os.getenv("MICROSOFT_SCOPES", "offline_access User.Read Mail.Read Mail.Send Calendars.ReadWrite")

    # Yahoo IMAP/SMTP (app password)
    yahoo_email = os.getenv("YAHOO_EMAIL", "")
    yahoo_app_password = os.getenv("YAHOO_APP_PASSWORD", "")
    yahoo_imap_host = os.getenv("YAHOO_IMAP_HOST", "imap.mail.yahoo.com")
    yahoo_imap_port = int(os.getenv("YAHOO_IMAP_PORT", "993"))
    yahoo_smtp_host = os.getenv("YAHOO_SMTP_HOST", "smtp.mail.yahoo.com")
    yahoo_smtp_port = int(os.getenv("YAHOO_SMTP_PORT", "587"))

    # CalDAV (Apple iCloud / other)
    caldav_url = os.getenv("CALDAV_URL", "")
    caldav_username = os.getenv("CALDAV_USERNAME", "")
    caldav_password = os.getenv("CALDAV_PASSWORD", "")

    # Notifications (email delivery; independent of LLM)
    notifications_enabled = os.getenv("NOTIFICATIONS_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
    notification_email_to = os.getenv("NOTIFICATION_EMAIL_TO", "")
    notification_email_from = os.getenv("NOTIFICATION_EMAIL_FROM", "")
    smtp_host = os.getenv("SMTP_HOST", "")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_username = os.getenv("SMTP_USERNAME", "")
    smtp_password = os.getenv("SMTP_PASSWORD", "")
    smtp_use_tls = os.getenv("SMTP_USE_TLS", "true").strip().lower() in {"1", "true", "yes"}

    # Local authentication (optional; enable before exposing the app beyond loopback)
    app_auth_enabled = os.getenv("APP_AUTH_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
    session_secret = os.getenv("SESSION_SECRET", "")

settings = Settings()
