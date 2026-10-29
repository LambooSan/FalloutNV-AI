"""Settings panel in the browser (http://127.0.0.1:8766 by default).

Stdlib HTTP in a background thread: one static page (web/index.html) and a small JSON API for the
status and log, config.yaml, the lore files, and the lore_check / lore_stub tools.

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

from .config import MODEL_ROLES, Config, load_config

log = logging.getLogger(__name__)

COMPANION_DIR = Path(__file__).resolve().parents[1]
LORE_DIR = COMPANION_DIR / "lore"
PAGE = Path(__file__).resolve().parent / "web" / "index.html"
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
                return {"state": "off", "detail": "выключено ключом запуска"}
            return {"state": "ready" if component.ready else "error", "detail": component.error or ""}

        config = self.config
        return {
            "uptime": int(time.time() - self.started),
            "game": {"connected": self.game is not None, "language": self.language,
                     "plugin_version": (self.game or {}).get("plugin_version"),
                     "data_dir": (self.game or {}).get("data_dir")},
            "models": [{"role": role, "about": MODEL_ROLES[role], "model": config.models[role].model,
                        "provider": config.models[role].provider, "base_url": config.models[role].base_url}
                       for role in self.roles],
            "voice": part(self.voice, config.voice.enabled),
            "tts": part(self.speech, config.tts.enabled),
            "vision": {"state": "ready" if config.vision.enabled and "vision" in self.roles else "off"},
            "actions": {"state": "ready" if "actions" in self.roles else "off"},
            "log": list(self.log_buffer.lines) if self.log_buffer else [],
        }


# --- config.yaml ---------------------------------------------------------------------------------

def editable_config(path: Path) -> dict:
    """config.yaml as the panel edits it: the `models:` layout, every section present."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    raw = raw or {}
    config = load_config(path if path.exists() else None)
    models = dict(raw.get("models") or {})
    default = {**(raw.get("llm") or {}), **(models.get("default") or {})}
    legacy_vision = {k: v for k, v in (raw.get("vision") or {}).items()
                     if k in ("base_url", "model", "api_key_env", "reasoning_effort") and v not in ("", None)}
    result = {
        "language": config.language,
        "history_turns": config.history_turns,
        "actions_enabled": config.actions_enabled,
        "server": asdict(config.server),
        "web": asdict(config.web),
        "models": {"default": {**asdict(config.llm), **default}},
        "voice": asdict(config.voice),
        "tts": asdict(config.tts),
        "vision": asdict(config.vision),
        "conversation": asdict(config.conversation),
    }
    for role in MODEL_ROLES:
        result["models"][role] = {**(legacy_vision if role == "vision" else {}), **(models.get(role) or {})}
    return result


def save_config(path: Path, data: dict) -> None:
    """Writes the panel's config. Fails (and writes nothing) if load_config would reject it."""
    models = data.get("models") or {}
    clean = {
        "language": data.get("language", "auto"),
        "history_turns": data.get("history_turns", 10),
        "actions_enabled": data.get("actions_enabled", True),
        "server": data.get("server") or {},
        "web": data.get("web") or {},
        "models": {"default": models.get("default") or {},
                   **{role: {k: v for k, v in (models.get(role) or {}).items() if v not in ("", None)}
                      for role in MODEL_ROLES}},
        **{section: data.get(section) or {} for section in ("voice", "tts", "vision", "conversation")},
    }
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
    for path in [LORE_DIR / "world.yaml", LORE_DIR / "factions.yaml",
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
        raise ValueError("не знаю, где папка Data игры: запустите игру с плагином или укажите путь")
    return ["--data-dir", str(data_dir), "--code-page", body.get("code_page") or game_files().get("code_page", "cp1251")]


def stub(body: dict) -> dict:
    args = tool_args(body)
    mode, query = body.get("mode"), (body.get("query") or "").strip()
    if mode not in ("edid", "name", "near") or not query:
        raise ValueError("нужен способ поиска и строка")
    args += [f"--{mode}", query]
    if body.get("generic"):
        args.append("--generic")
    if body.get("out"):
        name = body["out"] if body["out"].endswith(".yaml") else body["out"] + ".yaml"
        if not _NPC_FILE.match(name):
            raise ValueError("имя файла: латинские буквы, цифры, - и _")
        args += ["--out", str(LORE_DIR / "npcs" / name)]
    return run_tool("lore_stub.py", args)


def list_models(base_url: str) -> list[str]:
    response = httpx.get(base_url.rstrip("/") + "/models", timeout=5)
    response.raise_for_status()
    return sorted(m.get("id", "") for m in response.json().get("data", []))


# --- HTTP ----------------------------------------------------------------------------------------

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
        try:
            if url.path == "/":
                self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif url.path == "/api/status":
                self._json(self.status.snapshot())
            elif url.path == "/api/config":
                self._json({"config": editable_config(self.status.config_path), "roles": MODEL_ROLES,
                            "path": str(self.status.config_path)})
            elif url.path == "/api/models":
                self._json({"models": list_models(query.get("base_url", ""))})
            elif url.path == "/api/lore":
                self._json({"files": lore_files(), "game": game_files()})
            elif url.path == "/api/lore/file":
                self._json({"text": lore_path(query.get("path", "")).read_text(encoding="utf-8")})
            else:
                self._send(404, b"not found", "text/plain")
        except ConnectionError:
            raise
        except Exception as error:
            self._json({"error": str(error)}, 400)

    def do_POST(self) -> None:
        if not self._local() or self.headers.get("X-FNVAI") != "1":
            return self._send(403, b"forbidden", "text/plain")
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            path = urlparse(self.path).path
            if path == "/api/config":
                save_config(self.status.config_path, body)
                self._json({"ok": True})
            elif path == "/api/lore/file":
                save_lore(body.get("path", ""), body.get("text", ""))
                self._json({"ok": True})
            elif path == "/api/lore/reload":
                if self.status.reload_lore is None:
                    raise ValueError("компаньон ещё запускается")
                self._json({"ok": True, "summary": self.status.reload_lore()})
            elif path == "/api/lore/check":
                self._json(run_tool("lore_check.py", tool_args(body)))
            elif path == "/api/lore/stub":
                self._json(stub(body))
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
