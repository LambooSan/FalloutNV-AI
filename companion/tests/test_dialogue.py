from fnvai.dialogue import Dialogue, Surroundings, strip_stage_directions


def test_stage_directions_are_not_spoken():
    narrated = ("*Слышится тяжелый скрип двери, и старик уходит.*\n\n"
                "Держи, парень, вот тебе три связки динамита.")
    assert strip_stage_directions(narrated) == "Держи, парень, вот тебе три связки динамита."
    assert strip_stage_directions("Ну [вздыхает] ладно.") == "Ну ладно."
    assert strip_stage_directions("Цена (за штуку) двадцать пять.") == "Цена (за штуку) двадцать пять."
    assert strip_stage_directions("(вскрикивает) Простите! Я стою... (всхлипывает) Не надо!") == \
        "Простите! Я стою... Не надо!"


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


async def test_npcs_know_who_died_or_left():
    model = ScriptedModel("Привет.", "Ну?", "Ужас.")
    dialogue = Dialogue(model, history_turns=4)
    trudy, sunny, joe = {"ref_id": 1, "name": "Труди"}, {"ref_id": 2, "name": "Санни"}, {"ref_id": 3, "name": "Джо"}
    await dialogue.reply(sunny, {"name": "Курьер"}, "Привет", "ru", audience=[sunny, trudy, joe])
    await dialogue.interject(joe, {"name": "Курьер"}, "ru", audience=[joe, trudy])
    # Sunny lies dead, Joe walked off; Trudy remembers both talking
    around = Surroundings(frozenset({1}), ({"ref_id": 2, "name": "Санни", "kind": "npc"},))
    await dialogue.reply(trudy, {"name": "Курьер"}, "Что случилось?", "ru", audience=[trudy], around=around)
    system = model.seen[-1][0]["content"]
    assert "Lying dead nearby: Санни." in system
    assert "Санни, who was here earlier, is dead now." in system
    assert "No longer here: Джо." in system


async def test_npc_spoken_to_by_another_npc_answers_them():
    model = ScriptedModel("Папа, скажи хоть что-нибудь!", "Сэмми, дочка... прости меня.")
    dialogue = Dialogue(model, history_turns=4)
    sammy, frank = {"ref_id": 1, "name": "Сэмми"}, {"ref_id": 2, "name": "Фрэнк"}
    await dialogue.reply(sammy, PLAYER, "Скажи ему всё.", "ru", audience=[sammy, frank])
    assert await dialogue.interject(frank, PLAYER, "ru", audience=[sammy, frank], by=sammy)
    assert "Сэмми just said that to you" in model.seen[-1][-1]["content"]
    assert dialogue.memory.lines(1)[-1].addressee == "Сэмми"  # said to her, not to the player


async def test_staying_quiet_with_a_stray_bracket():
    dialogue = Dialogue(ScriptedModel("-)"), history_turns=4)
    assert await dialogue.greet(TRUDY, PLAYER, "You heard news.", "ru") is None


async def test_a_reply_that_speaks_for_someone_else_is_not_said():
    sunny = {"ref_id": 1, "name": "Санни Смайлс", "follows_player": True}
    ranger = {"ref_id": 2, "name": "Рейнджер Кадлоу"}
    model = ScriptedModel("(Рейнджер Кадлоу, to Курьер) Не бойся, я не кусаюсь.",
                          "(Рейнджер Кадлоу, to Курьер) Не делай резких движений.")
    dialogue = Dialogue(model, history_turns=4)
    assert await dialogue.interject(sunny, PLAYER, "ru", audience=[ranger, sunny], by=ranger) is None
    model = ScriptedModel("(Рейнджер Кадлоу, to Курьер) Не бойся.", "Рейнджер своё дело знает.")
    dialogue = Dialogue(model, history_turns=4)
    assert await dialogue.interject(sunny, PLAYER, "ru", audience=[ranger, sunny], by=ranger) == \
        "Рейнджер своё дело знает."
    # The ranger is told whose company Санни is.
    model = ScriptedModel("Присаживайся.")
    await Dialogue(model, history_turns=4).reply(ranger, PLAYER, "Можно погреться?", "ru", audience=[ranger, sunny])
    assert "Санни Смайлс (Курьер's companion" in model.seen[0][0]["content"]


async def test_a_reply_stops_where_it_starts_speaking_for_others():
    sunny = {"ref_id": 1, "name": "Санни Смайлс", "follows_player": True}
    henry = {"ref_id": 2, "name": "Доктор Генри"}
    model = ScriptedModel("Ой, LambooSan, ну ты и рассказчик!\n\n[Доктор Генри, to Санни Смайлс] Доктор, вы же "
                          "понимаете.\n\n[Доктор Генри, to Санни Смайлс] Мы сделаем")
    assert await Dialogue(model, history_turns=4).reply(sunny, PLAYER, "Ну?", "ru", audience=[sunny, henry]) == \
        "Ой, LambooSan, ну ты и рассказчик!"
