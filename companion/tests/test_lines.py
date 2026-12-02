"""NPCs' own lines from the game: which may be said now, and what goes into their prompt."""

import struct
from pathlib import Path

import pytest

from fnvai.lines import (GET_OBJECTIVE_COMPLETED, GET_OBJECTIVE_DISPLAYED, GET_QUEST_VARIABLE, GET_STAGE,
                         GET_STAGE_DONE, Condition, GameLine, LineBook, _condition, holds)
from fnvai.lore import QuestState
from fnvai.prompts import build_system_prompt

QUEST = "falloutnv.esm:15834F"   # VES02DialogueGeckoman: Barton Thorn's scheme, a quest without objectives
BARTON = "falloutnv.esm:157C8D"


def stage_is(value: float, op: int = 0, alt: bool = False) -> Condition:
    return Condition(GET_STAGE, QUEST, 0, op, value, alt)


LINES = [
    GameLine("Привет! Ты можешь мне помочь?", "GREETING", "", (stage_is(50, op=4),)),
    GameLine("Ты все-таки мне поможешь?", "GREETING", "", (stage_is(50),)),
    GameLine("Поторопись! Она на гребне, за сломанной радиовышкой.", "GREETING", "", (stage_is(60),)),
    GameLine("Прости, что наврал, но надо было выбить гекконов. Теперь с тобой разберусь.", "GREETING", "",
             (stage_is(70),)),
    GameLine("Мою девушку схватили гекконы, там, на горе. Пожалуйста!", "Что случилось?", "Что случилось?"),
    GameLine("Ладно, просто оставь меня наедине с моим горем.", "До свидания.", "До свидания."),
]
BOOK = LineBook({BARTON: LINES})


def at(stage: int | None, **extra) -> dict:
    return {QUEST: QuestState(running=True, stage=stage, **extra)}


# --- whether a line may be said now ---------------------------------------------------------------


def test_a_line_is_said_at_its_stage_and_not_before_or_after():
    confession = LINES[3]
    assert holds(confession, at(70)) is True
    assert holds(confession, at(60)) is False
    assert holds(GameLine("без условий"), {}) is True


def test_what_cant_be_told_is_unknown_not_yes():
    assert holds(LINES[3], {}) is None  # the quest isn't reported (not watched yet)
    variable = GameLine("x", conditions=(Condition(GET_QUEST_VARIABLE, QUEST, 3, 0, 1.0),))
    assert holds(variable, at(70)) is None  # a quest script's variable: never visible


def test_an_older_plugin_without_the_stage_goes_by_the_latest_stage_done():
    assert holds(LINES[3], {QUEST: QuestState(done={50, 60, 70})}) is True


def test_or_joins_the_next_condition_and_groups_are_anded():
    # (stage == 50 OR stage == 60) AND stage done 50
    line = GameLine("x", conditions=(stage_is(50, alt=True), stage_is(60),
                                     Condition(GET_STAGE_DONE, QUEST, 50, 0, 1.0)))
    assert holds(line, at(60, done={50})) is True
    assert holds(line, at(70, done={50})) is False
    assert holds(line, at(60, done=set())) is False


def test_objectives_are_known_for_quests_in_the_pip_boy():
    shown_not_done = GameLine("x", conditions=(Condition(GET_OBJECTIVE_DISPLAYED, QUEST, 10, 0, 1.0),
                                               Condition(GET_OBJECTIVE_COMPLETED, QUEST, 10, 0, 0.0)))
    assert holds(shown_not_done, {QUEST: QuestState(running=True, objectives={10: 1})}) is True
    assert holds(shown_not_done, {QUEST: QuestState(running=True, objectives={10: 3})}) is False


def test_a_condition_record_is_read_as_the_game_stores_it():
    # CTDA: op in the top bits, OR in bit 0; value; function; param 1 (the quest); param 2; run on; reference
    raw = struct.pack("<B3xfH2xIIII", (0 << 5) | 1, 70.0, GET_STAGE, 0x0015834F, 0, 0, 0)
    condition = _condition(raw, lambda form_id: f"falloutnv.esm:{form_id & 0xFFFFFF:06X}")
    assert condition == Condition(GET_STAGE, QUEST, 0, 0, 70.0, True)
    compared_to_a_global = bytes([raw[0] | 0x04]) + raw[1:]
    assert _condition(compared_to_a_global, str) is None


# --- what goes into the prompt --------------------------------------------------------------------


def test_where_his_story_stands_follows_the_quest_stage():
    assert [line.text for line in BOOK.now(BARTON, at(0), 2)] == ["Привет! Ты можешь мне помочь?"]
    assert [line.text for line in BOOK.now(BARTON, at(70), 2)][0].startswith("Прости, что наврал")
    assert BOOK.now(BARTON, {}, 2) == []  # nothing known yet: nothing said as if it were so


def test_his_voice_never_gives_away_what_comes_later():
    for stage in (0, 50, 60):
        assert not any("наврал" in text for text in BOOK.style(BARTON, at(stage), 4))
    assert any("наврал" in text for text in BOOK.style(BARTON, at(70), 6))


def test_what_he_said_on_the_matter_shares_its_words_and_may_be_said_now():
    found = [line.text for line in BOOK.about(BARTON, "Что с твоей девушкой?", at(50), 3)]
    assert found[0].startswith("Мою девушку схватили")
    assert all("наврал" not in text for text in BOOK.about(BARTON, "ты наврал?", at(50), 3))


def test_the_prompt_quotes_them_under_what_each_is_for():
    prompt = build_system_prompt({"name": "Бартон Торн"}, {"name": "Курьер"}, "ru", own_words={
        "now": ["Прости, что наврал."], "about": [("Что случилось?", "Мою девушку схватили гекконы.")],
        "style": ["Ладно, просто оставь меня."]})
    assert "## Where your story stands right now" in prompt and '"Прости, что наврал."' in prompt
    assert '(to "Что случилось?") "Мою девушку схватили гекконы."' in prompt
    assert "## How you talk" in prompt and "never repeat them word for word" in prompt
    assert "Where your story stands" not in build_system_prompt({"name": "Бартон Торн"}, {"name": "Курьер"}, "ru")


def test_the_dialogue_takes_as_many_of_each_as_configured():
    from fnvai.dialogue import Dialogue
    from fnvai.lines import GameLinesConfig
    from fnvai.llm import MockModel
    from fnvai.lore import Lore

    dialogue = Dialogue(MockModel(), history_turns=4, lore=Lore(Path("lore")))
    dialogue.lore.line_book = BOOK
    npc = {"ref_id": 1, "name": "Бартон Торн", "base_key": {"mod": "FalloutNV.esm", "id": 0x157C8D}}
    words = dialogue._own_words(npc, at(70), "Ты мне наврал про девушку?")
    assert words["now"][0].startswith("Прости, что наврал") and words["about"] and words["style"]
    assert words["now"][0] not in [t for _, t in words["about"]] + words["style"]  # each line once
    dialogue.game_lines = GameLinesConfig(style=0, now=0, about=0)
    assert dialogue._own_words(npc, at(70), "наврал") == {"now": [], "about": [], "style": []}


# --- watching what their lines depend on ----------------------------------------------------------


async def test_the_quests_an_npcs_lines_depend_on_are_watched_once_they_are_near():
    from fnvai.config import Config
    from fnvai.dialogue import Dialogue
    from fnvai.llm import MockModel
    from fnvai.lore import Lore
    from fnvai.runtime import Runtime
    from fnvai.server import GameSession
    from test_authority import Sent

    dialogue = Dialogue(MockModel(), history_turns=4, lore=Lore(Path("lore")))
    dialogue.lore.line_book = BOOK
    session = GameSession(Runtime(Config(), dialogue), writer=Sent())
    barton = {"ref_id": 7, "name": "Бартон Торн", "kind": "npc", "distance": 400,
              "base_key": {"mod": "FalloutNV.esm", "id": 0x157C8D}}
    await session.handle({"type": "look_around", "nearby": [barton], "player": {"name": "Курьер"}})
    await session.handle({"type": "look_around", "nearby": [barton], "player": {"name": "Курьер"}})
    watched = [m for m in session._writer.messages if m["type"] == "watch_quests"]
    assert len(watched) == 1  # once, when he was first near
    assert {"mod": "falloutnv.esm", "id": 0x15834F} in watched[0]["quests"]


# --- the real game, when it is on this computer ---------------------------------------------------

GAME = Path("D:/Game/FNVEE/Data")


@pytest.mark.skipif(not (GAME / "FalloutNV.esm").exists(), reason="the game's files aren't on this computer")
def test_barton_thorns_confession_comes_at_the_ambush_in_the_real_game(tmp_path):
    book = LineBook.build(GAME, "cp1251", tmp_path)
    assert QUEST in book.quests_of(BARTON)
    assert book.now(BARTON, at(70), 1)[0].text.startswith("Прости, что наврал")
    assert not any("наврал" in line.text for line in book.now(BARTON, at(50), 2))


def test_pronouns_and_fillers_dont_make_a_line_relevant():
    doc = "falloutnv.esm:104C0E"
    book = LineBook({doc: [GameLine("Ты что, пытаешься убить меня?"),
                           GameLine("Тебе пришлось два дня пролежать без сознания.")]})
    assert book.about(doc, "Кто меня подстрелил?", {}, 3) == []  # "меня" alone says nothing
    assert [l.text for l in book.about(doc, "Долго я был без сознания?", {}, 3)] == [
        "Тебе пришлось два дня пролежать без сознания."]


# --- for the lore model ----------------------------------------------------------------------------


def test_a_lines_condition_is_written_in_lores_own_words():
    from fnvai.lines import GET_QUEST_COMPLETED, lore_condition

    edid_of = {QUEST: "VES02DialogueGeckoman"}.get
    assert lore_condition(stage_is(70), edid_of) == "VES02DialogueGeckoman.done(70)"
    assert lore_condition(stage_is(50, op=4), edid_of) == "not VES02DialogueGeckoman.done(50)"
    assert lore_condition(Condition(GET_STAGE_DONE, QUEST, 30, 0, 0.0), edid_of) == "not VES02DialogueGeckoman.done(30)"
    assert lore_condition(Condition(GET_QUEST_COMPLETED, QUEST, 0, 0, 1.0), edid_of) == "VES02DialogueGeckoman.completed"
    assert lore_condition(Condition(GET_QUEST_VARIABLE, QUEST, 3, 0, 1.0), edid_of) is None  # lore has no words
    assert lore_condition(stage_is(70), {}.get) is None  # a quest the index doesn't know


def test_the_lore_model_gets_their_story_in_order_then_the_rest_within_budget():
    from fnvai.lines import for_lore

    said = for_lore(BOOK, BARTON, {QUEST: "VES02DialogueGeckoman"}.get)
    assert said[0] == '[GREETING] "Привет! Ты можешь мне помочь?"  (if: not VES02DialogueGeckoman.done(50))'
    assert "(if: VES02DialogueGeckoman.done(70))" in said[3] and "наврал" in said[3]
    assert said[4] == '[Что случилось?] (to "Что случилось?") "Мою девушку схватили гекконы, там, на горе. Пожалуйста!"'
    assert sum(map(len, for_lore(BOOK, BARTON, {}.get, budget=200))) <= 200


def test_the_lore_model_is_asked_to_build_on_their_lines():
    from fnvai import characters

    said = ['[GREETING] "Прости, что наврал."  (if: VES02DialogueGeckoman.done(70))']
    for messages in (characters.draft_messages("VESGSGeckoman", None, "", [], said),
                     characters.rewrite_messages("VESGSGeckoman", {"bio": "You are Barton."}, "", None, [], said)):
        asked = messages[-1]["content"]
        assert "What they say in the game" in asked and said[0] in asked and 'exactly as given' in asked
    assert "What they say in the game" not in characters.draft_messages("X", None)[-1]["content"]


def test_the_panel_finds_an_npcs_lines_by_editor_id(tmp_path):
    from fnvai import web
    from fnvai.config import Config
    from fnvai.esm import FormIndex, FormInfo
    from fnvai.lore import Lore

    index = FormIndex({BARTON: FormInfo("NPC_", "VESGSGeckoman", "Бартон Торн"),
                       QUEST: FormInfo("QUST", "VES02DialogueGeckoman", "")})
    status = web.Status(Config(), tmp_path / "config.yaml", ["dialogue"])
    status.lore = Lore(Path("lore"), index)
    status.lore.line_book = BOOK
    said = status.npc_lines("VESGSGeckoman")
    assert len(said) == len(LINES) and any("done(70)" in line for line in said)
    assert status.npc_lines("NobodyAtAll") == []


# --- regions and a batch run nobody watches ---------------------------------------------------------


def test_a_regions_new_facts_are_checked_and_made_up_conditions_left_out():
    from fnvai import characters

    reply = ('Sure: {"facts": ["Гекконы облюбовали источник.", {"text": "The ambush is known.", '
             '"if": "VES02DialogueGeckoman.done(70)"}, {"text": "Made up", "if": "BartonIsAngry"}, 7, ""]}')
    assert characters.parse_region_reply(reply) == [
        "Гекконы облюбовали источник.", {"text": "The ambush is known.", "if": "VES02DialogueGeckoman.done(70)"}]


def test_new_facts_are_only_added_and_everything_already_there_stays_as_written(tmp_path):
    from fnvai import characters

    original = ("id: goodsprings\n# Quests used below:\n#   VCG02 (Sunny)\nfacts:\n"
                "  - \"{Goodsprings} is a small town.\"\n\n  - text: \"Geckos at the spring.\"\n"
                "    if: not VCG02.done(50)\n")
    path = tmp_path / "goodsprings.yaml"
    path.write_text(original, encoding="utf-8")
    characters.append_region_facts(path, ["Новый факт.", {"text": "После засады.", "if": "VES02.done(70)"}],
                                   "drafted: check it")
    written = path.read_text(encoding="utf-8")
    assert written.startswith(original)  # not a byte of what was there changes
    assert written[len(original):] == ("  # drafted: check it\n  - Новый факт.\n  - text: После засады.\n"
                                       "    if: VES02.done(70)\n")


def test_a_batch_run_mends_or_drops_conditions_the_panel_would_refuse():
    from fnvai import characters

    reply = json_reply = ('{"bio": ["You are Trudy.", {"text": "Ringo is safe.", "if": "VMS16.done(50), not VMS16.done(65)"},'
                          ' {"text": "Made up", "if": "TrudyIsHappy"}], "speech": "Warm."}')
    with pytest.raises(ValueError):
        characters.parse_reply(reply)  # the panel shows the author why
    mended = characters.parse_reply(json_reply, salvage=True)
    parts = mended["bio"] if isinstance(mended["bio"], list) else [mended["bio"]]
    assert {"text": "Ringo is safe.", "if": ["VMS16.done(50)", "not VMS16.done(65)"]} in parts
    assert not any("Made up" in (p["text"] if isinstance(p, dict) else p) for p in parts)


def test_the_lore_model_gets_the_rules_for_rewriting_with_every_request():
    from fnvai import characters

    rules = characters.REWRITING_RULES.read_text(encoding="utf-8")
    assert "Never drop or weaken a fact" in rules and "Before answering" in rules
    for messages in (characters.draft_messages("X", None), characters.rewrite_messages("X", {"bio": "b"}, ""),
                     characters.region_messages("goodsprings", [], [])):
        assert "Never invent an `if`" in messages[0]["content"]


def test_a_rewrite_that_drops_a_placeholder_is_caught():
    from fnvai import characters

    veronica = {"bio": "You are {Veronica}. You are on the road, often through {Trading188}.", "speech": "Calls people champ."}
    worse = {"bio": ["You are {Veronica}, often seen near 188 - Trading Post."], "speech": "Sarcastic."}
    assert characters.lost_placeholders(veronica, worse) == {"Trading188"}
    assert characters.lost_placeholders(veronica, {**veronica, "speech": "Bright."}) == set()


VERONICA = {"region": "trading188", "bio": "You are {Veronica}. You are Brotherhood, raised in the bunker, and you "
            "left to see whether the wasteland has a point your elders are missing. You are loyal to the "
            "Brotherhood even when you are furious with it.", "speech": "Bright, sarcastic. You call people champ."}


def test_a_rewrite_keeps_every_word_of_the_entry_and_takes_only_what_is_new():
    from fnvai import characters

    # What the local model really answered: her loyalty rewritten away in the first part, one new part.
    proposal = {"bio": ["You are {Veronica}. You are a former member of the Brotherhood, raised in the bunker, and "
                        "you left to see whether the wasteland has a point your elders are missing.",
                        {"text": "You have never been to the Strip, and you know {Benny} runs a casino there.",
                         "if": "VMQ01.done(100)"}],
                "speech": "Sarcastic."}
    entry = characters.add_only(VERONICA, proposal)
    assert entry["bio"][0] == VERONICA["bio"]  # "loyal to the Brotherhood" stays, word for word
    assert entry["bio"][1] == proposal["bio"][1] and len(entry["bio"]) == 2
    assert entry["speech"] == VERONICA["speech"] and entry["region"] == "trading188"


def test_a_rewrite_that_adds_nothing_changes_nothing():
    from fnvai import characters

    assert characters.add_only(VERONICA, {"bio": [VERONICA["bio"].replace("furious", "angry")]}) is None
    assert characters.add_only(VERONICA, {"bio": []}) is None


def test_a_rewrite_adds_at_most_three_parts():
    from fnvai import characters

    facts = ["Caravans pay well for salvaged scrap.", "Geckos nest beyond the radio tower.",
             "Powder Gangers escaped from prison recently.", "Ghouls guard the rocket facility.",
             "Legion scouts watch the river crossing.", "Merchants distrust paper money lately."]
    many = {"bio": [VERONICA["bio"]] + facts}
    entry = characters.add_only({"bio": [VERONICA["bio"]]}, many, plain=True)
    assert len(entry["bio"]) == 1 + 3


def test_by_default_only_points_of_their_story_are_added():
    from fnvai import characters

    trudy = {"bio": "You run the Prospector Saloon in {Goodsprings} and you keep the peace."}
    # What the local model answered: her core said again (not starting "You are"), then a story point.
    proposal = {"bio": ["You run {GSProspectorSaloonInterior}, the heart of {Goodsprings}, and enjoy the radio.",
                        {"text": "You worry about the Powder Gangers.", "if": "not VMS16.completed"}]}
    assert characters.add_only(trudy, proposal)["bio"] == [trudy["bio"], proposal["bio"][1]]
    assert len(characters.add_only(trudy, proposal, plain=True)["bio"]) == 3


def test_their_bio_written_anew_is_not_taken_for_an_addition():
    from fnvai import characters

    barton = {"bio": "You are Barton Thorn. You hang around {GoodspringsSource} and you send travelers after a "
                     "\"friend\" who needs help. You take what the traveler leaves behind."}
    # What the local model answered: the core said again in other words, then the ambush part.
    proposal = {"bio": ["You are Barton Thorn. You hang around {GoodspringsSource} and you pretend to be a neighbor in "
                        "need of help. You claim your girlfriend has been taken by geckos near the broken radio tower.",
                        {"text": "You have dropped your act: you lied to the traveler to get the geckos cleared out.",
                         "if": "VES02DialogueGeckoman.done(70)"}]}
    entry = characters.add_only(barton, proposal)
    assert entry["bio"] == [barton["bio"], proposal["bio"][1]]  # no second "You are Barton Thorn"
