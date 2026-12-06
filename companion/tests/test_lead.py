"""An NPC who leads the player somewhere: only to a place the game named around, or to someone standing here.

From the game: asked "веди меня", Orris said "let's go, stay close" and then followed the player, as following
was all an NPC could do."""

from fnvai.actions import NOTHING, Actions, Choice, Decision, available_actions, parse_choice
from fnvai.config import Config
from fnvai.dialogue import Dialogue
from fnvai.llm import MockModel
from fnvai.prompts import build_system_prompt
from fnvai.runtime import Runtime
from fnvai.server import GameSession

from test_authority import FRIEND, HOST, Sent

ORRIS = {"ref_id": 0x11BED0, "name": "Оррис", "kind": "npc", "distance": 200}
KING = {"ref_id": 0x10C6A2, "name": "Король", "kind": "npc", "distance": 900}
PLAYER = {"name": "Курьер", "game_hours": 100.0}
PLACES = [{"ref_id": 0x11C0AA, "name": "Атомный Ранглер", "kind": "door", "distance": 2400},
          {"ref_id": 0x11C0BB, "name": "Старый Мормонский Форт", "kind": "marker", "distance": 6100}]


class LeadingPicker:
    def __init__(self, choices):
        self.choices, self.offered, self.places = choices, [], []

    async def pick(self, npc, player_name, conversation, actions, *args, places=None, **kwargs):
        self.offered.append(actions)
        self.places.append(places)
        return Decision(self.choices)


def test_lead_is_offered_only_when_there_is_somewhere_to_lead_to():
    assert "lead" in available_actions(ORRIS, False, False, places=["Атомный Ранглер"])
    assert "lead" not in available_actions(ORRIS, False, False)
    assert "lead" not in available_actions(ORRIS, False, False, fight=True, places=["Атомный Ранглер"])
    assert "lead" not in available_actions({**ORRIS, "kind": "creature"}, False, False, places=["Атомный Ранглер"])


def test_lead_goes_only_to_a_place_on_the_list():
    actions = ["none", "lead"]
    places = ["Атомный Ранглер"]
    assert parse_choice({"action": "lead", "target": "Атомный Ранглер"}, actions, places=places) \
        == Choice("lead", target="Атомный Ранглер")
    assert parse_choice({"action": "lead", "target": "Стрип"}, actions, places=places) == NOTHING
    assert parse_choice({"action": "lead", "target": "none"}, actions, places=places) == NOTHING
    assert Choice("lead", target="Атомный Ранглер").describe() == "lead to Атомный Ранглер"


def _session(picker, coop=None) -> tuple[GameSession, Sent]:
    runtime = Runtime(Config(), Dialogue(MockModel(), history_turns=4))
    runtime.actions = Actions(picker)
    writer = Sent()
    session = GameSession(runtime, writer=writer)
    if coop is not None:
        session._on_coop(coop)
        runtime.sessions.add(session)
    return session, writer


async def test_the_npc_leads_to_the_door_the_game_named_and_follows_once_there():
    picker = LeadingPicker([Choice("lead", target="Атомный Ранглер")])
    session, sent = _session(picker)
    await session.handle({"type": "player_say", "request_id": 1, "text": "Веди меня в Атомный Ранглер.",
                          "npc": ORRIS, "nearby": [ORRIS, KING], "places": PLACES, "player": PLAYER})
    # The doors and landmarks around, and the people standing here; never the NPC themselves.
    assert picker.places[0] == ["Атомный Ранглер", "Старый Мормонский Форт", "Король"]
    assert "lead" in picker.offered[0]
    steps = [m for m in sent.messages if m.get("type") == "npc_actions"]
    assert steps and steps[0]["actions"] == [{"action": "lead", "place_ref": 0x11C0AA, "place": "Атомный Ранглер"}]
    assert ORRIS["ref_id"] in session._actions.following  # leading is travelling with the player too

    await session.handle({"type": "action_result", "ref_id": ORRIS["ref_id"], "action": "lead", "ok": True})
    await session.handle({"type": "lead_done", "ref_id": ORRIS["ref_id"], "place": "Атомный Ранглер"})
    notes = [h.text for h in session._dialogue.memory.lines(ORRIS["ref_id"]) if h.speaker_ref == 0]
    assert notes[-2].startswith("You set off to lead Курьер to Атомный Ранглер")
    assert notes[-1].startswith("You led Курьер to Атомный Ранглер: you are there now")


async def test_a_friend_in_co_op_is_not_led_the_escort_would_follow_the_host():
    session, _ = _session(LeadingPicker([]), FRIEND)
    assert session._places_for(ORRIS, {"places": PLACES, "nearby": [ORRIS, KING]}) == {}
    host, _ = _session(LeadingPicker([]), HOST)
    assert "Атомный Ранглер" in host._places_for(ORRIS, {"places": PLACES, "nearby": [ORRIS]})


async def test_a_plugin_from_before_lead_is_not_offered_it():
    """From the game: an older FNVAI.dll (no `places` in its messages) answered unknown_action, and the
    model asked for "lead to Ринго" after every line."""
    session, _ = _session(LeadingPicker([]))
    assert session._places_for(ORRIS, {"nearby": [ORRIS, KING]}) == {}
    # A newer plugin with nothing around still sends places: the people standing here will do.
    assert session._places_for(ORRIS, {"places": [], "nearby": [ORRIS, KING]}) == {"Король": KING["ref_id"]}


def test_the_npc_knows_where_it_can_lead_and_that_it_cannot_elsewhere():
    prompt = build_system_prompt(ORRIS, PLAYER, "ru", places=["Атомный Ранглер", "Король"])
    assert "lead Курьер only to these places nearby, or to someone standing here: Атомный Ранглер, Король" in prompt
    assert "can't walk ahead and lead Курьер anywhere from here" in build_system_prompt(ORRIS, PLAYER, "ru")
