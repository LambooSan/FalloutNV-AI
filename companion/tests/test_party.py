"""Several players in one co-op world: who hears an NPC, and one conversation with an NPC at a time."""

import asyncio
import json
import socket

import numpy as np

from fnvai import PROTOCOL_VERSION
from fnvai.config import Config
from fnvai.dialogue import Dialogue
from fnvai.llm import MockModel
from fnvai.party import Chorus, Floor, Nearby, host_ref, world_of
from fnvai.runtime import Runtime
from fnvai.server import serve

COURIER, FRIEND = {"id": 0, "name": "Курьер"}, {"id": 1, "name": "Друг"}


def _coop(role: str, me: int, host: str = "Курьер") -> dict:
    return {"loaded": True, "api": True, "role": role, "me": me,
            "players": [{"id": 0, "name": host}, {"id": 1, "name": "Друг"}]}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Game:
    """One player's game connected to the companion."""

    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer

    @classmethod
    async def connect(cls, port: int, coop: dict | None) -> "Game":
        for _ in range(50):
            try:
                game = cls(*await asyncio.open_connection("127.0.0.1", port))
                break
            except OSError:
                await asyncio.sleep(0.05)
        game.send({"type": "hello", "protocol": PROTOCOL_VERSION, "language_probe": {"caps_name": "Бутылочная крышка"}})
        if coop is not None:
            game.send({"type": "coop", "state": coop})
        await game.writer.drain()
        return game

    def send(self, message: dict) -> None:
        self.writer.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))

    async def receive(self, timeout: float = 5) -> dict:
        return json.loads(await asyncio.wait_for(self.reader.readline(), timeout=timeout))

    async def nothing(self, timeout: float = 0.5) -> bool:
        try:
            await asyncio.wait_for(self.reader.readline(), timeout=timeout)
        except asyncio.TimeoutError:
            return True
        return False


async def _companion(model=None):
    config = Config()
    config.server.port = _free_port()
    config.initiative.enabled = False  # nobody speaks up on their own in these tests
    task = asyncio.create_task(serve(Runtime(config, Dialogue(model or MockModel(), history_turns=4))))
    return config.server.port, task


SUNNY = {"ref_id": 0x104C0C, "name": "Санни Смайлс", "kind": "npc"}


def _says(text: str, npc: dict, player: str, distance: int = 150) -> dict:
    return {"type": "player_say", "request_id": 1, "text": text, "npc": npc,
            "nearby": [{**npc, "distance": distance}], "player": {"name": player, "game_hours": 100}}


def _looks_around(nearby: list[dict], player: str) -> dict:
    return {"type": "look_around", "nearby": nearby, "player": {"name": player, "game_hours": 100}}


# --- the parts ------------------------------------------------------------------------------------


def test_a_world_is_one_co_op_session_named_by_its_host():
    assert world_of(_coop("host", 0)) == world_of(_coop("friend", 1)) == "coop:Курьер"
    assert world_of(_coop("friend", 1, host="Другой хост")) != world_of(_coop("host", 0))
    assert world_of({"loaded": True, "api": False}) is None  # an official co-op build: can't tell
    assert world_of({**_coop("host", 0), "role": "none"}) is None and world_of({}) is None


def test_an_npc_is_known_by_the_hosts_id_everywhere():
    assert host_ref({"ref_id": 0xFF000123, "host_ref": 0xFF000456}) == 0xFF000456  # a copy in a friend's game
    assert host_ref({"ref_id": 0x104C0C}) == 0x104C0C  # from the game's files: the same id everywhere


def test_an_npc_is_near_only_while_reported_close_lately():
    near = Nearby()
    near.note({"nearby": [{"ref_id": 0xFF000123, "host_ref": 0xFF000456, "distance": 400},
                          {"ref_id": 7, "distance": 3000}]}, now=100.0)
    assert near.local(0xFF000456, 1000, now=101.0) == 0xFF000123  # the host's NPC is this copy here
    assert near.local(7, 1000, now=101.0) is None   # too far to hear
    assert near.local(0xFF000456, 1000, now=130.0) is None  # not reported for a while: moved on
    near.note({"npc": {"ref_id": 9, "name": "под прицелом"}}, now=100.0)
    assert near.local(9, 1000, now=100.0) == 9  # the one looked at is close enough


async def test_an_npc_talks_with_one_player_at_a_time():
    floor, key = Floor(), ("coop:Курьер", 1)
    assert await floor.take(key, "Курьер")
    assert floor.holder(key) == "Курьер" and not await floor.take_now(key, "Друг")
    waiting = asyncio.create_task(floor.take(key, "Друг"))
    await asyncio.sleep(0.05)
    assert not waiting.done()  # the friend's line waits its turn
    floor.give_back(key)
    assert await waiting and floor.holder(key) == "Друг"
    assert not await floor.take(key, "Третий", wait=0.05)  # still busy past the wait: told so
    floor.give_back(key)
    assert floor.spoke_lately(key)


class Voices:
    """Where one game's NPC voices play."""

    def __init__(self):
        self.generation, self.clips = 0, []
        self.in_game = True

    def play(self, audio, generation, on_start=None, ref_id=None):
        if generation == self.generation:
            self.clips.append(ref_id)

    def stop(self):
        self.generation += 1


def test_the_voice_is_made_once_and_plays_at_each_players_copy_of_the_npc():
    lead, friend, third = Voices(), Voices(), Voices()
    chorus = Chorus(lead, [(friend, 0xFF000123), (third, 0x104C0C)])
    clip = np.zeros(10, dtype=np.float32)
    chorus.play(clip, chorus.generation, ref_id=0x104C0C)
    third.stop()  # that player starts talking: the NPC goes quiet in their game only
    chorus.play(clip, chorus.generation, ref_id=0x104C0C)
    assert lead.clips == [0x104C0C, 0x104C0C] and friend.clips == [0xFF000123, 0xFF000123]
    assert third.clips == [0x104C0C]
    lead.stop()  # the one who spoke cuts the NPC short: the reply stops being made
    assert chorus.generation != 0


# --- several games on one companion ---------------------------------------------------------------


async def test_everyone_near_the_npc_hears_the_reply_and_other_worlds_dont():
    port, companion = await _companion()
    try:
        host = await Game.connect(port, _coop("host", 0))
        friend = await Game.connect(port, _coop("friend", 1))
        stranger = await Game.connect(port, None)  # a single-player game on the same companion
        far = await Game.connect(port, _coop("friend", 1, host="Другой хост"))  # another co-op session
        # The friend's game has its own copy of Sunny nearby; the stranger's has the same id in its world.
        friend.send(_looks_around([{**SUNNY, "ref_id": 0xFF000777, "host_ref": SUNNY["ref_id"], "distance": 300}],
                                  "Друг"))
        stranger.send(_looks_around([{**SUNNY, "distance": 100}], "Чужой"))
        far.send(_looks_around([{**SUNNY, "distance": 100}], "Дальний"))
        for game in (friend, stranger, far):
            await game.writer.drain()
        await asyncio.sleep(0.2)

        host.send(_says("Привет, Санни", SUNNY, "Курьер"))
        await host.writer.drain()
        mine = await host.receive()
        assert mine["type"] == "npc_say" and mine["ref_id"] == SUNNY["ref_id"] and mine["request_id"] == 1
        heard = await friend.receive()
        assert heard == {"type": "npc_say", "ref_id": 0xFF000777, "speaker": "Санни Смайлс", "text": mine["text"]}
        assert await stranger.nothing() and await far.nothing()
    finally:
        companion.cancel()


async def test_a_friend_out_of_earshot_hears_nothing():
    port, companion = await _companion()
    try:
        host = await Game.connect(port, _coop("host", 0))
        friend = await Game.connect(port, _coop("friend", 1))
        friend.send(_looks_around([{**SUNNY, "distance": 1900}], "Друг"))  # across the street
        await friend.writer.drain()
        await asyncio.sleep(0.2)
        host.send(_says("Привет, Санни", SUNNY, "Курьер"))
        await host.writer.drain()
        assert (await host.receive())["type"] == "npc_say"
        assert await friend.nothing()
    finally:
        companion.cancel()


class SlowModel:
    """A model that takes its time, and counts how many replies are being made at once."""

    def __init__(self, seconds: float = 0.3):
        self.seconds, self.now, self.most = seconds, 0, 0

    async def complete(self, messages):
        self.now += 1
        self.most = max(self.most, self.now)
        try:
            await asyncio.sleep(self.seconds)
        finally:
            self.now -= 1
        return f"Ответ на: {messages[-1]['content'][-20:]}"


async def test_two_players_talking_to_one_npc_are_answered_in_turn():
    model = SlowModel()
    port, companion = await _companion(model)
    try:
        host = await Game.connect(port, _coop("host", 0))
        friend = await Game.connect(port, _coop("friend", 1))
        host.send(_says("Санни, где вода?", SUNNY, "Курьер"))
        friend.send(_says("Санни, где пёс?", SUNNY, "Друг"))
        await host.writer.drain()
        await friend.writer.drain()
        # Each hears both replies (they stand by her); hers to one player came whole before the other's began.
        texts = [(await host.receive())["text"] for _ in range(2)]
        assert len(texts) == 2 and model.most == 1
    finally:
        companion.cancel()


async def test_different_npcs_answer_different_players_at_once():
    model = SlowModel()
    port, companion = await _companion(model)
    trudy = {"ref_id": 0x104C1A, "name": "Труди", "kind": "npc"}
    try:
        host = await Game.connect(port, _coop("host", 0))
        friend = await Game.connect(port, _coop("friend", 1))
        host.send(_says("Санни, привет", SUNNY, "Курьер"))
        friend.send(_says("Труди, привет", trudy, "Друг"))
        await host.writer.drain()
        await friend.writer.drain()
        assert (await host.receive())["ref_id"] == SUNNY["ref_id"]
        assert (await friend.receive())["ref_id"] == trudy["ref_id"]
        assert model.most == 2  # nobody waited
    finally:
        companion.cancel()


async def test_one_player_alone_is_never_kept_waiting():
    model = SlowModel()
    port, companion = await _companion(model)
    try:
        game = await Game.connect(port, None)
        game.send(_says("Санни, раз", SUNNY, "Курьер"))
        game.send(_says("Санни, два", SUNNY, "Курьер"))
        await game.writer.drain()
        assert [(await game.receive())["type"] for _ in range(2)] == ["npc_say", "npc_say"]
        assert model.most == 2  # as before co-op: both answered at once
    finally:
        companion.cancel()
