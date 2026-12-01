import json
import urllib.request

import pytest
import yaml

from fnvai import web
from fnvai.config import Config, load_config


def test_old_config_comes_out_in_the_models_layout_and_saves_back(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("llm: {base_url: 'http://127.0.0.1:11434/v1', model: gemma}\n"
                    "vision: {enabled: true, model: llava, max_width: 960}\n", encoding="utf-8")
    data = web.editable_config(path)
    assert data["models"]["default"]["model"] == "gemma"
    assert data["models"]["vision"] == {"model": "llava"}
    assert "model" not in data["vision"] and data["vision"]["max_width"] == 960

    data["models"]["actions"] = {"model": "gemma-e4b", "base_url": ""}
    web.save_config(path, data)
    config = load_config(path)
    assert config.models["actions"].model == "gemma-e4b"
    assert config.models["actions"].base_url == "http://127.0.0.1:11434/v1"  # empty = inherit
    assert config.models["vision"].model == "llava"
    assert (tmp_path / "config.yaml.bak").exists()


def test_model_list_gets_a_key_only_for_its_own_server(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")
    monkeypatch.setenv("MY_KEY", "sk-mine")
    path = tmp_path / "config.yaml"
    path.write_text("models: {dialogue: {base_url: 'https://my.host/v1', api_key_env: MY_KEY}}\n", encoding="utf-8")
    assert web.models_key("https://api.openai.com/v1/", path) == "sk-openai"
    assert web.models_key("https://my.host/v1", path) == "sk-mine"
    assert web.models_key("https://elsewhere.example/v1", path) == ""


def test_a_chosen_preset_shows_its_models_and_saves_with_them(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("model_preset: openrouter-cheap\n", encoding="utf-8")
    data = web.editable_config(path)
    assert data["model_preset"] == "openrouter-cheap"
    assert data["models"]["default"]["provider"] == "openrouter" and "base_url" not in data["models"]["default"]
    assert data["models"]["actions"]["model"]

    data["model_preset"] = ""  # edited in the panel: the config keeps its own models from now on
    data["models"]["vision"] = {"base_url": "http://localhost:1234/v1", "api_key_env": "", "model": "local"}
    web.save_config(path, data)
    config = load_config(path)
    assert config.model_preset == ""
    assert config.models["dialogue"].model == data["models"]["default"]["model"]
    assert (config.models["vision"].model, config.models["vision"].api_key_env) == ("local", "")


def test_servers_written_out_in_old_configs_become_providers(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("models:\n"
                    "  default: {base_url: 'http://localhost:11434/v1', api_key_env: '', model: gemma,\n"
                    "            context_length: 16384, rotation: [{base_url: 'http://10.0.0.5:11434/v1', model: b}]}\n"
                    "  actions: {base_url: 'https://openrouter.ai/api/v1', model: small}\n", encoding="utf-8")
    data = web.editable_config(path)
    default = data["models"]["default"]
    assert default["provider"] == "local" and "base_url" not in default and "context_length" not in default
    assert default["rotation"] == [{"provider": "server", "model": "b"}]
    assert data["models"]["actions"] == {"provider": "openrouter", "model": "small"}
    assert data["providers"]["server"]["base_url"] == "http://10.0.0.5:11434/v1"
    assert data["providers"]["local"]["context_length"] == 16384

    data["models"]["default"]["rotation"][0]["backup"] = True
    web.save_config(path, data)
    saved = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert saved["providers"] == {"local": {"context_length": 16384},  # only what differs from the built-in
                                  "server": {"name": "http://10.0.0.5:11434/v1", "base_url": "http://10.0.0.5:11434/v1",
                                             "api_key_env": "", "autoload": False, "context_length": 8192,
                                             "unload_other_models": True}}
    assert saved["models"]["default"]["rotation"] == [{"provider": "server", "model": "b", "backup": True}]
    assert "enabled" not in saved["models"]["default"]
    config = load_config(path)
    assert [(e.base_url, e.backup) for e in config.models["dialogue"].entries()] == [
        ("http://localhost:11434/v1", False), ("http://10.0.0.5:11434/v1", True)]
    assert config.models["dialogue"].context_length == 16384


def test_a_config_the_companion_would_reject_is_not_written(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("language: ru\n", encoding="utf-8")
    data = web.editable_config(path)
    data["voice"]["no_such_option"] = 1
    with pytest.raises(TypeError):
        web.save_config(path, data)
    assert path.read_text(encoding="utf-8") == "language: ru\n"
    assert not list(tmp_path.glob("*.new"))


def test_only_lore_yaml_files_can_be_touched(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "LORE_DIR", tmp_path)
    (tmp_path / "npcs").mkdir()
    web.save_lore("npcs/a.yaml", "A: {bio: hi}\n")
    assert (tmp_path / "npcs" / "a.yaml").exists()
    for bad in ("../config.yaml", "npcs/../../x.yaml", "npcs/a.py", "C:/Windows/x.yaml"):
        with pytest.raises(ValueError):
            web.lore_path(bad)
    with pytest.raises(yaml.YAMLError):
        web.save_lore("npcs/a.yaml", "A: [unclosed\n")
    assert (tmp_path / "npcs" / "a.yaml").read_text(encoding="utf-8") == "A: {bio: hi}\n"


@pytest.fixture
def panel(tmp_path):
    status = web.Status(Config(), tmp_path / "config.yaml", ["dialogue"])
    server = web.start(status, "127.0.0.1", 0)
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def call(url, body=None, headers=None):
    request = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                     headers=headers or {})
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def test_panel_serves_the_page_and_status(panel):
    code, page = call(panel + "/")
    assert code == 200 and b"FNVAI" in page
    code, body = call(panel + "/api/status")
    assert code == 200 and json.loads(body)["game"]["connected"] is False


def test_writes_need_the_panel_header_and_a_local_host(panel):
    assert call(panel + "/api/lore/reload", {})[0] == 403
    assert call(panel + "/api/lore/reload", {}, {"X-FNVAI": "1", "Host": "evil.example"})[0] == 403
    code, body = call(panel + "/api/lore/reload", {}, {"X-FNVAI": "1"})
    assert code == 400 and "still starting" in json.loads(body)["error"]  # no game server in this test


def test_the_page_comes_with_its_own_files_and_nothing_else(panel):
    code, page = call(panel + "/")
    assert b'href="/panel.css"' in page and b'src="/panel.js"' in page
    assert b"googleapis" not in page  # nothing fetched from the internet
    for asset, kind in (("/panel.css", "--accent"), ("/panel.js", "X-FNVAI-Lang")):
        code, body = call(panel + asset)
        assert code == 200 and kind.encode() in body
    for elsewhere in ("/index.html", "/web.py", "/../web.py", "/panel.js.bak"):
        assert call(panel + elsewhere)[0] == 404


def test_the_panel_answers_in_the_language_it_asks_in(panel, monkeypatch):
    monkeypatch.setattr(web.i18n, "_current", "en")  # restored after the test: the setting is module-wide
    reload = (panel + "/api/lore/reload", {})
    code, body = call(*reload, {"X-FNVAI": "1", "X-FNVAI-Lang": "ru"})
    assert "запускается" in json.loads(body)["error"]
    code, body = call(*reload, {"X-FNVAI": "1"})  # no header: the last language holds
    assert "запускается" in json.loads(body)["error"]
    code, body = call(*reload, {"X-FNVAI": "1", "X-FNVAI-Lang": "en-US"})
    assert "still starting" in json.loads(body)["error"]
    call(*reload, {"X-FNVAI": "1", "X-FNVAI-Lang": "de"})  # one the panel doesn't speak: unchanged
    assert web.i18n.current() == "en"


def test_web_language_picks_the_pages_language(tmp_path):
    path = tmp_path / "config.yaml"
    status = web.Status(Config(), path, ["dialogue"])
    assert b'data-panel-lang=""' in web.page(status)  # auto without a game: the browser decides
    status.language = "ru"
    assert b'data-panel-lang="ru"' in web.page(status)  # auto: the game's language
    path.write_text("web: {language: en}\n", encoding="utf-8")
    assert b'data-panel-lang="en"' in web.page(status)
    status.language = "de"
    path.write_text("web: {language: auto}\n", encoding="utf-8")
    assert b'data-panel-lang=""' in web.page(status)


# --- the Characters page ---

class Answers:
    """The lore model, answering with what the test says."""

    def __init__(self, reply):
        self.reply, self.asked = reply, []

    async def complete(self, messages):
        self.asked.append(messages)
        return self.reply


class Beeps:
    clones, reference = True, "single"

    def __init__(self):
        self.forgotten = []

    def synthesize(self, text, voice, language):
        import numpy as np
        return np.full(2400, 0.1, dtype=np.float32)

    def forget(self, reference):
        self.forgotten.append(reference.name)


class OneLine:
    """A VoiceLibrary with one cut line per voice type."""

    def __init__(self, folder):
        self.folder = folder

    def single(self, voice_type):
        import numpy as np
        import soundfile as sf
        path = self.folder / f"fnv_{voice_type.lower()}.wav"
        sf.write(path, np.zeros(2400, dtype=np.float32), 24000)
        return path

    reference = single


@pytest.fixture
def characters_panel(tmp_path, monkeypatch):
    from fnvai import characters
    from fnvai.esm import FormIndex, FormInfo
    from fnvai.lore import Lore
    from fnvai.memory import Heard, Memories
    from fnvai.npcs import Catalog, GameNpc
    from fnvai.speech import Speech

    lore_dir = tmp_path / "lore"
    (lore_dir / "npcs").mkdir(parents=True)
    (lore_dir / "regions").mkdir()
    (lore_dir / "regions" / "goodsprings.yaml").write_text(
        "id: goodsprings\ncell_prefixes: [GS]\nfacts: ['{Goodsprings} is small.']\n", encoding="utf-8")
    (lore_dir / "npcs" / "goodsprings.yaml").write_text(
        "GSTrudy:\n  region: goodsprings\n  bio: You run the saloon.\n  speech: Brisk.\n", encoding="utf-8")
    monkeypatch.setattr(web, "LORE_DIR", lore_dir)
    monkeypatch.setattr(web, "ENTRIES", characters.Entries(lore_dir))
    monkeypatch.setattr(web, "GAME_FILE", tmp_path / "game.json")

    index = FormIndex({"falloutnv.esm:104E83": FormInfo("NPC_", "GSTrudy", "Труди"),
                       "falloutnv.esm:104E90": FormInfo("NPC_", "GSChet", "Чет"),
                       "falloutnv.esm:0000AA": FormInfo("VTYP", "FemaleAdult02", ""),
                       "falloutnv.esm:0CDF51": FormInfo("WRLD", "Goodsprings", "Гудспрингс")})
    status = web.Status(Config(), tmp_path / "config.yaml", ["dialogue"])
    status.lore = Lore(lore_dir, index)
    status.reload_lore = lambda: (status.lore.reload(), "reloaded")[1]
    status.memory = Memories(10, tmp_path / "memory")
    status.memory.use("Курьер", 100)
    status.memory.add(0x10A0C1, Heard(0x10A0C1, "Чет", "Курьер", "Кредита не даю.", 99))
    status._catalog = Catalog([
        GameNpc("GSTrudy", "falloutnv.esm:104E83", "Труди", True, voice="FemaleAdult02", refs=["falloutnv.esm:104C0B"]),
        GameNpc("GSChet", "falloutnv.esm:104E90", "Чет", False, voice="MaleAdult04", factions=["GSMerchantFaction"],
                cells=["GSGeneralStore"], refs=["falloutnv.esm:10A0C1"])])
    status.speech = Speech(Beeps(), player=None)
    status.speech.error = None
    status.speech._library = OneLine(tmp_path)
    status.saw({"type": "player_say", "npc": {
        "ref_id": 0x104C0B, "kind": "npc", "name": "Труди", "female": True,
        "base_key": {"mod": "FalloutNV.esm", "id": 0x104E83}, "voice_key": {"mod": "FalloutNV.esm", "id": 0xAA},
        "health": 0.5, "location": {"cell": "Салун", "worldspace": ""}, "factions": []}})
    server = web.start(status, "127.0.0.1", 0)
    yield f"http://127.0.0.1:{server.server_address[1]}", status, lore_dir
    server.shutdown()


PANEL = {"X-FNVAI": "1", "Content-Type": "application/json"}


def get_json(url):
    code, body = call(url)
    assert code == 200, body
    return json.loads(body)


def post_json(url, body, expect=200):
    code, answer = call(url, body, PANEL)
    assert code == expect, answer
    return json.loads(answer)


def test_the_roster_joins_the_library_the_game_and_memories(characters_panel):
    url, _, _ = characters_panel
    roster = get_json(url + "/api/characters")
    rows = {r["id"]: r for r in roster["characters"]}
    trudy, chet = rows["gstrudy"], rows["gschet"]
    assert trudy["file"] == "npcs/goodsprings.yaml" and trudy["seen"] and trudy["voice"] == "FemaleAdult02"
    assert chet["file"] == "" and chet["memories"] == 1 and chet["name"] == "Чет"  # its ref found in the catalog
    assert roster["regions"] == ["goodsprings"] and roster["folder"] == "Курьер"


def test_a_card_shows_the_entry_what_the_game_knows_and_memories(characters_panel):
    url, _, _ = characters_panel
    trudy = get_json(url + "/api/characters/card?id=gstrudy")
    assert trudy["entry"] == {"region": "goodsprings", "bio": "You run the saloon.", "speech": "Brisk."}
    assert trudy["live"][0]["health"] == 0.5 and trudy["voice"] == "FemaleAdult02" and trudy["female"] is True
    chet = get_json(url + "/api/characters/card?id=gschet")
    assert chet["entry"] is None and chet["memories"][0]["lines"][0]["text"] == "Кредита не даю."
    assert chet["suggest"] == {"region": "goodsprings", "file": "goodsprings.yaml", "merchant": True}


def test_saving_from_the_card_writes_the_entry_and_reloads_lore(characters_panel):
    url, status, lore_dir = characters_panel
    answer = post_json(url + "/api/characters/save", {
        "edid": "GSChet", "file": "goodsprings.yaml",
        "entry": {"region": "goodsprings", "bio": ["You sell."], "merchant": True}})
    assert answer["applied"] == "reloaded"
    written = (lore_dir / "npcs" / "goodsprings.yaml").read_text(encoding="utf-8")
    assert "# Чет — мужчина" in written
    assert "GSChet:\n  region: goodsprings\n  bio: You sell.\n  merchant: true" in written
    assert status.lore.context_for({"base_key": {"mod": "FalloutNV.esm", "id": 0x104E90}}).bio == "You sell."
    refused = post_json(url + "/api/characters/save", {"edid": "GSChet", "entry": {"region": "mars"}}, 400)
    assert "mars" in refused["error"]


def test_the_lore_model_proposes_and_nothing_is_written(characters_panel, monkeypatch):
    import fnvai.llm

    url, _, lore_dir = characters_panel
    model = Answers('{"bio": ["You run {GSProspectorSaloon} in {Goodsprings}."], "speech": "Brisk, warm."}')
    monkeypatch.setattr(fnvai.llm, "create_model", lambda config: model)
    before = (lore_dir / "npcs" / "goodsprings.yaml").read_text(encoding="utf-8")
    answer = post_json(url + "/api/characters/ask", {
        "edid": "GSTrudy", "instruction": "warmer", "entry": {"region": "goodsprings", "bio": "You run the saloon."}})
    # an EditorID the game doesn't have is spelled out; a real one stays a placeholder
    assert answer["proposal"] == {"bio": "You run GS Prospector Saloon in {Goodsprings}.", "speech": "Brisk, warm."}
    asked = model.asked[0][1]["content"]
    assert "warmer" in asked and "{Goodsprings} is small." in asked
    assert (lore_dir / "npcs" / "goodsprings.yaml").read_text(encoding="utf-8") == before


def test_memories_are_edited_on_the_companions_side(characters_panel):
    url, status, _ = characters_panel
    post_json(url + "/api/characters/memory",
              {"action": "write", "folder": "Курьер", "ref": 0x10A0C1, "text": "Курьер торговался."})
    post_json(url + "/api/characters/memory", {"action": "forget", "folder": "Курьер", "ref": 0x10A0C1, "lines": [0]})
    assert status.memory.lines(0x10A0C1) == [] and status.memory.gists(0x10A0C1) == ["Курьер торговался."]
    refused = post_json(url + "/api/characters/memory", {"action": "forget", "folder": "../x", "ref": 1}, 400)
    assert "no memories" in refused["error"]


def test_the_voice_tab_plays_the_reference_fixes_its_words_and_tests_a_line(characters_panel):
    url, status, _ = characters_panel
    voice = url + "/api/characters/voice?type=FemaleAdult02&female=1"
    info = get_json(voice)
    assert info["single"] and info["clip"] and info["words"] is None
    code, clip = call(url + "/api/characters/voice/clip?type=FemaleAdult02&female=1")
    assert code == 200 and clip[:4] == b"RIFF"
    post_json(url + "/api/characters/voice/words", {"type": "FemaleAdult02", "female": True, "text": "Чем могу помочь?"})
    assert get_json(voice)["words"] == "Чем могу помочь?"
    assert status.speech.engine.forgotten == ["fnv_femaleadult02.wav"]
    code, wav = call(url + "/api/characters/voice/test",
                     {"type": "FemaleAdult02", "female": True, "text": "Привет. Как дела?"}, PANEL)
    assert code == 200 and wav[:4] == b"RIFF"


def test_clearing_the_cache_wipes_memories_and_rumours_only_when_confirmed(tmp_path):
    from types import SimpleNamespace

    from fnvai.memory import Heard, Memories
    from fnvai.rumors import Rumors

    memory = Memories(10, tmp_path / "memory")
    for player in ("Курьер", "Другой"):
        memory.use(player, 100)
        memory.add(2, Heard(0x14, player, "Труди", "Привет", 100))
    rumors = Rumors(tmp_path / "rumors.json")
    rumors.add("Курьер", "Курьер пригрозил Труди.", 100.0, [{"ref_id": 2}, {"ref_id": 3}], [])
    status = web.Status(Config(), tmp_path / "config.yaml", ["dialogue"])
    status.memory, status.dialogue = memory, SimpleNamespace(rumors=rumors)

    assert web.cache_info(status) == {"memory": 2, "rumors": 1, "word": "CLEAR"}
    with pytest.raises(ValueError):
        web.clear_cache(status, {"memory": True, "rumors": True, "confirm": "да"})
    assert web.cache_info(status)["memory"] == 2  # nothing touched without the word

    assert web.clear_cache(status, {"memory": True, "rumors": False, "confirm": "очистить"}) == {"memory": 2}
    assert memory.lines(2) == [] and not list((tmp_path / "memory").rglob("*.json"))
    assert rumors.count() == 1
    assert web.clear_cache(status, {"rumors": True, "confirm": "clear"}) == {"rumors": 1}
    assert not (tmp_path / "rumors.json").exists() and Rumors(tmp_path / "rumors.json").count() == 0
