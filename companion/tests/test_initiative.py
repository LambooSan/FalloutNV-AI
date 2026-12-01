from fnvai.dialogue import Dialogue
from fnvai.initiative import DEATH, MEETING, RETURN, RUMOR, WEAPON, Acquaintance, Initiative, InitiativeConfig

from test_dialogue import PLAYER, ScriptedModel

SUNNY = {"ref_id": 1, "name": "Санни Смайлс", "kind": "npc", "distance": 300, "sees_player": True}
TRUDY = {"ref_id": 2, "name": "Труди", "kind": "npc", "distance": 200, "sees_player": True}


def _choose(initiative, nearby, now=0.0, player=None, met=None, rumors=None, bio=(), deaths=None):
    met = met or {}
    return initiative.choose(
        {"nearby": nearby, "player": {"name": "Курьер", "game_hours": 100, **(player or {})}}, now,
        can_talk=lambda npc: True,
        acquaintance=lambda npc: met.get(npc["ref_id"], Acquaintance()),
        rumors=lambda npc: (rumors or {}).get(npc["ref_id"], []),
        has_bio=lambda npc: npc["ref_id"] in bio, deaths=deaths)


def test_first_meeting_only_for_written_up_npcs_unless_strangers():
    assert _choose(Initiative(), [SUNNY]) is None
    opening = _choose(Initiative(), [SUNNY], bio={1})
    assert opening.kind == MEETING and opening.npc is SUNNY
    assert _choose(Initiative(InitiativeConfig(strangers=True)), [SUNNY]).kind == MEETING


def test_who_speaks_up_follows_reasons_then_distance():
    met = {1: Acquaintance(True, 10), 2: Acquaintance(True, 99)}
    opening = _choose(Initiative(), [TRUDY, SUNNY], met=met)
    assert opening.npc is SUNNY and opening.kind == RETURN and "4 days" in opening.reason
    opening = _choose(Initiative(), [SUNNY, TRUDY], met=met, rumors={2: ["Курьер убил Джо."]})
    assert opening.npc is TRUDY and opening.kind == RUMOR
    assert _choose(Initiative(), [SUNNY, TRUDY], player={"weapon_out": True, "weapon": "Varmint rifle"}).npc is TRUDY
    assert _choose(Initiative(), [SUNNY], deaths=["Джо Кобб"]).kind == DEATH


def test_nobody_speaks_up_far_away_unseen_or_in_a_fight():
    assert _choose(Initiative(), [{**SUNNY, "distance": 900}], bio={1}) is None
    assert _choose(Initiative(), [{**SUNNY, "sees_player": False}], bio={1}) is None
    assert _choose(Initiative(), [SUNNY, {**TRUDY, "in_combat": True}], bio={1}) is None


def test_cooldowns_and_things_said_once():
    initiative = Initiative(InitiativeConfig(cooldown_seconds=90, npc_cooldown_minutes=15))
    rumors = {1: ["Курьер убил Джо."]}
    assert _choose(initiative, [SUNNY], rumors=rumors).kind == RUMOR
    assert not initiative.ready(30, last_line=-100)  # too soon after anyone
    assert initiative.ready(100, last_line=-100) and not initiative.ready(100, last_line=95)
    assert _choose(initiative, [SUNNY], now=100, rumors=rumors) is None  # Sunny spoke up 100 s ago
    assert _choose(initiative, [SUNNY], now=1000, rumors=rumors) is None  # already raised that rumour

    gun = {"weapon_out": True, "weapon": "Varmint rifle"}
    assert _choose(initiative, [SUNNY], now=2000, player=gun).kind == WEAPON
    assert _choose(initiative, [SUNNY], now=3000, player=gun) is None  # still the same drawn gun
    _choose(initiative, [SUNNY], now=3100)  # holstered
    assert _choose(initiative, [SUNNY], now=4000, player=gun).kind == WEAPON


async def test_greeting_can_stay_quiet_and_is_remembered():
    model = ScriptedModel("-", "Эй, Курьер! Давно не заходил.")
    dialogue = Dialogue(model, history_turns=4)
    assert not dialogue.acquaintance(SUNNY, PLAYER).met
    assert await dialogue.greet(SUNNY, PLAYER, "Courier is back.", "ru", audience=[SUNNY, TRUDY]) is None
    line = await dialogue.greet(SUNNY, PLAYER, "Courier is back.", "ru", audience=[SUNNY, TRUDY])
    assert line == "Эй, Курьер! Давно не заходил."
    assert "Courier is back." in model.seen[-1][-1]["content"]
    assert dialogue.acquaintance(SUNNY, PLAYER).met
    assert dialogue.recent_lines(TRUDY)[-1] == "Санни Смайлс: Эй, Курьер! Давно не заходил."  # Trudy heard it
