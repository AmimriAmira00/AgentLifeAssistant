from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from app.config import ROOT_DIR, settings
from app.database.migrate import migrate

(ROOT_DIR / "data").mkdir(parents=True, exist_ok=True)
settings.upload_dir.mkdir(parents=True, exist_ok=True)
settings.chroma_persist_dir.mkdir(parents=True, exist_ok=True)

class Base(DeclarativeBase):
    pass

_is_sqlite = settings.database_url.startswith("sqlite")
_engine_args = {"check_same_thread": False, "timeout": 30} if _is_sqlite else {}
engine = create_engine(settings.database_url, connect_args=_engine_args, pool_pre_ping=True, future=True)
if _is_sqlite:
    @event.listens_for(engine, "connect")
    def _enable_sqlite_pragmas(connection, _record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
        # WAL allows concurrent readers while a writer commits; skip for in-memory DBs.
        if not settings.database_url.endswith(":memory:") and ":memory:" not in settings.database_url:
            try:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
            except Exception:
                pass
        cursor.close()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

def init_db() -> None:
    from app.database import models  # noqa: F401
    Base.metadata.create_all(bind=engine)
    migrate(engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
