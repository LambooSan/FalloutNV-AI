"""Who has the last word on what (ARCHITECTURE.md): the world's game on the world, the companion on minds."""

import asyncio

from fnvai import PROTOCOL_VERSION
from fnvai.actions import Actions
from fnvai.config import Config
from fnvai.dialogue import Dialogue
from fnvai.llm import MockModel
from fnvai.runtime import Runtime
from fnvai.server import GameSession

HOST = {"loaded": True, "api": True, "role": "host", "me": 0,
        "players": [{"id": 0, "name": "Курьер"}, {"id": 1, "name": "Друг"}]}
FRIEND = {**HOST, "role": "friend", "me": 1}
BOONE = {"ref_id": 0x92BD2, "name": "Бун", "kind": "npc"}


def _runtime() -> Runtime:
    runtime = Runtime(Config(), Dialogue(MockModel(), history_turns=4))
    runtime.actions = Actions(picker=None)
    return runtime


class Sent:
    def __init__(self):
        self.messages = []

    def write(self, data):
        import json

        self.messages.append(json.loads(data))

    async def drain(self):
        pass


def _session(runtime: Runtime, coop: dict | None = None) -> GameSession:
    session = GameSession(runtime, writer=Sent())
    if coop is not None:
        session._on_coop(coop)
        runtime.sessions.add(session)
    return session


def _report(escort, hours=100.0, **extra) -> dict:
    return {"type": "look_around", "nearby": [{**BOONE, "escort": escort, **extra}],
            "player": {"name": "Курьер", "game_hours": hours}}


async def test_who_follows_is_the_games_word_not_the_companions():
    runtime = _runtime()
    game = _session(runtime)
    actions = runtime.actions
    await game.handle(_report("follow"))
    assert BOONE["ref_id"] in actions.following
    await game.handle(_report("stay"))
    assert BOONE["ref_id"] in actions.staying and BOONE["ref_id"] not in actions.following
    await game.handle(_report("sleep", hours=120.0))
    assert BOONE["ref_id"] in actions.asleep and actions.asleep[BOONE["ref_id"]][0] == 120.0
    await game.handle(_report(None))  # another mod took him away, or he was dismissed in the game
    assert BOONE["ref_id"] not in actions.following | actions.staying


async def test_an_older_plugin_that_doesnt_say_leaves_the_companions_idea_alone():
    runtime = _runtime()
    runtime.actions.following.add(BOONE["ref_id"])
    await _session(runtime).handle({"type": "look_around", "nearby": [dict(BOONE)],
                                    "player": {"name": "Курьер", "game_hours": 100.0}})
    assert BOONE["ref_id"] in runtime.actions.following


async def test_a_friends_game_mirrors_the_host_and_has_no_say_on_the_world():
    runtime = _runtime()
    host, friend = _session(runtime, HOST), _session(runtime, FRIEND)
    await host.handle(_report("follow"))
    await friend.handle(_report(None))  # his copy in the friend's game runs no package of the plugin's
    assert BOONE["ref_id"] in runtime.actions.following
    assert host.authority and not friend.authority


async def test_a_death_is_one_death_in_a_shared_world_whoever_saw_it():
    runtime = _runtime()
    host, friend = _session(runtime, HOST), _session(runtime, FRIEND)
    notes = []
    runtime.dialogue.note_all = lambda refs, text: notes.append(text)
    alive = {"npc": BOONE, "nearby": [], "player": {"name": "Курьер"}}
    host._notice_deaths(alive)
    friend._notice_deaths({**alive, "player": {"name": "Друг"}})
    dead = {"nearby": [{"ref_id": 7, "name": "Чет"}], "bodies": [dict(BOONE)]}
    assert host._notice_deaths({**dead, "player": {"name": "Курьер"}}) == ["Бун"]
    assert friend._notice_deaths({**dead, "player": {"name": "Друг"}}) == []  # already known in this world
    assert notes == ["Бун was killed here."]


async def test_only_the_worlds_game_wakes_sleepers_and_tells_of_quests():
    runtime = _runtime()
    friend = _session(runtime, FRIEND)
    runtime.actions.fell_asleep(BOONE["ref_id"], 10.0)
    await friend._wake_sleepers({"nearby": [BOONE], "player": {"game_hours": 30.0}})
    assert friend._writer.messages == [] and BOONE["ref_id"] in runtime.actions.asleep

    news = []
    runtime.dialogue.memory.add_quest_news = lambda ref, items: news.append(items)
    quest = {"key": {"mod": "FalloutNV.esm", "id": 0x104C1C}, "running": True, "done": []}
    along = [{**BOONE, "teammate": True}]
    friend._watch_quests({"quests": [quest], "nearby": along, "player": {"game_hours": 30.0}})
    friend._watch_quests({"quests": [{**quest, "done": [10]}], "nearby": along, "player": {"game_hours": 31.0}})
    assert news == []  # the host's game tells Boone of it, once


async def test_a_plugin_behind_the_companion_is_told_to_update():
    session = _session(_runtime())
    await session.handle({"type": "hello", "protocol": PROTOCOL_VERSION - 1, "language_probe": {}})
    notice = session._writer.messages[0]
    assert notice["type"] == "notice" and "FNVAI.dll" in notice["text"]


async def test_halves_of_a_deal_need_both_plugins_new_enough():
    runtime = _runtime()
    host, friend = _session(runtime, HOST), _session(runtime, FRIEND)
    host.protocol, friend.protocol = PROTOCOL_VERSION, PROTOCOL_VERSION
    assert friend._host_session() is host
    host.protocol = 1  # the host still runs an older FNVAI.dll: it can't run its half
    assert friend._host_session() is None
    await asyncio.sleep(0)


class Recorder:
    """A dialogue model that keeps what it was sent."""

    def __init__(self):
        self.sent = []

    async def complete(self, messages):
        self.sent.append(messages)
        return "Ну."


async def test_turning_on_the_player_goes_into_the_npcs_history_where_it_happened():
    """Barton Thorn denied the setup three times, then drew on the player and kept denying it."""
    model = Recorder()
    session = GameSession(Runtime(Config(), Dialogue(model, history_turns=8)), writer=Sent())
    barton = {"ref_id": 0x104CF2, "name": "Бартон Торн", "kind": "npc", "distance": 300}
    player = {"name": "Курьер", "game_hours": 100.0}
    await session.handle({"type": "player_say", "request_id": 1, "text": "Ты меня подставишь?", "npc": barton,
                          "nearby": [barton], "player": player})
    await session.handle({"type": "look_around", "player": player,
                          "nearby": [{**barton, "in_combat": True, "fighting_player": True}]})
    await session.handle({"type": "player_say", "request_id": 2, "text": "Ну вот, серьёзно?", "player": player,
                          "npc": {**barton, "in_combat": True, "fighting_player": True}, "nearby": []})
    last_turn = model.sent[-1][-1]["content"]
    assert "[You attacked Курьер: you drew your weapon on them and opened fire.]" in last_turn
    assert last_turn.index("opened fire") < last_turn.index("Ну вот, серьёзно?")  # before the line, as it was

    await session.handle({"type": "look_around", "player": player, "nearby": [{**barton, "in_combat": False}]})
    notes = [h.text for h in session._dialogue.memory.lines(barton["ref_id"]) if h.speaker_ref == 0]
    assert notes[-1] == "The fight with Курьер is over: nobody is shooting now."
    assert len([n for n in notes if "opened fire" in n]) == 1  # once when it began, not on every report


async def test_the_hosts_campfires_and_bedrolls_are_passed_on_to_a_friends_game_once_each_change():
    runtime = _runtime()
    players = [{"id": 0, "name": "Курьер"}, {"id": 1, "name": "Друг"}]
    host = _session(runtime, {"loaded": True, "api": True, "role": "host", "me": 0, "players": players})
    friend = _session(runtime, {"loaded": True, "api": True, "role": "friend", "me": 1, "players": players})
    fire = {"ref": 0xFF000801, "base": 0x13E3FA, "space": 0xDA726, "x": 1.0, "y": 2.0, "z": 3.0, "angle": 90.0}

    await host.handle({"type": "camp", "objects": [fire]})
    assert friend._writer.messages[-1] == {"type": "camp_sync", "objects": [fire]}
    sent = len(friend._writer.messages)
    await friend._sync_camp()  # nothing new: nothing sent
    await host.handle({"type": "camp", "objects": [fire]})
    assert len(friend._writer.messages) == sent
    friend._camp_sent = None  # a save loaded in the friend's game: the list goes again
    await friend._sync_camp()
    assert len(friend._writer.messages) == sent + 1
    await host.handle({"type": "camp", "objects": []})  # it burnt out: the friend's copy goes too
    assert friend._writer.messages[-1] == {"type": "camp_sync", "objects": []}
    assert not any(m.get("type") == "camp_sync" for m in host._writer.messages)  # the host has the originals
