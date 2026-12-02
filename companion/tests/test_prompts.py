from fnvai.prompts import build_system_prompt


def test_prompt_names_npc_place_and_language():
    npc = {"name": "Док Митчелл", "kind": "npc", "female": False, "race": "Европеоид",
           "location": {"cell": "Дом Дока Митчелла", "interior": True}}
    prompt = build_system_prompt(npc, {"name": "Курьер"}, "ru")
    assert "Док Митчелл" in prompt
    assert "inside Дом Дока Митчелла" in prompt
    assert "talking face to face with Курьер" in prompt
    assert "Always reply in Russian" in prompt


def test_creature_without_location():
    prompt = build_system_prompt({"name": "Gecko", "kind": "creature"}, None, "en")
    assert "a creature" in prompt
    assert "the Mojave Wasteland" in prompt
    assert "the Courier" in prompt


def test_prompt_tells_where_the_player_stands():
    npc = {"name": "Труди", "kind": "npc", "factions": [
        {"name": "Гудспрингс", "grudge": ["attacked"],
         "reputation": {"name": "Гудспрингс", "fame": 4, "infamy": 30, "fame_level": 0, "infamy_level": 2}}]}
    prompt = build_system_prompt(npc, {"name": "Курьер"}, "ru")
    assert "Among Гудспрингс, Курьер is Hated (fame 4, infamy 30)" in prompt
    assert "Курьер attacked one of your people" in prompt
    assert "You can settle this" in prompt


def test_a_fleeing_npc_is_told_to_stop_threatening():
    npc = {"name": "Труди", "kind": "npc", "in_combat": True, "ai_procedure": 16, "health": 0.9}
    prompt = build_system_prompt(npc, {"name": "Курьер"}, "ru")
    assert "running from Курьер in panic" in prompt
    hurt = {"name": "Труди", "kind": "npc", "in_combat": True, "ai_procedure": 13, "health": 0.15}
    assert "badly wounded (15% of your health left)" in build_system_prompt(hurt, {"name": "Курьер"}, "ru")


def test_an_npc_attacking_the_player_doesnt_deny_it_whatever_their_bio_says():
    from fnvai.lore import NpcContext

    barton = {"ref_id": 1, "name": "Бартон Торн", "in_combat": True, "fighting_player": True}
    context = NpcContext(bio="You send travelers into a gecko den. You do not admit the setup.")
    prompt = build_system_prompt(barton, {"name": "Курьер"}, "ru", context)
    assert "You are attacking Курьер right now and have already opened fire" in prompt and "never deny" in prompt
    assert "never say you'll shoot if they try" in prompt  # in the fight, not threatening one
    assert "most likely" not in prompt
    busy = build_system_prompt({**barton, "fighting_player": False}, {"name": "Курьер"}, "ru")
    assert "most likely with Курьер" in busy and "You are attacking" not in busy  # in a fight, with whom unknown


def test_coming_along_is_the_npcs_own_call_and_a_threat_can_change_it():
    barton = {"ref_id": 1, "name": "Бартон Торн"}
    prompt = build_system_prompt(barton, {"name": "Курьер"}, "ru")
    assert "## If Курьер asks you to come along" in prompt
    assert "being asked is not a reason to go" in prompt and "give in and come along against your will" in prompt
    coward = build_system_prompt({**barton, "confidence": 0}, {"name": "Курьер"}, "ru")
    brave = build_system_prompt({**barton, "confidence": 4}, {"name": "Курьер"}, "ru")
    assert "you are no fighter: you give in" in coward and "you may stand your ground" in brave
    for already in ({"with_player": "following"}, {"teammate": True}, {"in_combat": True}):
        assert "asks you to come along" not in build_system_prompt({**barton, **already}, {"name": "Курьер"}, "ru")
