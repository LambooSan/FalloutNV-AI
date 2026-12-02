"""What each NPC remembers: the lines it heard or said, and the gist of older ones.

Recent lines become the chat history of the NPC's next reply. Lines that fall out of it can be
boiled down by the dialogue model to a sentence or two ("Курьер грозился сжечь салун, но заплатил
50 крышек"), which the NPC keeps for a long time.

With a store (store.py, cache/fnvai.db), memory is kept per world (player character) and per NPC, so it
survives restarts of the companion. Every line carries the game time (GameDaysPassed) it was said at: loading an
earlier save drops what happened after it, as with rumours.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field

from .store import Store

log = logging.getLogger(__name__)

MAX_QUEST_NEWS = 200  # a companion forgets the oldest quest events beyond this


@dataclass
class MemoryConfig:
    keep: bool = True       # remember across restarts and reloads (on disk, per player character)
    summarize: bool = True  # boil lines that fall out of the history down to a gist
    max_gists: int = 10     # oldest gists are forgotten beyond this


@dataclass(frozen=True)
class Heard:
    speaker_ref: int
    speaker: str
    addressee: str
    text: str
    hours: float | None = None  # game hours when it was said


@dataclass
class Gist:
    text: str
    hours: float | None  # game time of the last line it covers


@dataclass(frozen=True)
class QuestNews:
    """Something that happened in one of the player's quests while this NPC travelled with them."""
    key: str          # the quest's form key
    what: str         # "started", "objective" (shown), "done" (objective), "stage", "completed"
    id: int = 0       # the objective or stage
    hours: float | None = None


@dataclass
class _Npc:
    lines: list[Heard] = field(default_factory=list)
    gists: list[Gist] = field(default_factory=list)
    who: dict = field(default_factory=dict)  # {"name", "edid"}: for the settings panel
    quests: list[QuestNews] = field(default_factory=list)  # what a companion saw of the player's quests


def _folder_name(player: str) -> str:
    return re.sub(r"[^\w\-]", "_", player.strip()) or "_"


def merge_world(store: Store, old: str, new: str) -> int:
    """Moves every NPC's memories of world `old` into `new` (both as kept: _folder_name), merging with
    what `new` already holds: lines and gists in game-time order, quest news added. Returns how many NPCs.
    For a world kept under the wrong name: a player name with a space around it, co-op's name for it."""
    if old == new:
        return 0
    moved = 0
    for ref in store.npc_refs(old):
        theirs = _read(store.npc(old, ref) or {})
        mine = _read(store.npc(new, ref) or {})

        def by_time(items):
            return sorted(items, key=lambda x: x.hours if x.hours is not None else float("-inf"))

        merged = _Npc(by_time(mine.lines + theirs.lines), by_time(mine.gists + theirs.gists),
                      {**theirs.who, **mine.who}, list(dict.fromkeys(mine.quests + theirs.quests)))
        store.put_npc(new, ref, _data(merged))
        moved += 1
    store.drop_world(old)
    if moved:
        log.info("memory: %d NPCs' memories of %r moved into %r", moved, old, new)
    return moved


def ago(hours: float) -> str:
    if hours < 1:
        return "less than an hour"
    if hours < 36:
        count = round(hours)
        return f"{count} hour{'s' if count != 1 else ''}"
    count = round(hours / 24)
    return f"{count} day{'s' if count != 1 else ''}"


class Memories:
    def __init__(self, limit: int, store: Store | None = None, config: MemoryConfig | None = None):
        """`limit`: lines kept as history per NPC; `store`: where to keep them (None: in RAM only)."""
        self.limit = max(limit, 1)
        self.config = config or MemoryConfig()
        self._store = store
        self._kept = store if self.config.keep else None
        self._npcs: dict[int, _Npc] = {}
        self.player = ""
        self.hours: float | None = None  # game time of the latest message from the game

    def reconfigure(self, limit: int, config: MemoryConfig) -> None:
        """New settings from a saved config.yaml; what is remembered stays."""
        self.limit = max(limit, 1)
        self.config = config
        self._kept = self._store if config.keep else None

    @property
    def chunk(self) -> int:
        """Lines summarized at a time; history grows to limit + chunk before they are taken out."""
        return max(self.limit // 3, 2) if self.config.summarize else 1

    def _world(self) -> str:
        return _folder_name(self.player)

    def _adopt_old_names(self) -> None:
        """Memories kept before names were trimmed: " Name" was filed as "_Name". Moved over once."""
        if self._store is None:
            return
        world = self._world()
        for old in (f"_{world}", f"{world}_", f"_{world}_"):
            if old in self._store.worlds():
                merge_world(self._store, old, world)

    def use(self, player: str, hours: float | None) -> None:
        """Whose game this is and what time it is; another character has their own memories."""
        player = (player or "").strip()
        if player and player != self.player:
            self._npcs.clear()
            self.player = player
            self._adopt_old_names()
        if hours is not None:
            self.hours = hours

    def _npc(self, ref: int) -> _Npc:
        if ref in self._npcs:
            return self._npcs[ref]
        npc = _Npc()
        if self._kept is not None:
            try:
                raw = self._kept.npc(self._world(), ref)
                npc = _read(raw) if raw is not None else npc
            except (ValueError, TypeError) as error:
                log.warning("memory: could not read %08X of %s (%s); starting afresh", ref, self._world(), error)
        self._npcs[ref] = npc
        return npc

    def _save(self, ref: int) -> None:
        if self._kept is not None:
            self._kept.put_npc(self._world(), ref, _data(self._npc(ref)))

    def note(self, ref: int, name: str | None, edid: str | None) -> None:
        """Who `ref` is; kept with their memories (saved with the next line) for the settings panel."""
        who = {k: v for k, v in (("name", name), ("edid", edid)) if v}
        npc = self._npc(ref)
        if who and {**npc.who, **who} != npc.who:
            npc.who = {**npc.who, **who}

    def add_quest_news(self, ref: int, news: list[QuestNews]) -> None:
        """A companion was there when this happened in the player's quests."""
        if news:
            npc = self._npc(ref)
            npc.quests.extend(news)
            del npc.quests[:-MAX_QUEST_NEWS]
            self._save(ref)

    def quest_news(self, ref: int) -> list[QuestNews]:
        return list(self._npc(ref).quests)

    def lines(self, ref: int) -> list[Heard]:
        return list(self._npc(ref).lines)

    def add(self, ref: int, heard: Heard) -> list[Heard]:
        """Remembers `heard`; returns the oldest lines it pushed out of the history, if any."""
        npc = self._npc(ref)
        npc.lines.append(heard)
        dropped: list[Heard] = []
        if len(npc.lines) >= self.limit + self.chunk:
            dropped, npc.lines = npc.lines[:self.chunk], npc.lines[self.chunk:]
        self._save(ref)
        return dropped

    def add_gist(self, ref: int, text: str, hours: float | None) -> None:
        npc = self._npc(ref)
        npc.gists.append(Gist(text, hours))
        npc.gists.sort(key=lambda g: g.hours if g.hours is not None else -1)
        del npc.gists[:-self.config.max_gists]
        self._save(ref)

    def gists(self, ref: int) -> list[str]:
        """What this NPC remembers from before its recent lines, oldest first, with how long ago."""
        result = []
        for gist in self._npc(ref).gists:
            if gist.hours is not None and self.hours is not None and self.hours - gist.hours >= 1:
                result.append(f"{gist.text} ({ago(self.hours - gist.hours)} ago)")
            else:
                result.append(gist.text)
        return result

    def load_game(self, player: str, hours: float | None) -> None:
        """A save was loaded. Kept on disk: what happened after its moment didn't happen in this timeline.
        In RAM only: everything belongs to the old game."""
        self._npcs.clear()
        self.use(player, hours)
        if self._kept is None or hours is None:
            if self._kept is None:
                log.info("memory: forgotten (not kept between loads)")
            return
        dropped = 0
        for ref in self._kept.npc_refs(self._world()):
            npc = self._npc(ref)
            lines = [h for h in npc.lines if h.hours is None or h.hours <= hours + 0.01]
            gists = [g for g in npc.gists if g.hours is None or g.hours <= hours + 0.01]
            news = [q for q in npc.quests if q.hours is None or q.hours <= hours + 0.01]
            if (len(lines), len(gists), len(news)) != (len(npc.lines), len(npc.gists), len(npc.quests)):
                dropped += len(npc.lines) - len(lines) + len(npc.gists) - len(gists) + len(npc.quests) - len(news)
                npc.lines, npc.gists, npc.quests = lines, gists, news
                self._save(ref)
        if dropped:
            log.info("memory: %d lines and gists from a later game time dropped", dropped)

    # --- the settings panel ---------------------------------------------------------------------
    # These run on the companion's event loop (the panel hands them over), like everything else here.

    def count(self) -> int:
        """NPCs with memories: kept for every player character, or in RAM when they aren't kept."""
        if self._store is not None:
            return self._store.count_npcs()
        return len(self._npcs)

    def wipe(self) -> int:
        """Every NPC forgets everything, for every player character. Returns how many NPCs had memories."""
        removed = self.count()
        self._npcs.clear()
        if self._store is not None:
            self._store.wipe_memory()
        log.info("memory: wiped (%d NPCs)", removed)
        return removed


    def folders(self) -> list[str]:
        """Players with memories kept, the current one first, then the most recently played."""
        current = _folder_name(self.player) if self.player else ""
        names = self._store.worlds() if self._store is not None else []
        if current:
            names = [current] + [n for n in names if n != current]
        return names

    def _is_current(self, folder: str) -> bool:
        return bool(self.player) and folder == _folder_name(self.player)

    def _get(self, folder: str, ref: int) -> _Npc:
        if self._is_current(folder):
            return self._npc(ref)
        raw = self._store.npc(folder, ref) if self._store is not None else None
        return _read(raw) if raw is not None else _Npc()

    def _put(self, folder: str, ref: int, npc: _Npc) -> None:
        if self._is_current(folder):
            self._npcs[ref] = npc
            self._save(ref)
            return
        if self._store is None:
            raise ValueError("memories are not kept on disk")
        self._store.put_npc(folder, ref, _data(npc))

    def known(self, folder: str) -> list[dict]:
        """Every NPC with memories of this player: ref, who they are, how much they remember."""
        refs: set[int] = set(self._store.npc_refs(folder)) if self._store is not None else set()
        if self._is_current(folder):
            refs |= {ref for ref, npc in self._npcs.items() if npc.lines or npc.gists}
        result = []
        for ref in sorted(refs):
            try:
                npc = self._get(folder, ref)
            except (OSError, ValueError, TypeError):
                continue
            name = npc.who.get("name") or next((h.speaker for h in npc.lines if h.speaker_ref == ref and h.speaker), "")
            times = [h.hours for h in npc.lines if h.hours is not None] + [g.hours for g in npc.gists if g.hours is not None]
            result.append({"ref": ref, "name": name, "edid": npc.who.get("edid", ""), "lines": len(npc.lines),
                           "gists": len(npc.gists), "hours": max(times) if times else None})
        return result

    def record(self, folder: str, ref: int) -> dict:
        npc = self._get(folder, ref)
        return {"lines": [asdict(h) for h in npc.lines], "gists": [asdict(g) for g in npc.gists], "who": npc.who,
                "now": self.hours if self._is_current(folder) else None}

    def forget(self, folder: str, ref: int, lines: list[int] = (), gists: list[int] = ()) -> None:
        """Takes out the lines and gists at these positions."""
        npc = self._get(folder, ref)
        drop_lines, drop_gists = set(lines), set(gists)
        npc.lines = [h for i, h in enumerate(npc.lines) if i not in drop_lines]
        npc.gists = [g for i, g in enumerate(npc.gists) if i not in drop_gists]
        self._put(folder, ref, npc)

    def write_gist(self, folder: str, ref: int, text: str, position: int | None = None) -> None:
        """A memory written by hand: a new gist (at the latest game time known), or `position` reworded."""
        text = text.strip()
        if not text:
            raise ValueError("empty memory")
        npc = self._get(folder, ref)
        if position is not None:
            npc.gists[position] = Gist(text, npc.gists[position].hours)
        else:
            times = [h.hours for h in npc.lines if h.hours is not None] + [g.hours for g in npc.gists if g.hours is not None]
            hours = self.hours if self._is_current(folder) and self.hours is not None else max(times, default=None)
            npc.gists.append(Gist(text, hours))
            npc.gists.sort(key=lambda g: g.hours if g.hours is not None else -1)
        self._put(folder, ref, npc)


def _read(raw: dict) -> _Npc:
    return _Npc([Heard(**h) for h in raw.get("lines", [])], [Gist(**g) for g in raw.get("gists", [])],
                dict(raw.get("who") or {}), [QuestNews(**q) for q in raw.get("quests", [])])


def _data(npc: _Npc) -> dict:
    data = {"lines": [asdict(h) for h in npc.lines], "gists": [asdict(g) for g in npc.gists]}
    if npc.who:
        data["who"] = npc.who
    if npc.quests:
        data["quests"] = [asdict(q) for q in npc.quests]
    return data
