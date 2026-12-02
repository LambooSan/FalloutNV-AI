"""Settings panel in the browser (http://127.0.0.1:8766 by default).

Stdlib HTTP in a background thread: one page (web/index.html with panel.css and panel.js, no files from
the internet) and a small JSON API for the status and log, config.yaml, the lore files, and the
lore_check / lore_stub tools. The page speaks English and Russian; it sends its language in the
X-FNVAI-Lang header and the API answers in it (see i18n.py).

It only answers requests addressed to localhost, and every write needs the X-FNVAI header: a web page
from elsewhere can't send that header without a CORS preflight, which this server never approves.
"""

from __future__ import annotations

import collections
import json
import logging
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

import httpx
import yaml

from . import characters, i18n, keys, presets, providers
from .config import MODEL_ROLES, Config, LLMConfig, _model_configs, load_config

from .i18n import t

log = logging.getLogger(__name__)

COMPANION_DIR = Path(__file__).resolve().parents[1]
LORE_DIR = COMPANION_DIR / "lore"
WEB_DIR = Path(__file__).resolve().parent / "web"
PAGE = WEB_DIR / "index.html"
# The page's own files; nothing else in web/ (or above it) is served.
ASSETS = {"/panel.css": "text/css; charset=utf-8", "/panel.js": "text/javascript; charset=utf-8"}
GAME_FILE = COMPANION_DIR / "cache" / "game.json"  # the last game's Data folder, for the tools
_LOCAL_HOSTS = ("127.0.0.1", "localhost")
_NPC_FILE = re.compile(r"^[a-z0-9_-]{1,40}\.yaml$")
_TOOL_TIMEOUT = 600  # the first run indexes the game's masters


class LogBuffer(logging.Handler):
    """The last lines of the companion's log, for the status page."""

    def __init__(self, size: int = 300):
        super().__init__()
        self.lines: collections.deque[str] = collections.deque(maxlen=size)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


class Status:
    """What the panel shows about the running companion. Written by the game server, read by the panel."""

    def __init__(self, config: Config, config_path: Path, roles: list[str], voice=None, speech=None,
                 log_buffer: LogBuffer | None = None):
        self.config = config
        self.config_path = config_path
        self.roles = roles
        self.voice = voice
        self.speech = speech
        self.log_buffer = log_buffer
        self.started = time.time()
        self.game: dict | None = None  # the plugin's hello while a game is connected
        self.language = ""
        self.reload_lore: Callable[[], str] | None = None  # set by the game server; returns a summary
        self.apply_config: Callable[[], str] | None = None  # puts a saved config.yaml to work; returns what changed
        self.apply_keys: Callable[[], str] | None = None    # models take keys saved in the panel
        # For the Characters page, set by the game server:
        self.lore = None    # the companion's Lore (its FormIndex names things)
        self.memory = None  # its Memories
        self.dialogue = None  # its Dialogue (rumours hang off it and change when the config is saved)
        self.on_loop: Callable[[Callable], object] | None = None  # runs a function on the companion's event loop
        self._seen: dict[int, dict] = {}  # ref ID -> the plugin's latest description of that actor
        self._seen_lock = threading.Lock()
        self._catalog = None
        self._catalog_lock = threading.Lock()
        self._lines = None  # LineBook read for the panel when no game session built one

    def saw(self, message: dict) -> None:
        """Actors the plugin described (the one talked to, and everyone nearby), kept for the panel."""
        actors = [message.get("npc") or {}] + list(message.get("nearby") or [])
        now = time.time()
        with self._seen_lock:
            for actor in actors:
                if isinstance(actor, dict) and actor.get("ref_id") and actor.get("kind") in ("npc", "creature"):
                    self._seen[actor["ref_id"]] = {**actor, "seen_at": now}

    def seen(self) -> list[dict]:
        with self._seen_lock:
            return list(self._seen.values())

    def run(self, work: Callable):
        """`work()` on the companion's event loop, where memories are touched; here when there is none."""
        return self.on_loop(work) if self.on_loop is not None else work()

    def index(self):
        from .esm import FormIndex

        return self.lore.index if self.lore is not None else FormIndex()

    def catalog(self, build: bool = True):
        """Every NPC of the game's masters, read the first time it is needed (cached on disk after that)."""
        from .esm import FormIndex
        from .npcs import Catalog

        with self._catalog_lock:
            if self._catalog is None and build:
                game = game_files()
                if not game.get("data_dir"):
                    return None
                data_dir, code_page = Path(game["data_dir"]), game.get("code_page", "cp1252")
                index = self.index()
                if not len(index):
                    index = FormIndex.build(data_dir, code_page, COMPANION_DIR / "cache")
                self._catalog = Catalog.build(data_dir, code_page, COMPANION_DIR / "cache", index)
            return self._catalog

    def line_book(self):
        """What every NPC says in the game (lines.LineBook): the one the game session built, else read here."""
        from .lines import LineBook

        if self.lore is not None and self.lore.line_book is not None:
            return self.lore.line_book
        with self._catalog_lock:
            if self._lines is None:
                game = game_files()
                if not game.get("data_dir"):
                    return None
                self._lines = LineBook.build(Path(game["data_dir"]), game.get("code_page", "cp1252"),
                                             COMPANION_DIR / "cache")
            return self._lines

    def npc_lines(self, edid: str) -> list[str]:
        """An NPC's own lines for the lore model, with when each is said (lines.for_lore)."""
        from .lines import for_lore

        book, index = self.line_book(), self.index()
        key = index.key_of(edid) if edid and len(index) else None
        if book is None or key is None:
            return []
        return for_lore(book, key, lambda quest: (index.by_ref(quest).edid if index.by_ref(quest) else None))

    def game_connected(self, hello: dict, language: str) -> None:
        self.game, self.language = hello, language
        data_dir = hello.get("data_dir")
        if data_dir:
            code_page = f"cp{(hello.get('language_probe') or {}).get('code_page', 1252)}"
            try:
                GAME_FILE.parent.mkdir(exist_ok=True)
                GAME_FILE.write_text(json.dumps({"data_dir": data_dir, "code_page": code_page}), encoding="utf-8")
            except OSError:
                log.warning("could not remember the game's Data folder in %s", GAME_FILE)

    def game_disconnected(self) -> None:
        self.game = None

    def snapshot(self) -> dict:
        def part(component, enabled: bool) -> dict:
            if not enabled:
                return {"state": "off"}
            if component is None:
                return {"state": "off", "detail": t("switched off by a command-line flag", "выключено ключом запуска")}
            if component.ready:
                return {"state": "ready"}
            if component.error == "still loading":
                return {"state": "wait", "detail": t("loading", "загружается")}
            if component.error is None:  # speech needs the game's voice files
                return {"state": "wait", "detail": t("waiting for the game", "ждёт подключения игры")}
            return {"state": "error", "detail": component.error}

        config = self.config
        return {
            "uptime": int(time.time() - self.started),
            "game": {"connected": self.game is not None, "language": self.language,
                     "plugin_version": (self.game or {}).get("plugin_version"),
                     "data_dir": (self.game or {}).get("data_dir")},
            "models": [{"role": role, "about": MODEL_ROLES[role],
                        "model": ", ".join(e.model for e in config.models[role].entries() if e.model),
                        "provider": _provider_name(config, config.models[role].provider),
                        "base_url": config.models[role].base_url}
                       for role in self.roles],
            "voice": part(self.voice, config.voice.enabled),
            "tts": {**part(self.speech, config.tts.enabled),
                    **({"detail": t("volume 0: NPCs speak silently", "громкость 0 — NPC говорят беззвучно")} if config.tts.enabled and config.tts.volume <= 0
                       else {})},
            "vision": {"state": "ready" if config.vision.enabled and "vision" in self.roles else "off"},
            "actions": {"state": "ready" if "actions" in self.roles else "off"},
            "log": list(self.log_buffer.lines) if self.log_buffer else [],
        }


def _provider_name(config: Config, provider_id: str) -> str:
    provider = config.providers.get(provider_id)
    return provider.name if provider else provider_id


# --- config.yaml ---------------------------------------------------------------------------------

def _free_id(catalog: dict) -> str:
    return next(pid for pid in ("server", *(f"server-{n}" for n in range(2, 100))) if pid not in catalog)


def _named_provider(entry: dict, catalog: dict[str, providers.Provider]) -> dict:
    """An entry written with its own address (configs from before providers) as one naming a provider.
    A server the catalog doesn't have joins it; settings the entry gave its server go to the provider."""
    entry = dict(entry)
    if isinstance(entry.get("rotation"), list):
        entry["rotation"] = [_named_provider(e, catalog) for e in entry["rotation"] if isinstance(e, dict)]
    if entry.get("provider") not in (None, "", providers.INLINE):
        return entry
    entry.pop("provider", None)
    if not entry.get("base_url"):
        return entry  # inherits the provider of the model it belongs to
    server = {k: entry.pop(k) for k in providers.SERVED if k in entry}
    provider_id = providers.by_address(catalog, server["base_url"])
    if not provider_id:
        provider_id = _free_id(catalog)
        catalog[provider_id] = providers.Provider(name=server["base_url"], **server)
    else:
        for key, value in server.items():
            setattr(catalog[provider_id], key, value)
    return {"provider": provider_id, **entry}


def panel_models(models: dict, catalog: dict[str, providers.Provider], legacy: dict | None = None) -> dict:
    """A models section as the panel edits it: the default complete, each role with what it sets, every
    model naming a provider. Servers written out in older configs join `catalog`."""
    legacy = legacy or {}
    default = {**(legacy.get("llm") or {}), **(models.get("default") or {})}
    if default.get("provider") in (None, "", providers.INLINE) and not default.get("base_url"):
        default = {"base_url": LLMConfig.base_url, "api_key_env": LLMConfig.api_key_env, **default}
    legacy_vision = {k: v for k, v in (legacy.get("vision") or {}).items()
                     if k in ("base_url", "model", "api_key_env", "reasoning_effort") and v not in ("", None)}
    base = {k: v for k, v in asdict(LLMConfig()).items() if k not in providers.SERVED}
    result = {"default": {**base, **_named_provider(default, catalog)}}
    for role in MODEL_ROLES:
        result[role] = _named_provider({**(legacy_vision if role == "vision" else {}), **(models.get(role) or {})},
                                       catalog)
    return result


def panel_providers(catalog: dict[str, providers.Provider]) -> dict:
    return {pid: asdict(provider) for pid, provider in catalog.items()}


def editable_config(path: Path) -> dict:
    """config.yaml as the panel edits it: the `models:` layout, every section present. With a preset
    chosen, `models` shows that preset's models."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    raw = raw or {}
    config = load_config(path if path.exists() else None)
    preset = presets.load(config.model_preset) if config.model_preset else None
    catalog = providers.catalog({**((preset or {}).get("providers") or {}), **(raw.get("providers") or {})})
    models = panel_models(preset["models"], catalog) if preset else panel_models(raw.get("models") or {}, catalog, raw)
    return {
        "language": config.language,
        "history_turns": config.history_turns,
        "actions_enabled": config.actions_enabled,
        "model_preset": config.model_preset if preset else "",
        "server": asdict(config.server),
        "web": asdict(config.web),
        "providers": panel_providers(catalog),
        "models": models,
        "voice": asdict(config.voice),
        "tts": asdict(config.tts),
        "vision": asdict(config.vision),
        "conversation": asdict(config.conversation),
        "initiative": asdict(config.initiative),
        "memory": asdict(config.memory),
        "game_lines": asdict(config.game_lines),
        "rumors": asdict(config.rumors),
    }


_SLOT_DEFAULTS = {"enabled": True, "backup": False}


def _is_default_flag(key: str, value) -> bool:
    return key in _SLOT_DEFAULTS and _SLOT_DEFAULTS[key] == value


def _clean(entry: dict) -> dict:
    """What a role or rotation entry sets: empty fields inherit. An empty key variable stays when the
    entry has its own address (that server takes no key). A named provider brings its own address."""
    named = entry.get("provider") not in (None, "", providers.INLINE, providers.MOCK)
    clean = {k: v for k, v in entry.items()
             if (v not in ("", None, []) or (k == "api_key_env" and entry.get("base_url")))
             and not (named and k in providers.SERVED) and not _is_default_flag(k, v)}
    if "rotation" in clean:
        clean["rotation"] = [e for e in (_clean(e) for e in clean["rotation"] if isinstance(e, dict)) if e]
    return clean


def clean_models(models: dict) -> dict:
    default = dict(models.get("default") or {})
    named = default.get("provider") not in (None, "", providers.INLINE, providers.MOCK)
    default = {k: v for k, v in default.items()
               if not (named and k in providers.SERVED) and not _is_default_flag(k, v)}
    if "rotation" in default:
        default["rotation"] = [e for e in (_clean(e) for e in default["rotation"] if isinstance(e, dict)) if e]
    return {"default": default, **{role: _clean(models.get(role) or {}) for role in MODEL_ROLES}}


def save_config(path: Path, data: dict) -> None:
    """Writes the panel's config. Fails (and writes nothing) if load_config would reject it."""
    clean = {
        "language": data.get("language", "auto"),
        "history_turns": data.get("history_turns", 10),
        "actions_enabled": data.get("actions_enabled", True),
        # The preset's models are written too, so the config still works if the preset goes away.
        "model_preset": data.get("model_preset") or "",
        "server": data.get("server") or {},
        "web": data.get("web") or {},
        "providers": providers.own(data.get("providers") or {}),
        "models": clean_models(data.get("models") or {}),
        **{section: data.get(section) or {} for section in ("voice", "tts", "vision", "conversation", "initiative", "memory", "rumors", "game_lines")},
    }
    if not clean["providers"]:
        del clean["providers"]
    text = ("# Written by the settings panel. Every option is explained in config.example.yaml.\n"
            "# Roles under models: inherit models.default and override only what they set.\n\n"
            + yaml.safe_dump(clean, allow_unicode=True, sort_keys=False, width=110))
    trial = path.with_name(path.name + ".new")
    trial.write_text(text, encoding="utf-8")
    try:
        load_config(trial)  # unknown keys or wrong types raise here
    except Exception:
        trial.unlink()
        raise
    if path.exists():
        shutil.copyfile(path, path.with_name(path.name + ".bak"))
    trial.replace(path)


# --- lore files ----------------------------------------------------------------------------------

def lore_files() -> list[dict]:
    files = []
    for path in [LORE_DIR / "world.yaml", LORE_DIR / "factions.yaml", LORE_DIR / "actions.yaml",
                 *sorted((LORE_DIR / "regions").glob("*.yaml")), *sorted((LORE_DIR / "npcs").glob("*.yaml"))]:
        if not path.exists():
            continue
        entry = {"path": path.relative_to(LORE_DIR).as_posix(), "group": path.parent.name if path.parent != LORE_DIR else "world"}
        if entry["group"] == "npcs":
            try:
                entry["npcs"] = list(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
            except yaml.YAMLError:
                entry["npcs"], entry["broken"] = [], True
        files.append(entry)
    return files


def lore_path(relative: str) -> Path:
    """A lore file named by the panel; anything outside lore/ (or not .yaml) is refused."""
    path = (LORE_DIR / relative).resolve()
    if path.suffix != ".yaml" or LORE_DIR.resolve() not in path.parents:
        raise ValueError(f"not a lore file: {relative}")
    return path


def save_lore(relative: str, text: str) -> None:
    yaml.safe_load(text)  # refuse what the companion couldn't read
    path = lore_path(relative)
    path.write_text(text, encoding="utf-8", newline="\n")


# --- tools ---------------------------------------------------------------------------------------

def game_files() -> dict:
    try:
        return json.loads(GAME_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def run_tool(script: str, args: list[str]) -> dict:
    """Runs tools/<script> with this Python; stdout and stderr come back as text."""
    result = subprocess.run([sys.executable, str(COMPANION_DIR / "tools" / script), *args],
                            cwd=COMPANION_DIR, capture_output=True, timeout=_TOOL_TIMEOUT,
                            encoding="utf-8", errors="replace")
    return {"code": result.returncode, "out": result.stdout, "err": result.stderr}


def tool_args(body: dict) -> list[str]:
    data_dir = body.get("data_dir") or game_files().get("data_dir")
    if not data_dir:
        raise ValueError(t("don't know where the game's Data folder is: start the game with the plugin or enter the path",
                           "не знаю, где папка Data игры: запустите игру с плагином или укажите путь"))
    return ["--data-dir", str(data_dir), "--code-page", body.get("code_page") or game_files().get("code_page", "cp1251")]


def stub(body: dict) -> dict:
    args = tool_args(body)
    mode, query = body.get("mode"), (body.get("query") or "").strip()
    if mode not in ("edid", "name", "near") or not query:
        raise ValueError(t("pick what to search by and type something", "нужен способ поиска и строка"))
    args += [f"--{mode}", query]
    if body.get("generic"):
        args.append("--generic")
    if body.get("out"):
        name = body["out"] if body["out"].endswith(".yaml") else body["out"] + ".yaml"
        if not _NPC_FILE.match(name):
            raise ValueError(t("file name: latin letters, digits, - and _", "имя файла: латинские буквы, цифры, - и _"))
        args += ["--out", str(LORE_DIR / "npcs" / name)]
    return run_tool("lore_stub.py", args)


def _key_names(config: Config) -> list[str]:
    served = [p.api_key_env for p in config.providers.values() if p.api_key_env]
    used = [e.api_key_env for m in [config.llm, *config.models.values()] for e in m.entries() if e.api_key_env]
    return list(dict.fromkeys([*keys.SERVICE_KEYS.values(), *served, *used]))


def models_key(base_url: str, config_path: Path | None) -> str:
    """The API key for base_url: a known service's, or the one config.yaml pairs with that address. The
    key for a server goes only to that server's address, so a page asking with its own address gets none."""
    url = base_url.rstrip("/")
    key_env = keys.service_key(url)
    if not key_env and config_path is not None:
        config = load_config(config_path)
        provider = config.providers.get(providers.by_address(config.providers, url))
        key_env = provider.api_key_env if provider else ""
        key_env = key_env or next((e.api_key_env for m in [config.llm, *config.models.values()] for e in m.entries()
                                   if e.base_url.rstrip("/") == url and e.api_key_env), "")
    return keys.get(key_env)


def list_models(base_url: str, api_key: str = "") -> list[dict]:
    """[{id, image}]; image is whether the model takes pictures, None where the server doesn't say."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    response = httpx.get(base_url.rstrip("/") + "/models", headers=headers, timeout=10)
    response.raise_for_status()
    found = []
    for m in response.json().get("data", []):
        modalities = (m.get("architecture") or {}).get("input_modalities")
        found.append({"id": m.get("id", ""), "image": "image" in modalities if modalities is not None else None})
    return sorted(found, key=lambda m: m["id"])


def own_providers(config_path: Path) -> dict:
    """The `providers:` config.yaml has: the player's servers and changed built-ins."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    return (raw or {}).get("providers") or {}


def preset_list(config_path: Path | None = None) -> list[dict]:
    """Every preset with its models as the panel edits them, the providers they use, and which model each
    role uses there."""
    own = own_providers(config_path) if config_path else {}
    result = []
    for preset in presets.all_presets():
        brought = {**preset["providers"], **own}
        try:
            _, roles = _model_configs({"models": preset["models"], "providers": brought})
        except ValueError as error:  # e.g. a provider of the player's own that is gone now
            log.warning("preset %s: %s", preset["id"], error)
            continue
        picks = {role: [{"base_url": e.base_url.rstrip("/"), "model": e.model} for e in model.entries()]
                 for role, model in roles.items()}
        catalog = providers.catalog(brought)
        models = panel_models(preset["models"], catalog)
        result.append({**preset, "models": models, "providers": panel_providers(catalog), "picks": picks})
    return result


# --- characters ----------------------------------------------------------------------------------

ENTRIES = characters.Entries(LORE_DIR)
_ENTRY_TOKENS = 1500  # the lore model writes a whole entry as JSON


def _ref_id(cid: str) -> int | None:
    return int(cid[4:], 16) if cid.startswith("ref:") else None


def _memory_folder(status: Status, folder: str = "") -> tuple[str, list[str]]:
    if status.memory is None:
        return "", []
    folders = status.run(status.memory.folders)
    return (folder if folder in folders else folders[0] if folders else ""), folders


def _known_memories(status: Status, folder: str) -> list[dict]:
    """Who has memories in `folder`, each with its EditorID where it can be told."""
    if status.memory is None or not folder:
        return []
    known = status.run(lambda: status.memory.known(folder))
    catalog = status.catalog(build=False)
    for item in known:
        if not item["edid"] and catalog is not None:
            npc = catalog.by_ref(item["ref"])
            item["edid"] = npc.edid if npc else ""
    return known


def roster(status: Status, folder: str = "") -> dict:
    """Everyone the page lists: the library's entries, actors seen this session, NPCs with memories."""
    index, catalog = status.index(), status.catalog()
    rows: dict[str, dict] = {}

    def row(cid: str) -> dict:
        return rows.setdefault(cid, {"id": cid, "edid": "", "name": "", "female": None, "voice": "", "file": "",
                                     "region": "", "bio": False, "gaps": False, "seen": None, "memories": 0,
                                     "refs": []})

    for key, found in ENTRIES.all().items():
        entry, game, info = found["entry"], catalog.by_edid(found["edid"]) if catalog else None, index.by_edid(key)
        r = row(key)
        r.update(edid=found["edid"], file=found["file"], region=str(entry.get("region") or ""),
                 bio=bool(entry.get("bio")), gaps=characters.has_gaps(entry),
                 name=(game.name if game else info.name if info else ""))
        if game:
            r.update(female=game.female, voice=game.voice)
    for actor in status.seen():
        info = index.get(actor.get("base_key"))
        cid = info.edid.lower() if info and info.edid else f"ref:{actor['ref_id']:08X}"
        r = row(cid)
        r["edid"] = r["edid"] or (info.edid if info else "")
        r["name"] = actor.get("name") or r["name"]
        r["female"] = bool(actor.get("female")) if r["female"] is None else r["female"]
        r["seen"] = max(r["seen"] or 0, actor["seen_at"])
        r["refs"].append(actor["ref_id"])
    folder, folders = _memory_folder(status, folder)
    for item in _known_memories(status, folder):
        cid = item["edid"].lower() if item["edid"] else f"ref:{item['ref']:08X}"
        r = row(cid)
        r["edid"] = r["edid"] or item["edid"]
        r["name"] = r["name"] or item["name"]
        r["memories"] += item["lines"] + item["gists"]
        if item["ref"] not in r["refs"]:
            r["refs"].append(item["ref"])
    for r in rows.values():
        game = catalog.by_edid(r["edid"]) if catalog is not None and r["edid"] else None
        if game is not None:
            r["name"] = r["name"] or game.name
            r["voice"] = r["voice"] or game.voice
            r["female"] = game.female if r["female"] is None else r["female"]
        # Actors that only overheard, remembered before memories noted who they are: a levelled spawn, say.
        r["name"] = r["name"] or r["edid"] or t("no name", "без имени") + f" · {r['id'][4:]}"
    return {"characters": sorted(rows.values(), key=lambda r: r["name"].lower()),
            "regions": ENTRIES.regions(), "files": ENTRIES.files(), "folder": folder, "folders": folders,
            "catalog": len(catalog) if catalog is not None else 0, "game": game_files()}


def _live(actor: dict, index) -> dict:
    """What the plugin last said about an actor, with names for the panel."""
    from . import standing

    location = actor.get("location") or {}
    factions = []
    for faction in actor.get("factions") or []:
        info = index.get(faction.get("key"))
        factions.append({"name": (info.name or info.edid) if info else faction.get("name", "?"),
                         "rank": faction.get("rank"), "grudge": faction.get("grudge") or [],
                         "reputation": standing.title(faction["reputation"]) if faction.get("reputation") else ""})
    keep = ("name", "ref_id", "female", "race", "health", "in_combat", "fighting_player", "caps", "weapon",
            "weapon_out", "wearing", "distance", "sees_player", "seen_at", "kind")
    return {**{k: actor.get(k) for k in keep}, "factions": factions,
            "location": ", ".join(p for p in (location.get("cell"), location.get("worldspace")) if p),
            "voice": (index.get(actor.get("voice_key")).edid if index.get(actor.get("voice_key")) else "")}


def card(status: Status, cid: str, folder: str = "") -> dict:
    """One character: lore entry, what the game knows, memories, voice."""
    index, catalog = status.index(), status.catalog()
    ref = _ref_id(cid)

    def same(actor: dict) -> bool:
        if ref is not None:
            return actor["ref_id"] == ref
        info = index.get(actor.get("base_key"))
        return bool(info) and info.edid.lower() == cid

    live = [a for a in status.seen() if same(a)]
    edid = ""
    if ref is None:
        found = ENTRIES.get(cid)
        info = index.by_edid(cid)
        game = catalog.by_edid(cid) if catalog else None
        edid = found["edid"] if found else game.edid if game else info.edid if info else ""
    if not edid and live:
        info = index.get(live[0].get("base_key"))
        edid = info.edid if info else ""
    found = ENTRIES.get(edid) if edid else None
    game = catalog.by_edid(edid) if catalog and edid else None
    folder, folders = _memory_folder(status, folder)
    memories = []
    for item in _known_memories(status, folder):
        if (ref is not None and item["ref"] == ref) or (edid and item["edid"].lower() == edid.lower()):
            record = status.run(lambda r=item["ref"]: status.memory.record(folder, r))
            memories.append({**item, **record})
    lives = [_live(a, index) for a in sorted(live, key=lambda a: -a["seen_at"])]
    name = (lives[0]["name"] if lives else "") or (game.name if game else "") or \
           next((m["name"] for m in memories if m["name"]), "") or edid or cid
    female = lives[0]["female"] if lives and lives[0]["female"] is not None else game.female if game else False
    voice = (lives[0]["voice"] if lives else "") or (game.voice if game else "")
    return {"id": cid, "edid": edid, "name": name, "female": bool(female), "voice": voice,
            "entry": (found or {}).get("entry"), "file": (found or {}).get("file", ""),
            "text": ENTRIES.text_of(edid) if found else "",
            "game": asdict(game) if game else None, "live": lives,
            "folder": folder, "folders": folders, "memories": memories,
            "suggest": _suggestion(status, game) if not found else None}


def _suggestion(status: Status, game) -> dict:
    """Where a new entry would go: the region the game places them in, and its file if there is one."""
    region = game.region(status.lore) if game is not None and status.lore is not None else None
    files = ENTRIES.files()
    file = f"{region}.yaml" if region and f"{region}.yaml" in files else "panel.yaml"
    return {"region": region or "", "file": file, "merchant": bool(game and game.merchant_hint)}


def save_character(status: Status, body: dict) -> dict:
    edid = (body.get("edid") or "").strip()
    catalog = status.catalog()
    game = catalog.by_edid(edid) if catalog and edid else None
    comment = game.comment() if game is not None and body.get("comment", True) else []
    file = ENTRIES.save(edid, body.get("entry") or {}, (body.get("file") or "").strip(), comment)
    applied = status.reload_lore() if status.reload_lore is not None else ""
    return {"ok": True, "file": file, "applied": applied}


def _region_facts(status: Status, region: str) -> list[str]:
    from .lore import _raw_text

    if status.lore is None or region not in status.lore._regions:
        return []
    return [_raw_text(fact) for fact in status.lore._regions[region].facts][:12]


def ask_lore_model(status: Status, body: dict) -> dict:
    """An entry proposed by the lore model: the current one changed as asked, or a first draft."""
    from .llm import create_model

    edid = (body.get("edid") or "").strip()
    catalog = status.catalog()
    game = catalog.by_edid(edid) if catalog and edid else None
    entry = body.get("entry") or {}
    facts = _region_facts(status, str(entry.get("region") or (game.region(status.lore) if game and status.lore else "")))
    known = asdict(game) if game else None
    said = status.npc_lines(edid)  # what they say in the game: the bio is built on it
    if body.get("draft"):
        messages = characters.draft_messages(edid, known, body.get("instruction", ""), facts, said)
    else:
        messages = characters.rewrite_messages(edid, entry, body.get("instruction", ""), known, facts, said)
    import asyncio
    from dataclasses import replace

    # Roles default to reply-sized budgets (200 tokens); a whole entry in JSON needs more, and more time.
    lore = status.config.models["lore"]
    roomy = replace(lore, max_tokens=max(lore.max_tokens, _ENTRY_TOKENS),
                    timeout_seconds=max(lore.timeout_seconds, 120), temperature=min(lore.temperature, 0.7),
                    rotation=[{**e, "max_tokens": max(int(e["max_tokens"]), _ENTRY_TOKENS)} if e.get("max_tokens") else e
                              for e in lore.rotation])
    reply = asyncio.run(create_model(roomy).complete(messages))
    index, aliases = status.index(), (status.lore._aliases if status.lore is not None else {})
    known = (lambda key: key in aliases or index.by_edid(key) is not None) if len(index) else (lambda key: True)
    proposal = characters.tidy_placeholders(characters.parse_reply(reply), known)
    lost = characters.lost_placeholders(entry, proposal) if not body.get("draft") else set()
    warnings = [t("it dropped ", "потеряны ") + ", ".join("{" + p + "}" for p in sorted(lost))] if lost else []
    return {"proposal": proposal, "lines": len(said), "warnings": warnings}


def change_memory(status: Status, body: dict) -> dict:
    if status.memory is None:
        raise ValueError(t("memory is off", "память выключена"))
    folder, ref = body.get("folder") or "", int(body.get("ref"))
    if folder not in status.run(status.memory.folders):
        raise ValueError(t("no memories of player", "нет памяти игрока") + f" {folder}")
    if body.get("action") == "forget":
        status.run(lambda: status.memory.forget(folder, ref, body.get("lines") or [], body.get("gists") or []))
    elif body.get("action") == "write":
        status.run(lambda: status.memory.write_gist(folder, ref, body.get("text") or "", body.get("position")))
    else:
        raise ValueError(t("action: forget or write", "action: forget или write"))
    return {"ok": True}


CLEAR_WORDS = {"en": "CLEAR", "ru": "ОЧИСТИТЬ"}  # typed in the panel to confirm: wiping can't be undone


def _rumors(status: Status):
    return status.dialogue.rumors if status.dialogue is not None else None


def cache_info(status: Status) -> dict:
    """How much would be wiped: NPCs with memories, rumours. None for what is switched off."""
    rumors = _rumors(status)
    return {"memory": status.run(status.memory.count) if status.memory is not None else None,
            "rumors": status.run(rumors.count) if rumors is not None else None,
            "word": CLEAR_WORDS[i18n.current()]}


def clear_cache(status: Status, body: dict) -> dict:
    """Wipes what was asked for, once the word was typed. Memories and rumours of every player character."""
    if str(body.get("confirm") or "").strip().upper() not in CLEAR_WORDS.values():
        word = CLEAR_WORDS[i18n.current()]
        raise ValueError(t(f"not confirmed: type {word}", f"не подтверждено: нужно ввести {word}"))
    done = {}
    if body.get("memory"):
        if status.memory is None:
            raise ValueError(t("memory is off", "память выключена"))
        done["memory"] = status.run(status.memory.wipe)
    if body.get("rumors"):
        rumors = _rumors(status)
        if rumors is None:
            raise ValueError(t("rumours are off", "слухи выключены"))
        done["rumors"] = status.run(rumors.wipe)
    if not done:
        raise ValueError(t("nothing selected", "ничего не выбрано"))
    return done


def _voice_library(status: Status):
    from .voices import VoiceLibrary

    speech = status.speech
    if speech is not None and speech._library is not None:
        return speech._library
    data_dir = game_files().get("data_dir")
    if not data_dir:
        raise ValueError(t("don't know where the game's Data folder is: start the game with the plugin at least once", "не знаю, где папка Data игры: запустите игру с плагином хотя бы раз"))
    return VoiceLibrary(Path(data_dir), COMPANION_DIR / "cache")


def voice_info(status: Status, voice: str, female: bool) -> dict:
    speech = status.speech
    if speech is None:
        return {"engine": "", "state": "off"}
    engine = status.config.tts.engine
    clones = getattr(speech.engine, "clones", True)
    result = {"engine": engine, "state": "ready" if speech.error is None else "error", "error": speech.error,
              "clones": clones, "single": speech.single_reference, "clip": False, "words": None}
    if clones:
        reference = speech.reference_for(voice, female, _voice_library(status))
        if reference is not None:
            kept = reference.with_suffix(".txt")
            result.update(clip=True, reference=reference.name, used=reference.stem,
                          words=kept.read_text(encoding="utf-8").strip() if kept.exists() else None)
    return result


def voice_clip(status: Status, voice: str, female: bool) -> bytes:
    reference = status.speech.reference_for(voice, female, _voice_library(status)) if status.speech else None
    if reference is None:
        raise ValueError(t("no voice sample for", "нет образца голоса") + f" {voice}")
    return reference.read_bytes()


def save_words(status: Status, voice: str, female: bool, text: str) -> None:
    """Corrected words of a single-line reference (Qwen3-TTS clones better with the exact words)."""
    text = text.strip()
    if status.speech is None or not status.speech.single_reference:
        raise ValueError(t("only Qwen3-TTS uses the sample's words", "слова образца нужны только Qwen3-TTS"))
    if not text:
        raise ValueError(t("the words are empty", "пустые слова"))
    reference = status.speech.reference_for(voice, female, _voice_library(status))
    if reference is None:
        raise ValueError(t("no voice sample for", "нет образца голоса") + f" {voice}")
    reference.with_suffix(".txt").write_text(text, encoding="utf-8")
    forget = getattr(status.speech.engine, "forget", None)
    if forget is not None:
        forget(reference)


def voice_test(status: Status, voice: str, female: bool, text: str) -> bytes:
    import io

    import numpy as np
    import soundfile as sf

    from .tts import OUTPUT_RATE

    if status.speech is None:
        raise ValueError(t("NPC voices are off", "озвучка выключена"))
    language = status.language or ("ru" if re.search(r"[а-яё]", text, re.IGNORECASE) else "en")
    audio = status.speech.sample(voice, female, text, language, _voice_library(status))
    buffer = io.BytesIO()
    sf.write(buffer, np.clip(audio, -1, 1), OUTPUT_RATE, format="WAV", subtype="PCM_16")
    return buffer.getvalue()


# --- HTTP ----------------------------------------------------------------------------------------

def page(status: Status) -> bytes:
    """index.html with the language web.language asks for ("" lets the browser's language decide)."""
    try:
        setting = load_config(status.config_path).web.language
    except Exception:  # a broken config.yaml still gets its panel, to be fixed there
        setting = status.config.web.language
    language = i18n.panel_language(setting, status.language)
    return PAGE.read_bytes().replace(b'data-panel-lang=""', f'data-panel-lang="{language}"'.encode(), 1)


class Handler(BaseHTTPRequestHandler):
    status: Status  # set on the subclass made by start()

    def log_message(self, format: str, *args) -> None:  # the default writes every request to stderr
        pass

    def _local(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in _LOCAL_HOSTS

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value, code: int = 200) -> None:
        self._send(code, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self) -> None:
        if not self._local():
            return self._send(403, b"localhost only", "text/plain")
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        i18n.use(self.headers.get("X-FNVAI-Lang"))
        try:
            if url.path == "/":
                self._send(200, page(self.status), "text/html; charset=utf-8")
            elif url.path in ASSETS:
                self._send(200, (WEB_DIR / url.path[1:]).read_bytes(), ASSETS[url.path])
            elif url.path == "/api/status":
                self._json(self.status.snapshot())
            elif url.path == "/api/config":
                self._json({"config": editable_config(self.status.config_path), "roles": MODEL_ROLES,
                            "path": str(self.status.config_path)})
            elif url.path == "/api/presets":
                self._json({"presets": preset_list(self.status.config_path)})
            elif url.path == "/api/keys":
                self._json({"keys": keys.status(_key_names(load_config(self.status.config_path)))})
            elif url.path == "/api/models":
                base_url = query.get("base_url", "")
                self._json({"models": list_models(base_url, models_key(base_url, self.status.config_path))})
            elif url.path == "/api/lore":
                self._json({"files": lore_files(), "game": game_files()})
            elif url.path == "/api/lore/file":
                self._json({"text": lore_path(query.get("path", "")).read_text(encoding="utf-8")})
            elif url.path == "/api/cache":
                self._json(cache_info(self.status))
            elif url.path == "/api/characters":
                self._json(roster(self.status, query.get("folder", "")))
            elif url.path == "/api/characters/card":
                self._json(card(self.status, query.get("id", "").lower(), query.get("folder", "")))
            elif url.path == "/api/characters/search":
                catalog = self.status.catalog()
                if catalog is None:
                    raise ValueError(t("don't know where the game's Data folder is: start the game with the plugin at least once", "не знаю, где папка Data игры: запустите игру с плагином хотя бы раз"))
                have = ENTRIES.all()
                self._json({"found": [{"edid": n.edid, "name": n.name, "female": n.female, "voice": n.voice,
                                       "places": n.places[:2], "in_library": n.edid.lower() in have}
                                      for n in catalog.search(query.get("q", ""))]})
            elif url.path == "/api/characters/voice":
                self._json(voice_info(self.status, query.get("type", ""), query.get("female") == "1"))
            elif url.path == "/api/characters/voice/clip":
                self._send(200, voice_clip(self.status, query.get("type", ""), query.get("female") == "1"), "audio/wav")
            else:
                self._send(404, b"not found", "text/plain")
        except ConnectionError:
            raise
        except Exception as error:
            self._json({"error": str(error)}, 400)

    def do_POST(self) -> None:
        if not self._local() or self.headers.get("X-FNVAI") != "1":
            return self._send(403, b"forbidden", "text/plain")
        i18n.use(self.headers.get("X-FNVAI-Lang"))
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            path = urlparse(self.path).path
            if path == "/api/config":
                save_config(self.status.config_path, body)
                applied = self.status.apply_config() if self.status.apply_config is not None else ""
                self._json({"ok": True, "applied": applied})
            elif path == "/api/presets":
                models = clean_models(body.get("models") or {})
                own = providers.own(body.get("providers") or {})
                self._json({"id": presets.save(body.get("name", ""), body.get("about", ""), models, providers=own)})
            elif path == "/api/presets/import":
                self._json({"id": presets.import_text(body.get("text", ""),
                                                      providers=own_providers(self.status.config_path))})
            elif path == "/api/presets/export":
                models = clean_models(body.get("models") or {})
                own = providers.own(body.get("providers") or {})
                self._json({"text": presets.text({"name": body.get("name", ""), "about": body.get("about", ""),
                                                  "models": presets.validate(models, own),
                                                  "providers": presets.used_providers(models, own)})})
            elif path == "/api/presets/delete":
                presets.delete(body.get("id", ""))
                self._json({"ok": True})
            elif path == "/api/keys":
                keys.save({str(k): str(v) for k, v in body.items()})
                self._json({"ok": True, "applied": self.status.apply_keys() if self.status.apply_keys else ""})
            elif path == "/api/lore/file":
                save_lore(body.get("path", ""), body.get("text", ""))
                self._json({"ok": True})
            elif path == "/api/lore/reload":
                if self.status.reload_lore is None:
                    raise ValueError(t("the companion is still starting", "компаньон ещё запускается"))
                self._json({"ok": True, "summary": self.status.reload_lore()})
            elif path == "/api/lore/check":
                self._json(run_tool("lore_check.py", tool_args(body)))
            elif path == "/api/lore/stub":
                self._json(stub(body))
            elif path == "/api/characters/save":
                self._json(save_character(self.status, body))
            elif path == "/api/characters/delete":
                ENTRIES.delete(body.get("edid", ""))
                self._json({"ok": True, "applied": self.status.reload_lore() if self.status.reload_lore else ""})
            elif path == "/api/characters/ask":
                self._json(ask_lore_model(self.status, body))
            elif path == "/api/cache/clear":
                self._json(clear_cache(self.status, body))
            elif path == "/api/characters/memory":
                self._json(change_memory(self.status, body))
            elif path == "/api/characters/voice/words":
                save_words(self.status, body.get("type", ""), bool(body.get("female")), body.get("text", ""))
                self._json({"ok": True})
            elif path == "/api/characters/voice/test":
                self._send(200, voice_test(self.status, body.get("type", ""), bool(body.get("female")),
                                           body.get("text", "")), "audio/wav")
            else:
                self._send(404, b"not found", "text/plain")
        except ConnectionError:
            raise
        except Exception as error:
            self._json({"error": str(error)}, 400)


class PanelServer(ThreadingHTTPServer):
    daemon_threads = True
    # Native code that holds the GIL (loading Whisper can take minutes when VRAM is short) freezes the
    # whole process; a deep backlog keeps the browser's requests waiting instead of refused.
    request_queue_size = 64

    def handle_error(self, request, client_address) -> None:
        if not isinstance(sys.exc_info()[1], ConnectionError):  # the browser gave up waiting: not news
            super().handle_error(request, client_address)


def start(status: Status, host: str, port: int) -> ThreadingHTTPServer | None:
    handler = type("BoundHandler", (Handler,), {"status": status})
    try:
        server = PanelServer((host, port), handler)
    except OSError as error:
        log.warning("settings panel not started: %s:%s is busy (%s)", host, port, error)
        return None
    threading.Thread(target=server.serve_forever, name="web", daemon=True).start()
    log.info("settings panel: http://%s:%s", host, port)
    return server
