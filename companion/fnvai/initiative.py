"""NPCs who speak to the player first.

While nobody talks, the plugin sends a look around every few seconds (who is near, the player,
bodies). Plain rules pick at most one NPC with something to say: a killing just now, a drawn gun,
news about the player, an old acquaintance back after a long time, a first meeting. The dialogue
model then has the last word: the NPC may still choose to stay quiet.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import condition
from .memory import ago


@dataclass
class InitiativeConfig:
    enabled: bool = True
    radius: int = 500               # NPCs this close who see the player may speak up (1000 is about 14 m)
    cooldown_seconds: int = 90      # between any two NPCs speaking up
    npc_cooldown_minutes: int = 15  # the same NPC speaks up at most this often
    quiet_seconds: int = 20         # not while a conversation goes on: this long after the last line
    return_hours: int = 24          # an acquaintance greets the player back after this many game hours apart
    strangers: bool = False         # NPCs without a lore bio greet the player on first meeting too


# Most pressing first.
DEATH, WEAPON, AILING, HURT, TIRED, RUMOR, RETURN, MEETING = range(8)
# A companion speaking up about this may act on it too, but only in its own way: worried about the player,
# they patch them up; hurt, they patch themselves up or sit down; tired, they sit down or turn in.
ACTING = {AILING: {"treat"}, HURT: {"treat", "stay"}, TIRED: {"stay", "sleep", "campfire"}}


@dataclass
class Opening:
    npc: dict
    reason: str  # for the prompt: why this NPC speaks up now
    kind: int
    rumor: str = ""
    ailments: list[condition.Issue] = field(default_factory=list)  # what about the player they bring up


@dataclass
class Acquaintance:
    """What an NPC knows of the player: whether they met, when they last heard them (game hours)."""
    met: bool = False
    last_hours: float | None = None


@dataclass
class Initiative:
    config: InitiativeConfig = field(default_factory=InitiativeConfig)
    _last_any: float = float("-inf")                            # when someone last spoke up
    _last_npc: dict[int, float] = field(default_factory=dict)   # ref -> when they last spoke up
    _raised: set[tuple[int, str]] = field(default_factory=set)  # (ref, rumour) already brought up
    _warned: set[int] = field(default_factory=set)              # refs that remarked on the drawn weapon
    # (ref, ailment) -> how bad it was when that companion brought it up: again only once it gets worse,
    # or after it went away and came back.
    _tended: dict[tuple[int, str], int] = field(default_factory=dict)

    def forget_all(self) -> None:
        self._last_npc.clear()
        self._raised.clear()
        self._warned.clear()
        self._tended.clear()
        self._last_any = float("-inf")

    def ready(self, now: float, last_line: float) -> bool:
        config = self.config
        return (config.enabled and now - self._last_any >= config.cooldown_seconds
                and now - last_line >= config.quiet_seconds)

    def choose(self, message: dict, now: float, can_talk, acquaintance, rumors, has_bio,
               deaths: list[str] | None = None) -> Opening | None:
        """Who speaks up, and why; None if nobody. `acquaintance(npc)` -> Acquaintance,
        `rumors(npc)` -> what they heard about the player, `has_bio(npc)` -> written up in the lore,
        `deaths`: names of people just found killed here."""
        config = self.config
        player = message.get("player") or {}
        name = player.get("name") or "the Courier"
        nearby = [a for a in message.get("nearby") or [] if a.get("ref_id")]
        if not player.get("weapon_out"):
            self._warned.clear()  # holstered: drawing it again is news again
        ailing = condition.issues(player)
        clock = player.get("clock")
        # How bad each thing a companion here might bring up is now: the player's state, their own.
        current: dict[tuple[int, str], int] = {}
        for npc in nearby:
            if condition.travels_with_player(npc):
                for issue in ailing + condition.own_issues(npc, clock):
                    current[(npc["ref_id"], issue.key)] = issue.level
        present = {a["ref_id"] for a in nearby}
        for seen in [k for k in self._tended if k[0] in present and current.get(k, 0) < self._tended[k]]:
            # Healed, rested or better: a relapse is worth a word again.
            if seen not in current:
                del self._tended[seen]
            else:
                self._tended[seen] = current[seen]
        if any(a.get("in_combat") or a.get("fighting_player") for a in nearby):
            return None  # a fight is no time for small talk
        cooldown = config.npc_cooldown_minutes * 60
        hours = player.get("game_hours")

        best: tuple[int, int, Opening] | None = None
        for npc in nearby:
            ref = npc["ref_id"]
            if (npc.get("distance", 1e9) > config.radius or not npc.get("sees_player")
                    or now - self._last_npc.get(ref, float("-inf")) < cooldown or not can_talk(npc)
                    or npc.get("sleeping")):
                continue
            opening = self._reason(npc, name, player, hours, acquaintance, rumors, has_bio, deaths or [], ailing,
                                   clock)
            if opening is not None:
                key = (opening.kind, npc.get("distance", 0))
                if best is None or key < best[:2]:
                    best = (*key, opening)
        if best is None:
            return None
        opening = best[2]
        ref = opening.npc["ref_id"]
        self._last_any = self._last_npc[ref] = now  # also if they choose to stay quiet: ask again later
        if opening.kind == WEAPON:
            self._warned.add(ref)
        if opening.rumor:
            self._raised.add((ref, opening.rumor))
        for issue in opening.ailments:
            self._tended[(ref, issue.key)] = issue.level
        return opening

    def _reason(self, npc: dict, name: str, player: dict, hours: float | None, acquaintance, rumors, has_bio,
                deaths: list[str], ailing: list[condition.Issue] | None = None,
                clock: float | None = None) -> Opening | None:
        ref = npc["ref_id"]
        if deaths:
            return Opening(npc, f"{', '.join(deaths)} lies dead here, killed just now.", DEATH)
        if player.get("weapon_out") and player.get("weapon") and ref not in self._warned:
            return Opening(npc, f"{name} has come up close to you with a {player['weapon']} drawn.", WEAPON)
        if condition.travels_with_player(npc):
            worse = [i for i in ailing or [] if i.level >= 2 and i.level > self._tended.get((ref, i.key), 0)]
            if worse:
                return Opening(npc, f"You travel with {name}, and you notice that {name} "
                                    + "; ".join(i.text for i in worse) + ". Speak to them about it the way you "
                                    "would: worry, scold, joke, push them to rest or eat. If something in your "
                                    "pack would help, use it on them or offer it.", AILING, ailments=worse)
            mine = [i for i in condition.own_issues(npc, clock)
                    if i.level >= 2 and i.level > self._tended.get((ref, i.key), 0)]
            hurt = [i for i in mine if i.key == "self:health"]
            if hurt:
                return Opening(npc, f"You travel with {name}, and {hurt[0].text}. Tell {name}, your own way: ask "
                                    "for a rest stop to patch yourself up, or insist on one if it is bad, or grit "
                                    "your teeth. If you carry something that helps, you may use it on yourself "
                                    "now.", HURT, ailments=hurt)
            if mine:
                return Opening(npc, f"You travel with {name}, and {mine[0].text}. Say so your own way: suggest "
                                    "making camp (a campfire to rest by) or turning in for the night, or grumble about it.", TIRED,
                               ailments=mine)
        fresh = [r for r in rumors(npc) if (ref, r) not in self._raised]
        if fresh:
            return Opening(npc, f"You have heard this about {name}: {fresh[-1]}", RUMOR, rumor=fresh[-1])
        known = acquaintance(npc)
        if known.met:
            if (hours is not None and known.last_hours is not None
                    and hours - known.last_hours >= self.config.return_hours):
                return Opening(npc, f"You last saw {name} {ago(hours - known.last_hours)} ago, "
                                    f"and here they are again.", RETURN)
            return None
        if self.config.strangers or has_bio(npc):
            return Opening(npc, f"{name}, someone you have never spoken with, has come up close to you.", MEETING)
        return None
