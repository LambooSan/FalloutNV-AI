from fnvai.language import detect_language


def test_known_localizations():
    assert detect_language({"caps_name": "Крышка"}) == "ru"
    assert detect_language({"caps_name": "Крышки от бутылок"}) == "ru"
    assert detect_language({"caps_name": "Бутылочная крышка"}) == "ru"
    assert detect_language({"caps_name": "Bottle Cap"}) == "en"
    assert detect_language({"caps_name": "Kronkorken"}) == "de"


def test_unknown_cyrillic_translation_is_russian():
    assert detect_language({"caps_name": "Пробка"}) == "ru"


def test_missing_probe_defaults_to_english():
    assert detect_language(None) == "en"
    assert detect_language({"caps_name": ""}) == "en"


def test_override_wins():
    assert detect_language({"caps_name": "Крышка"}, override="en") == "en"
