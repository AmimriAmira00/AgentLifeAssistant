"""Runtime app settings stored locally (data/app_settings.json).

Environment variables remain defaults. Runtime settings let the user switch
provider/model/key from the UI without editing .env.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.config import ROOT_DIR, settings

SETTINGS_PATH = ROOT_DIR / "data" / "app_settings.json"

DEFAULTS = {
    "llm_provider": settings.llm_provider or "ollama",
    "ollama_model": settings.ollama_model,
    "ollama_base_url": settings.ollama_base_url,
    "gemini_api_key": settings.gemini_api_key,
    "gemini_model": settings.gemini_model,
    "embedding_provider": settings.embedding_provider or "",  # empty = follow llm provider
    "app_auth_enabled": "true" if settings.app_auth_enabled else "false",
}


def _load() -> dict[str, Any]:
    if not SETTINGS_PATH.exists():
        return {}
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_settings() -> dict[str, Any]:
    merged = DEFAULTS.copy()
    merged.update({k: v for k, v in _load().items() if k in DEFAULTS and v is not None})
    # normalize
    merged["llm_provider"] = str(merged.get("llm_provider") or "ollama").strip().lower()
    merged["embedding_provider"] = str(merged.get("embedding_provider") or "").strip().lower()
    return merged


def save_settings(updates: dict[str, Any]) -> dict[str, Any]:
    current = _load()
    for key, value in updates.items():
        if key not in DEFAULTS:
            continue
        if isinstance(value, str):
            value = value.strip()
        # don't wipe secrets when UI sends masked/empty placeholder
        if key == "gemini_api_key" and value in {"", "***"}:
            continue
        # allow explicit empty embedding_provider (= follow llm provider)
        if key == "embedding_provider" and value == "":
            current[key] = ""
            continue
        # ignore empty strings for other fields too (keep existing/default)
        if value == "":
            continue
        current[key] = value
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")
    return load_settings()


def get(key: str, default: Any = None) -> Any:
    return load_settings().get(key, default)


def public_settings() -> dict[str, Any]:
    data = load_settings()
    key = str(data.get("gemini_api_key") or "")
    return {
        "llm_provider": data.get("llm_provider", "ollama"),
        "ollama_model": data.get("ollama_model", ""),
        "ollama_base_url": data.get("ollama_base_url", ""),
        "gemini_model": data.get("gemini_model", ""),
        "gemini_api_key_set": bool(key.strip()),
        "gemini_api_key_masked": ("***" + key[-4:]) if len(key) > 4 else ("" if not key else "***"),
        "embedding_provider": data.get("embedding_provider", ""),
        "app_auth_enabled": str(data.get("app_auth_enabled", "false")).lower() in {"1", "true", "yes"},
    }
