"""Extensible connector/plugin registry for external services (Phase 4).

Core task management, scheduling, inbox intelligence, and the agent never import
vendor SDKs directly: they depend on the `EmailProvider` / `CalendarProvider`
protocols in `base.py`. A new provider only needs a module implementing those
protocols and one `ConnectorSpec` registration here (or an installed Python
entry point in group `life_agent.connectors`).

See `docs/CONNECTORS.md` for a step-by-step developer guide.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from importlib import metadata
from typing import Any, Callable

from sqlalchemy.orm import Session

KINDS = {"email", "calendar", "llm"}
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,29}$")
_BUILTINS = {"email": {"gmail", "outlook", "yahoo"}, "calendar": {"local", "google", "outlook", "caldav"}}
_REGISTRY: dict[tuple[str, str], "ConnectorSpec"] = {}
_DISCOVERED = False


@dataclass(frozen=True)
class ConnectorSpec:
    kind: str
    provider: str
    label: str
    factory: Callable[[Session], Any]
    capabilities: tuple[str, ...] = ()
    permissions: dict[str, Any] = field(default_factory=dict)
    config_hint: str | None = None
    is_configured: Callable[[], bool] | None = None
    builtin: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind, "provider": self.provider, "label": self.label,
            "capabilities": list(self.capabilities), "permissions": self.permissions,
            "config_hint": self.config_hint,
            "configured": bool(self.is_configured()) if self.is_configured else True,
            "builtin": self.builtin,
        }


def register(spec: ConnectorSpec) -> ConnectorSpec:
    """Register a connector; re-registering the same kind/provider replaces it."""
    if spec.kind not in KINDS:
        raise ValueError(f"Connector kind must be one of {', '.join(sorted(KINDS))}.")
    if not _NAME_RE.match(spec.provider):
        raise ValueError("Provider name must be 2-30 lowercase letters/digits/underscores, starting with a letter.")
    if not callable(spec.factory):
        raise ValueError("ConnectorSpec.factory must be callable(db).")
    if spec.kind in {"email", "calendar"} and spec.provider in _BUILTINS[spec.kind]:
        raise ValueError(f"Built-in provider '{spec.provider}' cannot be overridden; choose a new name.")
    _REGISTRY[(spec.kind, spec.provider)] = spec
    return spec


def unregister(kind: str, provider: str) -> bool:
    return _REGISTRY.pop((kind, provider), None) is not None


def get(kind: str, provider: str) -> ConnectorSpec | None:
    discover()
    return _REGISTRY.get((kind, str(provider or "").strip().lower()))


def list_specs(kind: str | None = None) -> list[ConnectorSpec]:
    discover()
    return [spec for (k, _), spec in sorted(_REGISTRY.items()) if kind is None or k == kind]


def discover() -> None:
    """Load connectors advertised by installed packages via entry points (once)."""
    global _DISCOVERED
    if _DISCOVERED:
        return
    _DISCOVERED = True
    try:
        eps = metadata.entry_points()
        selected = eps.select(group="life_agent.connectors") if hasattr(eps, "select") else eps.get("life_agent.connectors", [])
    except Exception:
        return
    for ep in selected:
        try:
            result = ep.load()
            specs = result if isinstance(result, (list, tuple)) else [result]
            for spec in specs:
                if isinstance(spec, ConnectorSpec):
                    register(spec)
                elif callable(spec):
                    spec()
        except Exception:
            # A broken optional plugin must never break the local app.
            continue


def catalog() -> dict[str, Any]:
    return {
        "contracts": {
            "email": "app.services.integrations.base.EmailProvider",
            "calendar": "app.services.integrations.base.CalendarProvider",
            "llm": "app.services.llm_service.build_chat_model / build_embeddings",
        },
        "entry_point_group": "life_agent.connectors",
        "external_connectors": [spec.to_dict() for spec in list_specs()],
        "developer_guide": "docs/CONNECTORS.md",
    }
