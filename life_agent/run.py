"""Local launcher and administration CLI for Life Agent.

Usage:
  python run.py [api|ui|start|stop|status|backup|backups|restore|auth-setup|diagnose]
  python run.py backup "before update"
  python run.py restore life_agent_20261224T120000000000Z.db
"""

from __future__ import annotations

import getpass
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from app.config import ROOT_DIR, settings


def _db():
    from app.database.database import SessionLocal, init_db
    init_db()
    return SessionLocal()


def _start_api():
    import uvicorn
    uvicorn.run("app.api.main:app", host=settings.api_host, port=settings.api_port, reload=False)


def _start_ui():
    import streamlit.web.cli as stcli
    sys.argv = ["streamlit", "run", "app/ui/dashboard.py", "--server.address", "127.0.0.1"]
    sys.exit(stcli.main())


def _start_detached():
    pid_file = ROOT_DIR / "data" / "life_agent.pid"
    if pid_file.exists():
        try:
            old = int(pid_file.read_text(encoding="utf-8").strip())
            import psutil  # optional; fall back to tasklist/os.kill
            if psutil.pid_exists(old):
                print(f"API already running with PID {old}.")
                return
        except Exception:
            pass
    log = (ROOT_DIR / "data" / "api.log").open("ab")
    creation = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "api"],
        cwd=str(ROOT_DIR), stdout=log, stderr=subprocess.STDOUT,
        creationflags=creation if os.name == "nt" else 0,
        start_new_session=os.name != "nt",
    )
    pid_file.write_text(str(proc.pid), encoding="utf-8")
    print(f"Started Life Agent API (PID {proc.pid}) on http://{settings.api_host}:{settings.api_port}")
    print(f"Logs: {log.name}")


def _stop():
    pid_file = ROOT_DIR / "data" / "life_agent.pid"
    if not pid_file.exists():
        print("No PID file found; nothing to stop.")
        return
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
    except ValueError:
        pid_file.unlink(missing_ok=True)
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], check=False, capture_output=True)
        else:
            os.kill(pid, 15)
        print(f"Stopped process {pid}.")
    except Exception as exc:
        print(f"Could not stop PID {pid}: {exc}")
    pid_file.unlink(missing_ok=True)


def _status():
    from app.services import auth_service, llm_service
    db = _db()
    try:
        auth = auth_service.auth_status(db)
        print("Database:", settings.database_url)
        print("LLM provider:", llm_service.chat_provider(), "| Embeddings:", llm_service.embedding_provider())
        print("Local auth:", "enabled" if auth["enabled"] else "disabled", "| configured:", auth["configured"])
        print("Web UI served by API at http://%s:%s/" % (settings.api_host, settings.api_port))
    finally:
        db.close()
    try:
        import httpx
        r = httpx.get(f"http://{settings.api_host}:{settings.api_port}/api/health", timeout=2)
        print("API health:", r.status_code, r.json().get("status"))
    except Exception:
        print("API health: not reachable (core local data is intact; start with 'python run.py api').")


def _backup(note=None):
    from app.services import backup_service
    db = _db()
    try:
        row = backup_service.create_backup(db, note=note)
        print("Backup created:", row["filename"], "| sha256:", row["sha256"][:16])
    finally:
        db.close()


def _list_backups():
    from app.services import backup_service
    db = _db()
    try:
        rows = backup_service.list_backups(db)
        if not rows:
            print("No backups found.")
        for r in rows:
            print(r["created_at"], r["filename"], r["size_bytes"], "bytes", "present" if r["exists"] else "MISSING")
    finally:
        db.close()


def _restore(filename):
    from app.services import backup_service
    db = _db()
    try:
        result = backup_service.restore_backup(db, filename)
        print("Restored:", result["restored"], "| Safety backup:", result["safety_backup"])
        print("Restart the application before continuing.")
    finally:
        db.close()


def _auth_setup():
    from app.services import auth_service
    db = _db()
    try:
        username = input("Local username: ").strip()
        password = getpass.getpass("Password (10+ characters): ")
        result = auth_service.setup_credential(db, username, password)
        auth_service.set_auth_enabled(True, db)
        print("Local credential created for", result["username"], "and authentication enabled.")
    except ValueError as exc:
        raise SystemExit(str(exc))
    finally:
        db.close()


def _diagnose():
    print("Python:", sys.version.split()[0])
    print("Root:", ROOT_DIR)
    print("Configured database:", settings.database_url)
    if settings.database_url.startswith("sqlite:///"):
        path = Path(settings.database_url[len("sqlite:///"):])
        print("Database file present:", path.is_file())
        if path.is_file():
            conn = sqlite3.connect(str(path))
            try:
                print("SQLite quick_check:", conn.execute("PRAGMA quick_check").fetchone()[0])
                print("Tables:", conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0])
            finally:
                conn.close()
    print("Encryption key present:", (ROOT_DIR / "data" / "secret.key").is_file())
    print("Chroma directory present:", settings.chroma_persist_dir.is_dir())
    print("LLM provider:", settings.llm_provider, "| Gemini key configured:", bool(settings.gemini_api_key))
    if settings.llm_provider != "ollama":
        print("Cloud LLM selected: chat messages may leave this machine.")
    try:
        import httpx
        r = httpx.get(settings.ollama_base_url + "/api/tags", timeout=2)
        print("Ollama reachable:", r.status_code == 200)
    except Exception:
        print("Ollama reachable: no (offline/local mode still works for tasks, calendar and planning)")
    _status()


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "api"
    if cmd == "api":
        _start_api()
    elif cmd == "ui":
        _start_ui()
    elif cmd == "start":
        _start_detached()
    elif cmd == "stop":
        _stop()
    elif cmd == "status":
        _status()
    elif cmd == "backup":
        _backup(" ".join(sys.argv[2:]) or None)
    elif cmd == "backups":
        _list_backups()
    elif cmd == "restore":
        if len(sys.argv) < 3:
            raise SystemExit("Usage: python run.py restore <backup-filename>")
        _restore(sys.argv[2])
    elif cmd == "auth-setup":
        _auth_setup()
    elif cmd == "diagnose":
        _diagnose()
    else:
        raise SystemExit("Usage: python run.py [api|ui|start|stop|status|backup|backups|restore|auth-setup|diagnose]")


if __name__ == "__main__":
    main()
