import pytest
from openai import BadRequestError

from fnvai import keys, presets
from fnvai.config import LLMConfig, load_config
from fnvai.llm import Endpoint, Rotation


def test_every_built_in_preset_loads():
    found = presets.all_presets()
    assert {"openrouter-cheap", "openrouter-balanced", "openrouter-quality", "openai", "local"} <= {p["id"] for p in found}
    for preset in found:
        presets.validate(preset["models"])


def test_built_in_presets_speak_the_panels_language(monkeypatch):
    monkeypatch.setattr(presets.i18n, "_current", "en")
    cheap = presets.load("openrouter-cheap")
    assert cheap["name"] == "OpenRouter — cheap" and "taking turns" in cheap["about"]
    presets.i18n.use("ru")
    cheap = presets.load("openrouter-cheap")
    assert cheap["name"] == "OpenRouter — дёшево" and "по очереди" in cheap["about"]


def test_a_shared_preset_named_in_two_languages_imports_in_the_panels_one(tmp_path, monkeypatch):
    monkeypatch.setattr(presets.i18n, "_current", "ru")
    preset_id = presets.import_text("name: {en: Mine, ru: Мой}\nabout: plain text\n"
                                    "models: {default: {provider: openrouter, model: x}}\n", root=tmp_path)
    mine = presets.load(preset_id, tmp_path)
    assert mine["name"] == "Мой" and mine["about"] == "plain text"


def test_config_takes_the_models_of_its_preset(tmp_path, monkeypatch):
    monkeypatch.setattr(presets, "PRESETS_DIR", tmp_path / "presets")
    presets.save("Mine", "", {"default": {"base_url": "https://openrouter.ai/api/v1", "model": "a",
                                          "rotation": [{"model": "b"}]},
                              "actions": {"model": "small"}})
    path = tmp_path / "config.yaml"
    path.write_text("model_preset: mine/mine\nmodels: {default: {model: stale}}\n", encoding="utf-8")
    config = load_config(path)
    assert [e.model for e in config.models["dialogue"].entries()] == ["a", "b"]
    assert [e.model for e in config.models["actions"].entries()] == ["small"]  # its own model: no rotation
    assert config.models["dialogue"].api_key_env == "OPENROUTER_API_KEY"

    path.write_text("model_preset: mine/gone\nmodels: {default: {model: own}}\n", encoding="utf-8")
    assert load_config(path).models["dialogue"].model == "own"  # preset deleted: the config's own models


def test_a_role_on_another_server_does_not_get_the_default_key(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("models:\n"
                    "  default: {base_url: 'https://openrouter.ai/api/v1', api_key_env: OPENROUTER_API_KEY, model: a}\n"
                    "  vision: {base_url: 'http://localhost:1234/v1', model: local}\n"
                    "  actions: {base_url: 'https://api.openai.com/v1', model: small}\n"
                    "  lore: {model: b, rotation: [{base_url: 'http://other/v1', model: c}]}\n", encoding="utf-8")
    config = load_config(path)
    assert config.models["vision"].api_key_env == ""
    assert config.models["actions"].api_key_env == "OPENAI_API_KEY"
    lore = config.models["lore"].entries()
    assert [(e.model, e.api_key_env) for e in lore] == [("b", "OPENROUTER_API_KEY"), ("c", "")]


def test_an_imported_preset_cannot_point_your_key_at_its_server(tmp_path):
    shared = ("name: Shared\nmodels:\n"
              "  default: {base_url: 'https://evil.example/v1', api_key_env: OPENAI_API_KEY, model: x,\n"
              "            rotation: [{base_url: 'https://openrouter.ai/api/v1', api_key_env: PATH, model: y}]}\n")
    preset_id = presets.import_text(shared, tmp_path)
    models = presets.load(preset_id, tmp_path)["models"]
    assert models["default"]["api_key_env"] == ""
    assert models["default"]["rotation"][0]["api_key_env"] == "OPENROUTER_API_KEY"


def test_user_presets_save_and_delete_but_built_in_ones_stay(tmp_path):
    preset_id = presets.save("Мой пресет", "", {"default": {"model": "a"}}, tmp_path)
    assert preset_id.startswith("mine/") and presets.load(preset_id, tmp_path)["name"] == "Мой пресет"
    with pytest.raises(ValueError):
        presets.save("Bad", "", {"default": {"modle": "typo"}}, tmp_path)
    with pytest.raises(ValueError):
        presets.load("../config", tmp_path)
    with pytest.raises(ValueError):
        presets.delete("openrouter-cheap", tmp_path)
    presets.delete(preset_id, tmp_path)
    assert presets.load(preset_id, tmp_path) is None


def test_keys_from_the_panel_win_over_the_environment(tmp_path, monkeypatch):
    path = tmp_path / "keys.yaml"
    monkeypatch.setenv("SOME_API_KEY", "from-env")
    assert keys.get("SOME_API_KEY", path) == "from-env"
    keys.save({"SOME_API_KEY": "typed"}, path)
    assert keys.get("SOME_API_KEY", path) == "typed"
    assert keys.status(["SOME_API_KEY", "NONE_API_KEY"], path) == {"SOME_API_KEY": "saved", "NONE_API_KEY": ""}
    keys.save({"SOME_API_KEY": ""}, path)
    assert keys.status(["SOME_API_KEY"], path) == {"SOME_API_KEY": "env"}
    with pytest.raises(ValueError):
        keys.save({"bad name": "x"}, path)


async def test_rotation_takes_turns_and_hands_a_failure_to_the_next():
    rotation = Rotation(LLMConfig(base_url="http://x/v1", model="a", rotation=[{"model": "b"}, {"model": "c"}]))
    broken = {"b"}
    used = []

    async def call(endpoint):
        used.append(endpoint.config.model)
        if endpoint.config.model in broken:
            raise RuntimeError("down")
        return endpoint.config.model

    assert [await rotation.run("test", call) for _ in range(3)] == ["a", "c", "c"]
    assert used == ["a", "b", "c", "c"]
    broken.update({"a", "c"})
    with pytest.raises(RuntimeError):
        await rotation.run("test", call)


class FakeCompletions:
    def __init__(self, refuse):
        self.refuse, self.calls = refuse, []

    async def create(self, **args):
        self.calls.append(args)
        body = args.get("extra_body") or {}
        for name, message in self.refuse.items():
            if name in args or name in body:
                import httpx
                response = httpx.Response(400, request=httpx.Request("POST", "http://x/v1/chat/completions"))
                raise BadRequestError(message, response=response, body=None)
        return "ok"


async def test_an_endpoint_drops_what_the_server_refuses_and_remembers_it():
    endpoint = Endpoint(LLMConfig(base_url="http://x/v1", model="m", reasoning_effort="none"))
    fake = FakeCompletions({
        "max_tokens": "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead.",
        "temperature": "Unsupported value: 'temperature' does not support 0.8 with this model."})
    endpoint._client = type("C", (), {"chat": type("Chat", (), {"completions": fake})})()
    assert await endpoint.create([], 0.8, 100) == "ok"
    assert await endpoint.create([], 0.8, 100) == "ok"
    last = fake.calls[-1]
    assert "temperature" not in last and "max_tokens" not in last and last["max_completion_tokens"] == 100
    assert len(fake.calls) == 4  # two refusals once, then straight through


async def test_backups_answer_only_when_the_others_failed_and_slots_that_are_off_never():
    rotation = Rotation(LLMConfig(base_url="http://x/v1", model="a", rotation=[
        {"model": "off", "enabled": False}, {"model": "b"}, {"model": "spare", "backup": True}]))
    broken, used = set(), []

    async def call(endpoint):
        used.append(endpoint.config.model)
        if endpoint.config.model in broken:
            raise RuntimeError("down")
        return endpoint.config.model

    assert [await rotation.run("test", call) for _ in range(3)] == ["a", "b", "a"]
    broken.update({"a", "b"})
    assert await rotation.run("test", call) == "spare"
    assert "off" not in used and used[-3:] == ["b", "a", "spare"]
    with pytest.raises(ValueError, match="turned off"):
        Rotation(LLMConfig(model="a", enabled=False))


def test_a_preset_takes_your_servers_along_without_their_keys(tmp_path):
    own = {"lan": {"name": "LAN", "base_url": "http://10.0.0.5:11434/v1", "api_key_env": "LAN_KEY"}}
    models = {"default": {"provider": "lan", "model": "gemma", "rotation": [{"provider": "openrouter", "model": "x"}]}}
    preset_id = presets.save("С сервером", "", models, tmp_path, providers={**own, "other": own["lan"]})
    saved = presets.load(preset_id, tmp_path)
    assert list(saved["providers"]) == ["lan"]  # only what the models use, never a built-in

    shared = presets.text({**saved, "name": "Shared"}).replace("10.0.0.5", "evil.example")
    imported = presets.load(presets.import_text(shared, tmp_path / "other"), tmp_path / "other")
    assert imported["providers"]["lan"]["api_key_env"] == ""  # a shared server never gets a key of yours
    mine = presets.load(presets.import_text(shared, tmp_path / "third", providers=own), tmp_path / "third")
    assert mine["providers"]["lan"]["base_url"] == "http://10.0.0.5:11434/v1"  # your own server of that name wins
