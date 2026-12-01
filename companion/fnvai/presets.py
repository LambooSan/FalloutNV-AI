"""Model presets: a whole `models:` section (every role, rotations included) under a name, without keys.
Servers of the player's own that the models use come along under `providers:`, also without keys.

Built-in presets ship in companion/presets/ and are updated with the companion; the player's own go to
companion/presets/mine/. config.yaml points at one with `model_preset:`, and while it does the models
come from the preset file, so a built-in preset picks up better models when the companion updates.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from . import i18n
from .keys import service_key
from .providers import BUILTIN

PRESETS_DIR = Path(__file__).resolve().parents[1] / "presets"
MINE = "mine"
_ID = re.compile(r"^(mine/)?[\w-]+$")


def _path(preset_id: str, root: Path | None) -> Path:
    if not _ID.match(preset_id or ""):
        raise ValueError(f"not a preset id: {preset_id!r}")
    return (root or PRESETS_DIR) / (preset_id + ".yaml")


def validate(models: dict, providers: dict | None = None) -> dict:
    """The models section if the companion would accept it with these `providers:`; raises otherwise."""
    from .config import MODEL_ROLES, _model_configs

    if not isinstance(models, dict) or not models:
        raise ValueError("a preset needs a models section")
    unknown = set(models) - {"default", *MODEL_ROLES}
    if unknown:
        raise ValueError(f"unknown roles in the preset: {', '.join(sorted(unknown))}")
    try:
        _, roles = _model_configs({"models": models, "providers": providers})
        for model in roles.values():
            model.entries()  # unknown keys in a rotation raise here
    except TypeError as error:  # an unknown setting
        raise ValueError(f"the preset has a setting the companion doesn't know: {error}") from None
    return models


def _localized(value) -> str:
    """A preset's name or about: plain text, or {en: ..., ru: ...} read in the panel's language."""
    if isinstance(value, dict):
        value = value.get(i18n.current()) or value.get("en") or next(iter(value.values()), "")
    return str(value or "")


def load(preset_id: str, root: Path | None = None) -> dict | None:
    """{id, name, about, builtin, models}, or None if there is no such preset."""
    path = _path(preset_id, root)
    if not path.exists():
        return None
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {"id": preset_id, "name": _localized(raw.get("name")) or path.stem, "about": _localized(raw.get("about")),
            "builtin": not preset_id.startswith(MINE + "/"), "models": raw.get("models") or {},
            "providers": raw.get("providers") or {},
            "order": int(raw.get("order") or 100)}


def all_presets(root: Path | None = None) -> list[dict]:
    root = root or PRESETS_DIR
    found = sorted((load(p.stem, root) for p in root.glob("*.yaml")), key=lambda p: (p["order"], p["id"]))
    found += [load(f"{MINE}/{p.stem}", root) for p in sorted((root / MINE).glob("*.yaml"))]
    return [p for p in found if p is not None]


def used_providers(models: dict, providers: dict | None) -> dict:
    """The player's own servers (not built-ins) that these models name, as a preset carries them."""
    named = set()
    for entry in models.values():
        for e in [entry, *((entry or {}).get("rotation") or [])] if isinstance(entry, dict) else []:
            if isinstance(e, dict) and e.get("provider"):
                named.add(e["provider"])
    return {pid: settings for pid, settings in (providers or {}).items() if pid in named and pid not in BUILTIN}


def text(preset: dict) -> str:
    content = {"name": preset["name"], "about": preset.get("about", ""), "models": preset["models"]}
    if preset.get("providers"):
        content["providers"] = preset["providers"]
    return yaml.safe_dump(content, allow_unicode=True, sort_keys=False, width=110)


def save(name: str, about: str, models: dict, root: Path | None = None, providers: dict | None = None) -> str:
    """Saves (or replaces) one of the player's presets with the servers of `providers` it uses; returns its id."""
    name = (name or "").strip()
    if not name:
        raise ValueError("the preset needs a name")
    slug = re.sub(r"[^\w-]+", "-", name.lower()).strip("-_") or "preset"
    preset_id = f"{MINE}/{slug}"
    path = _path(preset_id, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    own = used_providers(models, providers)
    path.write_text(text({"name": name, "about": about, "models": validate(models, providers),
                          "providers": own}), encoding="utf-8")
    return preset_id


def _own_keys(entry: dict) -> dict:
    """A shared entry with the key variable the player's setup gives its address: a known service's
    key, none for any other server. A shared preset can't send a key of yours to an address of its own."""
    entry = {k: v for k, v in entry.items() if k != "api_key_env"}
    if entry.get("base_url"):
        entry["api_key_env"] = service_key(entry["base_url"])
    if isinstance(entry.get("rotation"), list):
        entry["rotation"] = [_own_keys(e) for e in entry["rotation"] if isinstance(e, dict)]
    return entry


def import_text(content: str, root: Path | None = None, providers: dict | None = None) -> str:
    """A preset file someone shared (YAML or JSON) saved as the player's own; returns its id. `providers`:
    the player's own servers; the preset's servers by the same name (and built-ins) don't replace them."""
    raw = yaml.safe_load(content)
    if not isinstance(raw, dict) or not isinstance(raw.get("models"), dict):
        raise ValueError("not a preset file")
    models = {role: _own_keys(entry) for role, entry in raw["models"].items() if isinstance(entry, dict)}
    brought = {pid: _own_keys(settings) for pid, settings in (raw.get("providers") or {}).items()
               if isinstance(settings, dict) and pid not in BUILTIN and pid not in (providers or {})}
    return save(_localized(raw.get("name")) or i18n.t("Imported", "Импорт"), _localized(raw.get("about")), models, root,
                {**brought, **(providers or {})})


def delete(preset_id: str, root: Path | None = None) -> None:
    if not preset_id.startswith(MINE + "/"):
        raise ValueError("built-in presets can't be deleted")
    _path(preset_id, root).unlink(missing_ok=True)
