"""What an NPC does when a co-op friend asked: each part runs in the game where it lives."""

import asyncio
import json
import socket

from fnvai import PROTOCOL_VERSION
from fnvai.config import Config
from fnvai.dialogue import Dialogue
from fnvai.llm import MockModel
from fnvai.party import PLAYER_REF, run_shared
from fnvai.runtime import Runtime
from fnvai.server import serve

STIMPAK = {"mod": "falloutnv.esm", "id": 0x15169}
FRIEND_ID = 1


class Games:
    """The host's and the friend's plugins as `run_shared` sees them: what each was asked, in order."""

    def __init__(self, host_results=None, friend_results=None):
        self.calls: list[tuple[str, dict]] = []
        self._results = {"host": list(host_results or []), "friend": list(friend_results or [])}

    async def _run(self, where: str, action: dict) -> dict:
        self.calls.append((where, action))
        planned = self._results[where]
        return planned.pop(0) if planned else {"ok": True, "count": action.get("count") or action.get("amount") or 1}

    def host(self, action):
        return self._run("host", action)

    def friend(self, action):
        return self._run("friend", action)

    async def step(self, action: dict, host_of=lambda ref: {0xFF000777: 0xFF000123}.get(ref)) -> dict:
        return await run_shared(action, self.host, self.friend, FRIEND_ID, host_of)

    def where(self) -> list[tuple[str, str]]:
        return [(where, action["action"]) for where, action in self.calls]


async def test_what_the_npc_does_runs_in_the_hosts_game_and_turns_on_the_friend():
    games = Games()
    await games.step({"action": "follow"})
    await games.step({"action": "attack"})
    await games.step({"action": "make_peace"})
    assert games.where() == [("host", "follow"), ("host", "attack"), ("host", "make_peace")]
    attack, peace = games.calls[1][1], games.calls[2][1]
    assert attack["target_player"] == FRIEND_ID and peace["target_player"] == FRIEND_ID  # the friend, not the host
    assert all(action["around_npc"] for _, action in games.calls)  # the scene is where the NPC is


async def test_trading_and_word_of_mouth_stay_in_the_friends_game():
    games = Games()
    for action in ("trade", "share", "vouch", "denounce"):
        await games.step({"action": action})
    assert {where for where, _ in games.calls} == {"friend"}


async def test_a_gift_leaves_the_npc_in_the_hosts_game_and_reaches_the_friends_pack():
    games = Games(host_results=[{"ok": True, "count": 2}])
    result = await games.step({"action": "give_item", "item": STIMPAK, "count": 2})
    assert result["ok"] and games.where() == [("host", "npc_hand"), ("friend", "player_get")]
    assert games.calls[0][1]["stash"] and games.calls[1][1]["count"] == 2


async def test_only_what_the_npc_had_comes_back():
    games = Games(host_results=[{"ok": True, "count": 1}])  # asked for 3, they had 1
    await games.step({"action": "return_item", "item": STIMPAK, "count": 3})
    assert games.calls[1][1] == {"action": "player_get", "item": STIMPAK, "count": 1}


async def test_what_the_friend_hands_over_is_what_the_npc_gets():
    games = Games(friend_results=[{"ok": True, "count": 1}])  # they had one spare
    await games.step({"action": "take_item", "item": STIMPAK, "count": 2})
    assert games.where() == [("friend", "player_hand"), ("host", "npc_get")]
    assert games.calls[1][1]["count"] == 1 and games.calls[1][1]["equip"]


async def test_a_half_that_fails_stops_the_deal_with_its_reason():
    games = Games(friend_results=[{"ok": False, "reason": "player_lacks_caps"}])
    result = await games.step({"action": "sell", "item": STIMPAK, "count": 1, "amount": 75})
    assert result == {"ok": False, "reason": "player_lacks_caps"}
    assert games.where() == [("friend", "player_hand")]  # the NPC gave nothing


async def test_a_sale_is_paid_for_then_handed_over():
    games = Games()
    assert (await games.step({"action": "sell", "item": STIMPAK, "count": 1, "amount": 75}))["ok"]
    assert games.where() == [("friend", "player_hand"), ("host", "npc_get"), ("host", "npc_hand"), ("friend", "player_get")]
    assert games.calls[0][1] == {"action": "player_hand", "caps": True, "amount": 75}


async def test_patching_up_the_friend_from_the_npcs_pack_and_another_npc_in_the_hosts_game():
    games = Games()
    await games.step({"action": "consume", "target": PLAYER_REF, "item": STIMPAK, "from_npc": True})
    assert games.where() == [("host", "npc_hand"), ("friend", "player_eat")]
    games = Games()
    await games.step({"action": "consume", "target": 0xFF000777, "item": STIMPAK, "from_npc": True})
    assert games.where() == [("host", "consume")] and games.calls[0][1]["target"] == 0xFF000123
    unknown = await Games().step({"action": "consume", "target": 0x1234, "item": STIMPAK, "from_npc": True})
    assert unknown == {"ok": False, "reason": "npc_gone"}


# --- across two connected games -------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Plugin:
    """A game's plugin: runs the NPC actions it is sent and reports each, as FNVAI.dll does."""

    def __init__(self, reader, writer, have: int = 5):
        self.reader, self.writer, self.have, self.done = reader, writer, have, []

    @classmethod
    async def connect(cls, port: int, coop: dict, **kwargs) -> "Plugin":
        for _ in range(50):
            try:
                plugin = cls(*await asyncio.open_connection("127.0.0.1", port), **kwargs)
                break
            except OSError:
                await asyncio.sleep(0.05)
        plugin.send({"type": "hello", "protocol": PROTOCOL_VERSION, "language_probe": {"caps_name": "Бутылочная крышка"}})
        plugin.send({"type": "coop", "state": coop})
        plugin.task = asyncio.create_task(plugin._run())
        return plugin

    def send(self, message: dict) -> None:
        self.writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))

    async def _run(self) -> None:
        while line := await self.reader.readline():
            message = json.loads(line)
            if message.get("type") != "npc_actions":
                continue
            for action in message["actions"]:
                self.done.append({**action, "ref_id": message["ref_id"]})
                count = action.get("count") or action.get("amount") or 1
                if action["action"] == "npc_hand":
                    count = min(count, self.have)
                self.send({"type": "action_result", "ref_id": message["ref_id"], "action": action["action"],
                           "ok": True, "reason": "", "count": count, **({"step_id": action["step_id"]}
                                                                        if "step_id" in action else {})})
            await self.writer.drain()


def _coop(role: str, me: int) -> dict:
    return {"loaded": True, "api": True, "role": role, "me": me,
            "players": [{"id": 0, "name": "Курьер"}, {"id": 1, "name": "Друг"}]}


async def test_a_friends_deal_runs_half_in_each_game_and_the_npc_hears_it_went_through():
    config = Config()
    config.server.port = _free_port()
    config.initiative.enabled = False
    runtime = Runtime(config, Dialogue(MockModel(), history_turns=4))
    companion = asyncio.create_task(serve(runtime))
    try:
        host = await Plugin.connect(config.server.port, _coop("host", 0), have=2)
        friend = await Plugin.connect(config.server.port, _coop("friend", 1))
        for _ in range(50):
            if len(runtime.sessions) == 2 and all(s.coop for s in runtime.sessions):
                break
            await asyncio.sleep(0.05)
        friend_session = next(s for s in runtime.sessions if s.coop.get("role") == "friend")
        host_session = friend_session._host_session()
        assert host_session is not None and host_session.coop["role"] == "host"

        # Sunny's copy in the friend's game is 0xFF000777; the host's own Sunny is 0xFF000123.
        sunny = {"ref_id": 0xFF000777, "host_ref": 0xFF000123, "name": "Санни Смайлс"}
        noted = []
        friend_session._dialogue.note = lambda ref, text: noted.append((ref, text))
        from fnvai.actions import Choice
        from fnvai.server import _Step

        friend_session._pending_actions[sunny["ref_id"]] = [_Step(Choice("give_item", count=3), "Друг")]
        await friend_session._act_in_both_games(host_session, sunny, [{"action": "give_item", "item": STIMPAK,
                                                                        "count": 3}])
        assert [(a["action"], a["ref_id"]) for a in host.done] == [("npc_hand", 0xFF000123)]
        assert [(a["action"], a["count"]) for a in friend.done] == [("player_get", 2)]  # the 2 Sunny had
        assert noted and noted[0][0] == 0xFF000777  # Sunny (in the friend's world) hears it went through
    finally:
        companion.cancel()
