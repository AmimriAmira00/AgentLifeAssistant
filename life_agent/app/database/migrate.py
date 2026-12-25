"""Small, idempotent schema upgrades for existing local SQLite databases.

`Base.metadata.create_all()` creates new tables but never alters existing ones,
so added columns are applied here in a version-free, repeat-safe way.
"""

from sqlalchemy import inspect, text

_CALENDAR_COLUMNS = {
    "source": "VARCHAR(16) NOT NULL DEFAULT 'local'",
    "external_id": "VARCHAR(255)",
    "external_etag": "VARCHAR(255)",
    "is_flexible": "BOOLEAN NOT NULL DEFAULT 1",
    "last_synced_at": "DATETIME",
    "is_dirty": "BOOLEAN NOT NULL DEFAULT 0",
    "source_provider": "VARCHAR(30)",
}

_TASK_COLUMNS = {
    "start_at": "DATETIME",
    "estimated_minutes": "INTEGER",
    "actual_minutes": "INTEGER",
    "category": "VARCHAR(80)",
    "progress": "INTEGER NOT NULL DEFAULT 0",
    "recurrence": "VARCHAR(120)",
    "depends_on_task_id": "INTEGER",
    "energy_level": "VARCHAR(10) NOT NULL DEFAULT 'medium'",
    "completed_at": "DATETIME",
    "source_kind": "VARCHAR(30)",
    "source_ref": "VARCHAR(255)",
    "project_id": "INTEGER REFERENCES projects(id) ON DELETE SET NULL",
    "postponed_count": "INTEGER NOT NULL DEFAULT 0",
    "last_postponed_at": "DATETIME",
}


def _add_missing_columns(connection, table: str, columns: dict[str, str]) -> None:
    inspector = inspect(connection)
    if table not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns(table)}
    for name, ddl in columns.items():
        if name not in existing:
            connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


_SUGGESTION_COLUMNS = {
    "uncertainty": "TEXT",
}

# Phase 4 additive columns (idempotent; existing rows keep their data).
_DOCUMENT_COLUMNS = {
    "sha256": "VARCHAR(64)",
}

_INTEGRATION_COLUMNS = {
    "token_expires_at": "DATETIME",
}


def migrate(engine) -> None:
    with engine.begin() as connection:
        _add_missing_columns(connection, "calendar_events", _CALENDAR_COLUMNS)
        _add_missing_columns(connection, "tasks", _TASK_COLUMNS)
        _add_missing_columns(connection, "inbox_suggestions", _SUGGESTION_COLUMNS)
        _add_missing_columns(connection, "documents", _DOCUMENT_COLUMNS)
        _add_missing_columns(connection, "integration_accounts", _INTEGRATION_COLUMNS)
