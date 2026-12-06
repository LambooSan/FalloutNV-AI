from pathlib import Path

from fnvai.esm import FormIndex, FormInfo, form_key
from fnvai.lore import Lore, QuestState, parse_quest_states
from fnvai.prompts import build_system_prompt

LORE_DIR = Path(__file__).resolve().parents[1] / "lore"

# A slice of what FalloutNV.esm yields for a Russian install.
INDEX = FormIndex({
    form_key("FalloutNV.esm", 0x104E84): FormInfo("NPC_", "GSSunnySmiles", "Санни Смайлс"),
    form_key("FalloutNV.esm", 0x10588D): FormInfo("CREA", "GSCheyenne", "Шайен"),
    form_key("FalloutNV.esm", 0x106185): FormInfo("CELL", "GSProspectorSaloonInterior", 'Салун "Старатель"'),
    form_key("FalloutNV.esm", 0x104C6C): FormInfo("NPC_", "GSTrudy", "Труди"),
    form_key("FalloutNV.esm", 0x0CDF51): FormInfo("MARK", "", "Гудспрингс"),
    form_key("FalloutNV.esm", 0x104F02): FormInfo("NPC_", "GSSettlerAAM", "Житель Гудспрингс"),
    form_key("FalloutNV.esm", 0x0DAEBB): FormInfo("CELL", "Goodsprings", ""),
    form_key("FalloutNV.esm", 0x0EEEEE): FormInfo("FACT", "PowderGangerFactionNV", "PowderGangerFactionNV"),
    form_key("FalloutNV.esm", 0x10A214): FormInfo("QUST", "VCG02", "ВНОВЬ В СЕДЛЕ"),
    form_key("FalloutNV.esm", 0x0FFF16): FormInfo("QUST", "VMS16", "СТРЕЛЬБА В ПРИЗРАЧНОМ ГОРОДЕ"),
    form_key("FalloutNV.esm", 0x104C7C): FormInfo("NPC_", "GSRingo", "Ринго"),
})

VCG02 = form_key("FalloutNV.esm", 0x10A214)
VMS16 = form_key("FalloutNV.esm", 0x0FFF16)

SUNNY = {"ref_id": 1, "kind": "npc", "name": "Санни Смайлс", "female": True,
         "base_key": {"mod": "FalloutNV.esm", "id": 0x104E84}}


def test_bio_is_found_by_editor_id_and_names_are_localized():
    context = Lore(LORE_DIR, INDEX).context_for(SUNNY)
    assert context.edid == "GSSunnySmiles"
    assert "from Гудспрингс" in context.bio
    assert "Шайен" in context.bio
    assert any("Салун \"Старатель\"" in fact for fact in context.region_facts)  # home region facts
    assert context.world_facts and not context.mute


def test_unknown_placeholders_fall_back_to_readable_english():
    lore = Lore(LORE_DIR, FormIndex())
    assert lore.resolve("Meet me at {GSProspectorSaloonInterior}") == "Meet me at GS Prospector Saloon Interior"


def test_settler_without_bio_gets_region_from_cell_and_faction_line():
    settler = {"ref_id": 2, "kind": "npc", "base_key": {"mod": "FalloutNV.esm", "id": 0x104F02},
               "location": {"cell_key": {"mod": "FalloutNV.esm", "id": 0x0DAEBB}},
               "factions": [{"key": {"mod": "FalloutNV.esm", "id": 0x0EEEEE}}]}
    context = Lore(LORE_DIR, INDEX).context_for(settler)
    assert context.bio == ""
    assert any("Гудспрингс" in fact for fact in context.region_facts)
    assert context.faction_lines and "Powder Ganger" in context.faction_lines[0]


def test_creatures_are_mute_unless_bio_says_they_speak():
    lore = Lore(LORE_DIR, INDEX)
    dog = {"ref_id": 3, "kind": "creature", "base_key": {"mod": "FalloutNV.esm", "id": 0x10588D}}
    assert lore.context_for(dog).mute


def test_prompt_contains_bio_and_grammar_note():
    lore = Lore(LORE_DIR, INDEX)
    prompt = build_system_prompt(SUNNY, {"name": "Курьер", "female": False}, "ru", lore.context_for(SUNNY))
    assert "## Who you are" in prompt and "crack shot" in prompt
    assert "use feminine forms when speaking about yourself" in prompt
    assert "the person you talk to is male" in prompt
    assert "Stick to what you know above" in prompt


def test_glossary_only_for_the_reply_language():
    lore = Lore(LORE_DIR, INDEX)
    russian = build_system_prompt(SUNNY, None, "ru", lore.context_for(SUNNY, "ru"))
    assert "## Names in Russian" in russian and "Powder Gangers: Подрывники" in russian
    english = build_system_prompt(SUNNY, None, "en", lore.context_for(SUNNY, "en"))
    assert "## Names in" not in english


def test_speech_vocabulary_has_local_names_and_skips_english_fallbacks():
    words = Lore(LORE_DIR, INDEX).speech_vocabulary(SUNNY, "ru")
    assert words[0] == "Санни Смайлс"
    assert {"Гудспрингс", "Труди", "Шайен", "Подрывники", "гекконы"} <= set(words)
    assert all(not w.isascii() for w in words)  # e.g. unresolved "GS Gas Station" is left out


def test_quest_progress_changes_what_npcs_know():
    lore = Lore(LORE_DIR, INDEX)
    fresh = lore.context_for(SUNNY, "ru", {})
    assert "mean to clear them" in fresh.bio and "already showed" not in fresh.bio
    assert any("Geckos have moved in" in f for f in fresh.region_facts)
    assert any("hiding in the gas station" in f for f in fresh.region_facts)

    later = lore.context_for(SUNNY, "ru", {VCG02: QuestState(done={5, 10, 50}),
                                           VMS16: QuestState(done={10, 50, 100}, completed=True)})
    assert "already showed the courier how to shoot" in later.bio and "mean to clear them" not in later.bio
    assert "fought beside the courier" in later.bio
    assert any("cleared the geckos" in f for f in later.region_facts)
    assert not any("Geckos have moved in" in f for f in later.region_facts)
    assert any("Ринго is safe" in f for f in later.region_facts)


def test_and_conditions_and_middle_stages():
    lore = Lore(LORE_DIR, INDEX)
    helping = lore.context_for(SUNNY, "ru", {VMS16: QuestState(done={5, 10})})
    assert any("offered to help Ринго" in f for f in helping.region_facts)
    assert any("hiding in the gas station" in f for f in helping.region_facts)


def test_watched_quests_come_from_lore_conditions():
    keys = Lore(LORE_DIR, INDEX).watched_quests()
    assert {"mod": "falloutnv.esm", "id": 0x10A214} in keys
    assert {"mod": "falloutnv.esm", "id": 0x0FFF16} in keys


def test_plugin_quest_states_are_parsed():
    states = parse_quest_states([{"key": {"mod": "FalloutNV.esm", "id": 0x10A214},
                                  "done": [5, 50], "completed": False, "running": True}])
    assert states[VCG02] == QuestState(done={5, 50}, completed=False, running=True)


def test_bad_condition_is_ignored_not_fatal(tmp_path):
    (tmp_path / "npcs").mkdir()
    (tmp_path / "npcs" / "x.yaml").write_text(
        "GSSunnySmiles:\n  bio:\n    - always\n    - text: never\n      if: VCG02 stage 50\n", encoding="utf-8")
    assert Lore(tmp_path, INDEX).context_for(SUNNY).bio == "always"


def test_prompt_without_bio_forbids_inventing_names():
    prompt = build_system_prompt({"name": "Житель", "kind": "npc"}, None, "ru")
    assert "Do not invent names" in prompt


def test_custom_actions_come_from_actions_yaml_with_the_drinks_this_install_has():
    index = FormIndex({**INDEX._forms,
                       form_key("FalloutNV.esm", 0x015197): FormInfo("ALCH", "Beer", "Пиво"),
                       form_key("FalloutNV.esm", 0x032C75): FormInfo("ALCH", "Whiskey", "Виски")})
    trudy = {"ref_id": 4, "kind": "npc", "base_key": {"mod": "FalloutNV.esm", "id": 0x104C6C}}
    actions = {a.id: a for a in Lore(LORE_DIR, index).context_for(trudy).actions}
    assert set(actions) == {"pour_drink", "buy_round"}
    round_ = actions["buy_round"]
    assert round_.everyone and [(d.edid, d.name, d.price) for d in round_.drinks] == [
        ("Beer", "Пиво", 5), ("Whiskey", "Виски", 12)]
    assert [d.edid for d in actions["pour_drink"].drinks] == ["Beer", "Whiskey"]  # no sarsaparilla here
    assert Lore(LORE_DIR, index).context_for(SUNNY).actions == []


def test_family_is_named_in_the_prompt_and_found_among_people_around():
    index = FormIndex({
        form_key("FalloutNV.esm", 0x1001): FormInfo("NPC_", "NVCCSammyWeathers", "Сэмми Уизерс"),
        form_key("FalloutNV.esm", 0x1002): FormInfo("NPC_", "NVCCMrsWeathers", "Миссис Уизерс"),
        form_key("FalloutNV.esm", 0x1003): FormInfo("NPC_", "1EFrankWeathers", "Фрэнк Уизерс"),
        form_key("FalloutNV.esm", 0x1004): FormInfo("NPC_", "NVCCKennyWeathers", "Кенни Уизерс"),
    })
    lore = Lore(LORE_DIR, index)
    sammy = {"ref_id": 1, "kind": "npc", "name": "Сэмми Уизерс", "base_key": {"mod": "FalloutNV.esm", "id": 0x1001}}
    frank = {"ref_id": 3, "kind": "npc", "name": "Фрэнк Уизерс", "base_key": {"mod": "FalloutNV.esm", "id": 0x1003}}
    stranger = {"ref_id": 9, "kind": "npc", "name": "Беженец", "base_key": {"mod": "FalloutNV.esm", "id": 0x104F02}}
    assert lore.kin(sammy, [sammy, frank, stranger]) == [(frank, "father")]
    system = build_system_prompt(sammy, {"name": "Курьер"}, "ru", lore.context_for(sammy))
    assert "Фрэнк Уизерс is your father." in system and "Миссис Уизерс is your mother." in system


def test_a_hunter_who_knows_the_bedroll_can_teach_it_until_the_player_knows_it():
    lore = Lore(LORE_DIR, INDEX)
    context = lore.context_for(SUNNY)
    assert context.teaches == ["bedroll"]
    learner = {"name": "Курьер", "recipes": []}
    assert "## What you can teach" in build_system_prompt(SUNNY, learner, "ru", context)
    knows = build_system_prompt(SUNNY, {**learner, "recipes": ["bedroll"]}, "ru", context)
    assert "already knows" in knows
    # Without FNVAI_Camping.esp the game has no recipe: nothing to teach, so not a word of it.
    assert "## What you can teach" not in build_system_prompt(SUNNY, {"name": "Курьер"}, "ru", context)
