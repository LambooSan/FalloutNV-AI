from fnvai import condition
from fnvai.actions import available_actions, companion_kit, parse_choice
from fnvai.initiative import AILING, Acquaintance, Initiative
from fnvai.prompts import build_system_prompt

SUNNY = {"ref_id": 1, "name": "Санни Смайлс", "kind": "npc", "distance": 300, "sees_player": True,
         "follows_player": True, "aid": [{"key": {"mod": "FalloutNV.esm", "id": 0x15169}, "name": "Стимулятор",
                                          "count": 3}]}
TRUDY = {"ref_id": 2, "name": "Труди", "kind": "npc", "distance": 200, "sees_player": True}


def hurt(health=1.0, **condition_):
    return {"name": "Курьер", "game_hours": 100, "health": health,
            "condition": {"crippled": [], "effects": [], **condition_}}


def _choose(initiative, nearby, player, now=0.0):
    return initiative.choose({"nearby": nearby, "player": player}, now, can_talk=lambda npc: True,
                             acquaintance=lambda npc: Acquaintance(True, 99), rumors=lambda npc: [],
                             has_bio=lambda npc: True)


def test_what_ails_the_player_worst_first():
    found = condition.issues(hurt(0.2, crippled=["left_leg"], rads=450, thirst=250,
                                  effects=[{"name": "Зависимость от Психо", "kind": "addiction"},
                                           {"name": "Виски", "kind": "effect"}]))
    assert found[0].key == "health"  # worst first
    keys = {i.key: i for i in found}
    assert keys["health"].level == 3 and keys["limb:left_leg"].visible
    assert keys["rads"].level == 2 and not keys["rads"].visible
    assert keys["thirst"].level == 1
    assert keys["addiction:Зависимость от Психо"].level == 2
    assert keys["effect:Виски"].level == 1
    assert condition.issues(hurt(0.9, rads=0, thirst=0)) == []


def test_companions_see_everything_strangers_only_what_shows():
    player = hurt(0.4, rads=450)
    mine = condition.describe(SUNNY, player, "Курьер")
    theirs = condition.describe(TRUDY, player, "Курьер")
    assert any("radiation" in line for line in mine)
    assert any("Стимулятор x3" in line for line in condition.describe_self(SUNNY))  # their pack: their own
    assert not any("radiation" in line for line in theirs) and any("wounded" in line for line in theirs)
    prompt = build_system_prompt(SUNNY, player, "ru")
    assert "Курьер is wounded and bleeding." in prompt


def test_a_companion_speaks_up_when_it_gets_worse_not_again_and_again():
    initiative = Initiative()
    opening = _choose(initiative, [TRUDY, SUNNY], hurt(0.4))
    assert opening.npc is SUNNY and opening.kind == AILING and "wounded" in opening.reason
    initiative._last_any = float("-inf")
    initiative._last_npc.clear()
    assert _choose(initiative, [SUNNY], hurt(0.4)) is None  # already said
    opening = _choose(initiative, [SUNNY], hurt(0.2))  # worse now
    assert opening is not None and opening.kind == AILING
    initiative._last_any = float("-inf")
    initiative._last_npc.clear()
    assert _choose(initiative, [SUNNY], hurt(1.0)) is None  # healed
    assert _choose(initiative, [SUNNY], hurt(0.4)).kind == AILING  # hurt again: worth a word again


def test_strangers_do_not_nag_about_health():
    assert _choose(Initiative(), [TRUDY], hurt(0.2)) is None


def test_a_companion_can_patch_the_player_up_from_their_own_pack():
    kit = companion_kit(SUNNY)
    assert [k.name for k in kit] == ["Стимулятор"] and kit[0].max_count == 3
    actions = available_actions(SUNNY, False, True, kit=kit)
    assert "treat" in actions
    assert "treat" not in available_actions(TRUDY, False, False)
    patients = ["Курьер", "yourself", "Шайен"]
    choice = parse_choice({"action": "treat", "item": "Стимулятор", "count": "5", "target": "Курьер"}, actions,
                          kit=kit, patients=patients)
    assert choice.action == "treat" and choice.item.name == "Стимулятор" and choice.count == 1
    assert choice.target == ""  # the player
    # "Шайен, подлечи": the dog gets it, not the player.
    assert parse_choice({"action": "treat", "item": "Стимулятор", "target": "Шайен"}, actions, kit=kit,
                        patients=patients).target == "Шайен"
    assert parse_choice({"action": "treat", "item": "Антирадин", "target": "Курьер"}, actions, kit=kit,
                        patients=patients).action == "none"
    # Not sure for whom: nothing, rather than the player's stimpak going to the wrong one.
    assert parse_choice({"action": "treat", "item": "Стимулятор", "target": "none"}, actions, kit=kit,
                        patients=patients).action == "none"


def test_npcs_know_the_time_of_day():
    from fnvai.prompts import describe_time
    assert describe_time({"clock": 0.47}) .startswith("It is 00:28, deep in the night")
    assert "evening" in describe_time({"clock": 18.5})
    assert "(you are indoors)" in describe_time({"clock": 13.0}, indoors=True)
    assert describe_time({}) == ""
    assert "It is 00:28" in build_system_prompt(SUNNY, {**hurt(), "clock": 0.47}, "ru")


def test_a_companion_feels_their_own_wounds_and_tiredness():
    assert [i.key for i in condition.own_issues({**SUNNY, "health": 0.3})] == ["self:health"]
    assert condition.own_issues({**SUNNY, "health": 0.3, "in_combat": True}) == []  # a fight: no time for it
    assert [i.key for i in condition.own_issues({**SUNNY, "awake_hours": 20})] == ["self:tired"]
    assert [i.key for i in condition.own_issues(SUNNY, clock=2.5)] == ["self:tired"]  # deep night
    assert condition.own_issues({**SUNNY, "awake_hours": 3}, clock=2.5) == []  # just got up
    assert condition.own_issues(SUNNY, clock=14.0) == []
    assert condition.own_issues({**SUNNY, "by_fire": True}, clock=2.5) == []  # camped already: nothing to ask for
    assert any("campfire" in line for line in condition.describe_self({**SUNNY, "by_fire": True}))
    lines = condition.describe_self({**SUNNY, "health": 0.3}, 14.0)
    assert lines[0].startswith("You are wounded") and "Стимулятор x3" in lines[1]
    assert condition.describe_self({**TRUDY, "health": 0.3}) == []  # not travelling with the player


def test_a_hurt_or_tired_companion_speaks_up_once():
    from fnvai.initiative import ACTING, HURT, TIRED
    initiative = Initiative()
    opening = _choose(initiative, [{**SUNNY, "health": 0.3}], hurt())
    assert opening.kind == HURT and opening.kind in ACTING and "rest stop" in opening.reason
    initiative._last_any = float("-inf")
    initiative._last_npc.clear()
    assert _choose(initiative, [{**SUNNY, "health": 0.3}], hurt()) is None
    opening = _choose(Initiative(), [SUNNY], {**hurt(), "clock": 2.0})
    assert opening.kind == TIRED and "camp" in opening.reason
    # The player's own trouble comes first.
    assert _choose(Initiative(), [{**SUNNY, "health": 0.3}], hurt(0.2)).kind == AILING


async def test_sleep_rest_and_getting_up():
    from fnvai.actions import Actions
    actions = Actions(None)
    actions.following.add(1)
    actions._before[1] = (True, False)
    actions.staying.add(1)
    actions.following.discard(1)
    actions.fell_asleep(1, 100.0)
    assert actions.woke_up(1, 107.5) == 7.5
    assert actions.state(1) == "following" and actions.woke[1] == 107.5 and 1 not in actions.asleep
