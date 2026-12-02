"""Word gets around: what the player says and does reaches people who weren't there.

After each exchange the actions model may sum it up as a rumour ("Курьер угрожал Труди, что
сожжёт салун"). A rumour remembers who witnessed it, their factions and where it happened. Members
of the same factions and people in the same place hear of it once enough game time has passed,
and forget it after a while. Time is the game's own clock (GameDaysPassed), so waiting or sleeping
spreads word, and loading an earlier save drops rumours from the future it no longer has.

Rumours are kept per player character (store.py, cache/fnvai.db), so they survive restarts of the
companion; the newest `max_kept` about each player, so the store doesn't grow without end.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field

from .store import Store

log = logging.getLogger(__name__)


@dataclass
class Rumor:
    text: str
    hours: float                                       # game hours when it happened
    witnesses: list[int] = field(default_factory=list)  # ref IDs of who saw or heard it
    factions: list[str] = field(default_factory=list)   # faction keys of the witnesses
    places: list[str] = field(default_factory=list)     # lore region ids and the cell where it happened
    # Only the NPC was there with the player: nobody overheard it, so it gets out only as that NPC's own
    # story, told to their people.
    private: bool = False
    source: str = ""  # that NPC's name
    # Killing where the player was, one rumour per place and day: who died, how many of each. A deed, not
    # talk: it comes first in what NPCs have heard, and a big one reaches the whole Mojave.
    dead: dict[str, int] = field(default_factory=dict)
    place: str = ""  # where it happened, as the game names it
    # Word needs a mouth: game hours when the last witness died (or when it happened, if nobody saw it).
    # What they had no time to tell goes no further.
    silenced: float | None = None
    # The NPC who alone knows it promised the player to keep quiet (quiet: and keeps their word; late: but
    # will blab anyway, only later).
    quiet: bool = False
    late: bool = False

    @property
    def deed(self) -> bool:
        return bool(self.dead)


@dataclass
class RumorsConfig:
    enabled: bool = True
    spread_hours: float = 2.0  # game hours before word reaches the witnesses' factions and the area
    private_spread_hours: float = 12.0  # ...and before one NPC's own story of a talk nobody saw reaches their people
    forget_days: float = 7.0   # game days after which a rumour is old news
    max_known: int = 4         # newest rumours an NPC brings to a conversation
    deed_kills: int = 3        # killing this many in one place is news across the whole Mojave...
    deed_hours: float = 24.0   # ...after this many game hours
    # Rumours kept about each player, the newest; older ones are forgotten for good. Far more than NPCs
    # ever bring up (max_known, forget_days): what's beyond only matters after loading a much older save.
    max_kept: int = 300


def faction_keys(actor: dict) -> list[str]:
    keys = []
    for faction in actor.get("factions") or []:
        key = faction.get("key") or {}
        if key.get("mod") and key.get("id") is not None:
            keys.append(f"{key['mod'].lower()}:{key['id']}")
    return keys


def places(actor: dict, regions: list[str]) -> list[str]:
    cell = (actor.get("location") or {}).get("cell_key") or {}
    here = [f"cell:{cell['mod'].lower()}:{cell['id']}"] if cell.get("mod") else []
    return list(regions) + here


_RETOLD_HOURS = 6.0   # a rumour this recent, among the same people, saying much the same, is the same one
_RETOLD_OVERLAP = 0.3  # share of words in common; the model rephrases the same talk freely


def _words(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"\w+", text.lower()) if len(w) >= 4}


def _retold(old: Rumor, new: Rumor) -> bool:
    if not 0 <= new.hours - old.hours <= _RETOLD_HOURS or not set(old.witnesses) & set(new.witnesses):
        return False
    a, b = _words(old.text), _words(new.text)
    return bool(a and b) and len(a & b) / len(a | b) >= _RETOLD_OVERLAP


_KILLED = " was killed."  # how kills were kept one by one, before they were added up per place
_FIGHT_HOURS = 24.0        # kills in one place within this long are one fight


def _read(raw: dict) -> Rumor:
    """A kept rumour. Ones written before talks in private were told apart: a single witness who wasn't
    a death means only that NPC was there."""
    if "private" not in raw and len(raw.get("witnesses") or []) == 1 and not raw.get("text", "").endswith(_KILLED):
        raw = {**raw, "private": True, "places": []}
    if not raw.get("dead") and raw.get("text", "").endswith(_KILLED):
        raw = {**raw, "dead": {raw["text"][:-len(_KILLED)]: 1}}
    return Rumor(**raw)


def _where(rumor: Rumor) -> str:
    """The place a fight is filed under: the lore region if there is one, else the cell."""
    regions = [p for p in rumor.places if not p.startswith("cell:")]
    return regions[0] if regions else (rumor.places[0] if rumor.places else "")


def _deed_text(player: str, rumor: Rumor) -> str:
    at = f" at {rumor.place}" if rumor.place else ""
    total = sum(rumor.dead.values())
    if total == 1:
        return f"{next(iter(rumor.dead))} was killed{at}, where {player} was."
    listing = ", ".join(f"{name} x{count}" if count > 1 else name for name, count in rumor.dead.items())
    return f"{player} was in a fight{at} that left {total} dead: {listing}."


def _found_text(rumor: Rumor) -> str:
    """A fight nobody lived to tell about: the bodies are found, not who did it."""
    at = f" at {rumor.place}" if rumor.place else " around here"
    total = sum(rumor.dead.values())
    listing = ", ".join(f"{name} x{count}" if count > 1 else name for name, count in rumor.dead.items())
    return f"{total} {'person was' if total == 1 else 'people were'} found dead{at} ({listing}). Nobody saw who did it."


def _told(rumor: Rumor, hours: float) -> bool:
    """Whether a witness is alive to tell it, or lived long enough (`hours`) to tell before they died."""
    if rumor.witnesses:
        return True
    return rumor.silenced is not None and rumor.silenced - rumor.hours >= hours


def _add_up(player: str, items: list[Rumor]) -> list[Rumor]:
    """Kills in the same place within a day become one rumour of that fight."""
    merged: list[Rumor] = []
    for rumor in items:
        if not rumor.deed:
            merged.append(rumor)
            continue
        fight = next((m for m in reversed(merged) if m.deed and _where(m) == _where(rumor)
                      and 0 <= rumor.hours - m.hours <= _FIGHT_HOURS), None)
        if fight is None:
            rumor = Rumor(**{**asdict(rumor), "dead": dict(rumor.dead)})
            rumor.text = _deed_text(player, rumor)
            merged.append(rumor)
            continue
        for name, count in rumor.dead.items():
            fight.dead[name] = fight.dead.get(name, 0) + count
        fight.witnesses = list(dict.fromkeys(fight.witnesses + rumor.witnesses))
        if fight.witnesses:
            fight.silenced = None
        fight.factions = sorted(set(fight.factions) | set(rumor.factions))
        fight.places = list(dict.fromkeys(fight.places + rumor.places))
        fight.place = fight.place or rumor.place
        fight.text = _deed_text(player, fight)
    return merged


def game_hours(player: dict | None) -> float | None:
    value = (player or {}).get("game_hours")
    return float(value) if isinstance(value, (int, float)) else None


class Rumors:
    def __init__(self, store: Store | None, config: RumorsConfig | None = None):
        """`store`: where they are kept (None: in RAM only)."""
        self._store = store
        self.config = config or RumorsConfig()
        self._all: dict[str, list[Rumor]] = {}  # player name -> rumours about them
        kept = store.rumors() if store is not None else {}
        for player, items in kept.items():
            name = player.strip()  # kept before names were trimmed: " Name" and "Name" are one player
            try:
                read = [_read(r) for r in items]
            except (ValueError, TypeError, KeyError) as error:
                log.warning("rumours: could not read those about %s (%s); starting afresh", player, error)
                continue
            mine = self._all.get(name, [])
            self._all[name] = _add_up(name, sorted(mine + read, key=lambda r: r.hours))
        for player in [p for p in kept if p != p.strip()]:
            log.info("rumours about %r now under %r", player, player.strip())
            store.put_rumors(player, [])
            self._save(player.strip())

    def _save(self, *players: str) -> None:
        """Keeps what changed: the rumours about `players`, the newest max_kept of each."""
        for player in players:
            items = self._all.get(player) or []
            if len(items) > self.config.max_kept > 0:
                del items[:-self.config.max_kept]
            if self._store is not None:
                self._store.put_rumors(player, [asdict(r) for r in items])

    def add(self, player: str, text: str, hours: float, witnesses: list[dict], regions: list[str],
            public: bool = False, secret: str = "none") -> None:
        """`witnesses`: the actors who heard it, the NPC talked to first; `regions`: lore regions of the one
        who said it. `public`: out in the open whoever saw it (a body in the street), not one NPC's word.
        `secret`: that NPC promised to keep quiet ("kept"), or promised but will talk anyway ("leaked")."""
        if not self.config.enabled or not text.strip():
            return
        present = [w for w in witnesses if w.get("ref_id")]
        private = len(present) == 1 and not public
        kept = secret in ("kept", "kept_all")
        # Who will tell it: a promise binds the one who made it, not whoever else overheard.
        tellers = witnesses[1:] if kept and not private else witnesses
        rumor = Rumor(
            text=text.strip(),
            hours=hours,
            witnesses=[w["ref_id"] for w in present],
            factions=sorted({key for w in tellers for key in faction_keys(w)}),
            # nobody around overheard a private talk: the area learns nothing from it
            places=[] if private else list(dict.fromkeys(p for w in witnesses[:1] for p in places(w, regions))),
            private=private,
            source=(present[0].get("name") or "") if private else "",
            quiet=kept and private,
            late=secret == "leaked",
        )
        items = self._all.setdefault(player, [])
        same = next((i for i, r in enumerate(items) if _retold(r, rumor)), None)
        if same is not None:
            # The same talk going on: its latest telling replaces the last, rather than piling up
            # six versions of "Boone and the courier talked about his wife".
            rumor.hours = items[same].hours  # it spreads from when it first happened
            items[same] = rumor
        else:
            items.append(rumor)
        promise = {"kept": "promised to keep it quiet; ", "kept_all": "promised to keep it quiet; ",
                   "leaked": "promised silence but will talk; "}.get(secret, "")
        log.info("rumour about %s: %s (%s%s%sfactions %d, places %s)", player, rumor.text,
                 "retold; " if same is not None else "", f"only {rumor.source} was there; " if private else "",
                 promise, len(rumor.factions), ", ".join(rumor.places) or "none")
        self._save(player)

    def add_death(self, player: str, name: str, hours: float, witnesses: list[dict], regions: list[str],
                  place: str = "", at: dict | None = None) -> None:
        """Someone was found killed where the player is: added to the fight going on in that place.
        `witnesses`: who saw it and could tell (not the player's party); `at`: an actor standing there, for
        where it was if nobody did."""
        if not self.config.enabled:
            return
        present = [w for w in witnesses if w.get("ref_id")]
        here = at or (present[0] if present else {})
        rumor = Rumor(text="", hours=hours, witnesses=[w["ref_id"] for w in present],
                      factions=sorted({key for w in witnesses for key in faction_keys(w)}),
                      places=list(dict.fromkeys(places(here, regions))),
                      dead={name: 1}, place=place, silenced=None if present else hours)
        items = self._all.setdefault(player, [])
        items[:] = _add_up(player, items + [rumor])
        fight = next(r for r in reversed(items) if r.deed and _where(r) == _where(rumor))
        log.info("rumour about %s: %s (factions %d, places %s)", player, fight.text, len(fight.factions),
                 ", ".join(fight.places) or "none")
        self._save(player)

    def hush(self, player: str, ref: int, hours: float, within: float | None = None) -> int:
        """The NPC `ref` promised `player` to keep quiet: what only they know and haven't told yet stays
        with them. `within`: only what happened in the last that many game hours (this conversation);
        None: everything between them. Returns how many rumours that was."""
        hushed = 0
        for rumor in self._all.get(player) or []:
            if (rumor.private and not rumor.quiet and not rumor.deed and rumor.witnesses == [ref]
                    and hours - rumor.hours < self._private_delay(rumor)
                    and (within is None or hours - rumor.hours <= within)):
                rumor.quiet, rumor.late = True, False
                hushed += 1
        if hushed:
            log.info("rumours: %d about %s will stay untold (a promise of silence)", hushed, player)
            self._save(player)
        return hushed

    def _private_delay(self, rumor: Rumor) -> float:
        """Game hours before one NPC's own story reaches their people: twice as long when they promised not to."""
        return self.config.private_spread_hours * (2 if rumor.late else 1)

    def witness_died(self, ref: int, hours: float) -> None:
        """A witness is dead: they tell nobody anything from now on."""
        changed = []
        for player, items in self._all.items():
            for rumor in items:
                if ref in rumor.witnesses:
                    rumor.witnesses.remove(ref)
                    changed.append(player)
                    if not rumor.witnesses:
                        rumor.silenced = hours
                        log.info("rumours: the last witness of %r is dead", rumor.text)
        self._save(*dict.fromkeys(changed))

    def revived(self, player: str, name: str) -> None:
        """`name` got back up (essential, or only knocked out): not one of the dead after all."""
        for rumor in reversed(self._all.get(player) or []):
            if rumor.dead.get(name):
                rumor.dead[name] -= 1
                if not rumor.dead[name]:
                    del rumor.dead[name]
                if rumor.dead:
                    rumor.text = _deed_text(player, rumor)
                else:
                    self._all[player].remove(rumor)
                self._save(player)
                return

    def count(self) -> int:
        return sum(len(items) for items in self._all.values())

    def wipe(self) -> int:
        """Nobody has heard anything about anyone. Returns how many rumours there were."""
        removed = self.count()
        self._all = {}
        if self._store is not None:
            self._store.wipe_rumors()
        log.info("rumours: wiped (%d)", removed)
        return removed

    def rewind(self, player: str, hours: float) -> None:
        """A save was loaded: what happened after its moment didn't happen in this timeline."""
        items = self._all.get(player) or []
        kept = [r for r in items if r.hours <= hours + 0.01]
        if len(kept) != len(items):
            log.info("rumours: %d from a later game time dropped", len(items) - len(kept))
            self._all[player] = kept
            self._save(player)

    def known_by(self, npc: dict, player: str, hours: float | None, regions: list[str]) -> list[str]:
        """What `npc` has heard about `player` by now, oldest first."""
        if not self.config.enabled or hours is None:
            return []
        mine, here = set(faction_keys(npc)), set(places(npc, regions))
        known, deeds = [], []
        for rumor in self._all.get(player) or []:
            age = hours - rumor.hours
            if age < 0 or age > self.config.forget_days * 24:
                continue
            if npc.get("ref_id") in rumor.witnesses:
                # They were there: they remember the talk itself (memory.py), not a stranger's one-line
                # retelling of it in the third person ("Сэмми Уизерс умолял...", told to Сэмми herself).
                continue
            if rumor.private:
                if rumor.quiet:
                    continue  # they gave their word and keep it
                if (age >= self._private_delay(rumor) and mine & set(rumor.factions)
                        and _told(rumor, self._private_delay(rumor))):
                    teller = rumor.source or "the one it happened to"
                    known.append(f"{rumor.text} (so {teller} tells it; nobody else was there)")
            elif not _told(rumor, self.config.spread_hours):
                # Nobody lived to tell it. Bodies are found in time by the people of the place, not who did it.
                if rumor.deed and age >= self.config.deed_hours and here & set(rumor.places):
                    deeds.append(_found_text(rumor))
            elif age >= self.config.spread_hours and (mine & set(rumor.factions) or here & set(rumor.places)):
                (deeds if rumor.deed else known).append(rumor.text)
            elif rumor.deed and age >= self.config.deed_hours and sum(rumor.dead.values()) >= self.config.deed_kills:
                deeds.append(rumor.text)  # a massacre is talked about everywhere
        # What the player did outweighs how they talked to someone: deeds first, talk in what room is left.
        most = self.config.max_known
        deeds = deeds[-max(most // 2, 1):] if known else deeds[-most:]
        return deeds + (known[-(most - len(deeds)):] if most > len(deeds) else [])
