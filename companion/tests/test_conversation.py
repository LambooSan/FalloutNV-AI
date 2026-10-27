from fnvai.conversation import ConversationConfig, build_scene, mentioned_in, mentions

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
