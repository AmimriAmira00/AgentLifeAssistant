"""Small, idempotent schema upgrades for existing local SQLite databases.

`Base.metadata.create_all()` creates new tables but never alters existing ones,
so added CalendarEvent columns are applied here in a version-free, repeat-safe way.
"""

from sqlalchemy import inspect, text

_CALENDAR_COLUMNS = {
    "source": "VARCHAR(16) NOT NULL DEFAULT 'local'",
    "external_id": "VARCHAR(255)",
    "external_etag": "VARCHAR(255)",
    "is_flexible": "BOOLEAN NOT NULL DEFAULT 1",
    "last_synced_at": "DATETIME",
    "is_dirty": "BOOLEAN NOT NULL DEFAULT 0",
}


def migrate(engine) -> None:
    inspector = inspect(engine)
    if "calendar_events" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("calendar_events")}
    additions = [
        (name, ddl) for name, ddl in _CALENDAR_COLUMNS.items() if name not in existing
    ]
    if not additions:
        return
    with engine.begin() as connection:
        for name, ddl in additions:
            connection.execute(text(f"ALTER TABLE calendar_events ADD COLUMN {name} {ddl}"))
