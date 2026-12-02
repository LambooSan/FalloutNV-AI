"""Where NPC memories and rumours are kept: one SQLite file, cache/fnvai.db.

Each NPC's memories of one world (a player character, or in co-op the host's) are one row, and each
player's rumours another, written as they change: a new line rewrites that NPC's row, not every
file. SQLite makes each write whole or not at all (a crash mid-write leaves the last good one) and
lets several games' sessions write without overwriting each other.

What a row holds is the same JSON the companion kept in files before (cache/memory/<player>/<ref>.json,
cache/rumors.json); those are read in once and kept, renamed *.migrated, as a backup.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory (
    world   TEXT    NOT NULL,  -- whose game: a player character's name, made safe as a folder name was
    ref     INTEGER NOT NULL,  -- the NPC's reference id
    data    TEXT    NOT NULL,  -- {"lines": [...], "gists": [...], "who": {...}, "quests": [...]}
    updated REAL    NOT NULL,
    PRIMARY KEY (world, ref)
);
CREATE TABLE IF NOT EXISTS rumors (
    player  TEXT    PRIMARY KEY,  -- who the rumours are about
    data    TEXT    NOT NULL,     -- [Rumor, ...] oldest first
    updated REAL    NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        # The companion's event loop does nearly all of it; the lock covers the rest (a worker thread).
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")  # with WAL: safe against crashes, quick to write
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _all(self, sql: str, *args) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _write(self, sql: str, *args) -> int:
        with self._lock:
            return self._db.execute(sql, args).rowcount

    def _now(self) -> float:
        """When a row is written: always later than the last write, though Windows' clock ticks coarsely
        (two worlds written in one tick still list in the order they were played)."""
        self._last = max(time.time(), getattr(self, "_last", 0.0) + 1e-6)
        return self._last

    # --- memories -------------------------------------------------------------------------------

    def npc(self, world: str, ref: int) -> dict | None:
        rows = self._all("SELECT data FROM memory WHERE world = ? AND ref = ?", world, ref)
        return json.loads(rows[0][0]) if rows else None

    def put_npc(self, world: str, ref: int, data: dict) -> None:
        self._write("INSERT INTO memory (world, ref, data, updated) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (world, ref) DO UPDATE SET data = excluded.data, updated = excluded.updated",
                    world, ref, json.dumps(data, ensure_ascii=False), self._now())

    def npc_refs(self, world: str) -> list[int]:
        return [ref for ref, in self._all("SELECT ref FROM memory WHERE world = ? ORDER BY ref", world)]

    def worlds(self) -> list[str]:
        """Worlds with memories, the most recently written first."""
        return [w for w, in self._all("SELECT world FROM memory GROUP BY world ORDER BY MAX(updated) DESC")]

    def count_npcs(self) -> int:
        return self._all("SELECT COUNT(*) FROM memory")[0][0]

    def drop_world(self, world: str) -> int:
        return self._write("DELETE FROM memory WHERE world = ?", world)

    def wipe_memory(self) -> int:
        return self._write("DELETE FROM memory")

    # --- rumours --------------------------------------------------------------------------------

    def rumors(self) -> dict[str, list[dict]]:
        return {player: json.loads(data) for player, data in self._all("SELECT player, data FROM rumors")}

    def put_rumors(self, player: str, items: list[dict]) -> None:
        if not items:
            self._write("DELETE FROM rumors WHERE player = ?", player)
            return
        self._write("INSERT INTO rumors (player, data, updated) VALUES (?, ?, ?) "
                    "ON CONFLICT (player) DO UPDATE SET data = excluded.data, updated = excluded.updated",
                    player, json.dumps(items, ensure_ascii=False), self._now())

    def wipe_rumors(self) -> int:
        return self._write("DELETE FROM rumors")

    # --- the files kept before --------------------------------------------------------------------

    def import_legacy(self, memory_dir: Path | None, rumors_file: Path | None) -> None:
        """Reads in what an older companion kept in files, once, and renames them *.migrated."""
        if self._all("SELECT value FROM meta WHERE key = 'legacy_imported'"):
            return
        npcs = rumours = 0
        if memory_dir is not None and memory_dir.is_dir():
            for folder in (d for d in memory_dir.iterdir() if d.is_dir()):
                for path in folder.glob("*.json"):
                    if not re.fullmatch(r"[0-9A-Fa-f]{8}", path.stem):
                        continue
                    try:
                        data = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, ValueError) as error:
                        log.warning("memory: could not read %s (%s); left out", path, error)
                        continue
                    if self.npc(folder.name, int(path.stem, 16)) is None:
                        self.put_npc(folder.name, int(path.stem, 16), data)
                        npcs += 1
        if rumors_file is not None and rumors_file.is_file():
            try:
                kept = self.rumors()
                for player, items in json.loads(rumors_file.read_text(encoding="utf-8")).items():
                    if player not in kept and isinstance(items, list):
                        self.put_rumors(player, items)
                        rumours += len(items)
            except (OSError, ValueError, AttributeError) as error:
                log.warning("rumours: could not read %s (%s); left out", rumors_file, error)
        self._write("INSERT OR REPLACE INTO meta (key, value) VALUES ('legacy_imported', ?)", str(time.time()))
        for old in (memory_dir, rumors_file):
            if old is not None and old.exists():
                try:
                    old.rename(old.with_name(old.name + ".migrated"))
                except OSError as error:
                    log.warning("could not rename %s after reading it in (%s)", old, error)
        if npcs or rumours:
            log.info("store: %d NPC memories and %d rumours read in from the old files into %s",
                     npcs, rumours, self.path.name)
