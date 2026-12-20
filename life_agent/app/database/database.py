from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from app.config import ROOT_DIR, settings
from app.database.migrate import migrate

(ROOT_DIR / "data").mkdir(parents=True, exist_ok=True)
settings.upload_dir.mkdir(parents=True, exist_ok=True)
settings.chroma_persist_dir.mkdir(parents=True, exist_ok=True)

class Base(DeclarativeBase):
    pass

_engine_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(settings.database_url, connect_args=_engine_args, future=True)
if settings.database_url.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(connection, _record):
        cursor=connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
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
