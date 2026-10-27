from fnvai.dialogue import Dialogue, strip_stage_directions


def test_stage_directions_are_not_spoken():
    narrated = ("*Слышится тяжелый скрип двери, и старик уходит.*\n\n"
                "Держи, парень, вот тебе три связки динамита.")
    assert strip_stage_directions(narrated) == "Держи, парень, вот тебе три связки динамита."
    assert strip_stage_directions("Ну [вздыхает] ладно.") == "Ну ладно."
    assert strip_stage_directions("Цена (за штуку) двадцать пять.") == "Цена (за штуку) двадцать пять."


async def test_whole_reply_of_narration_is_asked_again():
    model = ScriptedModel("*кивает*", "Ладно.")
    assert await Dialogue(model, history_turns=4).reply(
        {"ref_id": 1, "name": "Пит"}, None, "Ну?", "ru") == "Ладно."


async def test_game_notes_reach_the_npc_and_recent_lines():
    model = ScriptedModel("Держи.", "Вижу, денег нет.")
    dialogue = Dialogue(model, history_turns=4)
    pete = {"ref_id": 5, "name": "Забей-Пит"}
    await dialogue.reply(pete, {"name": "Курьер"}, "По рукам.", "ru")
    dialogue.note(5, "The deal fell through: Курьер doesn't have 500 caps.")
    assert dialogue.recent_lines(pete) == [
        "Курьер: По рукам.", "Забей-Пит: Держи.", "[The deal fell through: Курьер doesn't have 500 caps.]"]
    await dialogue.reply(pete, {"name": "Курьер"}, "И что теперь?", "ru")
    assert "[The deal fell through" in model.seen[-1][-1]["content"]


class ScriptedModel:
    def __init__(self, *answers: str):
        self.answers = list(answers)
        self.calls = 0
        self.seen = []

    async def complete(self, messages):
        self.calls += 1
        self.seen.append(messages)
        return self.answers.pop(0)


SUNNY = {"ref_id": 1, "name": "Санни Смайлс", "kind": "npc"}
TRUDY = {"ref_id": 2, "name": "Труди", "kind": "npc"}
CHET = {"ref_id": 3, "name": "Чет", "kind": "npc"}
PLAYER = {"name": "Курьер"}


def _roles(messages):
    return [m["role"] for m in messages]


async def test_bystanders_remember_what_they_overheard():
    model = ScriptedModel("Спроси у Труди, она знает.", "Налью, конечно.")
    dialogue = Dialogue(model, history_turns=4)
    await dialogue.reply(SUNNY, PLAYER, "Где тут выпить?", "ru", audience=[SUNNY, TRUDY])
    await dialogue.reply(TRUDY, PLAYER, "Труди, налей виски.", "ru", audience=[TRUDY])

    trudy_prompt = model.seen[1]
    assert _roles(trudy_prompt) == ["system", "user"]  # overheard lines merged into one user turn
    heard = trudy_prompt[1]["content"]
    assert "[Курьер, to Санни Смайлс] Где тут выпить?" in heard
    assert "[Санни Смайлс, to Курьер] Спроси у Труди, она знает." in heard
    assert heard.endswith("Труди, налей виски.")
    assert "Also within earshot" not in trudy_prompt[0]["content"]  # nobody else heard the second line


async def test_npc_out_of_earshot_heard_nothing():
    model = ScriptedModel("Привет.", "Чего надо?")
    dialogue = Dialogue(model, history_turns=4)
    await dialogue.reply(SUNNY, PLAYER, "Чет жадина.", "ru", audience=[SUNNY])
    await dialogue.reply(CHET, PLAYER, "Привет, Чет.", "ru", audience=[CHET])
    assert "жадина" not in str(model.seen[1])


async def test_interjection_can_stay_quiet_or_speak():
    model = ScriptedModel("Труди всё знает.", "-", "Ещё бы я не знала!")
    dialogue = Dialogue(model, history_turns=4)
    await dialogue.reply(SUNNY, PLAYER, "Кто тут главный?", "ru", audience=[SUNNY, TRUDY])
    assert await dialogue.interject(TRUDY, PLAYER, "ru", audience=[SUNNY, TRUDY]) is None
    line = await dialogue.interject(TRUDY, PLAYER, "ru", audience=[SUNNY, TRUDY])
    assert line == "Ещё бы я не знала!"
    prompt = model.seen[-1]
    assert _roles(prompt) == ["system", "user"] and "overheard this and were mentioned" in prompt[1]["content"]


async def test_roles_alternate_after_own_lines():
    model = ScriptedModel("Раз.", "Два.")
    dialogue = Dialogue(model, history_turns=4)
    await dialogue.reply(SUNNY, PLAYER, "Первый вопрос", "ru")
    await dialogue.reply(SUNNY, PLAYER, "Второй вопрос", "ru")
    assert _roles(model.seen[1]) == ["system", "user", "assistant", "user"]


NPC = {"ref_id": 1, "name": "Санни Смайлс", "kind": "npc"}


async def test_garbled_reply_is_regenerated_once():
    model = ScriptedModel("Нам лучше не лезть к ним вentу.", "Нам лучше не лезть к ним.")
    answer = await Dialogue(model, history_turns=4).reply(NPC, None, "Привет", "ru")
    assert answer == "Нам лучше не лезть к ним." and model.calls == 2


async def test_foreign_script_glitch_is_regenerated():
    model = ScriptedModel("Подрывников мы كتли в пух и прах.", "Подрывников мы разбили в пух и прах.")
    assert await Dialogue(model, history_turns=4).reply(NPC, None, "Ну?", "ru") == "Подрывников мы разбили в пух и прах."


async def test_accented_latin_is_not_a_glitch():
    model = ScriptedModel("Ça va, señor? Größe, łódź, čaj.")
    await Dialogue(model, history_turns=4).reply(NPC, None, "Hi", "fr")
    assert model.calls == 1


async def test_normal_reply_with_latin_word_is_kept():
    model = ScriptedModel("Держи свой Pip-Boy при себе.")
    assert await Dialogue(model, history_turns=4).reply(NPC, None, "Привет", "ru") == "Держи свой Pip-Boy при себе."
    assert model.calls == 1
