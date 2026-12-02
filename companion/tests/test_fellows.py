"""Several players in one conversation: the NPC tells them apart and never takes one for an NPC."""

from fnvai.dialogue import Dialogue
from fnvai.llm import MockModel
from fnvai.memory import Heard, Memories
from fnvai.party import split_players
from fnvai.prompts import build_system_prompt
from fnvai.rumors import Rumors, RumorsConfig

COOP = {"loaded": True, "api": True, "role": "host", "me": 0,
        "players": [{"id": 0, "name": "Курьер"}, {"id": 1, "name": "Друг"}, {"id": 2, "name": "Третий"}]}
SUNNY = {"ref_id": 0x104C0C, "name": "Санни Смайлс", "kind": "npc"}
TRUDY = {"ref_id": 0x104C1A, "name": "Труди", "kind": "npc", "factions": [{"key": {"mod": "FalloutNV.esm", "id": 5}}]}
PLAYER_REF = 0x14


def _stand_in(player_id: int, distance: int) -> dict:
    # Co-op shows another player as an actor; its own name may be anything (a race's default, "Courier"…).
    return {"ref_id": 0xFF000100 + player_id, "name": "Курьер", "kind": "npc", "coop_player": player_id,
            "distance": distance}


def test_other_players_are_taken_out_of_the_npcs_and_named_as_co_op_names_them():
    looked_at = {k: v for k, v in _stand_in(1, 0).items() if k != "distance"}  # the crosshair's comes without one
    message = {"npc": looked_at, "nearby": [{**SUNNY, "distance": 300}, _stand_in(1, 200), _stand_in(2, 1800)],
               "player": {"name": "Курьер"}}
    players = split_players(message, COOP, earshot=1000)
    assert message["nearby"] == [{**SUNNY, "distance": 300}]
    assert message["npc"] is None  # looking at a friend: an NPC nearby answers, not "Курьер" the stand-in
    assert [(p["name"], p["distance"]) for p in players] == [("Друг", 200), ("Третий", 1800)]
    assert message["player"]["fellows"] == ["Друг"]  # the third is too far to hear


def test_a_game_without_co_op_is_left_as_it_was():
    message = {"npc": SUNNY, "nearby": [{**SUNNY, "distance": 300}], "player": {"name": "Курьер"}}
    assert split_players(message, {}, earshot=1000) == []
    assert message["npc"] is SUNNY and "fellows" not in message["player"]


def test_the_npc_knows_who_of_the_group_is_here():
    prompt = build_system_prompt(SUNNY, {"name": "Курьер", "fellows": ["Друг", "Третий"]}, "ru")
    assert "talking face to face with Курьер" in prompt
    assert "Друг and Третий are here too, travelling together with Курьер" in prompt
    assert "here too" not in build_system_prompt(SUNNY, {"name": "Курьер"}, "ru")


def test_lines_are_told_apart_by_who_said_them():
    dialogue = Dialogue(MockModel(), history_turns=8)
    dialogue._now({"name": "Друг", "world": "Курьер"}, "ru")
    dialogue._record([SUNNY], Heard(PLAYER_REF, "Курьер", "Санни Смайлс", "Где вода?", 100))
    dialogue._record([SUNNY], Heard(SUNNY["ref_id"], "Санни Смайлс", "Курьер", "У колодца.", 100))
    dialogue._record([SUNNY], Heard(PLAYER_REF, "Друг", "Санни Смайлс", "А пёс твой где?", 100))
    turns = [m["content"] for m in dialogue._messages(SUNNY, "system")[1:]]
    assert turns == ["[Курьер, to you] Где вода?", "У колодца.", "[Друг, to you] А пёс твой где?"]


def test_she_has_met_the_one_who_talked_to_her_not_everyone_in_the_group():
    dialogue = Dialogue(MockModel(), history_turns=8)
    world = {"world": "Курьер", "shared": True, "game_hours": 101}
    dialogue._now({"name": "Курьер", **world}, "ru")
    dialogue._record([SUNNY], Heard(PLAYER_REF, "Курьер", "Санни Смайлс", "Привет", 100))
    dialogue._record([SUNNY], Heard(SUNNY["ref_id"], "Санни Смайлс", "Курьер", "Привет-привет", 100))
    assert dialogue.acquaintance(SUNNY, {"name": "Курьер", **world}).met
    assert not dialogue.acquaintance(SUNNY, {"name": "Друг", **world}).met  # she only saw him with the Courier


def test_alone_in_their_world_an_old_gist_still_means_they_met(tmp_path):
    from fnvai.store import Store

    memory = Memories(8, Store(tmp_path / "fnvai.db"))
    dialogue = Dialogue(MockModel(), history_turns=8, memory=memory)
    dialogue._now({"name": "Курьер", "game_hours": 200}, "ru")
    memory.add_gist(SUNNY["ref_id"], "Говорили о воде", 100)
    assert dialogue.acquaintance(SUNNY, {"name": "Курьер", "game_hours": 200}).met


def test_she_has_heard_about_everyone_of_the_group_standing_before_her(tmp_path):
    from fnvai.store import Store

    dialogue = Dialogue(MockModel(), history_turns=8)
    dialogue.rumors = Rumors(Store(tmp_path / "fnvai.db"), RumorsConfig(spread_hours=1))
    witness = {"ref_id": 7, "name": "Чет", "factions": TRUDY["factions"]}
    patron = {"ref_id": 8, "name": "Посетитель", "factions": TRUDY["factions"]}
    dialogue.rumors.add("Друг", "Друг обчистил кассу Чета.", 100.0, [witness, patron], [])
    dialogue.rumors.add("Курьер", "Курьер помог починить колодец.", 100.0, [witness, patron], [])
    prompt = dialogue._system(TRUDY, {"name": "Курьер", "fellows": ["Друг"], "game_hours": 110.0}, "ru",
                              None, [TRUDY], None)
    assert "Курьер помог починить колодец." in prompt and "Друг обчистил кассу Чета." in prompt
    alone = dialogue._system(TRUDY, {"name": "Курьер", "game_hours": 110.0}, "ru", None, [TRUDY], None)
    assert "Друг обчистил" not in alone  # he isn't here: not what she brings up


async def test_a_friend_standing_alone_is_nobody_to_answer():
    from fnvai.config import Config
    from fnvai.runtime import Runtime
    from fnvai.server import GameSession
    from test_authority import Sent

    session = GameSession(Runtime(Config(), Dialogue(MockModel(), history_turns=4)), writer=Sent())
    session._on_coop(COOP)
    await session.handle({"type": "player_say", "request_id": 1, "text": "Эй, Курьер!", "npc": _stand_in(1, 0),
                          "nearby": [_stand_in(1, 150)], "player": {"name": "Курьер"}})
    assert [m["type"] for m in session._writer.messages] == ["notice"]  # "Nobody around to answer"
