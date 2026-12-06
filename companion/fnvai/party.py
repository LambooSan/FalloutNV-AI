"""Several players in one world (New Vegas Co-op): who hears an NPC, and who gets to talk to them.

Each connected game is a session (server.GameSession). Sessions share a world when New Vegas Co-op
says they are in the same session, the same host; two separate single-player games on one companion
never do, even if the same NPCs have the same ids in both.

In a shared world:
- an NPC's reply reaches every player who has that NPC nearby, as subtitles and voice at the NPC in
  their own game (`Chorus`: the voice is made once and sent to each);
- an NPC talks with one player at a time (`Floor`): another player's line waits its turn, or is told
  the NPC is busy if the wait drags on;
- an NPC who just spoke doesn't open a new conversation in another player's game right away.

NPCs are known by the host's reference id: a friend's game reports its local copy's id with the host's
one as "host_ref" (the co-op API), and ids from the game's files are the same everywhere.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Hashable

SEEN_SECONDS = 15.0     # an NPC reported near a player this recently is still near them
QUIET_SECONDS = 60.0    # an NPC who just spoke doesn't speak up first in another player's game for this long
# A line waits this long for the NPC to be done with another player: their reply, its voice and what they
# do, which a local model may take a while over.
BUSY_SECONDS = 60.0


def host_ref(actor: dict) -> int | None:
    """The NPC's id in the host's game (the same for every player in a co-op session)."""
    ref = actor.get("host_ref") or actor.get("ref_id")
    return ref if isinstance(ref, int) and ref else None


def world_of(coop: dict) -> str | None:
    """The co-op session a game is in, named by its host; None outside one (or without the co-op API)."""
    if not coop.get("api") or coop.get("role") not in ("host", "friend"):
        return None
    host = next((p.get("name") for p in coop.get("players") or [] if p.get("id") == 0), None)
    return f"coop:{host}" if host else None


class Nearby:
    """NPCs one game reported near its player lately: host id -> (this game's id, distance, when)."""

    def __init__(self):
        self._seen: dict[int, tuple[int, float, float]] = {}
        self._hosts: dict[int, int] = {}  # this game's id -> the host's

    def note(self, message: dict, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        npc = message.get("npc")
        for actor in ([npc] if isinstance(npc, dict) else []) + list(message.get("nearby") or []):
            if not isinstance(actor, dict) or not actor.get("ref_id"):
                continue
            ref = host_ref(actor)
            distance = actor.get("distance")
            # The crosshair target comes without a distance: it's close enough to be looked at.
            self._seen[ref] = (actor["ref_id"], float(distance) if isinstance(distance, (int, float)) else 0.0, now)
            self._hosts[actor["ref_id"]] = ref

    def host_of(self, local: int) -> int | None:
        """The host's id for an actor this game reported (None: never seen here)."""
        return self._hosts.get(local)

    def local(self, ref: int, within: float, now: float | None = None) -> int | None:
        """This game's id for the host's NPC `ref`, if its player is within `within` of them lately."""
        now = time.monotonic() if now is None else now
        seen = self._seen.get(ref)
        if seen is None or now - seen[2] > SEEN_SECONDS or seen[1] > within:
            return None
        return seen[0]

    def forget(self) -> None:
        self._seen.clear()
        self._hosts.clear()


class Floor:
    """Who an NPC is talking with right now, across every game connected; one at a time."""

    def __init__(self):
        self._locks: dict[Hashable, asyncio.Lock] = {}
        self._holders: dict[Hashable, str] = {}
        self._spoke: dict[Hashable, float] = {}

    def lock(self, key: Hashable) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    def holder(self, key: Hashable) -> str | None:
        """The player the NPC is talking with, while they are."""
        return self._holders.get(key) if self.lock(key).locked() else None

    async def take(self, key: Hashable, player: str, wait: float = BUSY_SECONDS) -> bool:
        """Waits for the NPC to be free (at most `wait` seconds); False if they still aren't."""
        try:
            await asyncio.wait_for(self.lock(key).acquire(), wait)
        except asyncio.TimeoutError:
            return False
        self._holders[key] = player
        return True

    async def take_now(self, key: Hashable, player: str) -> bool:
        """The NPC if free this moment (an NPC speaking up first doesn't queue)."""
        lock = self.lock(key)
        if lock.locked():
            return False
        await lock.acquire()  # free: acquired at once, without giving way to another task
        self._holders[key] = player
        return True

    def give_back(self, key: Hashable) -> None:
        self._holders.pop(key, None)
        self._spoke[key] = time.monotonic()
        lock = self.lock(key)
        if lock.locked():
            lock.release()

    def spoke_lately(self, key: Hashable, seconds: float = QUIET_SECONDS) -> bool:
        spoke = self._spoke.get(key)
        return spoke is not None and time.monotonic() - spoke < seconds


class Chorus:
    """One NPC's voice played in several games: the speaker's own (`lead`, which decides when it's cut
    short) and every other player near the NPC, each at their own copy of them. Clips are made once."""

    def __init__(self, lead, others: list[tuple[object, int]]):
        """`others`: (where that game's voices play, the NPC's id in that game)."""
        self._lead = lead
        # Each listener's own generation now: one who starts talking cuts the NPC short in their game only.
        self._others = [(player, ref, player.generation) for player, ref in others]
        self.in_game = getattr(lead, "in_game", False)

    @property
    def generation(self) -> int:
        return self._lead.generation

    def play(self, audio, generation: int, on_start=None, ref_id: int | None = None) -> None:
        self._lead.play(audio, generation, on_start, ref_id)
        for player, ref, theirs in self._others:
            player.play(audio, theirs, None, ref)

    def stop(self) -> None:
        self._lead.stop()


# --- What an NPC does when a friend asked -------------------------------------------------------------
# The NPC lives in the host's game (where it goes, whom it fights, what it carries); the friend's pack and
# caps in the friend's own. Each step the NPC takes runs where its parts live: a handover is split in two
# halves run one after the other (the plugin's npc_hand/npc_get and player_hand/player_get), the second
# moving exactly what the first did. Trading and the NPC's pack screen stay in the friend's game (co-op
# keeps those screens in step itself), and so do word-of-mouth reputation changes (co-op passes them on).

PLAYER_REF = 0x14
IN_HOSTS_GAME = {"follow", "lead", "stay", "sleep", "campfire", "stop", "rest_up", "attack", "make_peace"}
STEP_SECONDS = 15.0  # a game that doesn't report a step back by then didn't do it


async def run_shared(step: dict, in_hosts_game, in_friends_game, me: int, host_ref_of) -> dict:
    """Runs one of the NPC's steps for a friend: `in_hosts_game(action)` / `in_friends_game(action)` send
    an action to that game's plugin and return its result. `me`: the friend's co-op player id (whom the
    NPC fights or makes peace with); `host_ref_of(ref)`: the host's id for an actor in the friend's game.
    Returns {"ok", "reason"} for the whole step."""
    action = step.get("action")
    item, count, amount = step.get("item"), step.get("count") or 1, step.get("amount") or 0

    async def both(first, second, make_second) -> dict:
        done = await first
        if not done.get("ok"):
            return done
        return await second(make_second(done.get("count") or 0))

    if action in IN_HOSTS_GAME:
        extra = {"around_npc": True}
        if action in ("attack", "make_peace"):
            extra["target_player"] = me
        return await in_hosts_game({**step, **extra})
    if action == "give_item":
        return await both(in_hosts_game({"action": "npc_hand", "item": item, "count": count, "stash": True}),
                          in_friends_game, lambda n: {"action": "player_get", "item": item, "count": n})
    if action == "return_item":
        return await both(in_hosts_game({"action": "npc_hand", "item": item, "count": count,
                                         "lacking": "npc_lacks_return"}),
                          in_friends_game, lambda n: {"action": "player_get", "item": item, "count": n})
    if action == "give_caps":
        return await both(in_hosts_game({"action": "npc_hand", "caps": True, "amount": amount,
                                         "lacking": "npc_has_no_caps"}),
                          in_friends_game, lambda n: {"action": "player_get", "caps": True, "amount": n})
    if action == "take_caps":
        return await both(in_friends_game({"action": "player_hand", "caps": True, "amount": amount}),
                          in_hosts_game, lambda n: {"action": "npc_get", "caps": True, "amount": n})
    if action == "take_item":
        return await both(in_friends_game({"action": "player_hand", "item": item, "count": count}),
                          in_hosts_game, lambda n: {"action": "npc_get", "item": item, "count": n, "equip": True})
    if action == "sell":
        if amount > 0:
            paid = await both(in_friends_game({"action": "player_hand", "caps": True, "amount": amount}),
                              in_hosts_game, lambda n: {"action": "npc_get", "caps": True, "amount": n})
            if not paid.get("ok"):
                return paid
        return await both(in_hosts_game({"action": "npc_hand", "item": item, "count": count, "stash": True}),
                          in_friends_game, lambda n: {"action": "player_get", "item": item, "count": n})
    if action == "consume":
        target = step.get("target")
        if target == PLAYER_REF:  # the friend eats or drinks: in their game, from the NPC's pack if so
            if step.get("from_npc"):
                return await both(in_hosts_game({"action": "npc_hand", "item": item, "count": 1,
                                                 "lacking": "npc_lacks_item"}),
                                  in_friends_game, lambda n: {"action": "player_eat", "item": item, "give": True,
                                                              "silent": True})
            return await in_friends_game({"action": "player_eat", "item": item, "give": bool(step.get("give"))})
        target_there = host_ref_of(target) if target else None
        if target and target_there is None:
            return {"ok": False, "reason": "npc_gone"}
        return await in_hosts_game({**step, "target": target_there, "around_npc": True} if target else
                                   {**step, "around_npc": True})
    return await in_friends_game(step)  # trade, share, vouch / forgive / denounce, and anything new


class Errands:
    """Steps sent to a game's plugin whose results someone waits for, across every connected game."""

    def __init__(self):
        self._waiting: dict[int, asyncio.Future] = {}
        self._next = 0

    async def run(self, session, ref: int, action: dict, timeout: float = STEP_SECONDS) -> dict:
        self._next += 1
        step_id = self._next
        future = asyncio.get_running_loop().create_future()
        self._waiting[step_id] = future
        try:
            await session.send({"type": "npc_actions", "ref_id": ref, "actions": [{**action, "step_id": step_id}]})
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            return {"ok": False, "reason": "timeout"}
        except ConnectionError:
            return {"ok": False, "reason": "failed"}
        finally:
            self._waiting.pop(step_id, None)

    def answer(self, result: dict) -> None:
        future = self._waiting.get(result.get("step_id"))
        if future is not None and not future.done():
            future.set_result(result)


# --- Other players ---------------------------------------------------------------------------------
# In a co-op game the other players' characters are actors too (co-op's stand-ins). The plugin marks them
# ("coop_player": their id). They are people, not NPCs: never a target, a witness, a body or a companion,
# but the NPC knows who of the group is here and calls them by name.

def split_players(message: dict, coop: dict, earshot: float | None = None) -> list[dict]:
    """Takes the other players out of `message`'s actors (nearby, npc) and returns them: [{"id", "name",
    "distance"}], named as co-op names them. The names of those within `earshot` go on the player too, as
    "fellows": who of the group hears the conversation."""
    names = {p.get("id"): p.get("name") for p in coop.get("players") or []}
    here: dict[int, dict] = {}

    def player_of(actor) -> dict | None:
        if not isinstance(actor, dict) or not isinstance(actor.get("coop_player"), int):
            return None
        pid = actor["coop_player"]
        found = here.setdefault(pid, {"id": pid, "name": names.get(pid) or actor.get("name") or f"player {pid}"})
        if isinstance(actor.get("distance"), (int, float)):  # the same one twice (looked at, and nearby): closest
            found["distance"] = min(actor["distance"], found.get("distance", actor["distance"]))
        return found

    nearby = message.get("nearby")
    if isinstance(nearby, list):
        message["nearby"] = [a for a in nearby if player_of(a) is None]
    if player_of(message.get("npc")) is not None:
        message["npc"] = None  # looking at a friend: whoever answers, it's an NPC (the companion picks)
    players = sorted(here.values(), key=lambda p: p.get("distance", 0))
    if players and isinstance(message.get("player"), dict):
        message["player"]["fellows"] = [p["name"] for p in players
                                         if earshot is None or p.get("distance", 0) <= earshot]
    return players
