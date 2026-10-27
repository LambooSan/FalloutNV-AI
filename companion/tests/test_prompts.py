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
