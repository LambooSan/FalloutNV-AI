"""API keys typed into the settings panel.

Stored in keys.yaml next to config.yaml (not committed, never part of a preset), under the name of the
environment variable a model's `api_key_env` points at. A key saved here wins over that variable, so
what was typed in the panel is what gets used.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml

from .providers import service_keys

KEYS_PATH = Path(__file__).resolve().parents[1] / "keys.yaml"

# Known services by address, with the key each one takes (the built-in providers).
SERVICE_KEYS = service_keys()


def service_key(base_url: str) -> str:
    """The key variable of a known service at base_url, or ""."""
    return SERVICE_KEYS.get((base_url or "").rstrip("/"), "")


def _stored(path: Path | None) -> dict[str, str]:
    path = path or KEYS_PATH
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {str(k): str(v) for k, v in raw.items() if v}


def get(name: str, path: Path | None = None) -> str:
    """The key for `name`: the one saved in the panel, else the environment variable."""
    if not name:
        return ""
    return _stored(path).get(name) or os.environ.get(name, "")


def status(names: list[str], path: Path | None = None) -> dict[str, str]:
    """Where each key comes from: "saved", "env" or "" (none). The keys themselves never leave here."""
    stored = _stored(path)
    return {name: "saved" if name in stored else "env" if os.environ.get(name) else "" for name in names}


def save(updates: dict[str, str], path: Path | None = None) -> None:
    """Sets the given keys; an empty value removes the saved one."""
    path = path or KEYS_PATH
    stored = _stored(path)
    for name, value in updates.items():
        if not name.replace("_", "").isalnum():
            raise ValueError(f"not a key name: {name!r}")
        value = (value or "").strip()
        if value:
            stored[name] = value
        else:
            stored.pop(name, None)
    path.write_text("# API keys saved by the settings panel. Keep this file private.\n"
                    + yaml.safe_dump(stored, sort_keys=True), encoding="utf-8")
