from fnvai.stress import Stresser, render, strip_marks


def test_the_dialogue_models_marks_reach_the_voice_only(tmp_path):
    assert strip_marks("Нет вод+ы, +5 к силе.") == "Нет воды, +5 к силе."
    s = stresser(tmp_path, "Мох+аве\n")
    # The model marked the homograph from the meaning; the list adds the rest.
    assert s.apply("Нет вод+ы в Мохаве.", "ru", "acute") == "Нет воды́ в Мохáве.".replace("a", "а")
    assert s.apply("Нет вод+ы.", "ru", "none") == "Нет воды."
    assert s.apply("Нет вод+ы.", "en", "acute") == "Нет воды."


def stresser(tmp_path, words: str) -> Stresser:
    path = tmp_path / "stress.txt"
    path.write_text(words, encoding="utf-8")
    return Stresser(path, use_model=False)


def test_the_word_list_marks_words_in_any_case(tmp_path):
    s = stresser(tmp_path, "# comment\nМох+аве\nвод+ы\n")
    assert s.mark("Нет воды в Мохаве.") == "Нет вод+ы в Мох+аве."
    assert s.mark("Воды!") == "Вод+ы!"
    assert s.mark("Водопад") == "Водопад"  # only the whole word


def test_marks_are_written_the_way_the_engine_reads_them(tmp_path):
    assert render("вод+ы", "acute") == "воды́"
    assert render("вод+ы", "upper") == "водЫ"
    assert render("вод+ы", "plus") == "вод+ы"
    assert render("вод+ы", "none") == "воды"
    s = stresser(tmp_path, "вод+ы\nеё+\n")
    assert s.apply("Нет воды.", "ru", "acute") == "Нет воды́."
    assert s.apply("No water.", "en", "acute") == "No water."
    assert s.apply("Нет воды.", "ru", "none") == "Нет воды."


def test_a_mark_before_a_consonant_is_dropped():
    assert strip_marks("Такая т+ьма, +5 к силе.") == "Такая тьма, +5 к силе."
    assert render("т+ьма и дорог+а", "acute") == "тьма и дорога́"
    assert Stresser(use_model=False).apply("Глухая т+ьма.", "ru", "acute") == "Глухая тьма."


def test_only_homographs_keep_the_dialogue_models_marks():
    stresser = Stresser(use_model=False)
    assert stresser.apply("Добр+ое утр+о, нет вод+ы.", "ru", "upper") == "Доброе утро, нет водЫ."


def test_news_is_told_from_leading_by_the_word_before():
    stresser = Stresser(use_model=False)
    assert stresser.apply("Принесло нам добрые вести.", "ru", "upper") == "Принесло нам добрые вЕсти."
    assert stresser.apply("Надо вести дела.", "ru", "upper") == "Надо вести дела."


def test_one_deed_after_a_preposition_many_otherwise():
    stresser = Stresser(use_model=False)
    assert stresser.apply("Бродишь без дела.", "ru", "upper") == "Бродишь без дЕла."
    assert stresser.apply("Как дела?", "ru", "upper") == "Как дела?"
