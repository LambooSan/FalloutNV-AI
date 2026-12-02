from fnvai.conversation import ConversationConfig, addressed_in, build_scene, mentioned_in, mentions

CONFIG = ConversationConfig()


def actor(ref, name, distance, sees=True, kind="npc", **extra):
    return {"ref_id": ref, "name": name, "distance": distance, "sees_player": sees, "kind": kind, **extra}


def talks(a):
    return a.get("kind") != "creature"


def test_names_match_in_any_case_but_not_lookalike_words():
    assert mentions("Чет", "Спроси у Чета")
    assert mentions("Чет", "Отдай это Чету")
    assert not mentions("Чет", "У меня четыре крышки")
    assert mentions("Труди", "А Труди что думает?")
    assert not mentions("Труди", "Это стоило много труда")
    assert mentions("Санни Смайлс", "Санни, пошли")
    assert mentions("Забей-Пит", "Где Забей-Пита носит?")
    assert mentions("Труди", "Труди, налей мне", only_start=True)
    assert not mentions("Труди", "Налей мне, как Труди просила", only_start=True)


def test_crosshair_target_and_who_overhears():
    sunny = actor(1, "Санни Смайлс", 150)
    trudy = actor(2, "Труди", 600, sees=True)
    behind_wall = actor(3, "Чет", 600, sees=False)
    whispering_distance = actor(4, "Ринго", 200, sees=False)
    far = actor(5, "Док Митчелл", 1800)
    message = {"npc": sunny, "nearby": [sunny, whispering_distance, trudy, behind_wall, far]}
    scene = build_scene(message, "Привет", CONFIG, talks)
    assert scene.target is sunny
    assert [a["name"] for a in scene.audience] == ["Санни Смайлс", "Ринго", "Труди"]


def test_calling_someone_by_name_makes_them_the_target():
    sunny, trudy = actor(1, "Санни Смайлс", 150), actor(2, "Труди", 500)
    scene = build_scene({"npc": sunny, "nearby": [sunny, trudy]}, "Труди, налей мне виски", CONFIG, talks)
    assert scene.target is trudy


def test_looking_at_a_dog_while_calling_someone():
    dog = actor(9, "Шайен", 80, kind="creature")
    trudy = actor(2, "Труди", 500)
    assert build_scene({"npc": dog, "nearby": [dog, trudy]}, "Труди, это твоя собака?", CONFIG, talks).target is trudy


def test_without_crosshair_the_closest_facing_npc_answers():
    dog = actor(9, "Шайен", 80, kind="creature")
    away = actor(1, "Санни Смайлс", 300, sees=False)
    trudy = actor(2, "Труди", 500)
    scene = build_scene({"npc": None, "nearby": [dog, away, trudy]}, "Есть кто?", CONFIG, talks)
    assert scene.target is trudy


def test_npc_right_next_to_the_player_answers_with_their_back_turned():
    chet = actor(3, "Чет", 180, sees=False)  # facing his shelves, the player beside him
    assert build_scene({"npc": None, "nearby": [chet]}, "Эй, Чет", CONFIG, talks).target is chet
    away = actor(3, "Чет", 500, sees=False)
    assert build_scene({"npc": None, "nearby": [away]}, "Эй", CONFIG, talks).target is None


def test_last_partner_keeps_answering_without_crosshair_or_line_of_sight():
    chet = actor(3, "Чет", 900, sees=False)  # behind the counter while the player jumps on the fridges
    trudy = actor(2, "Труди", 400)
    message = {"npc": None, "nearby": [trudy, chet]}
    assert build_scene(message, "Ну давай, зови всех", CONFIG, talks, partner_ref=3).target is chet
    assert build_scene(message, "Ну давай, зови всех", CONFIG, talks).target is trudy  # no partner: closest facing
    far = actor(3, "Чет", 1500, sees=False)
    assert build_scene({"npc": None, "nearby": [far]}, "Эй", CONFIG, talks, partner_ref=3).target is None


def test_nobody_to_talk_to():
    assert build_scene({"npc": None, "nearby": [actor(1, "Труди", 1500)]}, "Эй", CONFIG, talks).target is None


def test_mentioned_bystanders_but_not_generic_names():
    sunny, trudy = actor(1, "Санни Смайлс", 150), actor(2, "Труди", 500)
    settler_a, settler_b = actor(3, "Житель Гудспрингс", 300), actor(4, "Житель Гудспрингс", 350)
    scene = build_scene({"npc": sunny, "nearby": [sunny, settler_a, settler_b, trudy]},
                        "А что Труди скажет? И житель гудспрингс тоже?", CONFIG, talks)
    assert [a["name"] for a in scene.mentioned] == ["Труди"]
    assert [a["name"] for a in mentioned_in("Спроси у Труди, она знает", scene)] == ["Труди"]


def test_npc_in_combat_answers_when_spoken_to_but_does_not_chime_in():
    angry_chet = actor(3, "Чет", 200, in_combat=True)  # the player is shooting up his shop
    scene = build_scene({"npc": None, "nearby": [angry_chet]}, "Что ты мне сделаешь?", CONFIG, talks)
    assert scene.target is angry_chet

    sunny = actor(1, "Санни Смайлс", 150)
    fighting = actor(2, "Труди", 300, in_combat=True)
    scene = build_scene({"npc": sunny, "nearby": [sunny, fighting]}, "А Труди что думает?", CONFIG, talks)
    assert scene.mentioned == []


def test_sleeping_bystander_does_not_overhear_but_wakes_when_spoken_to():
    sleeper = actor(2, "Фрэнк Уизерс", 300, sleeping=True)
    message = {"npc": actor(1, "Сэмми Уизерс", 100), "nearby": [actor(1, "Сэмми Уизерс", 100), sleeper]}
    assert [a["ref_id"] for a in build_scene(message, "Привет", CONFIG, talks).audience] == [1]
    message["npc"] = sleeper
    assert build_scene(message, "Просыпайся", CONFIG, talks).target["ref_id"] == 2


def test_a_shared_surname_does_not_name_the_whole_family():
    sammy, kenny, mom = actor(1, "Сэмми Уизерс", 100), actor(2, "Кенни Уизерс", 150), actor(3, "Миссис Уизерс", 200)
    message = {"npc": sammy, "nearby": [sammy, kenny, mom]}
    scene = build_scene(message, "Я видел, где Кенни Уизерс.", CONFIG, talks)
    assert [a["ref_id"] for a in scene.mentioned] == [2]


def test_npc_lines_reach_whoever_they_call_by_name_or_as_family():
    sammy, kenny, frank = actor(1, "Сэмми Уизерс", 100), actor(2, "Кенни Уизерс", 150), actor(3, "Фрэнк Уизерс", 200)
    audience = [sammy, kenny, frank]
    assert addressed_in("Кенни, замолчи!", audience, sammy) == [kenny]
    assert addressed_in("Папа, скажи хоть что-нибудь!", audience, sammy, [(frank, "father")]) == [frank]
    assert addressed_in("Папа, скажи хоть что-нибудь!", audience, sammy) == []  # no family in lore
    assert addressed_in("Я, Сэмми, не боюсь.", audience, sammy) == []  # not to herself


def test_the_one_called_last_answers():
    trudy, sunny, local = actor(1, "Труди", 100), actor(2, "Санни Смайлс", 150), actor(3, "Ринго", 200)
    audience = [trudy, sunny, local]
    line = "Труди, ты права, в наших краях сейчас неспокойно. Береги себя, Санни!"
    assert addressed_in(line, audience, local) == [sunny, trudy]
    scene = build_scene({"npc": local, "nearby": [local, trudy, sunny]}, "Береги её, Санни, и ты, Ринго", CONFIG, talks)
    assert scene.target is local and scene.mentioned == [sunny]
    scene = build_scene({"npc": sunny, "nearby": [sunny, trudy, local]}, "Ринго, слышал? И ты, Труди", CONFIG, talks)
    assert scene.target is local and scene.mentioned == [trudy]


def test_a_town_or_faction_does_not_call_its_nameless_residents():
    trudy = actor(1, "Труди", 100)
    resident = actor(2, "Житель Гудспрингс", 200, generic=True)
    king = actor(3, "Член банды Королей", 250, generic=True)
    audience = [trudy, resident, king]
    assert addressed_in("Возвращайся живым, это лучший подарок для всего Гудспрингс.", audience, trudy) == []
    assert addressed_in("Короли нынче злые.", audience, trudy) == []
    assert addressed_in("Эй, житель Гудспрингс, ты что скажешь?", audience, trudy) == [resident]
    # Without the flag (no catalog) a name is still matched by any of its words, as before.
    assert addressed_in("Для всего Гудспрингс.", [trudy, actor(2, "Житель Гудспрингс", 200)], trudy) != []


def test_whoever_is_attacking_the_player_hears_them_shout_in_the_fight():
    """As it went with Barton Thorn: running off, back turned, the player yelling "stop!" after him."""
    for distance, sees in ((326, False), (745, True), (592, False)):
        barton = actor(1, "Бартон Торн", distance, sees=sees, in_combat=True, fighting_player=True)
        gecko = actor(2, "Геккон", 930, kind="creature", in_combat=True, fighting_player=True)
        scene = build_scene({"npc": None, "nearby": [barton, gecko]}, "Да стой ты!", CONFIG, talks)
        assert scene.target is barton, (distance, sees)


def test_the_attacker_answers_before_a_bystander_standing_closer():
    bystander = actor(1, "Труди", 150)
    attacker = actor(2, "Бартон Торн", 600, sees=False, in_combat=True, fighting_player=True)
    scene = build_scene({"npc": None, "nearby": [bystander, attacker]}, "Прекрати стрелять!", CONFIG, talks)
    assert scene.target is attacker


def test_an_attacker_out_of_earshot_doesnt_hear():
    far = actor(1, "Бартон Торн", 1500, in_combat=True, fighting_player=True)
    assert build_scene({"npc": None, "nearby": [far]}, "Стой!", CONFIG, talks).target is None
